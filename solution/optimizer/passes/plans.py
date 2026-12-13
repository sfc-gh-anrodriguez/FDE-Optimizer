"""Pass 5: join, sort and aggregation plan choices.

A. **`NLJOIN` <-> `HJOIN` by cost.** The docs are explicit that `HJOIN` "gives the same
   result as `NLJOIN`, errors included; only the cost differs", so swapping is always
   legal and purely a cost decision:
       NLJOIN: |L| x |R| x (1 + bytes of the shorter key) + 2 per output pair
       HJOIN : 6 x (|L| + |R|) + key string bytes      + 2 per output pair
   Nested loops win only for tiny inputs; hashing wins as soon as |L| x |R| grows.

   Note on build-side selection: MiniVM's `HJOIN` cost is symmetric in its two inputs
   (6 plus key bytes *per row of either side*), so there is no cheaper build side to
   pick. Swapping the inputs would only change the output order (pairs are ordered by
   left then right position) without saving a cycle, so this pass does not do it.

B. **`SORT` + `SLICE` -> `TOPK`.** `TOPK d, n, keys` is defined as the first `n`
   positions of the order `SORT` would produce for the same keys, so fusing is exact,
   ties included. `TOPK`'s bounded insertion buffer is much cheaper than a full sort
   when `n` is small, and the cost model decides.

C. **Redundant `SORT` removal from the `sorted` constraint.** If the sort keys are a
   prefix of a table's `sorted` columns, all `ASC NF`, and read directly from that
   table, the rows are already in that order. A stable sort of already-ordered rows
   returns the identity permutation, so `SORT` becomes `IOTA`. `sorted` is a hard
   constraint, so this holds for every dataset of the schema.

D. **Unused aggregates** are removed by DCE, and group-key filters are handled by the
   filter pass; nothing extra is needed here.
"""
from ir import Node, SortKey, Value

from . import util

MARGIN = 0.5   # only change a stats-based plan when it is predicted at least 2x cheaper


def _swap_join_kind(prog, schema, check):
    changed = False
    for n in prog.nodes:
        check()
        if n.op not in ("NLJOIN", "HJOIN"):
            continue
        lk, rk = n.args
        rows = getattr(prog, "space_rows", {})
        L, R = rows.get(lk.a["space"], 0.0), rows.get(rk.a["space"], 0.0)
        out = rows.get(n.dests[0].a["space"], L * R)
        bl, br = lk.a["est"]["bytes"], rk.a["est"]["bytes"]
        nl_cost = L * R * (1 + min(bl, br)) + 2 * out
        hj_cost = L * (6 + bl) + R * (6 + br) + 2 * out
        # Only ever switch TOWARDS HJOIN. The decision rests on `stats`, which describe
        # only the sample the schema came from, and the two risks are not symmetric:
        # HJOIN is linear in |L| + |R|, so if the sample understates the data it loses a
        # few cycles on tiny inputs, while NLJOIN is quadratic and would blow up (the VM
        # allows 10,000 rows per table, i.e. up to 1e8 row pairs). A wide margin is
        # required on top of that.
        want = "HJOIN" if hj_cost < nl_cost * MARGIN else n.op
        if want != n.op:
            n.op = want
            changed = True
    return changed


def _sort_slice_to_topk(prog, schema, check):
    nodes = list(prog.nodes)
    uses = util.used_by(nodes)
    out, changed = [], False
    drop = set()
    for n in nodes:
        check()
        if n.op != "SLICE":
            continue
        s, k = n.args
        src = s.node
        if src is None or src.op != "SORT":
            continue
        if any(u is not n for u in uses.get(s.id, [])):
            continue  # the full sort order is needed elsewhere
        import cost
        est = cost.Estimator(prog, schema)
        est.space_rows = dict(getattr(prog, "space_rows", {}))
        keys = list(src.args)
        probe = Value(-1, "t", "col")
        probe.a["space"] = n.dests[0].a["space"]
        topk_cost = est._TOPK(Node("TOPK", [probe], [k] + keys))
        # Exact equivalence (TOPK is defined as the first n of the SORT order), so a plain
        # cost comparison is enough; no stats-risk margin is needed here.
        if topk_cost >= src.a.get("cost", 0) + n.a.get("cost", 0):
            continue
        drop.add(id(src))
        n.op = "TOPK"
        n.args = [k] + keys
        changed = True
    if not changed:
        return nodes, False
    return [x for x in nodes if id(x) not in drop], True


def _sorted_constraint_identity(prog, schema, check):
    changed = False
    for n in prog.nodes:
        check()
        if n.op != "SORT":
            continue
        keys = list(n.args)
        if any(k.desc or not k.nulls_first for k in keys):
            continue  # the constraint describes ASC NF order only
        srcs = []
        for k in keys:
            src = k.value.a.get("src")
            node = k.value.node
            if src is None or node is None or node.op != "LOAD":
                srcs = None
                break
            srcs.append(src)
        if not srcs:
            continue
        tables = {t for t, _ in srcs}
        if len(tables) != 1:
            continue
        table = srcs[0][0]
        tbl = schema.tables.get(table)
        if tbl is None:
            continue
        want = [c for _, c in srcs]
        have = tbl.constraints.sorted
        if not have or len(want) > len(have) or have[:len(want)] != want:
            continue
        n.op = "IOTA"
        n.args = [keys[0].value]
        changed = True
    return changed


def run(prog, schema, check):
    nodes, ch_b = _sort_slice_to_topk(prog, schema, check)
    if ch_b:
        prog = util.rebuild(util.sweep(nodes), schema)
    ch_a = _swap_join_kind(prog, schema, check)
    ch_c = _sorted_constraint_identity(prog, schema, check)
    if ch_a or ch_c:
        prog = util.rebuild(util.sweep(list(prog.nodes)), schema)
    return prog
