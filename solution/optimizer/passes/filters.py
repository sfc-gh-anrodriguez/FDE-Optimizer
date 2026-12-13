"""Pass 3: filter reordering, filter/sort reordering and conjunct short-circuiting.

Two rewrites, both chosen by the cost model:

A. **Cost-ordered conjunct short-circuiting.** `IDX w, AND(c1, c2, ...)` evaluates every
   conjunct on every row. Instead, filter on the cheapest-per-row-eliminated conjunct
   first, then recompute the remaining conjuncts only on the survivors, composing the
   positions with `GATHER`. `AND` is TRUE only when both sides are TRUE, so sequential
   filtering selects exactly the same rows in the same order (three-valued logic is
   preserved: FALSE and NULL both drop a row either way). Later conjuncts run on *fewer*
   rows, so no error can appear that the original did not hit.
   Conjuncts are ordered by `cost / (1 - selectivity)`: cheap, selective INT/DATE filters
   run before expensive string comparisons or divisions.

B. **Filter before SORT.** When a filter's predicate reads only columns gathered through
   a sort's positions, the filter can run before the sort, so the sort handles fewer rows.
   Sorting is stable and filtering keeps relative order, so `filter(sort(X))` and
   `sort(filter(X))` are the same sequence. This does NOT hold for `TOPK`: filtering the
   top n keeps a subset of those n rows, while taking the top n of the survivors refills
   the buffer with rows the original dropped, so TOPK is excluded.
"""
from ir import Node, SortKey, Value

from . import relocate, util

MIN_GAIN = 0.02  # require a 2% estimated improvement to accept a rewrite


def _conjuncts(v, acc, space, depth=0):
    """Flatten an AND tree into its conjunct values."""
    n = v.node
    if depth < 12 and n is not None and n.op == "AND" and len(n.dests) == 1 \
            and n.dests[0].a.get("space") is space and all(isinstance(a, Value) for a in n.args):
        for a in n.args:
            _conjuncts(a, acc, space, depth + 1)
    else:
        acc.append(v)
    return acc


def _split_filters(prog, schema, check):
    """Rewrite A: order AND conjuncts by cost / selectivity and filter in stages."""
    changed = False
    nodes = list(prog.nodes)
    out = []
    for n in nodes:
        check()
        if n.op != "IDX":
            out.append(n)
            continue
        m = n.args[0]
        space = m.a.get("space")
        parts = _conjuncts(m, [], space)
        if len(parts) < 2:
            out.append(n)
            continue
        # cost and selectivity of each conjunct
        info = []
        for p in parts:
            sel = min(1.0, max(1e-6, p.a["est"].get("sel", 0.5)))
            c = relocate.expr_cost(p, space)
            info.append((c, sel, p))
        # cheapest "price per row eliminated" first; a conjunct that removes nothing is last
        info.sort(key=lambda t: t[0] / max(1e-6, 1.0 - t[1]))
        if all(info[k][2] is parts[k] for k in range(len(parts))) and len(parts) == len(info) \
                and info[0][1] > 0.9:
            out.append(n)   # nothing selective enough to gain from staging
            continue
        first = info[0][2]
        rest = [t[2] for t in info[1:]]
        # stage 1: IDX on the first conjunct
        idx = Value(-1, n.dests[0].hint, "col")
        stage = Node("IDX", [idx], [first], line=n.line)
        idx.node = stage
        new_nodes = [stage]
        cur_idx = idx
        for p in rest:
            bnd = relocate.boundary(p, space)
            if bnd is None:
                new_nodes = None
                break
            subst = {}
            for b in bnd:
                if b.a.get("space") is not space:
                    new_nodes = None
                    break
                subst[b.id] = relocate.gather(b, cur_idx, new_nodes)
            if new_nodes is None:
                break
            p2 = relocate.clone(p, subst, new_nodes, space)
            nxt = Value(-1, n.dests[0].hint, "col")
            st = Node("IDX", [nxt], [p2], line=n.line)
            nxt.node = st
            new_nodes.append(st)
            cur_idx = relocate.gather(cur_idx, nxt, new_nodes, hint=n.dests[0].hint)
        if new_nodes is None:
            out.append(n)
            continue
        # the composed positions replace the original IDX result
        last = new_nodes[-1]
        if last.op != "GATHER":
            out.append(n)
            continue
        last.dests = n.dests
        n.dests[0].node = last
        out.extend(new_nodes)
        changed = True
    return (out, changed)


def _push_filter_before_sort(prog, schema, check):
    """Rewrite B: move a filter from after a SORT to before it (never TOPK).

        SORT perm, keys            ->   m' = predicate on the base columns
        g_i = GATHER(c_i, perm)         IDX fidx, m'
        m   = f(g_i)                    SORT perm2, GATHER(key_t, fidx) ...
        IDX w, m                        comp = GATHER(fidx, perm2)
        h_j = GATHER(g_j, w)            h_j = GATHER(c_j, comp)

    Requires every materialised sorted column to be used only by the predicate or by a
    gather through w, so the wide pre-filter gathers disappear entirely.
    """
    nodes = list(prog.nodes)
    uses = util.used_by(nodes)
    for n in nodes:
        check()
        if n.op != "IDX":
            continue
        m = n.args[0]
        space = m.a.get("space")
        # SORT only: filtering commutes with a full stable sort, but NOT with TOPK.
        # filter(TOPK_n(X)) keeps a subset of the top n, while TOPK_n(filter(X)) refills
        # the buffer from the survivors, so the two select different rows.
        if space is None or space.kind != "sorted":
            continue
        srt = next((s for s in nodes if s.op == "SORT" and s.dests[0].a.get("space") is space), None)
        if srt is None:
            continue
        perm = srt.dests[0]
        w = n.dests[0]
        # columns materialised through perm, and the predicate's boundary
        through_perm = {x.dests[0].id: x for x in nodes if x.op == "GATHER" and x.args[1] is perm}
        bnd = relocate.boundary(m, space)
        if not bnd or any(b.id not in through_perm for b in bnd):
            continue
        # perm itself must not be used for anything but those gathers
        if any(u.op != "GATHER" or u.args[1] is not perm for u in uses.get(perm.id, [])):
            continue
        # every sorted column must be used only by the predicate subgraph or via w
        pred_nodes = {id(x) for x in relocate.subgraph_nodes(m, space)}
        ok = True
        for vid, gnode in through_perm.items():
            for u in uses.get(vid, []):
                if id(u) in pred_nodes:
                    continue
                if u.op == "GATHER" and u.args[1] is w and u.args[0].id == vid:
                    continue
                ok = False
                break
            if not ok:
                break
        if not ok:
            continue
        if any(u.op != "GATHER" or u.args[1] is not w for u in uses.get(w.id, [])):
            continue  # the positions themselves are used elsewhere

        # ---- build the new pre-sort pipeline
        pre = []
        subst = {b.id: through_perm[b.id].args[0] for b in bnd}
        m2 = relocate.clone(m, subst, pre, space)
        fidx = Value(-1, "fw", "col")
        fnode = Node("IDX", [fidx], [m2], line=n.line)
        fidx.node = fnode
        pre.append(fnode)
        keys = srt.args
        new_keys = [SortKey(relocate.gather(k.value, fidx, pre, hint=k.value.hint), k.desc, k.nulls_first)
                    for k in keys]
        perm2 = Value(-1, perm.hint, "col")
        sn = Node("SORT", [perm2], new_keys, line=srt.line)
        perm2.node = sn
        pre.append(sn)
        comp = relocate.gather(fidx, perm2, pre, hint=w.hint)

        # ---- rebuild the program: drop the old sort/gathers/filter, redirect uses
        repl = {}
        out = []
        inserted = False
        for x in nodes:
            if x is srt:
                out.extend(pre)
                inserted = True
                continue
            if x is n or x.dests and x.dests[0].id in through_perm or id(x) in pred_nodes:
                continue
            args = []
            for a in x.args:
                if isinstance(a, Value):
                    if a.id in repl:
                        args.append(repl[a.id])
                    else:
                        args.append(a)
                elif isinstance(a, SortKey):
                    args.append(SortKey(repl.get(a.value.id, a.value), a.desc, a.nulls_first))
                else:
                    args.append(a)
            # a gather of a sorted column through w becomes a gather of the base column
            if x.op == "GATHER" and x.args[1] is w and x.args[0].id in through_perm:
                base = through_perm[x.args[0].id].args[0]
                x.args = [base, comp]
            else:
                x.args = args
            out.append(x)
        if not inserted:
            continue
        return (out, True)
    return (nodes, False)


def run(prog, schema, check):
    nodes, ch1 = _split_filters(prog, schema, check)
    if ch1:
        prog = util.rebuild(util.sweep(nodes), schema)
    nodes, ch2 = _push_filter_before_sort(prog, schema, check)
    if ch2:
        prog = util.rebuild(util.sweep(nodes), schema)
    return prog
