"""Helpers shared by the rewrite passes."""
import analysis
import cost
import ir
import syntax


def rebuild(nodes, schema):
    """Emit the node list as a program and re-compile it, so all facts are consistent."""
    prog = ir.Program(nodes, _values_of(nodes))
    text = ir.emit(prog)
    new = analysis.analyze(ir.build(syntax.parse(text)), schema)
    cost.estimate(new, schema)
    return new


def _values_of(nodes):
    vals = []
    for n in nodes:
        vals.extend(n.dests)
    for i, v in enumerate(vals):
        v.id = i
    return vals


def live_values(nodes):
    """Values whose data is needed by OUT (backwards liveness over the node list)."""
    live = set()
    for n in reversed(nodes):
        if n.op == "OUT" or any(v.id in live for v in n.dests):
            for v in n.value_args():
                live.add(v.id)
    return live


def used_by(nodes):
    """value id -> list of nodes reading it (within this node list)."""
    uses = {}
    for n in nodes:
        for v in n.value_args():
            uses.setdefault(v.id, []).append(n)
    return uses


def is_elementwise(op):
    return op in syntax.ELEMENTWISE
