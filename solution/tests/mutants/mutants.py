#!/usr/bin/env python3
"""Mock optimizers for evaluator self-verification.

usage: mutants.py MODE program.mini schema.json
Valid modes (the evaluator MUST accept them): identity, reorder_valid, dce_rename.
Buggy modes (the evaluator MUST reject them): everything else.
"""
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "evaluator"))
from mini import parse_program  # noqa: E402

KEYWORDS = {"NULL", "TRUE", "FALSE", "ASC", "DESC", "NF", "NL", "NULLEQ"}
ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def fmt(prog):
    return "".join("%s %s\n" % (op, ", ".join(ops)) if ops else "%s\n" % op for op, ops in prog)


def is_reg(tok):
    t = tok.split()[0] if tok.split() else tok
    return bool(ID.match(t)) and t.upper() not in KEYWORDS


def dests_srcs(op, ops):
    if op == "OUT":
        return [], [o for o in ops if is_reg(o)]
    if op == "LOAD":
        return [ops[0]], []
    if op in ("NLJOIN", "HJOIN"):
        return [ops[0], ops[1]], [o for o in ops[2:4]]
    if op == "SORT":
        return [ops[0]], [k.split()[0] for k in ops[1:]]
    if op == "TOPK":
        return [ops[0]], [k.split()[0] for k in ops[2:]]
    if op == "FILL":
        return [ops[0]], [ops[2]]
    return [ops[0]], [o for o in ops[1:] if is_reg(o)]


# ------------------------------------------------------------------ valid optimizers
def reorder_output(prog, force):
    ops_used = {op for op, _ in prog}
    if not force and ops_used & {"SORT", "TOPK"}:
        return prog
    *body, (o, outs) = prog
    assert o == "OUT"
    new = list(body)
    new.append(("IOTA", ["__z", outs[0]]))
    new.append(("SORT", ["__p", "__z DESC NL"]))
    names = []
    for i, r in enumerate(outs):
        new.append(("GATHER", ["__o%d" % i, r, "__p"]))
        names.append("__o%d" % i)
    new.append(("OUT", names))
    return new


def dce_rename(prog):
    live, keep = set(), []
    for op, ops in reversed(prog):
        d, s = dests_srcs(op, ops)
        if op == "OUT" or any(x in live for x in d):
            keep.append((op, ops))
            live -= set(d)
            live |= set(s)
    keep.reverse()
    mp = {}

    def rn(tok):
        if is_reg(tok):
            parts = tok.split()
            mp.setdefault(parts[0], "v%d" % len(mp))
            return " ".join([mp[parts[0]]] + parts[1:])
        return tok
    out = []
    for op, ops in keep:
        if op == "LOAD":
            out.append((op, [rn(ops[0]), ops[1]]))
        elif op == "TOPK":
            out.append((op, [rn(ops[0]), ops[1]] + [rn(k) for k in ops[2:]]))
        elif op in ("LEFT", "SUBSTR"):
            out.append((op, [rn(ops[0]), rn(ops[1])] + ops[2:]))
        elif op == "FILL":
            out.append((op, [rn(ops[0]), ops[1], rn(ops[2])]))
        else:
            out.append((op, [rn(o) for o in ops]))
    return out


# ------------------------------------------------------------------ buggy optimizers
def load_stats(schema_path):
    with open(schema_path) as f:
        return json.load(f)


def reg_columns(prog):
    m = {}
    for op, ops in prog:
        if op == "LOAD":
            t, c = ops[1].split(".")
            m[ops[0]] = (t.lower(), c.lower())
        else:
            d, _ = dests_srcs(op, ops)
            for x in d:
                m.pop(x, None)
    return m


def colstats(schema, t, c):
    for tn, td in schema.items():
        if tn.lower() == t:
            for cn, st in td["stats"]["columns"].items():
                if cn.lower() == c:
                    return td, st
    return None, None


def mutate(mode, prog, schema_path):
    out = []
    if mode == "drop_filter":
        return [("IOTA", ops) if op == "IDX" else (op, ops) for op, ops in prog]
    if mode == "swap_nf_nl":
        sw = {"NF": "NL", "NL": "NF"}
        for op, ops in prog:
            if op in ("SORT", "TOPK"):
                ops = [" ".join(sw.get(w.upper(), w) for w in o.split()) if i > (1 if op == "TOPK" else 0) else o
                       for i, o in enumerate(ops)]
            out.append((op, ops))
        return out
    if mode == "nulleq_flip":
        for op, ops in prog:
            if op in ("NLJOIN", "HJOIN"):
                ops = ops[:4] if len(ops) > 4 else ops + ["NULLEQ"]
            out.append((op, ops))
        return out
    if mode == "trim_as_rtrim":
        return [("RTRIM" if op == "TRIM" else op, ops) for op, ops in prog]
    if mode == "eq_to_is":
        return [("IS" if op == "EQ" else op, ops) for op, ops in prog]
    if mode == "and_or_swap":
        return [("OR" if op == "AND" else op, ops) for op, ops in prog]
    if mode == "nuke_wrap":
        return [("ADD", [ops[0], ops[1], "0"]) if op == "WRAP" else (op, ops) for op, ops in prog]
    if mode == "topk_off_by_one":
        for op, ops in prog:
            if op == "TOPK" and int(ops[1]) > 0:
                ops = [ops[0], str(int(ops[1]) - 1)] + ops[2:]
            out.append((op, ops))
        return out
    if mode == "slice_off_by_one":
        return [(op, [ops[0], ops[1], str(int(ops[2]) + 1)]) if op == "SLICE" else (op, ops) for op, ops in prog]
    if mode == "sort_drop_last_key":
        for op, ops in prog:
            first = 1 if op == "SORT" else 2
            if op in ("SORT", "TOPK") and len(ops) - first > 1:
                ops = ops[:-1]
            out.append((op, ops))
        return out
    if mode == "sort_unstable_desc_ties":  # reverses ASC/DESC of the last key
        for op, ops in prog:
            first = 1 if op == "SORT" else 2
            if op in ("SORT", "TOPK") and len(ops) > first:
                w = ops[-1].split()
                w[1] = "DESC" if w[1].upper() == "ASC" else "ASC"
                ops = ops[:-1] + [" ".join(w)]
            out.append((op, ops))
        return out
    if mode == "drop_first_filtered_row":
        return prog_drop_first_idx(prog)
    if mode.startswith("stats_"):
        schema = load_stats(schema_path)
        cols = reg_columns(prog)
        for i, (op, ops) in enumerate(prog):
            if mode == "stats_trust_nulls" and op == "ISNULL" and ops[1] in cols:
                td, st = colstats(schema, *cols[ops[1]])
                if st and st["nulls"] == 0:
                    out.append(("FILL", [ops[0], "FALSE", ops[1]]))
                    continue
            if mode == "stats_trust_max" and op == "GT" and ops[1] in cols and re.match(r"^-?\d+$", ops[2]):
                td, st = colstats(schema, *cols[ops[1]])
                if st and st.get("max") is not None and isinstance(st["max"], int) and st["max"] <= int(ops[2]):
                    out.append(("FILL", [ops[0], "FALSE", ops[1]]))
                    continue
            if mode == "stats_trust_unique" and op == "GROUP" and len(ops) == 2 and ops[1] in cols:
                td, st = colstats(schema, *cols[ops[1]])
                if st and st["nulls"] == 0 and st["distinct"] == td["stats"]["rows"] > 0:
                    out.append(("IOTA", ["__u", ops[1]]))
                    out.append(("GROUP", [ops[0], "__u"]))
                    continue
            if mode == "stats_trust_sorted" and op == "SORT" and len(ops) == 2:
                k = ops[1].split()
                if k[0] in cols and k[1].upper() == "ASC":
                    td, st = colstats(schema, *cols[k[0]])
                    h = st.get("histogram") if st else None
                    if h and h == sorted(h) and st["nulls"] == 0:
                        out.append(("IOTA", [ops[0], k[0]]))
                        continue
            out.append((op, ops))
        return out
    if mode == "hoist_arith":
        gat = {}      # reg -> (src, idx)
        ver = {}
        defv = {}
        res = []
        for op, ops in prog:
            d, s = dests_srcs(op, ops)
            if op == "GATHER":
                gat[ops[0]] = (ops[1], ops[2], ver.get(ops[1], 0), ver.get(ops[2], 0))
            if op in ("ADD", "SUB", "MUL", "DIV", "IDIV", "MOD", "LT", "GT", "EQ"):
                regs = [o for o in ops[1:] if is_reg(o)]
                if regs and all(r in gat for r in regs) and len({gat[r][1] for r in regs}) == 1 and all(
                        ver.get(gat[r][0], 0) == gat[r][2] and ver.get(gat[r][1], 0) == gat[r][3] for r in regs):
                    idx = gat[regs[0]][1]
                    new_ops = [ops[0] + "__h"] + [gat[o][0] if is_reg(o) else o for o in ops[1:]]
                    res.append((op, new_ops))
                    res.append(("GATHER", [ops[0], ops[0] + "__h", idx]))
                    for x in d:
                        ver[x] = ver.get(x, 0) + 1
                    continue
            for x in d:
                ver[x] = ver.get(x, 0) + 1
            res.append((op, ops))
        return res
    raise SystemExit("unknown mode " + mode)


def prog_drop_first_idx(prog):
    """Drop the first selected position of every IDX result (off-by-one filter)."""
    out = []
    for op, ops in prog:
        out.append((op, ops))
        if op == "IDX":
            d = ops[0]
            out.append(("IOTA", ["__q" + d, d]))
            out.append(("GT", ["__m" + d, "__q" + d, "0"]))
            out.append(("IDX", ["__k" + d, "__m" + d]))
            out.append(("GATHER", [d, d, "__k" + d]))
    return out


def main():
    mode, prog_path, schema_path = sys.argv[1], sys.argv[2], sys.argv[3]
    text = open(prog_path).read()
    if mode == "identity":
        sys.stdout.write(text)
        return
    if mode == "crash":
        sys.stderr.write("boom\n")
        sys.exit(3)
    if mode == "garbage":
        print("this is not a MiniVM program ???")
        return
    if mode == "empty":
        return
    if mode == "slow":
        time.sleep(5)
        sys.stdout.write(text)
        return
    prog = parse_program(text)
    if mode == "reorder_valid":
        prog = reorder_output(prog, False)
    elif mode == "reverse_always":
        prog = reorder_output(prog, True)
    elif mode == "dce_rename":
        prog = dce_rename(prog)
    else:
        prog = mutate(mode, prog, schema_path)
    sys.stdout.write(fmt(prog))


if __name__ == "__main__":
    main()
