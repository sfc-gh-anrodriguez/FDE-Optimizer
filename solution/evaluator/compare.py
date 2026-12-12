"""Result comparison and output-order analysis (zero-false-positive oriented)."""
import json
import re
from decimal import Decimal, getcontext

from mini import parse_program

getcontext().prec = 80

REL_TOL = Decimal("1e-6")
_NUMSTR = re.compile(r"^-?(0|[1-9][0-9]*)(\.[0-9]+)?$")
_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KEYWORDS = {"NULL", "TRUE", "FALSE", "ASC", "DESC", "NF", "NL", "NULLEQ"}


def order_specified(prog_text):
    """True iff a SORT/TOPK output reaches OUT (so output row order is specified).

    Order-dependent selection without a sort (e.g. SLICE) is NOT treated as ordered:
    bag comparison is a necessary condition anyway, and sequences are only demanded
    where the program explicitly sorts.
    """
    ordered = set()
    for op, ops in parse_program(prog_text):
        if op == "OUT":
            return any(o in ordered for o in ops)
        if op in ("SORT", "TOPK"):
            ordered.add(ops[0])
            continue
        if op == "LOAD":
            ordered.discard(ops[0])
            continue
        if op in ("NLJOIN", "HJOIN"):
            srcs, dests = ops[2:], ops[:2]
        elif op in ("GROUP", "GALL"):
            srcs, dests = ops[1:], ops[:1]
        else:
            srcs, dests = ops[1:], ops[:1]
        dep = any(_ID.match(s.split()[0]) and s.split()[0] in ordered for s in srcs if s)
        for d in dests:
            if dep:
                ordered.add(d)
            else:
                ordered.discard(d)
    return False


def parse_result(stdout):
    return json.loads(stdout, parse_float=Decimal, parse_int=int)


class _Num:
    __slots__ = ("v",)

    def __init__(self, v):
        self.v = v


def _canon(x):
    """Canonical comparable form of one cell. Decimal-looking strings become _Num."""
    if x is None:
        return ("n",)
    if isinstance(x, bool):
        return ("b", x)
    if isinstance(x, int):
        return ("i", Decimal(x))
    if isinstance(x, Decimal):
        return ("i", x)
    if isinstance(x, str):
        if _NUMSTR.match(x):
            return ("d", Decimal(x), x)
        return ("s", x)
    return ("?", repr(x))


def cells_equal(a, b):
    ca, cb = _canon(a), _canon(b)
    ka, kb = ca[0], cb[0]
    numeric = {"i", "d"}
    if ka in numeric and kb in numeric:
        if ka == "i" and kb == "i":
            return ca[1] == cb[1]
        x, y = ca[1], cb[1]
        if x == y:
            return True
        if ka == "d" and kb == "d" and ca[2] == cb[2]:
            return True
        m = max(abs(x), abs(y))
        return abs(x - y) <= REL_TOL * m
    if ka != kb:
        # a digit-only STR vs INT cannot be told apart from NUM by type; strict otherwise
        return False
    return ca[1:] == cb[1:] if ka in ("b", "s", "n") else ca == cb


def rows_equal(r1, r2):
    return len(r1) == len(r2) and all(cells_equal(a, b) for a, b in zip(r1, r2))


def _exact_key(row):
    out = []
    for c in row:
        k = _canon(c)
        if k[0] in ("i", "d"):
            out.append(("num", k[1].normalize() if k[1] != 0 else Decimal(0)))
        else:
            out.append(k)
    return tuple(out)


def _sig(row):
    """Bucket key: non-numeric cells exactly, numeric cells by marker."""
    out = []
    for c in row:
        k = _canon(c)
        out.append("#" if k[0] in ("i", "d") else k)
    return tuple(out)


def compare_results(orig, opt, ordered):
    """Return None if equivalent, else a short description of the first difference."""
    if orig.get("ncols") != opt.get("ncols"):
        return "ncols differ: %r vs %r" % (orig.get("ncols"), opt.get("ncols"))
    ro, rp = orig["rows"], opt["rows"]
    if len(ro) != len(rp):
        return "row count differs: original %d vs optimized %d" % (len(ro), len(rp))
    if ordered:
        for i, (a, b) in enumerate(zip(ro, rp)):
            if not rows_equal(a, b):
                return "ordered result differs at row %d: original %s vs optimized %s" % (
                    i, json.dumps(a, default=str), json.dumps(b, default=str))
        return None
    # bag comparison
    from collections import Counter
    co = Counter(_exact_key(r) for r in ro)
    cp = Counter(_exact_key(r) for r in rp)
    if co == cp:
        return None
    left_o = list((co - cp).elements())
    left_p = list((cp - co).elements())
    # tolerance matching of the exact-key leftovers
    ro2 = _rows_from_keys(ro, left_o)
    rp2 = _rows_from_keys(rp, left_p)
    buckets = {}
    for r in rp2:
        buckets.setdefault(_sig(r), []).append(r)
    for r in ro2:
        cands = buckets.get(_sig(r), [])
        for i, c in enumerate(cands):
            if rows_equal(r, c):
                cands.pop(i)
                break
        else:
            return "multiset differs: original row %s has no match in optimized output" % (
                json.dumps(r, default=str),)
    return None


def _rows_from_keys(rows, keys):
    want = list(keys)
    out = []
    pool = {}
    for r in rows:
        pool.setdefault(_exact_key(r), []).append(r)
    for k in want:
        out.append(pool[k].pop())
    return out
