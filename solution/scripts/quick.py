#!/usr/bin/env python3
"""Quick check: run ./optimize on the 8 examples, verify identical results and report cycles.

usage: python3 solution/scripts/quick.py [program.mini ...]
"""
import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "solution", "evaluator"))
import compare  # noqa: E402
import runner  # noqa: E402

EX = os.path.join(ROOT, "examples")
DATA = os.path.join(EX, "data.json")
SCHEMA = os.path.join(EX, "schema.json")


def main():
    progs = sys.argv[1:] or sorted(os.path.join(EX, "programs", f) for f in os.listdir(os.path.join(EX, "programs")))
    tmp = tempfile.mkdtemp(prefix="quick-")
    tot_a = tot_b = 0
    bad = 0
    for p in progs:
        r = subprocess.run([os.path.join(ROOT, "optimize"), p, SCHEMA], capture_output=True, text=True,
                           env=dict(os.environ, MINIVM_OPT_DEBUG="1"))
        q = os.path.join(tmp, os.path.basename(p))
        with open(q, "w") as f:
            f.write(r.stdout)
        sa, ra = runner.run_vm(p, DATA)
        sb, rb = runner.run_vm(q, DATA)
        name = os.path.basename(p)[:-5]
        if sa != "ok":
            print("%-8s original errors: %s" % (name, ra))
            continue
        if sb != "ok":
            print("%-8s OPTIMIZED ERROR: %s" % (name, rb))
            bad += 1
            continue
        ordered = compare.order_specified(open(p).read())
        diff = compare.compare_results(ra, rb, ordered)
        tot_a += ra["cycles"]
        tot_b += rb["cycles"]
        lines_a = len([x for x in open(p).read().splitlines() if x.strip() and not x.strip().startswith(";")])
        lines_b = len([x for x in r.stdout.splitlines() if x.strip()])
        print("%-8s %-4s %7d -> %7d  %+6.1f%%  lines %3d -> %3d %s" % (
            name, "OK" if not diff else "DIFF", ra["cycles"], rb["cycles"],
            -100.0 * (ra["cycles"] - rb["cycles"]) / ra["cycles"], lines_a, lines_b,
            (" " + r.stderr.strip()) if r.stderr.strip() else ""))
        if diff:
            print("    %s" % diff)
            bad += 1
    if tot_a:
        print("TOTAL    %7d -> %7d  %+.1f%%" % (tot_a, tot_b, -100.0 * (tot_a - tot_b) / tot_a))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
