"""Expression relocation: recompute an element-wise expression in a different row space.

Many rewrites (filter reordering, pushing a filter before a SORT or below a join, late
materialization) need the same primitive: take a value computed by element-wise
instructions over some *boundary* values, and recompute it over a different set of rows.

`boundary(v)` walks back from v through element-wise nodes that stay in v's row space and
returns the values at the edge (LOADs, GATHERs, aggregates, ...).

`clone(v, subst, out)` re-emits v's element-wise subgraph with boundary values replaced
per `subst`, appending the new nodes to `out` and returning the new value.

Relocation never changes which rows an instruction is evaluated on except by *removing*
rows, so it cannot introduce an error that the original program would not hit.
"""
from ir import Node, SortKey, Value

from . import util


def _is_ew_in_space(node, space):
    return node is not None and util.is_elementwise(node.op) and len(node.dests) == 1 \
        and node.dests[0].a.get("space") is space


def boundary(v, space=None, limit=400):
    """Boundary values of v's element-wise subgraph (v itself if it is not element-wise)."""
    space = space or v.a.get("space")
    out, seen, stack = [], set(), [v]
    while stack:
        if len(seen) > limit:
            return None
        x = stack.pop()
        if x.id in seen:
            continue
        seen.add(x.id)
        n = x.node
        if _is_ew_in_space(n, space):
            for a in n.args:
                if isinstance(a, Value):
                    stack.append(a)
        else:
            out.append(x)
    return out


def subgraph_nodes(v, space=None):
    """The element-wise nodes computing v, in program order (empty if v is a boundary)."""
    space = space or v.a.get("space")
    nodes, seen, stack = [], set(), [v]
    while stack:
        x = stack.pop()
        if x.id in seen:
            continue
        seen.add(x.id)
        n = x.node
        if _is_ew_in_space(n, space):
            nodes.append(n)
            for a in n.args:
                if isinstance(a, Value):
                    stack.append(a)
    order = {id(n): k for k, n in enumerate(nodes)}
    return sorted(nodes, key=lambda n: -order[id(n)])


def clone(v, subst, out, space=None, hint=None):
    """Re-emit v's subgraph with boundary substitutions; append nodes to `out`.

    `subst` maps value id -> replacement Value. Returns the new value for v.
    """
    space = space or v.a.get("space")
    mapping = dict(subst)
    if v.id in mapping:
        return mapping[v.id]
    for n in subgraph_nodes(v, space):
        args = []
        for a in n.args:
            if isinstance(a, Value):
                args.append(mapping.get(a.id, a))
            elif isinstance(a, SortKey):
                args.append(SortKey(mapping.get(a.value.id, a.value), a.desc, a.nulls_first))
            else:
                args.append(a)
        d = Value(-1, hint or n.dests[0].hint, "col")
        nn = Node(n.op, [d], args, n.nulleq, n.line)
        d.node = nn
        out.append(nn)
        mapping[n.dests[0].id] = d
    return mapping.get(v.id, v)


def gather(src, idx, out, hint=None):
    """Append `GATHER d, src, idx` and return d."""
    d = Value(-1, hint or src.hint, "col")
    n = Node("GATHER", [d], [src, idx], line=src.node.line if src.node else 0)
    d.node = n
    out.append(n)
    return d


def expr_cost(v, space=None):
    """Estimated cycles of the element-wise nodes exclusive to v's subgraph."""
    return sum(n.a.get("cost", 0) for n in subgraph_nodes(v, space))
