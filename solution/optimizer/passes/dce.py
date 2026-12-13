"""Pass 1: dead-code elimination, copy propagation and unused LOAD removal.

Legacy programs gather every column after every step and only output a few, so this is
the single biggest win: each removed instruction saves its whole cost (4 + per-element
base + string bytes). Removing an instruction that could error is sound: it can only
turn an erroring program into a working one, and the spec allows anything when the
input program errors.

Copy propagation: `GATHER d, s, i` is a pure copy of `s` when `i` enumerates exactly
`0 .. len(s)-1` in order. That holds when `i` comes from `IOTA` over a column of the same
row space, so every use of `d` can read `s` instead.
"""
from ir import SortKey, Value

from . import util


def _iota_identity(node_of, v):
    """True if the position column v is IOTA over a column whose space equals v's space."""
    n = node_of.get(v.id)
    return n is not None and n.op == "IOTA" and n.args[0].a["space"] is v.a["space"]


def run(prog, schema, check):
    nodes = list(prog.nodes)
    node_of = {v.id: n for n in nodes for v in n.dests}

    # ---- copy propagation: rewrite GATHER-with-identity-index into its source
    alias = {}

    def resolve(v):
        seen = 0
        while v.id in alias and seen < 1000:
            v = alias[v.id]
            seen += 1
        return v

    for n in nodes:
        check()
        if n.op == "GATHER":
            s, i = n.args
            if _iota_identity(node_of, resolve(i)) and resolve(s).a["space"] is n.dests[0].a["space"]:
                alias[n.dests[0].id] = s
    if alias:
        for n in nodes:
            for k, a in enumerate(n.args):
                if isinstance(a, Value):
                    n.args[k] = resolve(a)
                elif isinstance(a, SortKey):
                    a.value = resolve(a.value)

    # ---- dead code elimination (iterate: removing a node can kill its inputs)
    while True:
        check()
        live = util.live_values(nodes)
        keep = [n for n in nodes if n.op == "OUT" or any(v.id in live for v in n.dests)]
        if len(keep) == len(nodes):
            break
        nodes = keep
    if len(nodes) == len(prog.nodes) and not alias:
        return prog
    return util.rebuild(nodes, schema)
