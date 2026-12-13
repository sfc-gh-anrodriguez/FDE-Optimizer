"""Pass 4: late materialization and projection pruning.

Legacy programs re-gather every column at every stage. The key rewrite composes position
columns instead of data columns:

    s = GATHER(c, k)            ->    ki = GATHER(k, i)        (one shared index column)
    d = GATHER(s, i)                  d  = GATHER(c, ki)

By definition `d[t] = s[i[t]] = c[k[i[t]]]`, so the two are identical. A `GATHER` costs
1 per value produced and pays no string bytes, so composing indices turns N columns x
L levels of gathers into one composed index per level plus one gather per column at the
*final* (smallest) cardinality. The intermediate wide gathers then die in DCE, and
value numbering (pass 2) shares the composed index between all columns.

Index validity is preserved: `k` indexes `c` and `i` indexes `k`, so `GATHER(k, i)`
holds positions of `k`, which are valid positions into `c`. If the original errored
because `k` held an out-of-range value at a row `i` never selects, the rewrite may
succeed instead - allowed, since anything goes when the input program errors.

Projection pruning (not gathering unused columns) falls out of DCE once the chains are
composed, so there is nothing extra to do here.
"""
from ir import SortKey, Value

from . import relocate, util

MAX_STEPS = 4000


def _chain_gain(node_of, uses, d):
    """Rough estimated gain of fusing d = GATHER(GATHER(c,k), i): the intermediate
    gather's own cost, if d is its only consumer left afterwards."""
    s = d.node.args[0]
    inner = node_of.get(s.id)
    if inner is None:
        return 0.0
    return inner.a.get("cost", 0.0)


def run(prog, schema, check):
    nodes = list(prog.nodes)
    node_of = {v.id: n for n in nodes for v in n.dests}
    out = []
    changed = False
    steps = 0
    for n in nodes:
        check()
        if n.op != "GATHER":
            out.append(n)
            continue
        s, i = n.args
        inner = node_of.get(s.id)
        if inner is None or inner.op != "GATHER" or steps > MAX_STEPS:
            out.append(n)
            continue
        c, k = inner.args
        # positions of k selected by i: valid positions into c
        if k.a.get("pos_into") is None or c.a.get("space") is not k.a.get("pos_into"):
            out.append(n)
            continue
        if i.a.get("pos_into") is None or i.a.get("pos_into") is not s.a.get("space"):
            out.append(n)
            continue
        composed = relocate.gather(k, i, out, hint=k.hint)
        composed.a["space"] = i.a.get("space")
        composed.a["pos_into"] = c.a.get("space")
        n.args = [c, composed]
        out.append(n)
        changed = True
        steps += 1
    if not changed:
        return prog
    return util.rebuild(util.sweep(out), schema)
