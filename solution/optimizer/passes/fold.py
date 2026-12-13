"""Pass 2: constant folding, algebraic simplification and CSE/GVN.

Legality rules obeyed here:
  * Three-valued logic is preserved exactly. `x = x` is NOT TRUE (it is NULL where x is
    NULL), so it is only folded when x is provably non-NULL by a HARD constraint.
  * NUM precision and printed scale are preserved: a rewrite is only applied when the
    result value *and its spelling* must be identical, so `MUL x, n, 1` is not removed
    (`1.5 * 1` prints "1.5" but scale reasoning is subtle) unless the operand is INT.
  * Nothing is derived from `stats`: only `not_null`/`key`/`check` and opcode rules.
  * An instruction is never made to run on rows where the original did not run it, and
    folding never introduces an error (constant folding is skipped if it would raise).
"""
from decimal import Decimal, InvalidOperation

from ir import Node, SortKey, Value
from syntax import IntOp, Lit

from . import util

PURE = set()
PURE |= {"ADD", "SUB", "MUL", "DIV", "IDIV", "MOD", "NEG", "WRAP", "TRUNC"}
PURE |= {"EQ", "NE", "LT", "LE", "GT", "GE", "IS", "AND", "OR", "NOT", "ISNULL", "NVL", "IF",
         "NULLIF", "NULLIFE"}
PURE |= {"UPPER", "RTRIM", "TRIM", "LEFT", "SUBSTR", "LEN", "CAT"}
PURE |= {"YEAR", "MONTH", "DAY", "DOW", "DATEADD", "DATEDIFF"}
PURE |= {"LOAD", "IOTA", "IDX", "GATHER", "SLICE", "FILL", "SORT", "TOPK", "GROUP", "GALL",
         "GID", "GFIRST", "GCOUNT", "GCOUNTV", "GSUM", "GMIN", "GMAX", "NLJOIN", "HJOIN"}

BOOL_T = frozenset(["BOOL"])


def _key(n, rep):
    """Value-numbering key: opcode plus canonical operands (joins/sorts included)."""
    parts = [n.op, n.nulleq]
    for a in n.args:
        if isinstance(a, Value):
            parts.append(("v", rep(a).id))
        elif isinstance(a, SortKey):
            parts.append(("k", rep(a.value).id, a.desc, a.nulls_first))
        elif isinstance(a, Lit):
            parts.append(("l", a.kind, a.text))
        elif isinstance(a, IntOp):
            parts.append(("n", a.value))
        else:
            parts.append(("c", a.text))
    if n.op in ("ADD", "MUL", "AND", "OR", "IS", "EQ", "NE"):  # symmetric: sort the two operands
        head, ops = parts[:2], sorted(parts[2:], key=repr)
        parts = head + ops
    return tuple(parts)


def _lit(kind, value, text):
    return Lit(kind, value, text)


def _fold_value(op, vals):
    """Fold an all-literal element-wise op; return a Lit or None when not foldable/unsafe."""
    kinds = [v.kind for v in vals]
    if op in ("ISNULL",):
        return _lit("BOOL", kinds[0] == "NULL", "TRUE" if kinds[0] == "NULL" else "FALSE")
    if op == "IS":
        a, b = vals
        if "NULL" in kinds:
            r = kinds[0] == kinds[1]
        elif _cmp_ok(a, b):
            r = _cmp(a, b) == 0
        else:
            return None
        return _lit("BOOL", r, "TRUE" if r else "FALSE")
    if "NULL" in kinds:
        if op == "NVL":
            return vals[1] if kinds[0] == "NULL" else vals[0]
        if op == "AND" and any(k == "BOOL" and v.value is False for k, v in zip(kinds, vals)):
            return _lit("BOOL", False, "FALSE")
        if op == "OR" and any(k == "BOOL" and v.value is True for k, v in zip(kinds, vals)):
            return _lit("BOOL", True, "TRUE")
        if op == "IF":
            c = vals[0]
            if c.kind in ("BOOL", "NULL"):
                return vals[1] if (c.kind == "BOOL" and c.value) else vals[2]
            return None
        return _lit("NULL", None, "NULL")
    if op in ("AND", "OR", "NOT"):
        if any(k != "BOOL" for k in kinds):
            return None
        if op == "NOT":
            r = not vals[0].value
        else:
            r = (vals[0].value and vals[1].value) if op == "AND" else (vals[0].value or vals[1].value)
        return _lit("BOOL", r, "TRUE" if r else "FALSE")
    if op in ("EQ", "NE", "LT", "LE", "GT", "GE"):
        a, b = vals
        if not _cmp_ok(a, b):
            return None
        c = _cmp(a, b)
        r = {"EQ": c == 0, "NE": c != 0, "LT": c < 0, "LE": c <= 0, "GT": c > 0, "GE": c >= 0}[op]
        return _lit("BOOL", r, "TRUE" if r else "FALSE")
    if op == "NVL":
        return vals[0]
    if op == "IF":
        c = vals[0]
        return (vals[1] if c.value else vals[2]) if c.kind == "BOOL" else None
    if op == "NULLIF":
        a, b = vals
        if not _cmp_ok(a, b):
            return None
        return _lit("NULL", None, "NULL") if _cmp(a, b) == 0 else a
    if op == "NULLIFE":
        a = vals[0]
        if a.kind != "STR":
            return None
        return _lit("NULL", None, "NULL") if a.value == "" else a
    return None  # arithmetic/string/date folding on literals: skipped (rare, and spelling-sensitive)


def _cmp_ok(a, b):
    num = ("INT", "NUM")
    return a.kind == b.kind or (a.kind in num and b.kind in num)


def _cmp(a, b):
    x, y = a.value, b.value
    if a.kind in ("INT", "NUM") or b.kind in ("INT", "NUM"):
        x, y = Decimal(x), Decimal(y)
    return (x > y) - (x < y)


def _check_sat(schema, v, op, lit):
    """Decide `v op lit` from HARD `check` bounds only (never stats).

    Returns True if the comparison is TRUE for every row, False if FALSE for every row,
    or None if it depends on the data. Requires v to be provably non-NULL, since a NULL
    row would make the comparison NULL rather than TRUE/FALSE.
    """
    src = v.a.get("src")
    if src is None or v.a.get("nullable") or lit.kind == "NULL":
        return None
    bounds = schema.check_bounds(*src)
    if not bounds:
        return None
    lo, hi = bounds
    num = ("INT", "NUM")
    try:
        if lit.kind in num:
            x = Decimal(str(lit.value))
            lo = None if lo is None else Decimal(str(lo))
            hi = None if hi is None else Decimal(str(hi))
        elif lit.kind == "DATE":
            x = lit.value
            if (lo is not None and not hasattr(lo, "toordinal")) or (hi is not None and not hasattr(hi, "toordinal")):
                return None
        else:
            return None  # `check` only applies to INT, NUM and DATE columns
        if op == "GE":
            return True if (lo is not None and lo >= x) else (False if (hi is not None and hi < x) else None)
        if op == "GT":
            return True if (lo is not None and lo > x) else (False if (hi is not None and hi <= x) else None)
        if op == "LE":
            return True if (hi is not None and hi <= x) else (False if (lo is not None and lo > x) else None)
        if op == "LT":
            return True if (hi is not None and hi < x) else (False if (lo is not None and lo >= x) else None)
        out_of_range = (lo is not None and x < lo) or (hi is not None and x > hi)
        if op in ("EQ", "IS"):
            return False if out_of_range else None
        if op == "NE":
            return True if out_of_range else None
    except (InvalidOperation, TypeError):
        return None
    return None


def _simplify(n, schema):
    """Return a replacement Node for n, or None to keep it. Only provably value- and
    spelling-identical rewrites are allowed."""
    op, args = n.op, n.args
    d = n.dests[0]
    lits = [a for a in args if isinstance(a, Lit)]
    regs = [a for a in args if isinstance(a, Value)]

    # ---- comparison / NULL identities needing non-nullability (HARD constraints only)
    if op in ("EQ", "IS", "NE", "LE", "GE") and len(regs) == 2 and regs[0] is regs[1]:
        nn = not regs[0].a.get("nullable")
        if op == "IS" or nn:  # IS is never NULL; x=x etc. need x NOT NULL
            truth = op in ("EQ", "IS", "LE", "GE")
            return _fill(n, "BOOL", truth, "TRUE" if truth else "FALSE", regs[0])
    if op in ("LT", "GT") and len(regs) == 2 and regs[0] is regs[1] and not regs[0].a.get("nullable"):
        return _fill(n, "BOOL", False, "FALSE", regs[0])
    if op == "NVL" and isinstance(args[0], Value) and not args[0].a.get("nullable"):
        return _copy(n, args[0])
    if op == "ISNULL" and isinstance(args[0], Value) and not args[0].a.get("nullable"):
        return _fill(n, "BOOL", False, "FALSE", args[0])
    if op == "NULLIF" and len(regs) == 2 and regs[0] is regs[1]:
        return _fill(n, "NULL", None, "NULL", regs[0])
    if op == "IS" and len(args) == 2 and isinstance(args[1], Lit) and args[1].kind == "NULL":
        return Node("ISNULL", n.dests, [args[0]], line=n.line)  # same result, no string bytes
    if op == "NULLIFE" and isinstance(args[0], Value) and "STR" not in args[0].a.get("types", ()):
        return None

    # ---- three-valued logic with constants
    if op in ("AND", "OR") and len(args) == 2:
        for i in (0, 1):
            a, b = args[i], args[1 - i]
            if isinstance(a, Lit) and a.kind == "BOOL" and isinstance(b, Value):
                if op == "AND" and a.value:      # TRUE AND x = x
                    return _copy(n, b)
                if op == "OR" and not a.value:   # FALSE OR x = x
                    return _copy(n, b)
                if op == "AND" and not a.value:  # FALSE AND x = FALSE (even for NULL x)
                    return _fill(n, "BOOL", False, "FALSE", b)
                if op == "OR" and a.value:       # TRUE OR x = TRUE
                    return _fill(n, "BOOL", True, "TRUE", b)
    if op in ("AND", "OR") and len(regs) == 2 and regs[0] is regs[1]:
        return _copy(n, regs[0])  # x AND x = x, x OR x = x in three-valued logic

    # ---- arithmetic identities that cannot change the printed value
    if op in ("ADD", "SUB") and isinstance(args[1], Lit) and args[1].kind == "INT" and args[1].value == 0 \
            and isinstance(args[0], Value) and args[0].a.get("types") == frozenset(["INT"]):
        return _copy(n, args[0])              # INT + 0 / INT - 0 is the same INT
    if op == "ADD" and isinstance(args[0], Lit) and args[0].kind == "INT" and args[0].value == 0 \
            and isinstance(args[1], Value) and args[1].a.get("types") == frozenset(["INT"]):
        return _copy(n, args[1])
    if op == "MUL" and isinstance(args[0], Value) and args[0].a.get("types") == frozenset(["INT"]):
        b = args[1]
        if isinstance(b, Lit) and b.kind == "INT" and b.value == 1:
            return _copy(n, args[0])
    if op == "TRUNC" and isinstance(args[0], Value) and args[0].a.get("types") == frozenset(["INT"]):
        return _copy(n, args[0])              # TRUNC of an INT is that INT
    if op == "NOT" and isinstance(args[0], Value):
        src = args[0].node
        if src is not None and src.op == "NOT" and len(src.dests) == 1:
            return _copy(n, src.args[0])      # NOT NOT x = x (NULL-preserving)

    # ---- tautologies / contradictions from HARD check bounds
    if op in ("EQ", "NE", "LT", "LE", "GT", "GE", "IS") and len(regs) == 1 and len(lits) == 1:
        v, lit = regs[0], lits[0]
        o = op if args[0] is v else {"LT": "GT", "LE": "GE", "GT": "LT", "GE": "LE"}.get(op, op)
        r = _check_sat(schema, v, o, lit)
        if r is not None:
            return _fill(n, "BOOL", r, "TRUE" if r else "FALSE", v)

    # ---- string identities
    if op in ("UPPER", "RTRIM", "TRIM", "NULLIFE") and isinstance(args[0], Value):
        src = args[0].node
        if src is not None and src.op == op and len(src.dests) == 1:
            if op in ("UPPER", "RTRIM", "TRIM"):   # idempotent
                return _copy(n, args[0])
        if op == "RTRIM" and src is not None and src.op == "TRIM":
            return _copy(n, args[0])               # TRIM then RTRIM = TRIM
    if op == "CAT" and isinstance(args[1], Lit) and args[1].kind == "STR" and args[1].value == "" \
            and isinstance(args[0], Value) and args[0].a.get("types") <= frozenset(["STR"]):
        return _copy(n, args[0])
    return None


def _fill_base(v):
    """Walk back to the earliest column with the same row space, so a FILL used only for
    its length doesn't keep an expensive computation alive."""
    seen = 0
    while seen < 1000:
        src = v.node
        if src is None or src.op in ("LOAD", "IOTA", "FILL") or not util.is_elementwise(src.op):
            return v
        vals = [a for a in src.args if isinstance(a, Value) and a.a.get("space") is v.a.get("space")]
        if len(vals) < 1:
            return v
        v = vals[0]
        seen += 1
    return v


def _fill(n, kind, value, text, length_of):
    return Node("FILL", n.dests, [_lit(kind, value, text), _fill_base(length_of)], line=n.line)


def _copy(n, src):
    """A node marking dests[0] as an alias of src (removed by the alias pass below)."""
    nn = Node("__COPY", n.dests, [src], line=n.line)
    return nn


def run(prog, schema, check):
    nodes = list(prog.nodes)
    alias = {}

    def rep(v):
        seen = 0
        while v.id in alias and seen < 10000:
            v = alias[v.id]
            seen += 1
        return v

    out, seen_key, changed = [], {}, False
    for n in nodes:
        check()
        # rewrite operands through aliases first
        for k, a in enumerate(n.args):
            if isinstance(a, Value):
                r = rep(a)
                if r is not a:
                    n.args[k] = r
                    changed = True
            elif isinstance(a, SortKey):
                r = rep(a.value)
                if r is not a.value:
                    a.value = r
                    changed = True
        if n.op != "OUT":
            new = _simplify(n, schema)
            if new is not None:
                changed = True
                if new.op == "__COPY":
                    alias[n.dests[0].id] = new.args[0]
                    continue
                n = new
            # ---- CSE/GVN: identical pure op on identical operands
            if n.op in PURE:
                k = _key(n, rep)
                prev = seen_key.get(k)
                if prev is not None and len(prev.dests) == len(n.dests):
                    for old, newv in zip(n.dests, prev.dests):
                        alias[old.id] = newv
                    changed = True
                    continue
                seen_key[k] = n
        out.append(n)
    if not changed:
        return prog
    # drop instructions whose results became unused
    while True:
        live = util.live_values(out)
        keep = [n for n in out if n.op == "OUT" or any(v.id in live for v in n.dests)]
        if len(keep) == len(out):
            break
        out = keep
    return util.rebuild(out, schema)
