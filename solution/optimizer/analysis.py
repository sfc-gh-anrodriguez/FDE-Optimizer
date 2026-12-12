"""Static analyses over the IR. Uses ONLY hard constraints and opcode rules (never stats).

Per column Value (v.a):
  types     frozenset of possible non-NULL types (INT NUM STR DATE BOOL); empty = always NULL/never set
  nullable  False only when provably never NULL
  space     length/row-identity class (Space); equal len_root() => equal length
  pos_into  for position columns: the Space whose rows they index (all in range), else None
  src       (table, column) when the value is that stored column, possibly filtered/reordered
  ibits     bound on |INT value| as bits (INT values only), mag: bound on log10|NUM value|
  ordered   True if a SORT/TOPK result reaches this value (output-order requirement)
Per group Value: rows_space, groups_space, gall (bool)
Per Node (n.a): may_error (bool), why (str)
"""
import math

from ir import SortKey, Value
from syntax import IntOp, Lit

NUMERIC = frozenset(("INT", "NUM"))
ALL_TYPES = frozenset(("INT", "NUM", "STR", "DATE", "BOOL"))
INT_LIMIT_BITS = 127
NUM_LIMIT_MAG = 28.0        # |NUM| < 1e28
NUM_INT_MIX_BITS = 96       # INT operand above 2^96-1 meeting a NUM is an error
MAX_ROWS_BITS = 22          # a register holds at most 4,000,000 values


class Space:
    _next = 0

    def __init__(self, kind, parent=None, n=None, info=None):
        Space._next += 1
        self.id = Space._next
        self.kind, self.parent, self.n, self.info = kind, parent, n, info

    def len_root(self):
        s = self
        while s.kind == "sorted":
            s = s.parent
        return s

    def __repr__(self):
        return "S%d:%s" % (self.id, self.kind)


def _comparable(ta, tb):
    for x in ta:
        for y in tb:
            if not (x == y or (x in NUMERIC and y in NUMERIC)):
                return False
    return True


def _lit_facts(l):
    t = frozenset() if l.kind == "NULL" else frozenset((l.kind,))
    f = dict(types=t, nullable=l.kind == "NULL", lit=l)
    if l.kind == "INT":
        f["ibits"] = abs(l.value).bit_length()
        f["mag"] = math.log10(abs(l.value)) if l.value else 0.0
    elif l.kind == "NUM":
        f["mag"] = math.log10(abs(l.value)) if l.value else 0.0
    return f


def facts(x):
    """Facts of an operand (Value or Lit) as a dict."""
    return x.a if isinstance(x, Value) else _lit_facts(x)


def _mag_of(f):
    if "INT" in f["types"] and "NUM" not in f["types"]:
        return f.get("ibits", 127) * 0.30103
    return f.get("mag", NUM_LIMIT_MAG)


class Analyzer:
    def __init__(self, prog, schema):
        self.prog, self.schema = prog, schema
        self.table_space = {}

    def run(self):
        for n in self.prog.nodes:
            n.a["may_error"], n.a["why"] = False, ""
            getattr(self, "_" + n.op, self._elementwise)(n)
        out = self.prog.out
        self.prog.order_required = any(v.a.get("ordered") for v in out.args)
        return self.prog

    def err(self, n, why):
        if not n.a["may_error"]:
            n.a["may_error"], n.a["why"] = True, why

    def set(self, v, **kw):
        v.a.update(kw)

    # ---------------------------------------------------------------- helpers
    def _same_len(self, n, vals):
        roots = {v.a["space"].len_root() for v in vals}
        if len(roots) > 1:
            self.err(n, "operand lengths not provably equal")

    def _ordered(self, n):
        return any(v.a.get("ordered") for v in n.value_args())

    # ---------------------------------------------------------------- element-wise
    def _elementwise(self, n):
        op = n.op
        regs = [a for a in n.args if isinstance(a, Value)]
        self._same_len(n, regs)
        fs = [facts(a) for a in n.args if not isinstance(a, IntOp)]
        anynull = any(f["nullable"] for f in fs)
        res = dict(space=regs[0].a["space"], ordered=self._ordered(n), nullable=anynull, pos_into=None)
        T = [f["types"] for f in fs]

        def need(i, allowed, what):
            if not T[i] <= allowed:
                self.err(n, "%s operand may not be %s" % (op, what))

        if op in ("ADD", "SUB", "MUL"):
            need(0, NUMERIC, "numeric")
            need(1, NUMERIC, "numeric")
            both_int = T[0] <= {"INT"} and T[1] <= {"INT"}
            res["types"] = frozenset(["INT"]) if both_int else (frozenset(["NUM"]) if (T[0] | T[1]) & NUMERIC else frozenset())
            if both_int:
                a, b = fs[0].get("ibits", 127), fs[1].get("ibits", 127)
                bits = a + b if op == "MUL" else max(a, b) + 1
                res["ibits"] = bits
                if bits >= INT_LIMIT_BITS:
                    self.err(n, "INT overflow possible")
            else:
                if any("INT" in t and f.get("ibits", 127) > NUM_INT_MIX_BITS for t, f in zip(T, fs)):
                    self.err(n, "INT operand may exceed 2^96 in NUM arithmetic")
                ma, mb = _mag_of(fs[0]), _mag_of(fs[1])
                mag = ma + mb if op == "MUL" else max(ma, mb) + 0.30103
                res["mag"] = mag
                if mag >= NUM_LIMIT_MAG:
                    self.err(n, "NUM overflow possible")
            if res["types"] == {"INT"}:
                res["mag"] = res["ibits"] * 0.30103
        elif op == "DIV":
            need(0, NUMERIC, "numeric")
            need(1, NUMERIC, "numeric")
            res["types"] = frozenset(["NUM"])
            b = fs[1]
            lit = b.get("lit")
            if lit is not None and lit.kind in NUMERIC and lit.value != 0:
                q = _mag_of(fs[0]) - (math.log10(abs(lit.value)))
                res["mag"] = q
                if q >= NUM_LIMIT_MAG or any("INT" in t and f.get("ibits", 127) > NUM_INT_MIX_BITS for t, f in zip(T, fs)):
                    self.err(n, "DIV overflow possible")
            else:
                self.err(n, "DIV divisor may be 0")
        elif op in ("IDIV", "MOD"):
            need(0, {"INT"}, "INT")
            need(1, {"INT"}, "INT")
            res["types"] = frozenset(["INT"])
            lit = fs[1].get("lit")
            if lit is None or lit.kind != "INT" or lit.value == 0:
                self.err(n, "%s divisor may be 0" % op)
            res["ibits"] = fs[0].get("ibits", 127)
            if op == "IDIV" and lit is not None and lit.value == -1 and res["ibits"] >= INT_LIMIT_BITS:
                self.err(n, "IDIV overflow possible")
        elif op == "NEG":
            need(0, NUMERIC, "numeric")
            res["types"] = T[0] & NUMERIC
            res["ibits"], res["mag"] = fs[0].get("ibits", 127), fs[0].get("mag", NUM_LIMIT_MAG)
        elif op == "WRAP":
            need(0, {"INT"}, "INT")
            res["types"], res["ibits"] = frozenset(["INT"]), 31
        elif op == "TRUNC":
            need(0, NUMERIC, "numeric")
            res["types"] = frozenset(["INT"])
            res["ibits"] = min(fs[0].get("ibits", 127), int(_mag_of(fs[0]) / 0.30103) + 1)
        elif op in ("EQ", "NE", "LT", "LE", "GT", "GE", "IS"):
            if not _comparable(T[0], T[1]):
                self.err(n, "%s on incomparable types" % op)
            res["types"] = frozenset(["BOOL"])
            if op == "IS":
                res["nullable"] = False
        elif op in ("AND", "OR"):
            need(0, {"BOOL"}, "BOOL")
            need(1, {"BOOL"}, "BOOL")
            res["types"] = frozenset(["BOOL"])
        elif op == "NOT":
            need(0, {"BOOL"}, "BOOL")
            res["types"] = frozenset(["BOOL"])
        elif op == "ISNULL":
            res["types"], res["nullable"] = frozenset(["BOOL"]), False
        elif op == "NVL":
            res["types"] = T[0] | T[1]
            res["nullable"] = fs[0]["nullable"] and fs[1]["nullable"]
            self._carry_num(res, fs)
        elif op == "IF":
            need(0, {"BOOL"}, "BOOL")
            res["types"] = T[1] | T[2]
            res["nullable"] = fs[1]["nullable"] or fs[2]["nullable"]
            self._carry_num(res, fs[1:])
        elif op == "NULLIF":
            if not _comparable(T[0], T[1]):
                self.err(n, "NULLIF on incomparable types")
            res["types"], res["nullable"] = T[0], True
            self._carry_num(res, fs[:1])
        elif op == "NULLIFE":
            need(0, {"STR"}, "STR")
            res["types"], res["nullable"] = frozenset(["STR"]), True
        elif op in ("UPPER", "RTRIM", "TRIM", "LEFT", "SUBSTR"):
            need(0, {"STR"}, "STR")
            res["types"] = frozenset(["STR"])
        elif op == "LEN":
            need(0, {"STR"}, "STR")
            res["types"], res["ibits"] = frozenset(["INT"]), 32
        elif op == "CAT":
            need(0, {"STR"}, "STR")
            need(1, {"STR"}, "STR")
            res["types"] = frozenset(["STR"])
        elif op in ("YEAR", "MONTH", "DAY", "DOW"):
            need(0, {"DATE"}, "DATE")
            res["types"], res["ibits"] = frozenset(["INT"]), 14
        elif op == "DATEADD":
            need(0, {"DATE"}, "DATE")
            need(1, {"INT"}, "INT")
            res["types"] = frozenset(["DATE"])
            lit = fs[1].get("lit")
            if not (lit is not None and lit.kind == "INT" and lit.value == 0):
                self.err(n, "DATEADD may leave years 1..9999")
        elif op == "DATEDIFF":
            need(0, {"DATE"}, "DATE")
            need(1, {"DATE"}, "DATE")
            res["types"], res["ibits"] = frozenset(["INT"]), 22
        else:
            raise KeyError(op)
        if "INT" in res["types"] and "ibits" not in res:
            res["ibits"] = 127
        if res["types"] & NUMERIC and "mag" not in res:
            res["mag"] = res.get("ibits", 127) * 0.30103 if res["types"] == {"INT"} else NUM_LIMIT_MAG
        self.set(n.dests[0], **res)

    @staticmethod
    def _carry_num(res, fs):
        ib = [f.get("ibits", 127) for f in fs if "INT" in f["types"]]
        mg = [f.get("mag", NUM_LIMIT_MAG) for f in fs if f["types"] & NUMERIC]
        if ib:
            res["ibits"] = max(ib)
        if mg:
            res["mag"] = max(mg)

    # ---------------------------------------------------------------- columns
    def _LOAD(self, n):
        ref = n.args[0]
        t, c = self.schema.column(ref.table, ref.column)
        sp = self.table_space.setdefault(ref.table.lower(), Space("table", info=ref.table.lower()))
        f = dict(space=sp, pos_into=None, ordered=False)
        if c is None:
            self.err(n, "unknown table/column %s" % ref.text)
            f.update(types=ALL_TYPES, nullable=True)
        else:
            tn, cn = t.name.lower(), ref.column.lower()
            f.update(types=frozenset([c.type]), nullable=not self.schema.not_null(tn, cn), src=(tn, cn))
            bounds = self.schema.check_bounds(tn, cn)
            if c.type == "INT":
                f["ibits"] = 32
                if bounds and bounds[0] is not None and bounds[1] is not None:
                    f["ibits"] = max(abs(int(bounds[0])), abs(int(bounds[1]))).bit_length()
                f["mag"] = f["ibits"] * 0.30103
            elif c.type == "NUM":
                f["mag"] = NUM_LIMIT_MAG
                if bounds and bounds[0] is not None and bounds[1] is not None:
                    m = max(abs(bounds[0]), abs(bounds[1]))
                    f["mag"] = math.log10(m) if m else 0.0
        self.set(n.dests[0], **f)

    def _FILL(self, n):
        lit, s = n.args
        f = _lit_facts(lit)
        f.pop("lit", None)
        f.update(space=s.a["space"], pos_into=None, ordered=s.a.get("ordered", False))
        if lit.kind == "INT":
            f["ibits"] = abs(lit.value).bit_length()
        self.set(n.dests[0], **f)

    def _IOTA(self, n):
        s = n.args[0]
        self.set(n.dests[0], types=frozenset(["INT"]), nullable=False, space=s.a["space"],
                 pos_into=s.a["space"], ibits=MAX_ROWS_BITS, mag=7.0, ordered=s.a.get("ordered", False))

    def _IDX(self, n):
        s = n.args[0]
        if not s.a["types"] <= {"BOOL"}:
            self.err(n, "IDX needs BOOL")
        self.set(n.dests[0], types=frozenset(["INT"]), nullable=False,
                 space=Space("filter", s.a["space"], info=s), pos_into=s.a["space"],
                 ibits=MAX_ROWS_BITS, mag=7.0, ordered=s.a.get("ordered", False))

    def _GATHER(self, n):
        s, i = n.args
        ok = i.a.get("pos_into") is not None and i.a["pos_into"] is s.a["space"] and not i.a["nullable"]
        if not ok:
            if not (i.a.get("pos_into") is not None and i.a["pos_into"].len_root() is s.a["space"].len_root()
                    and not i.a["nullable"]):
                self.err(n, "GATHER index validity not provable")
        f = {k: v for k, v in s.a.items() if k in ("types", "nullable", "src", "ibits", "mag")}
        f.update(space=i.a["space"], ordered=s.a.get("ordered", False) or i.a.get("ordered", False),
                 pos_into=s.a.get("pos_into"))
        self.set(n.dests[0], **f)

    def _SLICE(self, n):
        s, k = n.args
        f = {key: v for key, v in s.a.items() if key in ("types", "nullable", "src", "ibits", "mag", "pos_into", "ordered")}
        f["space"] = Space("slice", s.a["space"], k.value)
        self.set(n.dests[0], **f)

    def _OUT(self, n):
        self._same_len(n, list(n.args))

    # ---------------------------------------------------------------- sorting
    def _sort_common(self, n, keys, kind, k=None):
        vals = [key.value for key in keys]
        self._same_len(n, vals)
        for v in vals:
            if len(v.a["types"]) > 1 and not v.a["types"] <= NUMERIC:
                self.err(n, "sort key with mixed types")
        sp = vals[0].a["space"]
        out_space = Space("sorted", sp) if kind == "sorted" else Space("topk", sp, k)
        self.set(n.dests[0], types=frozenset(["INT"]), nullable=False, space=out_space, pos_into=sp,
                 ibits=MAX_ROWS_BITS, mag=7.0, ordered=True)

    def _SORT(self, n):
        self._sort_common(n, n.args, "sorted")

    def _TOPK(self, n):
        self._sort_common(n, n.args[1:], "topk", n.args[0].value)

    # ---------------------------------------------------------------- joins
    def _join(self, n):
        lk, rk = n.args
        if not _comparable(lk.a["types"], rk.a["types"]):
            self.err(n, "join keys incomparable")
        sp = Space("join", info=(lk.a["space"], rk.a["space"]))
        ordered = lk.a.get("ordered", False) or rk.a.get("ordered", False)
        li, ri = n.dests
        self.set(li, types=frozenset(["INT"]), nullable=False, space=sp, pos_into=lk.a["space"],
                 ibits=MAX_ROWS_BITS, mag=7.0, ordered=ordered)
        self.set(ri, types=frozenset(["INT"]), nullable=False, space=sp, pos_into=rk.a["space"],
                 ibits=MAX_ROWS_BITS, mag=7.0, ordered=ordered)

    _NLJOIN = _join
    _HJOIN = _join

    # ---------------------------------------------------------------- grouping
    def _GROUP(self, n):
        keys = list(n.args)
        self._same_len(n, keys)
        for v in keys:
            if len(v.a["types"]) > 1 and not v.a["types"] <= NUMERIC:
                self.err(n, "group key with mixed types")
        g = n.dests[0]
        self.set(g, rows_space=keys[0].a["space"], groups_space=Space("groups", info=g), gall=False,
                 ordered=self._ordered(n), keys=keys)

    def _GALL(self, n):
        g = n.dests[0]
        self.set(g, rows_space=n.args[0].a["space"], groups_space=Space("one", n=1, info=g), gall=True,
                 ordered=False, keys=[])

    def _agg(self, n, **f):
        g = n.args[0]
        f.setdefault("ordered", g.a.get("ordered", False) or any(
            v.a.get("ordered") for v in n.args[1:] if isinstance(v, Value)))
        f.setdefault("pos_into", None)
        f["space"] = g.a["groups_space"]
        self.set(n.dests[0], **f)

    def _agg_input(self, n):
        g, s = n.args
        if s.a["space"].len_root() is not g.a["rows_space"].len_root():
            self.err(n, "aggregate input length not provably equal to the group set's rows")
        return g, s

    def _GID(self, n):
        g = n.args[0]
        self.set(n.dests[0], types=frozenset(["INT"]), nullable=False, space=g.a["rows_space"],
                 pos_into=g.a["groups_space"], ibits=MAX_ROWS_BITS, mag=7.0, ordered=g.a.get("ordered", False))

    def _GFIRST(self, n):
        g = n.args[0]
        self._agg(n, types=frozenset(["INT"]), nullable=g.a["gall"], pos_into=g.a["rows_space"],
                  ibits=MAX_ROWS_BITS, mag=7.0)

    def _GCOUNT(self, n):
        self._agg(n, types=frozenset(["INT"]), nullable=False, ibits=MAX_ROWS_BITS, mag=7.0)

    def _GCOUNTV(self, n):
        self._agg_input(n)
        self._agg(n, types=frozenset(["INT"]), nullable=False, ibits=MAX_ROWS_BITS, mag=7.0)

    def _GSUM(self, n):
        g, s = self._agg_input(n)
        t = s.a["types"]
        if not t <= NUMERIC:
            self.err(n, "GSUM of non-numeric")
        f = dict(nullable=s.a["nullable"] or g.a["gall"])
        if t <= {"INT"}:
            f.update(types=frozenset(["INT"]) if t else frozenset(), ibits=s.a.get("ibits", 127) + MAX_ROWS_BITS)
            f["mag"] = f["ibits"] * 0.30103
            if f["ibits"] >= INT_LIMIT_BITS:
                self.err(n, "GSUM INT overflow possible")
        else:
            f.update(types=frozenset(["NUM"]), mag=s.a.get("mag", NUM_LIMIT_MAG) + MAX_ROWS_BITS * 0.30103)
            if f["mag"] >= NUM_LIMIT_MAG:
                self.err(n, "GSUM NUM overflow possible")
        self._agg(n, **f)

    def _GMIN(self, n):
        g, s = self._agg_input(n)
        if len(s.a["types"]) > 1 and not s.a["types"] <= NUMERIC:
            self.err(n, "GMIN/GMAX on mixed types")
        f = {k: v for k, v in s.a.items() if k in ("types", "ibits", "mag", "src")}
        f["nullable"] = s.a["nullable"] or g.a["gall"]
        self._agg(n, **f)

    _GMAX = _GMIN


def analyze(prog, schema):
    return Analyzer(prog, schema).run()


def report(prog):
    """Human-readable per-instruction analysis (for --report)."""
    from ir import assign_names
    names = assign_names(prog)
    lines = []
    for n in prog.nodes:
        ds = []
        for v in n.dests:
            if v.kind == "grp":
                ds.append("%s:groups%s" % (names[v.id], "(GALL)" if v.a.get("gall") else ""))
            else:
                ds.append("%s:%s%s%s%s" % (names[v.id], "|".join(sorted(v.a.get("types", ()))) or "NULL",
                                          "?" if v.a.get("nullable") else "!",
                                          " ord" if v.a.get("ordered") else "",
                                          " pos" if v.a.get("pos_into") is not None else ""))
        lines.append("%-4d %-7s %-40s %s" % (n.line, n.op, ", ".join(ds),
                                             ("MAY-ERROR: " + n.a["why"]) if n.a.get("may_error") else "safe"))
    lines.append("order required: %s" % prog.order_required)
    return "\n".join(lines)
