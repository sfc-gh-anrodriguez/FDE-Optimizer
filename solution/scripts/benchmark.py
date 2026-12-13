#!/usr/bin/env python3
"""Benchmark ./optimize: cycles before/after and optimizer latency.

usage: python3 solution/scripts/benchmark.py [--fuzz N] [--seed S] [--out FILE]

Suites:
  examples   the 8 starter programs on examples/data.json
  synthetic  hand-written query shapes (filters, joins, group-by, top-n, string pipelines)
             run on the starter schema's data
  fuzz       N generated programs over generated schemas/datasets (the evaluator's
             generators), each optimized against the stats of dataset 0 and then measured
             on a DIFFERENT dataset, so stats-based choices are judged on unseen data

Results are written as markdown. Programs on which the original errors are skipped.
"""
import argparse
import json
import os
import random
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "solution", "evaluator"))
import compare  # noqa: E402
import datagen  # noqa: E402
import proggen  # noqa: E402
import runner  # noqa: E402

EX = os.path.join(ROOT, "examples")
OPT = os.path.join(ROOT, "optimize")

SYNTHETIC = {
    "filter_wide_gather": """
LOAD id, orders.o_id
LOAD cu, orders.o_cust
LOAD dt, orders.o_date
LOAD am, orders.o_amt
LOAD qt, orders.o_qty
LOAD st, orders.o_status
LOAD nt, orders.o_note
GT m, am, 300.00
IDX i, m
GATHER a1, id, i
GATHER a2, cu, i
GATHER a3, dt, i
GATHER a4, am, i
GATHER a5, qt, i
GATHER a6, st, i
GATHER a7, nt, i
OUT a1, a4
""",
    "two_filters_string_first": """
LOAD st, orders.o_status
LOAD nt, orders.o_note
LOAD qt, orders.o_qty
LOAD id, orders.o_id
UPPER u, st
CAT c, u, nt
EQ m1, c, 'ZZZ'
EQ m2, qt, 7
AND m, m1, m2
IDX i, m
GATHER o, id, i
OUT o
""",
    "sort_then_filter": """
LOAD id, orders.o_id
LOAD am, orders.o_amt
LOAD dt, orders.o_date
SORT p, am DESC NL, id ASC NF
GATHER s1, id, p
GATHER s2, am, p
GATHER s3, dt, p
YEAR y, s3
EQ m, y, 2023
IDX w, m
GATHER o1, s1, w
GATHER o2, s2, w
OUT o1, o2
""",
    "sort_slice_topn": """
LOAD id, orders.o_id
LOAD am, orders.o_amt
SORT p, am DESC NL, id ASC NF
SLICE q, p, 5
GATHER o1, id, q
GATHER o2, am, q
OUT o1, o2
""",
    "nested_loop_join": """
LOAD lo, lines.l_order
LOAD lq, lines.l_qty
LOAD oi, orders.o_id
LOAD oa, orders.o_amt
NLJOIN li, ri, lo, oi
GATHER x, lq, li
GATHER y, oa, ri
OUT x, y
""",
    "join_chain_wide": """
LOAD lo, lines.l_order
LOAD ln, lines.l_no
LOAD lp, lines.l_prod
LOAD lq, lines.l_qty
LOAD lpr, lines.l_price
LOAD oi, orders.o_id
LOAD od, orders.o_date
LOAD os, orders.o_status
HJOIN li, ri, lo, oi
GATHER j1, lo, li
GATHER j2, ln, li
GATHER j3, lp, li
GATHER j4, lq, li
GATHER j5, lpr, li
GATHER j6, oi, ri
GATHER j7, od, ri
GATHER j8, os, ri
LOAD pi, products.p_id
LOAD pn, products.p_name
HJOIN l2, r2, j3, pi
GATHER k1, j1, l2
GATHER k2, j2, l2
GATHER k4, j4, l2
GATHER k7, j7, l2
GATHER k9, pn, r2
OUT k1, k2, k4, k9
""",
    "group_aggregate": """
LOAD st, orders.o_status
LOAD qt, orders.o_qty
LOAD am, orders.o_amt
LOAD nt, orders.o_note
NULLIFE x, st
RTRIM r, x
UPPER u, r
GROUP g, u
GFIRST f, g
GATHER k, u, f
GCOUNT n, g
GSUM s, g, qt
GMAX mx, g, am
OUT k, n, s, mx
""",
    "sorted_table_sort": """
LOAD lo, lines.l_order
LOAD ln, lines.l_no
LOAD lq, lines.l_qty
SORT p, lo ASC NF, ln ASC NF
GATHER a, lo, p
GATHER b, ln, p
GATHER c, lq, p
OUT a, b, c
""",
    "redundant_recompute": """
LOAD am, orders.o_amt
LOAD id, orders.o_id
MUL t1, am, 2
MUL t2, am, 2
ADD s1, t1, t2
GT m, s1, 100.00
IDX i, m
GATHER o, id, i
OUT o
""",
    "date_filter_pipeline": """
LOAD dt, orders.o_date
LOAD am, orders.o_amt
LOAD id, orders.o_id
LOAD st, orders.o_status
YEAR y, dt
EQ m1, y, 2024
MONTH mo, dt
EQ m2, mo, 7
AND m, m1, m2
IDX i, m
GATHER a, id, i
GATHER b, am, i
GATHER c, st, i
SORT p, b DESC NL, a ASC NF
GATHER o1, a, p
GATHER o2, b, p
OUT o1, o2
""",
}


def measure(prog_path, schema_path, data_path, text):
    """Return (orig_cycles, opt_cycles, latency_ms, status)."""
    t0 = time.perf_counter()
    r = subprocess.run([OPT, prog_path, schema_path], capture_output=True, text=True)
    ms = (time.perf_counter() - t0) * 1000
    if r.returncode != 0:
        return None, None, ms, "optimizer exit %d" % r.returncode
    d = os.path.dirname(prog_path)
    opt_path = os.path.join(d, "opt_" + os.path.basename(prog_path))
    with open(opt_path, "w") as f:
        f.write(r.stdout)
    s1, r1 = runner.run_vm(prog_path, data_path)
    if s1 != "ok":
        return None, None, ms, "original errors"
    s2, r2 = runner.run_vm(opt_path, data_path)
    if s2 != "ok":
        return r1["cycles"], None, ms, "OPTIMIZED ERROR: %s" % r2
    diff = compare.compare_results(r1, r2, compare.order_specified(text))
    if diff:
        return r1["cycles"], r2["cycles"], ms, "MISMATCH: %s" % diff
    return r1["cycles"], r2["cycles"], ms, "ok"


def pct(a, b):
    return 0.0 if not a else -100.0 * (a - b) / a


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fuzz", type=int, default=300)
    ap.add_argument("--seed", type=int, default=99)
    ap.add_argument("--out", default=os.path.join(ROOT, "solution", "docs", "BENCHMARKS.md"))
    args = ap.parse_args()
    tmp = tempfile.mkdtemp(prefix="bench-")
    lat, rows, problems = [], {}, []

    def run_suite(name, cases):
        tot_a = tot_b = 0
        per = []
        for cname, (text, schema_path, data_path) in cases.items():
            pp = os.path.join(tmp, "%s_%s.mini" % (name, cname))
            with open(pp, "w") as f:
                f.write(text)
            a, b, ms, st = measure(pp, schema_path, data_path, text)
            lat.append(ms)
            if st == "original errors":
                continue
            if st != "ok":
                problems.append("%s/%s: %s" % (name, cname, st))
                continue
            tot_a += a
            tot_b += b
            per.append((cname, a, b, ms))
        rows[name] = (per, tot_a, tot_b)

    # ---- examples
    cases = {}
    for fn in sorted(os.listdir(os.path.join(EX, "programs"))):
        with open(os.path.join(EX, "programs", fn)) as f:
            cases[fn[:-5]] = (f.read(), os.path.join(EX, "schema.json"), os.path.join(EX, "data.json"))
    run_suite("examples", cases)

    # ---- synthetic
    run_suite("synthetic", {k: (v, os.path.join(EX, "schema.json"), os.path.join(EX, "data.json"))
                            for k, v in SYNTHETIC.items()})

    # ---- fuzz: optimize against dataset 0's stats, measure on dataset 1
    base = datagen.strip_rows(json.load(open(os.path.join(EX, "schema.json"))))
    fcases = {}
    for s in range(args.fuzz):
        rng = random.Random(args.seed + s)
        spec = base if s % 3 == 0 else datagen.random_spec(rng)
        d0 = datagen.generate(spec, "plain", rng)
        d1 = datagen.generate(spec, rng.choice(["plain", "nulls", "dups", "big", "tiny"]), rng)
        p0 = os.path.join(tmp, "f%d_0.json" % s)
        p1 = os.path.join(tmp, "f%d_1.json" % s)
        with open(p0, "w") as f:
            json.dump(d0, f)
        with open(p1, "w") as f:
            json.dump(d1, f)
        sch = runner.vm_schema(p0)
        if sch is None:
            continue
        sp = os.path.join(tmp, "f%d.schema.json" % s)
        with open(sp, "w") as f:
            f.write(sch)
        fcases["fuzz%d" % s] = (proggen.generate_program(spec, rng), sp, p1)
    run_suite("fuzz", fcases)

    lat.sort()
    p95 = lat[int(len(lat) * 0.95) - 1] if lat else 0
    out = ["# Benchmarks", "",
           "Generated by `python3 solution/scripts/benchmark.py --fuzz %d --seed %d` on %s."
           % (args.fuzz, args.seed, time.strftime("%Y-%m-%d")),
           "",
           "Cycles are what `bin/minivm` reports. Every optimized program is also checked for",
           "result equivalence (ordered or multiset per the rules in ARCHITECTURE section 3);",
           "a mismatch would be listed under Problems below.", ""]
    out += ["## Summary", "",
            "| Suite | Programs | Cycles before | Cycles after | Reduction |",
            "|---|---|---|---|---|"]
    g_a = g_b = 0
    for name in ("examples", "synthetic", "fuzz"):
        per, ta, tb = rows[name]
        g_a += ta
        g_b += tb
        out.append("| %s | %d | %d | %d | %.1f%% |" % (name, len(per), ta, tb, -pct(ta, tb)))
    out.append("| **all** | **%d** | **%d** | **%d** | **%.1f%%** |" % (
        sum(len(rows[n][0]) for n in rows), g_a, g_b, -pct(g_a, g_b)))
    out += ["", "## Optimizer latency (wall clock per program, includes interpreter startup)", "",
            "| Programs | Median | p95 | Max | Limit |", "|---|---|---|---|---|",
            "| %d | %.0f ms | %.0f ms | %.0f ms | 1000 ms |" % (
                len(lat), statistics.median(lat), p95, lat[-1] if lat else 0), ""]
    for name in ("examples", "synthetic"):
        per, ta, tb = rows[name]
        out += ["## %s" % name.capitalize(), "",
                "| Program | Before | After | Reduction | Latency |", "|---|---|---|---|---|"]
        for cname, a, b, ms in sorted(per, key=lambda t: pct(t[1], t[2])):
            out.append("| %s | %d | %d | %.1f%% | %.0f ms |" % (cname, a, b, -pct(a, b), ms))
        out.append("")
    per, ta, tb = rows["fuzz"]
    reds = sorted(-pct(a, b) for _, a, b, _ in per)
    worse = [(c, a, b) for c, a, b, _ in per if b > a]
    out += ["## Fuzz (optimized against one dataset's stats, measured on another)", "",
            "%d generated programs over generated schemas. Distribution of per-program reduction:" % len(per), "",
            "| Min | p10 | Median | p90 | Max | Programs made slower |", "|---|---|---|---|---|---|"]
    if reds:
        out.append("| %.1f%% | %.1f%% | %.1f%% | %.1f%% | %.1f%% | %d |" % (
            reds[0], reds[len(reds) // 10], statistics.median(reds), reds[(9 * len(reds)) // 10],
            reds[-1], len(worse)))
    out.append("")
    if worse:
        out += ["Programs where the optimized plan cost more on the measured dataset:", ""]
        for c, a, b in worse[:10]:
            out.append("- `%s`: %d -> %d cycles (%+.1f%%)" % (c, a, b, -pct(a, b)))
        out.append("")
    out += ["## Problems", ""]
    out += (["- " + p for p in problems] if problems else ["None: every optimized program matched its original."])
    out.append("")
    text = "\n".join(out)
    with open(args.out, "w") as f:
        f.write(text)
    print(text)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
