#!/usr/bin/env python3
"""Phase 2 infrastructure check: round-trip, fallback rate, latency, and cost-estimate accuracy.

usage: python3 solution/scripts/check_infra.py [--fuzz N]

For the 8 starter examples and N fuzz programs (generated with the evaluator's generators on the
starter schema and random schemas), it:
  * runs ./optimize and records wall-clock latency (process start to exit);
  * checks the output was RE-EMITTED (not the verbatim fallback) when the program is valid;
  * compares the cost estimator against the cycles bin/minivm reports on the stats-source data.
"""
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
sys.path.insert(0, os.path.join(ROOT, "solution", "optimizer"))

import datagen  # noqa: E402
import proggen  # noqa: E402
import runner  # noqa: E402


def estimate(prog_path, schema_path):
    out = subprocess.run([os.path.join(ROOT, "optimize"), "--report", prog_path, schema_path],
                         capture_output=True, text=True).stdout
    for line in out.splitlines():
        if line.startswith("estimated cycles:"):
            return float(line.split(":")[1])
    return None


def main():
    nfuzz = int(sys.argv[sys.argv.index("--fuzz") + 1]) if "--fuzz" in sys.argv else 150
    tmp = tempfile.mkdtemp(prefix="infra-")
    cases = []
    ex = os.path.join(ROOT, "examples")
    for fn in sorted(os.listdir(os.path.join(ex, "programs"))):
        cases.append((fn[:-5], open(os.path.join(ex, "programs", fn)).read(), json.load(open(os.path.join(ex, "data.json")))))
    base = datagen.strip_rows(json.load(open(os.path.join(ex, "schema.json"))))
    for s in range(nfuzz):
        rng = random.Random(7000 + s)
        spec = base if s % 3 == 0 else datagen.random_spec(rng)
        data = datagen.generate(spec, rng.choice(["plain", "nulls", "dups", "big"]), rng)
        cases.append(("fuzz%d" % s, proggen.generate_program(spec, rng), data))

    lat, ratios, reemit, fallback, invalid = [], [], 0, [], 0
    for name, prog, data in cases:
        pp, dp, sp, op = (os.path.join(tmp, name + x) for x in (".mini", ".json", ".schema.json", ".opt.mini"))
        open(pp, "w").write(prog)
        open(dp, "w").write(json.dumps(data))
        sch = runner.vm_schema(dp)
        if sch is None:
            invalid += 1
            continue
        open(sp, "w").write(sch)
        st, res = runner.run_vm(pp, dp)
        t0 = time.time()
        p = subprocess.run([os.path.join(ROOT, "optimize"), pp, sp], capture_output=True, text=True,
                           env=dict(os.environ, MINIVM_OPT_DEBUG="1"))
        lat.append((time.time() - t0) * 1000)
        if st != "ok":
            invalid += 1
            continue
        if p.stdout == prog:
            fallback.append((name, p.stderr.strip()))
        else:
            reemit += 1
        e = estimate(pp, sp)
        if e and res["cycles"]:
            ratios.append((e / res["cycles"], name))

    lat.sort()
    print("programs: %d (valid on their data: %d, invalid/erroring: %d)" % (len(cases), len(cases) - invalid, invalid))
    print("re-emitted: %d   verbatim fallback on valid programs: %d" % (reemit, len(fallback)))
    for n, why in fallback[:10]:
        print("   fallback %s: %s" % (n, why))
    print("optimize latency ms: median %.1f  p95 %.1f  max %.1f" % (
        statistics.median(lat), lat[int(len(lat) * 0.95) - 1], lat[-1]))
    r = sorted(x for x, _ in ratios)
    print("cost estimate / actual: median %.3f  p10 %.3f  p90 %.3f  (n=%d)" % (
        statistics.median(r), r[len(r) // 10], r[(9 * len(r)) // 10], len(r)))
    for x, n in ratios:
        if n.startswith("q"):
            print("   %s estimate/actual = %.3f" % (n, x))
    return 0 if not fallback else 1


if __name__ == "__main__":
    sys.exit(main())
