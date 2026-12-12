"""Constraint-respecting random table-set generator.

A *spec* is a table set without rows: {table: {"columns": [...], "key": [...],
"not_null": [...], "refs": {...}, "check": {...}, "sorted": [...]}}.
Generated data always satisfies the declared constraints (bin/minivm re-validates
on load; the evaluator drops any dataset it rejects) while stats vary wildly
between profiles, which is what exposes optimizers that trust stats.
"""
import copy
import datetime
import random
from decimal import Decimal

CONSTRAINT_KEYS = ("key", "not_null", "refs", "check", "sorted")

STR_POOL = ["", " ", "a", "A", "a ", " a", "ab", "AB", "Ab ", "abc", "open", "Open", "open ",
            "closed", "shipped", "ß", "straße", "Zoë", "zoë ", "x y", "10", "9", "é", "ÿ",
            "tent", "Tent 2 / Garden", "'q'", "a,b", "a;b"]

PROFILES = {
    #            rows lo,hi   null_p  small_domain  edge_p
    "empty":  dict(n=(0, 0),   null_p=0.0,  small=False, edge=0.0),
    "tiny":   dict(n=(1, 3),   null_p=0.15, small=False, edge=0.1),
    "plain":  dict(n=(8, 30),  null_p=0.0,  small=False, edge=0.0),
    "nulls":  dict(n=(6, 25),  null_p=0.4,  small=False, edge=0.0),
    "dups":   dict(n=(10, 40), null_p=0.1,  small=True,  edge=0.0),
    "edge":   dict(n=(5, 20),  null_p=0.2,  small=False, edge=0.35),
    "big":    dict(n=(60, 150), null_p=0.05, small=False, edge=0.02),
}

INT_MIN, INT_MAX = -(2 ** 31), 2 ** 31 - 1
D_MIN, D_MAX = datetime.date(1, 1, 1), datetime.date(9999, 12, 31)


def strip_rows(tableset):
    spec = {}
    for t, d in tableset.items():
        spec[t] = {k: copy.deepcopy(v) for k, v in d.items() if k != "rows" and k != "stats"}
    return spec


def _bounds(col_type, bound):
    lo, hi = (bound or [None, None])
    if col_type == "INT":
        lo = INT_MIN if lo is None else int(Decimal(str(lo)))
        hi = INT_MAX if hi is None else int(Decimal(str(hi)))
    elif col_type == "NUM":
        lo = None if lo is None else Decimal(str(lo))
        hi = None if hi is None else Decimal(str(hi))
    elif col_type == "DATE":
        lo = D_MIN if lo is None else datetime.date.fromisoformat(str(lo))
        hi = D_MAX if hi is None else datetime.date.fromisoformat(str(hi))
    return lo, hi


def _gen_value(rng, ctype, bound, prof, domain_seed, unique_hint=None):
    edge = rng.random() < prof["edge"]
    lo, hi = _bounds(ctype, bound)
    if ctype == "INT":
        dlo, dhi = max(lo, -20), min(hi, 60)
        if dlo > dhi:
            dlo, dhi = lo, min(hi, lo + 80)
        if edge:
            cands = [v for v in (lo, hi, 0, 1, -1, INT_MIN, INT_MAX, 2 ** 16, 65536 * 3) if lo <= v <= hi]
            return rng.choice(cands)
        if prof["small"]:
            base = [dlo, min(dlo + 1, dhi), dhi]
            return rng.choice(base)
        return rng.randint(dlo, dhi)
    if ctype == "NUM":
        if edge:
            cands = [Decimal("0"), Decimal("0.000001"), Decimal("-1.5"), Decimal("9999999999999999999999999999"),
                     Decimal("1E+27"), Decimal("0.0000000000000000000000000001"), Decimal("99999999.99"),
                     Decimal("1.0"), Decimal("1.00")]
            cands = [c for c in cands if (lo is None or c >= lo) and (hi is None or c <= hi)]
            if cands:
                return rng.choice(cands)
        scale = rng.choice([0, 1, 2, 2, 3])
        dlo = Decimal(-50) if lo is None else max(lo, Decimal(-50))
        dhi = Decimal(500) if hi is None else min(hi, Decimal(500))
        if lo is not None and lo > dlo:
            dlo = lo
        if dlo > dhi:
            dlo, dhi = (lo if lo is not None else dhi), (hi if hi is not None else dlo)
        if prof["small"]:
            return rng.choice([dlo, (dlo + dhi) / 2 if scale else dlo, dhi]).quantize(Decimal(1).scaleb(-scale))
        q = Decimal(1).scaleb(-scale)
        span = int((dhi - dlo) / q)
        v = dlo + q * rng.randint(0, max(span, 0))
        return v.quantize(q)
    if ctype == "STR":
        if unique_hint is not None:
            return "%s%d" % (rng.choice(["k", "K", "id-", "x "]), unique_hint)
        if prof["small"]:
            return rng.choice(["a", "A ", "b"])
        if edge or rng.random() < 0.5:
            return rng.choice(STR_POOL)
        return "".join(rng.choice("abcXYZ é") for _ in range(rng.randint(0, 6)))
    if ctype == "DATE":
        if edge:
            cands = [d for d in (D_MIN, D_MAX, datetime.date(2024, 2, 29), datetime.date(2023, 12, 31)) if lo <= d <= hi]
            return rng.choice(cands)
        dlo, dhi = max(lo, datetime.date(2022, 1, 1)), min(hi, datetime.date(2024, 12, 31))
        if dlo > dhi:
            dlo, dhi = lo, min(hi, lo + datetime.timedelta(days=400))
        span = (dhi - dlo).days
        if prof["small"]:
            span = min(span, 2)
        return dlo + datetime.timedelta(days=rng.randint(0, span))
    raise ValueError(ctype)


def _norm(v):
    if isinstance(v, Decimal):
        return v.normalize() if v != 0 else Decimal(0)
    return v


def _sort_key(v):
    return (0, 0) if v is None else (1, v)


def _topo(spec):
    order, seen = [], set()

    def visit(t):
        if t in seen:
            return
        seen.add(t)
        for target in spec[t].get("refs", {}).values():
            tt = target.split(".")[0].lower()
            if tt != t and tt in spec:
                visit(tt)
        order.append(t)
    for t in spec:
        visit(t)
    return order


def _out(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        return format(v, "f")
    if isinstance(v, datetime.date):
        return v.isoformat()
    return v


def generate(spec, profile, rng):
    """Generate a table set (spec + rows) satisfying all constraints."""
    prof = PROFILES[profile] if isinstance(profile, str) else profile
    spec = {t.lower(): d for t, d in spec.items()}
    gen = {}  # table -> list of row lists (python values)
    for t in _topo(spec):
        d = spec[t]
        cols = d["columns"]
        names = [c["name"].lower() for c in cols]
        types = {c["name"].lower(): c["type"] for c in cols}
        key = [k.lower() for k in d.get("key", [])]
        notnull = {k.lower() for k in d.get("not_null", [])} | set(key)
        refs = {k.lower(): v for k, v in d.get("refs", {}).items()}
        check = {k.lower(): v for k, v in d.get("check", {}).items()}
        n = rng.randint(*prof["n"])
        # a non-nullable ref into an empty parent forces an empty table
        parent_vals = {}
        for c, target in refs.items():
            pt, pc = target.split(".")
            pt, pc = pt.lower(), pc.lower()
            if pt == t:
                continue
            pidx = [x["name"].lower() for x in spec[pt]["columns"]].index(pc)
            vals = [r[pidx] for r in gen.get(pt, []) if r[pidx] is not None]
            parent_vals[c] = vals
            if not vals and c in notnull:
                n = 0
        rows = []
        for i in range(n):
            row = []
            for c in names:
                if c in refs:
                    row.append(None)  # filled later
                    continue
                if c not in notnull and rng.random() < prof["null_p"]:
                    row.append(None)
                    continue
                hint = i if (c in key and types[c] == "STR") else None
                row.append(_gen_value(rng, types[c], check.get(c), prof, None, hint))
            rows.append(row)
        # fill refs
        for c, target in refs.items():
            ci = names.index(c)
            pt, pc = target.split(".")
            pt, pc = pt.lower(), pc.lower()
            if pt == t:
                pidx = names.index(pc)
                vals = [r[pidx] for r in rows if r[pidx] is not None]
            else:
                vals = parent_vals[c]
            ptype = types[c]
            conv = []
            for v in vals:
                if ptype == "INT" and isinstance(v, Decimal):
                    if v == v.to_integral_value():
                        conv.append(int(v))
                elif ptype == "NUM" and isinstance(v, int):
                    conv.append(Decimal(v))
                else:
                    conv.append(v)
            for r in rows:
                if not conv or (c not in notnull and rng.random() < prof["null_p"]):
                    r[ci] = None
                else:
                    r[ci] = rng.choice(conv)
        # a not-null ref with no usable values cannot be satisfied
        rows = [r for r in rows if all(r[names.index(c)] is not None for c in notnull)]
        # enforce key uniqueness
        if key:
            seen, uniq = set(), []
            for r in rows:
                k = tuple(_norm(r[names.index(c)]) for c in key)
                if k not in seen:
                    seen.add(k)
                    uniq.append(r)
            rows = uniq
        # check bounds hold by construction except ref-filled columns: drop violators
        for c, bound in check.items():
            lo, hi = _bounds(types[c], bound)
            ci = names.index(c)
            keep = []
            for r in rows:
                v = r[ci]
                ok = v is None or ((lo is None or v >= lo) and (hi is None or v <= hi))
                if ok:
                    keep.append(r)
            rows = keep
        sorted_cols = [c.lower() for c in d.get("sorted", [])]
        if sorted_cols:
            idxs = [names.index(c) for c in sorted_cols]
            rows.sort(key=lambda r: tuple(_sort_key(r[i]) for i in idxs))
        gen[t] = rows
    out = {}
    for t, d in spec.items():
        td = {k: copy.deepcopy(v) for k, v in d.items() if k in ("columns",) + CONSTRAINT_KEYS}
        td["rows"] = [[_out(v) for v in r] for r in gen[t]]
        out[t] = td
    return out


def random_spec(rng):
    """Random schema with a mix of keys, not_null, refs, check and sorted constraints."""
    ntab = rng.randint(1, 3)
    spec = {}
    keys = {}  # table -> key column (INT)
    for ti in range(ntab):
        name = "t%d" % ti
        ncols = rng.randint(2, 6)
        cols = []
        for ci in range(ncols):
            ctype = rng.choice(["INT", "INT", "NUM", "STR", "STR", "DATE"])
            cols.append({"name": "c%d" % ci, "type": ctype})
        d = {"columns": cols}
        if rng.random() < 0.6:
            cols[0]["type"] = "INT"
            d["key"] = ["c0"]
            keys[name] = "c0"
        if rng.random() < 0.4:
            d["not_null"] = [c["name"] for c in rng.sample(cols, rng.randint(1, min(2, ncols)))]
        refs = {}
        for c in cols[1:]:
            parents = [t for t in keys if t != name or rng.random() < 0.2]
            if c["type"] == "INT" and parents and rng.random() < 0.4:
                pt = rng.choice(parents)
                refs[c["name"]] = "%s.%s" % (pt, keys[pt])
        if refs:
            d["refs"] = refs
        check = {}
        for c in cols:
            if c["name"] in refs or c["name"] == "c0" and "key" in d:
                continue
            if c["type"] == "INT" and rng.random() < 0.35:
                lo = rng.choice([None, 0, 1, -10])
                hi = rng.choice([None, 10, 50, 1000])
                check[c["name"]] = [lo, hi]
            elif c["type"] == "NUM" and rng.random() < 0.3:
                check[c["name"]] = [rng.choice([None, "0", "0.01"]), rng.choice([None, "100", "9999.99"])]
            elif c["type"] == "DATE" and rng.random() < 0.2:
                check[c["name"]] = ["2022-01-01", rng.choice([None, "2024-12-31"])]
        if check:
            d["check"] = check
        if rng.random() < 0.2:
            cand = [c["name"] for c in cols if c["name"] not in refs]
            d["sorted"] = rng.sample(cand, rng.randint(1, min(2, len(cand)))) if cand else []
            if not d["sorted"]:
                del d["sorted"]
        spec[name] = d
    return spec
