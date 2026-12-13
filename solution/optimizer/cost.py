"""Analytical cycle-cost estimator implementing docs/cycles.md.

This is the ONLY optimizer module that reads `stats`, and only to *estimate* row counts,
string bytes and selectivities, so candidate plans can be compared. Nothing here decides
whether a rewrite is legal.

Per column Value v.a["est"]: rows (of its space), nullf (NULL fraction), bytes (mean string
bytes per element, NULLs counted as 0), distinct, sel (BOOL: fraction TRUE), cs (ColumnStats
of the stored column it came from, if any).
"""
import math

from ir import Value
from syntax import IntOp, Lit

BASE = 4
ELEM_BASE = {"DIV": 6, "IDIV": 6, "MOD": 6, "TRUNC": 2, "YEAR": 2, "MONTH": 2, "DAY": 2, "DOW": 2,
             "DATEADD": 2, "DATEDIFF": 2}
CMP = ("EQ", "NE", "LT", "LE", "GT", "GE", "IS")
NO_BYTES = ("ISNULL", "NVL", "IF", "NULLIF", "NULLIFE")
FLIP = {"LT": "GT", "LE": "GE", "GT": "LT", "GE": "LE", "EQ": "EQ", "NE": "NE", "IS": "IS"}
DEFAULT_SEL = {"EQ": 0.1, "IS": 0.1, "NE": 0.9, "LT": 0.33, "LE": 0.33, "GT": 0.33, "GE": 0.33}


def _num(x):
    if x is None:
        return None
    if hasattr(x, "toordinal"):
        return float(x.toordinal())
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


_XFORM = {
    "UPPER": lambda v, n: v.upper(),
    "RTRIM": lambda v, n: v.rstrip(" "),
    "TRIM": lambda v, n: v.strip(" "),
    "NULLIFE": lambda v, n: None if v == "" else v,
    "LEFT": lambda v, n: v[:n.args[1].value],
    "SUBSTR": lambda v, n: v[n.args[1].value - 1:n.args[1].value - 1 + n.args[2].value],
}


def _lit_bytes(l):
    return len(l.value.encode("utf-8")) if l.kind == "STR" else 0


class Estimator:
    def __init__(self, prog, schema):
        self.prog, self.schema = prog, schema
        self.space_rows = {}

    # ---------------------------------------------------------------- helpers
    def rows(self, space):
        r = self.space_rows.get(space)
        if r is not None:
            return r
        if space.kind == "sorted":
            r = self.rows(space.parent)
        elif space.kind == "table":
            r = float(self.schema.rows(space.info))
        elif space.kind == "one":
            r = 1.0
        elif space.kind in ("slice", "topk"):
            r = min(float(space.n), self.rows(space.parent))
        else:
            r = 1.0  # filter/join/groups spaces are set when their node is costed
        self.space_rows[space] = r
        return r

    def e(self, x):
        if isinstance(x, Value):
            return x.a["est"]
        if isinstance(x, Lit):
            return dict(nullf=1.0 if x.kind == "NULL" else 0.0, bytes=_lit_bytes(x), distinct=1.0,
                        sel=1.0 if x.kind == "BOOL" and x.value else 0.0, cs=None, lit=x)
        return dict(nullf=0.0, bytes=0.0, distinct=1.0, sel=0.0, cs=None)

    # ---------------------------------------------------------------- selectivity
    def _frac_below(self, cs, x, inclusive):
        """Fraction of non-NULL values < x (or <= x if inclusive), from the 10-bucket
        equal-count histogram; repeated bounds (heavy values) are handled by position."""
        xv = _num(x)
        h = [_num(b) for b in cs.histogram] if cs.histogram else []
        if xv is None:
            return 0.33
        if not h:
            lo, hi = _num(cs.min), _num(cs.max)
            if lo is None or hi is None:
                return 0.33
            h = [lo, hi]
        nb = len(h) - 1
        if xv < h[0]:
            return 0.0
        if xv > h[-1]:
            return 1.0
        eq = [k for k, b in enumerate(h) if b == xv]
        if eq:
            return (eq[-1] if inclusive else eq[0]) / nb if nb else (1.0 if inclusive else 0.0)
        for k in range(nb):
            a, b = h[k], h[k + 1]
            if a < xv < b:
                return (k + (xv - a) / (b - a)) / nb
        return 0.5

    def _range_frac(self, cs, x, op, rows_total):
        """Fraction of non-NULL values satisfying `v op x`, combining histogram and `common`."""
        nonnull = max(1, rows_total - cs.nulls)
        eq = min(1.0, self._eq_frac(cs, x, rows_total) * rows_total / nonnull)
        lt = self._frac_below(cs, x, False)
        le = max(self._frac_below(cs, x, True), min(1.0, lt + eq))
        return {"LT": lt, "LE": le, "GT": 1 - le, "GE": 1 - lt}[op]

    def _eq_frac(self, cs, x, rows_total):
        if rows_total <= 0:
            return 0.0
        for v, cnt in cs.common:
            try:
                if v == x:
                    return cnt / rows_total
            except TypeError:
                pass
        xv, lo, hi = _num(x), _num(cs.min), _num(cs.max)
        if xv is not None and lo is not None and hi is not None and not lo <= xv <= hi:
            return 0.0
        nonnull = rows_total - cs.nulls
        common_mass = sum(c for _, c in cs.common)
        rest_d = max(1, cs.distinct - len(cs.common))
        return max(0.0, (nonnull - common_mass) / rest_d / rows_total)

    def _cmp_sel(self, op, a, b):
        ea, eb = self.e(a), self.e(b)
        nonnull = (1 - ea["nullf"]) * (1 - eb["nullf"])
        if op == "IS" and isinstance(b, Lit) and b.kind == "NULL":
            return ea["nullf"]
        if isinstance(a, Lit) and not isinstance(b, Lit):
            a, b, ea, eb, op = b, a, eb, ea, FLIP[op]
        cs, tbl_rows = ea.get("cs"), ea.get("cs_rows", 0)
        if isinstance(b, Lit) and b.kind != "NULL" and cs is not None and tbl_rows:
            nn = 1 - ea["nullf"]
            if op in ("EQ", "IS"):
                return self._eq_frac(cs, b.value, tbl_rows)
            if op == "NE":
                return max(0.0, nn - self._eq_frac(cs, b.value, tbl_rows))
            if cs.histogram or cs.min is not None:
                return nn * self._range_frac(cs, b.value, op, tbl_rows)
        ycs = ea.get("year_of")
        if isinstance(b, Lit) and b.kind == "INT" and ycs is not None and 1 <= b.value <= 9998:
            import datetime
            cs, _ = ycs
            nn = 1 - ea["nullf"]
            y0, y1 = datetime.date(b.value, 1, 1), datetime.date(b.value + 1, 1, 1)
            lo_y, hi_y = self._frac_below(cs, y0, False), self._frac_below(cs, y1, False)
            return nn * {"EQ": hi_y - lo_y, "IS": hi_y - lo_y, "NE": 1 - (hi_y - lo_y), "LT": lo_y,
                         "LE": hi_y, "GT": 1 - hi_y, "GE": 1 - lo_y}[op]
        dv = ea.get("derived")
        if isinstance(b, Lit) and b.kind == "STR" and dv is not None and op in ("EQ", "IS", "NE"):
            dcs, drows, chain = dv
            if drows:
                hit = 0
                for v, cnt in dcs.common:
                    x = v
                    for fn, node in chain:
                        x = None if x is None else fn(x, node)
                    if x == b.value:
                        hit += cnt
                f = hit / drows if hit else (1 - ea["nullf"]) / max(1.0, ea["distinct"])
                return f if op != "NE" else max(0.0, 1 - ea["nullf"] - f)
        if isinstance(b, Lit) and ea.get("part_card") and op in ("EQ", "IS", "NE"):
            f = 1.0 / ea["part_card"]
            return (1 - ea["nullf"]) * (f if op != "NE" else 1 - f)
        if op in ("EQ", "IS") and isinstance(b, Value):
            return nonnull / max(1.0, ea["distinct"], eb["distinct"])
        if op == "NE" and isinstance(b, Value):
            return nonnull * (1 - 1 / max(1.0, ea["distinct"], eb["distinct"]))
        return nonnull * DEFAULT_SEL[op]

    # ---------------------------------------------------------------- main
    def run(self):
        total = 0
        for n in self.prog.nodes:
            c = BASE + getattr(self, "_" + n.op, self._elementwise)(n)
            n.a["cost"] = c
            total += c
        self.prog.est_cost = total
        self.prog.space_rows = self.space_rows   # row counts per row space, for the passes
        return total

    def _set(self, v, **kw):
        v.a["est"] = kw

    def _elementwise(self, n):
        op = n.op
        regs = [a for a in n.args if isinstance(a, Value)]
        rows = self.rows(regs[0].a["space"])
        es = [self.e(a) for a in n.args if not isinstance(a, IntOp)]
        nullf = 1 - math.prod(1 - x["nullf"] for x in es)
        src = es[0]
        out = dict(nullf=nullf, bytes=0.0, distinct=src.get("distinct", rows), sel=0.5, cs=None)
        b = [x["bytes"] for x in es]
        if op in ("UPPER", "NULLIFE", "NULLIF"):
            out["bytes"] = b[0]
        elif op in ("RTRIM", "TRIM"):
            out["bytes"] = b[0] * 0.95
        elif op == "LEFT":
            out["bytes"] = min(b[0], n.args[1].value * 1.05)
        elif op == "SUBSTR":
            out["bytes"] = min(b[0], n.args[2].value * 1.05)
        elif op == "CAT":
            out["bytes"] = b[0] + b[1]
        elif op == "NVL":
            out["bytes"] = b[0] + es[0]["nullf"] * b[1]
            out["nullf"] = es[0]["nullf"] * es[1]["nullf"]
        elif op == "IF":
            out["bytes"] = max(b[1], b[2])
            out["nullf"] = max(es[1]["nullf"], es[2]["nullf"])
        if op == "NULLIF":
            out["nullf"] = min(1.0, es[0]["nullf"] + 0.1)
        if op in _XFORM and isinstance(n.args[0], Value):
            base = src.get("derived")
            if base is None and src.get("cs") is not None:
                base = (src["cs"], src.get("cs_rows", 0), [])
            if base is not None:
                out["derived"] = (base[0], base[1], base[2] + [(_XFORM[op], n)])
        if op == "YEAR" and src.get("cs") is not None and src["cs"].histogram:
            out["year_of"] = (src["cs"], src.get("cs_rows", 0))
        elif op in ("MONTH", "DAY", "DOW"):
            out["part_card"] = {"MONTH": 12, "DAY": 30, "DOW": 7}[op]
            out["distinct"] = float(out["part_card"])
        if op in CMP:
            out["sel"] = self._cmp_sel(op, n.args[0], n.args[1])
            out["nullf"] = 0.0 if op == "IS" else nullf
            out["distinct"] = 2.0
        elif op == "ISNULL":
            out["sel"], out["nullf"], out["distinct"] = es[0]["nullf"], 0.0, 2.0
        elif op == "AND":
            out["sel"] = es[0]["sel"] * es[1]["sel"]
        elif op == "OR":
            out["sel"] = es[0]["sel"] + es[1]["sel"] - es[0]["sel"] * es[1]["sel"]
        elif op == "NOT":
            out["sel"] = max(0.0, 1 - es[0]["sel"] - es[0]["nullf"])
        self._set(n.dests[0], **out)
        # cost
        per = ELEM_BASE.get(op, 1)
        if op in CMP:
            sb = min(b[0], b[1])
        elif op == "LEN":
            sb = b[0]
        elif op in NO_BYTES:
            sb = 0.0
        else:
            sb = sum(b) + out["bytes"]
        return rows * (per + sb)

    def _LOAD(self, n):
        ref = n.args[0]
        v = n.dests[0]
        sp = v.a["space"]
        rows = self.rows(sp)
        cs = self.schema.col_stats(ref.table, ref.column)
        trows = self.schema.rows(ref.table)
        if cs is None:
            self._set(v, nullf=0.0, bytes=0.0, distinct=rows, sel=0.5, cs=None)
        else:
            nf = cs.nulls / trows if trows else 0.0
            self._set(v, nullf=nf, bytes=cs.avg_bytes * (1 - nf), distinct=float(max(cs.distinct, 1)),
                      sel=0.5, cs=cs, cs_rows=trows)
        return rows

    def _copy(self, src, rows):
        e = dict(src.a["est"])
        e["distinct"] = min(e.get("distinct", rows), max(rows, 1.0))
        return e

    def _FILL(self, n):
        lit, s = n.args
        rows = self.rows(s.a["space"])
        e = self.e(lit)
        self._set(n.dests[0], nullf=e["nullf"], bytes=e["bytes"], distinct=1.0, sel=e["sel"], cs=None)
        return rows

    def _IOTA(self, n):
        rows = self.rows(n.args[0].a["space"])
        self._set(n.dests[0], nullf=0.0, bytes=0.0, distinct=rows, sel=0.5, cs=None)
        return rows

    def _IDX(self, n):
        s = n.args[0]
        rows = self.rows(s.a["space"])
        out = rows * min(1.0, max(0.0, s.a["est"]["sel"]))
        self.space_rows[n.dests[0].a["space"]] = out
        self._set(n.dests[0], nullf=0.0, bytes=0.0, distinct=out, sel=0.5, cs=None)
        return rows

    def _GATHER(self, n):
        s, i = n.args
        rows = self.rows(i.a["space"])
        self._set(n.dests[0], **self._copy(s, rows))
        return rows

    def _SLICE(self, n):
        s = n.args[0]
        rows = self.rows(n.dests[0].a["space"])
        self._set(n.dests[0], **self._copy(s, rows))
        return rows

    def _OUT(self, n):
        return 0

    # ---------------------------------------------------------------- sorting
    def _cmp_cost(self, keys, rows):
        cost, p_reach = 0.0, 1.0
        for k in keys:
            e = k.value.a["est"]
            cost += p_reach * (2 + e["bytes"] * 0.9)
            d = max(1.0, min(e["distinct"], rows))
            p_reach *= min(1.0, 1.0 / d + e["nullf"] ** 2)
        return cost

    @staticmethod
    def merge_compares(n):
        if n < 2:
            return 0.0
        return max(n - 1, n * math.log2(n) - 1.25 * n + 1)

    def _SORT(self, n):
        keys = list(n.args)
        rows = self.rows(keys[0].value.a["space"])
        self._set(n.dests[0], nullf=0.0, bytes=0.0, distinct=rows, sel=0.5, cs=None)
        return 2 * rows + self.merge_compares(rows) * self._cmp_cost(keys, rows)

    def _TOPK(self, n):
        k = n.args[0].value
        keys = list(n.args[1:])
        rows = self.rows(keys[0].value.a["space"])
        self._set(n.dests[0], nullf=0.0, bytes=0.0, distinct=min(rows, k), sel=0.5, cs=None)
        if rows <= 0:
            return 0.0
        kk = max(1.0, min(float(k), rows))
        entering = rows if k >= rows else kk * (1 + math.log(rows / kk))
        compares = max(0.0, rows - kk) + entering * (math.log2(kk) + 1)
        shifts = entering * kk / 2
        return 2 * rows + compares * self._cmp_cost(keys, rows) + shifts

    # ---------------------------------------------------------------- joins
    def _join_out(self, n, L, R):
        lk, rk = n.args
        el, er = lk.a["est"], rk.a["est"]
        d = max(1.0, min(el["distinct"], L), min(er["distinct"], R))
        out = L * R * (1 - el["nullf"]) * (1 - er["nullf"]) / d
        if n.nulleq:
            out += L * R * el["nullf"] * er["nullf"]
        return out

    def _join(self, n):
        lk, rk = n.args
        L, R = self.rows(lk.a["space"]), self.rows(rk.a["space"])
        out = self._join_out(n, L, R)
        self.space_rows[n.dests[0].a["space"]] = out
        li, ri = n.dests  # positions: at most |L| (|R|) distinct rows are referenced
        self._set(li, nullf=0.0, bytes=0.0, distinct=min(out, L), sel=0.5, cs=None)
        self._set(ri, nullf=0.0, bytes=0.0, distinct=min(out, R), sel=0.5, cs=None)
        bl, br = lk.a["est"]["bytes"], rk.a["est"]["bytes"]
        if n.op == "NLJOIN":
            return L * R * (1 + min(bl, br)) + 2 * out
        return L * (6 + bl) + R * (6 + br) + 2 * out

    _NLJOIN = _join
    _HJOIN = _join

    # ---------------------------------------------------------------- grouping
    def _GROUP(self, n):
        keys = list(n.args)
        g = n.dests[0]
        rows = self.rows(keys[0].a["space"])
        groups = 1.0
        for k in keys:
            e = k.a["est"]
            groups *= max(1.0, e["distinct"]) + (1 if e["nullf"] > 0 else 0)
        groups = min(groups, rows) if rows else 0.0
        self.space_rows[g.a["groups_space"]] = groups
        g.a["est"] = dict(rows=rows, groups=groups)
        return rows * (6 + sum(k.a["est"]["bytes"] for k in keys))

    def _GALL(self, n):
        g = n.dests[0]
        rows = self.rows(n.args[0].a["space"])
        g.a["est"] = dict(rows=rows, groups=1.0)
        return rows

    def _agg(self, n, per, **e):
        g = n.args[0]
        rows = g.a["est"]["rows"]
        groups = g.a["est"]["groups"]
        base = dict(nullf=0.0, bytes=0.0, distinct=groups, sel=0.5, cs=None)
        base.update(e)
        self._set(n.dests[0], **base)
        return rows * per

    def _GID(self, n):
        return self._agg(n, 1)

    def _GFIRST(self, n):
        return self._agg(n, 1)

    def _GCOUNT(self, n):
        return self._agg(n, 2)

    def _GCOUNTV(self, n):
        return self._agg(n, 2)

    def _GSUM(self, n):
        return self._agg(n, 2, nullf=n.args[1].a["est"]["nullf"] ** 2)

    def _GMIN(self, n):
        s = n.args[1].a["est"]
        rows = n.args[0].a["est"]["rows"]
        return self._agg(n, 2, bytes=s["bytes"], nullf=s["nullf"] ** 2) + rows * s["bytes"]

    _GMAX = _GMIN


def estimate(prog, schema):
    return Estimator(prog, schema).run()
