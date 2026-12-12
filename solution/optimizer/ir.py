"""SSA/DAG IR for MiniVM programs, built from the syntax tree, and the pretty-printer.

Every register definition becomes a fresh Value, so overwritten registers are explicit;
each Node consumes Values and produces 1 (or 2 for joins) Values. Literal-like operands
(Lit, IntOp, ColRef) are kept as-is. Sort keys become SortKey(value, desc, nulls_first).
"""
from syntax import ColRef, IntOp, Lit, RegRef, SortKeyRef, ParseError

GROUP_PRODUCERS = ("GROUP", "GALL")
GROUP_CONSUMERS = {"GID": 0, "GFIRST": 0, "GCOUNT": 0, "GCOUNTV": 0, "GSUM": 0, "GMIN": 0, "GMAX": 0}


class Value:
    __slots__ = ("id", "hint", "kind", "node", "uses", "a")

    def __init__(self, vid, hint, kind):
        self.id, self.hint, self.kind = vid, hint, kind  # kind: 'col' | 'grp'
        self.node = None
        self.uses = []
        self.a = {}  # analysis facts (filled by analysis.py / cost.py)

    def __repr__(self):
        return "%%%d(%s)" % (self.id, self.hint)


class SortKey:
    __slots__ = ("value", "desc", "nulls_first")

    def __init__(self, value, desc, nulls_first):
        self.value, self.desc, self.nulls_first = value, desc, nulls_first


class Node:
    __slots__ = ("op", "dests", "args", "nulleq", "line", "a")

    def __init__(self, op, dests, args, nulleq=False, line=0):
        self.op, self.dests, self.args, self.nulleq, self.line = op, dests, args, nulleq, line
        self.a = {}

    def value_args(self):
        for x in self.args:
            if isinstance(x, Value):
                yield x
            elif isinstance(x, SortKey):
                yield x.value


class Program:
    def __init__(self, nodes, values):
        self.nodes = nodes          # in program order; last is OUT
        self.values = values

    @property
    def out(self):
        return self.nodes[-1]


def build(instrs):
    env, values, nodes = {}, [], []

    def use(name, want):
        v = env.get(name)
        if v is None:
            raise ParseError("register %s read before it is set" % name)
        if v.kind != want:
            raise ParseError("register %s holds a %s, expected %s" % (name, v.kind, want))
        return v

    for ins in instrs:
        args = []
        for k, a in enumerate(ins.args):
            if isinstance(a, RegRef):
                want = "grp" if (ins.op in GROUP_CONSUMERS and k == 0) else "col"
                args.append(use(a.name, want))
            elif isinstance(a, SortKeyRef):
                args.append(SortKey(use(a.name, "col"), a.desc, a.nulls_first))
            else:
                args.append(a)
        dests = []
        for d in ins.dests:
            v = Value(len(values), d, "grp" if ins.op in GROUP_PRODUCERS else "col")
            values.append(v)
            dests.append(v)
        node = Node(ins.op, dests, args, ins.nulleq, ins.line)
        for v in dests:
            v.node = node
        for v in node.value_args():
            v.uses.append(node)
        # bind after reading operands (`ADD x, x, 1` reads the old x); for `HJOIN l, l, ..`
        # the register ends up holding the right positions, i.e. the last dest
        for name, v in zip(ins.dests, dests):
            env[name] = v
        nodes.append(node)
    return Program(nodes, values)


# ----------------------------------------------------------------------------- printing
def assign_names(prog):
    """Original register names where unambiguous, else name_k; never collides."""
    count = {}
    for v in prog.values:
        count[v.hint] = count.get(v.hint, 0) + 1
    taken = set(count)
    names, seen = {}, {}
    for v in prog.values:
        if count[v.hint] == 1:
            names[v.id] = v.hint
            continue
        k = seen.get(v.hint, 0)
        while True:
            k += 1
            cand = "%s_%d" % (v.hint, k)
            if cand not in taken:
                break
        seen[v.hint] = k
        taken.add(cand)
        names[v.id] = cand
    return names


def _arg_text(a, names):
    if isinstance(a, Value):
        return names[a.id]
    if isinstance(a, SortKey):
        return "%s %s %s" % (names[a.value.id], "DESC" if a.desc else "ASC", "NF" if a.nulls_first else "NL")
    if isinstance(a, (Lit, IntOp, ColRef)):
        return a.text
    raise TypeError(a)


def emit(prog, names=None):
    names = names or assign_names(prog)
    lines = []
    for n in prog.nodes:
        ops = [names[v.id] for v in n.dests] + [_arg_text(a, names) for a in n.args]
        if n.nulleq:
            ops.append("NULLEQ")
        lines.append(("%-7s %s" % (n.op, ", ".join(ops))).rstrip())
    return "\n".join(lines) + "\n"
