"""Typed random MiniVM program generator, driven by a schema spec.

Programs are built as pipelines (filter / join / compute steps, optional aggregation,
optional sort/topk/slice) over registers that carry a static type and a row-space token,
so the large majority of programs are valid. Invalid ones are harmless: the evaluator
ignores any program on which the original errors.
"""

NUMERIC = ("INT", "NUM")
FAMILY = {"INT": "N", "NUM": "N", "STR": "S", "DATE": "D", "BOOL": "B"}

STR_LITS = ["", " ", "a", "A", "open", "Open ", "ab", "x", "closed", "Zoë", "straße", "10", "k1", "'q'"]


class Reg:
    __slots__ = ("name", "type", "space")

    def __init__(self, name, typ, space):
        self.name, self.type, self.space = name, typ, space


def q(s):
    return "'" + s.replace("'", "''") + "'"


class ProgGen:
    def __init__(self, spec, rng):
        self.rng = rng
        self.spec = {t.lower(): d for t, d in spec.items()}
        self.lines = []
        self.n = 0
        self.space = 0
        self.table_space = {}
        self.dead = []
        self.cur = []

    # ---- helpers
    def fresh(self):
        if self.dead and self.rng.random() < 0.15:
            return self.dead.pop(self.rng.randrange(len(self.dead)))
        self.n += 1
        return "r%d" % self.n

    def new_space(self):
        self.space += 1
        return self.space

    def emit(self, text):
        self.lines.append(text)

    def lit(self, typ):
        r = self.rng
        if typ == "INT":
            return str(r.choice([0, 1, 2, 3, 5, 10, 20, 100, -1, r.randint(-5, 60)]))
        if typ == "NUM":
            return "%d.%02d" % (r.randint(0, 300), r.choice([0, 5, 50, 99]))
        if typ == "STR":
            return q(r.choice(STR_LITS))
        if typ == "DATE":
            return "#%04d-%02d-%02d#" % (r.choice([2022, 2023, 2024, 2024]), r.randint(1, 12), r.randint(1, 28))
        return r.choice(["TRUE", "FALSE"])

    def pick(self, pred=None):
        c = [x for x in self.cur if pred is None or pred(x)]
        return self.rng.choice(c) if c else None

    def add(self, op, srcs, typ, space=None, extra=""):
        d = self.fresh()
        self.emit("%s %s, %s" % (op, d, ", ".join(srcs)))
        reg = Reg(d, typ, space if space is not None else self.cur[0].space)
        self.cur.append(reg)
        return reg

    # ---- loading / gathering
    def load_cols(self, table, k):
        d = self.spec[table]
        cols = d["columns"]
        sp = self.table_space.setdefault(table, self.new_space())
        picked = self.rng.sample(cols, min(k, len(cols)))
        regs = []
        for c in picked:
            n = self.fresh()
            self.emit("LOAD %s, %s.%s" % (n, table, c["name"]))
            regs.append(Reg(n, c["type"], sp))
        return regs

    def gather(self, regs, idx_name, space):
        out = []
        for r in regs:
            n = self.fresh()
            self.emit("GATHER %s, %s, %s" % (n, r.name, idx_name))
            out.append(Reg(n, r.type, space))
        return out

    # ---- expressions (operate on self.cur, append result to self.cur)
    def num_operand(self):
        r = self.pick(lambda x: x.type in NUMERIC)
        return r

    def expr(self):
        rng = self.rng
        cats = []
        if any(x.type in NUMERIC for x in self.cur):
            cats += ["arith", "arith", "cmpnum", "cmpnum", "div", "unary"]
        if any(x.type == "STR" for x in self.cur):
            cats += ["str", "str", "cmpstr", "cmpstr", "len", "cat"]
        if any(x.type == "DATE" for x in self.cur):
            cats += ["date", "cmpdate", "datediff"]
        if any(x.type == "BOOL" for x in self.cur):
            cats += ["boolop", "boolop", "not"]
        cats += ["isnull", "nvl", "nullif", "if"]
        c = rng.choice(cats)
        try:
            return getattr(self, "_e_" + c)()
        except Exception:
            return None

    def _lit_or_reg(self, base, typ_lit=None):
        if self.rng.random() < 0.5:
            return self.lit(typ_lit or base.type)
        o = self.pick(lambda x: FAMILY[x.type] == FAMILY[base.type])
        return o.name if o else self.lit(typ_lit or base.type)

    def _e_arith(self):
        a = self.num_operand()
        b = self._lit_or_reg(a)
        op = self.rng.choice(["ADD", "SUB", "MUL"])
        t = "NUM" if "NUM" in (a.type, self._type_of(b)) else "INT"
        return self.add(op, [a.name, b], t)

    def _type_of(self, s):
        for r in self.cur:
            if r.name == s:
                return r.type
        return "NUM" if "." in s else "INT"

    def _e_div(self):
        a = self.num_operand()
        op = self.rng.choice(["DIV", "IDIV", "MOD"])
        if op == "DIV":
            b = self.rng.choice(["2", "3", "7", "4.00", "0.5"]) if self.rng.random() < 0.85 else self._lit_or_reg(a)
            return self.add("DIV", [a.name, b], "NUM")
        ai = self.pick(lambda x: x.type == "INT")
        if not ai:
            return None
        b = self.rng.choice(["2", "3", "7", "-4"]) if self.rng.random() < 0.85 else self._lit_or_reg(ai, "INT")
        return self.add(op, [ai.name, b], "INT")

    def _e_unary(self):
        a = self.num_operand()
        c = self.rng.choice(["NEG", "WRAP", "TRUNC"])
        if c == "WRAP":
            ai = self.pick(lambda x: x.type == "INT")
            return self.add("WRAP", [ai.name], "INT") if ai else None
        return self.add(c, [a.name], "INT" if c == "TRUNC" else a.type)

    def _cmp(self, base):
        op = self.rng.choice(["EQ", "NE", "LT", "LE", "GT", "GE", "IS"])
        b = self._lit_or_reg(base)
        return self.add(op, [base.name, b], "BOOL")

    def _e_cmpnum(self):
        return self._cmp(self.num_operand())

    def _e_cmpstr(self):
        return self._cmp(self.pick(lambda x: x.type == "STR"))

    def _e_cmpdate(self):
        return self._cmp(self.pick(lambda x: x.type == "DATE"))

    def _e_str(self):
        s = self.pick(lambda x: x.type == "STR")
        c = self.rng.choice(["UPPER", "RTRIM", "TRIM", "LEFT", "SUBSTR", "NULLIFE"])
        if c == "LEFT":
            return self.add("LEFT", [s.name, str(self.rng.choice([0, 1, 2, 3, 10]))], "STR")
        if c == "SUBSTR":
            return self.add("SUBSTR", [s.name, str(self.rng.choice([1, 2, 3])), str(self.rng.choice([0, 1, 2, 5]))], "STR")
        return self.add(c, [s.name], "STR")

    def _e_len(self):
        s = self.pick(lambda x: x.type == "STR")
        return self.add("LEN", [s.name], "INT")

    def _e_cat(self):
        s = self.pick(lambda x: x.type == "STR")
        return self.add("CAT", [s.name, self._lit_or_reg(s)], "STR")

    def _e_date(self):
        d = self.pick(lambda x: x.type == "DATE")
        c = self.rng.choice(["YEAR", "MONTH", "DAY", "DOW", "DATEADD"])
        if c == "DATEADD":
            return self.add("DATEADD", [d.name, str(self.rng.choice([0, 1, 30, -7, 365]))], "DATE")
        return self.add(c, [d.name], "INT")

    def _e_datediff(self):
        d = self.pick(lambda x: x.type == "DATE")
        return self.add("DATEDIFF", [d.name, self._lit_or_reg(d)], "INT")

    def _e_boolop(self):
        a = self.pick(lambda x: x.type == "BOOL")
        b = self.pick(lambda x: x.type == "BOOL")
        return self.add(self.rng.choice(["AND", "OR"]), [a.name, b.name], "BOOL")

    def _e_not(self):
        a = self.pick(lambda x: x.type == "BOOL")
        return self.add("NOT", [a.name], "BOOL")

    def _e_isnull(self):
        return self.add("ISNULL", [self.pick().name], "BOOL")

    def _e_nvl(self):
        a = self.pick(lambda x: x.type != "BOOL")
        return self.add("NVL", [a.name, self._lit_or_reg(a)], a.type)

    def _e_nullif(self):
        a = self.pick(lambda x: x.type != "BOOL")
        return self.add("NULLIF", [a.name, self._lit_or_reg(a)], a.type)

    def _e_if(self):
        c = self.pick(lambda x: x.type == "BOOL")
        a = self.pick(lambda x: x.type != "BOOL")
        if not c or not a:
            return None
        return self.add("IF", [c.name, a.name, self._lit_or_reg(a)], a.type)

    # ---- predicate: ensure a BOOL reg exists
    def predicate(self):
        for _ in range(self.rng.randint(1, 3)):
            self.expr()
        bools = [x for x in self.cur if x.type == "BOOL"]
        if not bools:
            c = self.pick()
            self._cmp(c) if c.type != "BOOL" else None
            bools = [x for x in self.cur if x.type == "BOOL"]
        if not bools:
            return None
        m = self.rng.choice(bools)
        if len(bools) > 1 and self.rng.random() < 0.5:
            o = self.rng.choice(bools)
            m = self.add(self.rng.choice(["AND", "OR"]), [m.name, o.name], "BOOL")
        return m

    # ---- steps
    def step_filter(self):
        m = self.predicate()
        if m is None:
            return
        p = self.fresh()
        self.emit("IDX %s, %s" % (p, m.name))
        sp = self.new_space()
        keep = [r for r in self.cur if r.type != "BOOL" or self.rng.random() < 0.3]
        if self.rng.random() < 0.6:
            keep = self.cur if self.rng.random() < 0.5 else keep
        old = self.cur
        self.cur = []
        self.dead += [r.name for r in old if r not in keep]
        self.cur = self.gather(keep, p, sp) or self.gather(old[:1], p, sp)

    def step_join(self):
        rng = self.rng
        left_cols = [r for r in self.cur if r.type != "BOOL"]
        if not left_cols:
            return
        lk = rng.choice(left_cols)
        tables = list(self.spec)
        for _ in range(8):
            u = rng.choice(tables)
            cands = [c for c in self.spec[u]["columns"] if FAMILY[c["type"]] == FAMILY[lk.type]]
            if cands:
                break
        else:
            return
        rc = rng.choice(cands)
        # load the right key plus other columns
        sp = self.table_space.setdefault(u, self.new_space())
        if self.table_space.get(u) in [r.space for r in self.cur]:
            sp = self.new_space()  # self-join: fresh space
        rn = self.fresh()
        self.emit("LOAD %s, %s.%s" % (rn, u, rc["name"]))
        rkey = Reg(rn, rc["type"], sp)
        others = [c for c in self.spec[u]["columns"] if c["name"] != rc["name"]]
        right = [rkey]
        for c in rng.sample(others, min(len(others), rng.randint(0, 3))):
            n = self.fresh()
            self.emit("LOAD %s, %s.%s" % (n, u, c["name"]))
            right.append(Reg(n, c["type"], sp))
        li, ri = self.fresh(), self.fresh()
        op = rng.choice(["HJOIN", "NLJOIN"])
        flag = ", NULLEQ" if rng.random() < 0.2 else ""
        self.emit("%s %s, %s, %s, %s%s" % (op, li, ri, lk.name, rkey.name, flag))
        nsp = self.new_space()
        old = list(self.cur)
        left = self.gather(old, li, nsp)
        rg = self.gather(right, ri, nsp)
        self.cur = left + rg

    def step_compute(self):
        for _ in range(self.rng.randint(1, 3)):
            self.expr()
        if self.rng.random() < 0.15:
            src = self.pick()
            t = self.rng.choice(["INT", "NUM", "STR", "DATE", "BOOL"])
            self.add("FILL", [self.lit(t), src.name], t)
        if self.rng.random() < 0.1:
            self.add("IOTA", [self.pick().name], "INT")

    def step_aggregate(self):
        rng = self.rng
        keys_pool = [r for r in self.cur if r.type != "BOOL"]
        g = self.fresh()
        old = list(self.cur)
        nsp = self.new_space()
        out = []
        if keys_pool and rng.random() < 0.8:
            keys = rng.sample(keys_pool, min(len(keys_pool), rng.randint(1, 2)))
            kt = keys
            if rng.random() < 0.3:  # normalised key
                s = [k for k in keys if k.type == "STR"]
                if s:
                    n = self.add("RTRIM", [s[0].name], "STR")
                    n2 = self.add("UPPER", [n.name], "STR")
                    kt = [n2] + [k for k in keys if k is not s[0]]
            self.emit("GROUP %s, %s" % (g, ", ".join(k.name for k in kt)))
            f = self.fresh()
            self.emit("GFIRST %s, %s" % (f, g))
            out += self.gather(keys, f, nsp)
        else:
            src = rng.choice(old)
            self.emit("GALL %s, %s" % (g, src.name))
        if rng.random() < 0.3 and keys_pool and "GROUP" in self.lines[-2]:
            x = self.fresh()
            self.emit("GID %s, %s" % (x, g))
            old.append(Reg(x, "INT", old[0].space))
        for _ in range(rng.randint(1, 3)):
            c = rng.choice(["GCOUNT", "GCOUNTV", "GSUM", "GMIN", "GMAX"])
            d = self.fresh()
            if c == "GCOUNT":
                self.emit("GCOUNT %s, %s" % (d, g))
                out.append(Reg(d, "INT", nsp))
                continue
            if c == "GSUM":
                s = [r for r in old if r.type in NUMERIC]
            else:
                s = [r for r in old if r.type != "BOOL"] if c != "GCOUNTV" else old
            if not s:
                continue
            s = rng.choice(s)
            self.emit("%s %s, %s, %s" % (c, d, g, s.name))
            out.append(Reg(d, "INT" if c == "GCOUNTV" else s.type, nsp))
        if not out:
            d = self.fresh()
            self.emit("GCOUNT %s, %s" % (d, g))
            out.append(Reg(d, "INT", nsp))
        self.dead += [r.name for r in old]
        self.cur = out

    def step_sort(self):
        rng = self.rng
        cols = [r for r in self.cur if r.type != "BOOL"]
        if not cols:
            return
        keys = rng.sample(cols, min(len(cols), rng.randint(1, 3)))
        ks = ", ".join("%s %s %s" % (k.name, rng.choice(["ASC", "DESC"]), rng.choice(["NF", "NL"])) for k in keys)
        p = self.fresh()
        if rng.random() < 0.4:
            self.emit("TOPK %s, %d, %s" % (p, rng.choice([0, 1, 2, 3, 5, 100]), ks))
        else:
            self.emit("SORT %s, %s" % (p, ks))
        old = self.cur
        self.cur = self.gather(old, p, self.new_space())

    def step_slice(self):
        n = self.rng.choice([0, 1, 2, 5, 10, 1000])
        old = self.cur
        sp = self.new_space()
        self.cur = []
        for r in old:
            d = self.fresh()
            self.emit("SLICE %s, %s, %d" % (d, r.name, n))
            self.cur.append(Reg(d, r.type, sp))

    # ---- driver
    def generate(self):
        rng = self.rng
        t = rng.choice(list(self.spec))
        self.cur = self.load_cols(t, rng.randint(2, 6))
        if rng.random() < 0.15:  # unused loads (legacy cruft)
            self.load_cols(rng.choice(list(self.spec)), 2)
        for _ in range(rng.randint(1, 4)):
            s = rng.choice(["filter", "filter", "join", "compute", "compute"])
            getattr(self, "step_" + s)()
            if not self.cur:
                break
        if self.cur and rng.random() < 0.5:
            self.step_aggregate()
            if rng.random() < 0.3:
                self.step_compute()
                self.step_filter()
        if self.cur and rng.random() < 0.55:
            self.step_sort()
        if self.cur and rng.random() < 0.2:
            self.step_slice()
        outs = [r for r in self.cur] or []
        if not outs:
            return None
        # prefer the most recently produced columns of the final space
        sp = self.cur[-1].space
        outs = [r for r in self.cur if r.space == sp]
        k = min(len(outs), rng.randint(1, 4))
        picked = rng.sample(outs, k) if rng.random() < 0.7 else outs[-k:]
        self.emit("OUT %s" % ", ".join(r.name for r in picked))
        return "\n".join(self.lines) + "\n"


def generate_program(spec, rng):
    for _ in range(5):
        try:
            g = ProgGen(spec, rng)
            p = g.generate()
            if p:
                return p
        except Exception:
            continue
    t = next(iter(spec))
    col = spec[t]["columns"][0]["name"]
    return "LOAD a, %s.%s\nOUT a\n" % (t, col)
