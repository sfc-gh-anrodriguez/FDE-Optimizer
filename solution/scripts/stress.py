#!/usr/bin/env python3
"""Latency stress test for ./optimize: large programs and wide schemas.

usage: python3 solution/scripts/stress.py [--reps N] [--json]

Builds worst-case-shaped programs (long gather chains, deep join chains, huge AND trees,
many columns, long string pipelines) up to the VM's 20,000-instruction limit, plus a wide
synthetic schema (40 tables x 40 columns), and reports wall-clock latency percentiles for
`./optimize`. The optimizer must stay under the 1 s limit on every one of them; its own
internal budget is 0.80 s, after which it prints the original program verbatim.
"""
import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "solution", "evaluator"))
import runner  # noqa: E402

OPT = os.path.join(ROOT, "optimize")
EX = os.path.join(ROOT, "examples")
LIMIT_MS = 1000.0


def wide_schema(tmp, ntables=40, ncols=40, nrows=200):
    """A wide table set: ntables x ncols columns, with keys, refs, checks and sorted."""
    ts = {}
    for t in range(ntables):
        cols, rows = [], []
        for c in range(ncols):
            kind = ["INT", "NUM", "STR", "DATE"][c % 4]
            cols.append({"name": "c%d" % c, "type": kind})
        for r in range(nrows):
            row = []
            for c in range(ncols):
                kind = cols[c]["type"]
                if c == 0:
                    row.append(r)
                elif kind == "INT":
                    row.append((r * (c + 1)) % 97)
                elif kind == "NUM":
                    row.append("%d.%02d" % (r % 50, c % 100))
                elif kind == "STR":
                    row.append("s%d_%d" % (r % 13, c))
                else:
                    row.append("2024-%02d-%02d" % (c % 12 + 1, r % 28 + 1))
            rows.append(row)
        d = {"columns": cols, "key": ["c0"], "not_null": ["c0"], "rows": rows}
        if t > 0:
            d["refs"] = {"c4": "t0.c0"}
            for r in d["rows"]:
                r[4] = r[0] % nrows
        d["check"] = {"c8": [0, 1000]}
        ts["t%d" % t] = d
    data_path = os.path.join(tmp, "wide.json")
    with open(data_path, "w") as f:
        json.dump(ts, f)
    sch = runner.vm_schema(data_path)
    schema_path = os.path.join(tmp, "wide.schema.json")
    with open(schema_path, "w") as f:
        f.write(sch or "{}")
    return data_path, schema_path, ts


def gen_long_gather_chain(n):
    """n stages of filter + gather over many columns (the legacy shape, at scale)."""
    out = ["LOAD c%d, t0.c%d" % (i, i) for i in range(20)]
    cur = ["c%d" % i for i in range(20)]
    stage = 0
    while len(out) < n:
        stage += 1
        out.append("GE m%d, c0, %d" % (stage, stage % 50))
        out.append("IDX i%d, m%d" % (stage, stage))
        nxt = []
        for k, r in enumerate(cur):
            out.append("GATHER g%d_%d, %s, i%d" % (stage, k, r, stage))
            nxt.append("g%d_%d" % (stage, k))
            if len(out) >= n:
                break
        cur = nxt
        if stage > 2000:
            break
    out.append("OUT %s" % cur[0])
    return "\n".join(out) + "\n"


def gen_deep_join_chain(ntables):
    out = ["LOAD k0, t0.c0", "LOAD v0, t0.c1"]
    cur_l, cur_v = "k0", "v0"
    for t in range(1, ntables):
        out.append("LOAD rk%d, t%d.c4" % (t, t))
        out.append("LOAD rv%d, t%d.c1" % (t, t))
        out.append("HJOIN li%d, ri%d, %s, rk%d" % (t, t, cur_l, t))
        out.append("GATHER nk%d, %s, li%d" % (t, cur_l, t))
        out.append("GATHER nv%d, %s, li%d" % (t, cur_v, t))
        cur_l, cur_v = "nk%d" % t, "nv%d" % t
    out.append("OUT %s, %s" % (cur_l, cur_v))
    return "\n".join(out) + "\n"


def gen_huge_and_tree(n):
    out = ["LOAD a, t0.c0", "LOAD b, t0.c8"]
    preds = []
    for i in range(n):
        out.append("GE p%d, a, %d" % (i, i % 100))
        preds.append("p%d" % i)
    acc = preds[0]
    for i, p in enumerate(preds[1:]):
        out.append("AND x%d, %s, %s" % (i, acc, p))
        acc = "x%d" % i
    out.append("IDX w, %s" % acc)
    out.append("GATHER o, a, w")
    out.append("OUT o")
    return "\n".join(out) + "\n"


def gen_string_pipeline(n):
    out = ["LOAD s, t0.c2", "LOAD a, t0.c0"]
    cur = "s"
    for i in range(n):
        op = ["UPPER", "RTRIM", "TRIM"][i % 3]
        out.append("%s s%d, %s" % (op, i, cur))
        cur = "s%d" % i
        if i % 7 == 0:
            out.append("CAT s%dc, %s, 'x'" % (i, cur))
            cur = "s%dc" % i
    out.append("LEN l, %s" % cur)
    out.append("GT m, l, 2")
    out.append("IDX w, m")
    out.append("GATHER o, a, w")
    out.append("OUT o")
    return "\n".join(out) + "\n"


def gen_many_sorts(n):
    out = ["LOAD a, t0.c0", "LOAD b, t0.c1", "LOAD c, t0.c2"]
    cur = "a"
    for i in range(n):
        out.append("SORT p%d, %s ASC NF, b DESC NL, c ASC NF" % (i, cur))
        out.append("GATHER a%d, %s, p%d" % (i, cur, i))
        out.append("GATHER b, b, p%d" % i)
        out.append("GATHER c, c, p%d" % i)
        cur = "a%d" % i
    out.append("OUT %s" % cur)
    return "\n".join(out) + "\n"


def gen_wide_group(ncols):
    out = ["LOAD k, t0.c2"] + ["LOAD v%d, t0.c%d" % (i, i) for i in range(1, ncols)]
    out.append("GROUP g, k")
    out.append("GFIRST f, g")
    out.append("GATHER kk, k, f")
    aggs = ["kk"]
    for i in range(1, ncols):
        if i % 4 == 1:
            out.append("GSUM s%d, g, v%d" % (i, i))
            aggs.append("s%d" % i)
        else:
            out.append("GCOUNT n%d, g" % i)
            aggs.append("n%d" % i)
    out.append("OUT %s" % ", ".join(aggs[:8]))
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="stress-")
    data_path, schema_path, _ = wide_schema(tmp)

    cases = {
        "gather_chain_1k": gen_long_gather_chain(1000),
        "gather_chain_5k": gen_long_gather_chain(5000),
        "gather_chain_20k": gen_long_gather_chain(19990),
        "deep_join_chain_39": gen_deep_join_chain(39),
        "and_tree_1k": gen_huge_and_tree(500),
        "and_tree_4k": gen_huge_and_tree(2000),
        "string_pipeline_2k": gen_string_pipeline(1800),
        "many_sorts_300": gen_many_sorts(300),
        "wide_group_40": gen_wide_group(40),
    }
    # the deadline path must also be fast and must print the original verbatim
    big = os.path.join(tmp, "deadline.mini")
    big_text = gen_long_gather_chain(19990)
    with open(big, "w") as f:
        f.write(big_text)
    t0 = time.perf_counter()
    r = subprocess.run([OPT, big, schema_path], capture_output=True, text=True,
                       env=dict(os.environ, MINIVM_OPT_BUDGET="0.05"))
    dl_ms = (time.perf_counter() - t0) * 1000
    dl_ok = r.returncode == 0 and r.stdout == big_text

    rows, all_ms, failures = [], [], []
    for name, text in sorted(cases.items()):
        pp = os.path.join(tmp, name + ".mini")
        with open(pp, "w") as f:
            f.write(text)
        ninstr = len([x for x in text.splitlines() if x.strip()])
        times, changed, errs = [], False, ""
        for _ in range(args.reps):
            t0 = time.perf_counter()
            r = subprocess.run([OPT, pp, schema_path], capture_output=True, text=True)
            times.append((time.perf_counter() - t0) * 1000)
            if r.returncode != 0:
                errs = "exit %d" % r.returncode
            elif r.stdout != text:
                changed = True
        all_ms.extend(times)
        worst = max(times)
        if errs or worst > LIMIT_MS:
            failures.append("%s: %s%s" % (name, errs, " %.0f ms over limit" % worst if worst > LIMIT_MS else ""))
        rows.append((name, ninstr, statistics.median(times), worst, "rewritten" if changed else "fallback"))

    all_ms.sort()

    def p(q):
        return all_ms[min(len(all_ms) - 1, int(len(all_ms) * q))]

    print("%-22s %8s %10s %10s  %s" % ("case", "instrs", "median ms", "max ms", "result"))
    for name, n, med, mx, st in rows:
        print("%-22s %8d %10.0f %10.0f  %s" % (name, n, med, mx, st))
    print("\nruns=%d  median=%.0f ms  p95=%.0f ms  p99=%.0f ms  max=%.0f ms  (limit %.0f ms)"
          % (len(all_ms), statistics.median(all_ms), p(0.95), p(0.99), all_ms[-1], LIMIT_MS))
    print("deadline path (MINIVM_OPT_BUDGET=0.05 on %d instructions): %.0f ms, %s"
          % (len([x for x in big_text.splitlines() if x.strip()]), dl_ms,
             "original printed verbatim" if dl_ok else "UNEXPECTED OUTPUT"))
    if not dl_ok:
        failures.append("deadline path did not fall back to the original program")
    if dl_ms > LIMIT_MS:
        failures.append("deadline path took %.0f ms" % dl_ms)
    if failures:
        print("\nFAILURES:")
        for f in failures:
            print("  " + f)
        return 1
    print("all cases under the 1 s limit")
    return 0


if __name__ == "__main__":
    sys.exit(main())
