#!/usr/bin/env python3
"""./evaluate OPTIMIZER -- differential tester for MiniVM optimizers.

Exit 0: no defect found. Exit 1: at least one defect. Exit 2: usage / environment error.

A *defect* is reported only when the ORIGINAL program succeeds on a dataset and the
optimized program (a) was not produced (crash / timeout / empty output), (b) errors in
bin/minivm, or (c) produces a result that differs by the task's rules (ordered comparison
iff a SORT/TOPK reaches OUT, else multiset; INT exact; NUM within 1e-6 relative).
Datasets on which the original errors are ignored ("if the input errors, anything goes").
"""
import argparse
import concurrent.futures as cf
import json
import os
import random
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import compare  # noqa: E402
import corpus  # noqa: E402
import datagen  # noqa: E402
import proggen  # noqa: E402
import runner  # noqa: E402

SOFT_STOP = 105.0   # stop scheduling new cases
HARD_STOP = 117.0   # abandon outstanding work
FUZZ_PROFILES = ["plain", "nulls", "dups", "edge", "big", "tiny", "empty"]


import functools  # noqa: E402


@functools.lru_cache(maxsize=1)
def _cases():
    return corpus.all_cases()


def _write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def _build_fuzz_case(seed):
    rng = random.Random(seed)
    if rng.random() < 0.35:
        base = os.path.join(runner.ROOT, "examples", "schema.json")
        try:
            with open(base) as f:
                spec = datagen.strip_rows(json.load(f))
        except OSError:
            spec = datagen.random_spec(rng)
    else:
        spec = datagen.random_spec(rng)
    profs = ["plain"] + rng.sample(FUZZ_PROFILES, 3)
    rng.shuffle(profs)
    datasets, names = [], []
    for p in profs:
        datasets.append(datagen.generate(spec, p, rng))
        names.append(p)
    prog = proggen.generate_program(spec, rng)
    return dict(name="fuzz#%d" % seed, prog=prog, datasets=datasets, gen=0, labels=names)


def _build_corpus_case(idx, base_seed):
    c = dict(_cases()[idx])
    spec = datagen.strip_rows(c["datasets"][0])
    rng = random.Random(base_seed * 1000003 + idx)
    datasets = list(c["datasets"])
    labels = ["hand%d" % i for i in range(len(datasets))]
    for p in rng.sample(FUZZ_PROFILES, min(c["gen"], len(FUZZ_PROFILES))):
        datasets.append(datagen.generate(spec, p, rng))
        labels.append("gen-" + p)
    c["datasets"], c["labels"] = datasets, labels
    return c


def run_task(task, optimizer, base_seed, out_dir):
    kind, ident = task
    res = dict(name="%s:%s" % (kind, ident), defects=[], effective=False, runs=0,
               orig_cycles=0, opt_cycles=0, regress=0, invalid_ds=0)
    try:
        case = _build_corpus_case(ident, base_seed) if kind == "corpus" else _build_fuzz_case(ident)
    except Exception as e:  # generator bug: never a defect
        res["name"] += " (generator error: %s)" % e
        return res
    res["name"] = case["name"]
    tmp = tempfile.mkdtemp(prefix="mvmeval-")
    try:
        prog_path = os.path.join(tmp, "program.mini")
        _write(prog_path, case["prog"])
        valid = []  # (label, data_path, original result)
        schema_text = None
        for k, ts in enumerate(case["datasets"]):
            dp = os.path.join(tmp, "data%d.json" % k)
            _write(dp, json.dumps(ts))
            if k == 0:  # stats source: the schema the optimizer sees
                schema_text = runner.vm_schema(dp)
                if schema_text is None:  # rejected by the VM: generator slip, not a defect
                    res["invalid_ds"] += 1
                    return res
            # other datasets: the VM re-checks constraints on load, so a bad one just errors here
            status, r = runner.run_vm(prog_path, dp)
            if status == "ok":
                valid.append((case["labels"][k], dp, r))
        if not valid:
            return res  # original errors everywhere: anything goes
        res["effective"] = True
        schema_path = os.path.join(tmp, "schema.json")
        _write(schema_path, schema_text)
        st, text, dt = runner.run_optimizer(optimizer, prog_path, schema_path)
        if st != "ok":
            _defect(res, case, tmp, out_dir, "optimizer_" + st, text, None, None)
            return res
        opt_path = os.path.join(tmp, "optimized.mini")
        _write(opt_path, text)
        ordered = compare.order_specified(case["prog"])
        for label, dp, orig in valid:
            res["runs"] += 1
            st2, r2 = runner.run_vm(opt_path, dp)
            if st2 != "ok":
                _defect(res, case, tmp, out_dir, "optimized_program_error",
                        "on dataset %s: %s" % (label, r2), dp, text)
                return res
            diff = compare.compare_results(orig, r2, ordered)
            if diff:
                _defect(res, case, tmp, out_dir, "result_mismatch",
                        "on dataset %s (%s comparison): %s" % (label, "ordered" if ordered else "multiset", diff),
                        dp, text)
                return res
            res["orig_cycles"] += orig["cycles"]
            res["opt_cycles"] += r2["cycles"]
            if r2["cycles"] > orig["cycles"]:
                res["regress"] += 1
        return res
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _defect(res, case, tmp, out_dir, kind, msg, data_path, optimized):
    d = os.path.join(out_dir, case["name"].replace("#", "_").replace(":", "_"))
    os.makedirs(d, exist_ok=True)
    _write(os.path.join(d, "original.mini"), case["prog"])
    if optimized is not None:
        _write(os.path.join(d, "optimized.mini"), optimized)
    for f in os.listdir(tmp):
        if f.startswith("data") or f == "schema.json":
            shutil.copy(os.path.join(tmp, f), os.path.join(d, f))
    res["defects"].append(dict(kind=kind, case=case["name"], message=msg, dir=d))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="evaluate", description=__doc__.split("\n")[0])
    ap.add_argument("optimizer", metavar="OPTIMIZER", help="command run as: OPTIMIZER program.mini schema.json")
    ap.add_argument("--seed", type=int, default=20240607)
    ap.add_argument("--fuzz", type=int, default=600, help="number of random fuzz cases (default 600)")
    ap.add_argument("--no-corpus", action="store_true", help="skip the handcrafted suite")
    ap.add_argument("--jobs", type=int, default=0, help="worker processes (default: auto)")
    ap.add_argument("--max-defects", type=int, default=5, help="stop scheduling after this many defects")
    ap.add_argument("--out", default=None, help="directory for defect reproductions")
    ap.add_argument("--budget", type=float, default=SOFT_STOP, help="seconds after which no new cases start (max 105)")
    args = ap.parse_args(argv)
    if not os.path.exists(runner.MINIVM):
        print("evaluate: bin/minivm not found at %s" % runner.MINIVM, file=sys.stderr)
        return 2
    budget = min(args.budget, SOFT_STOP)
    t0 = time.time()
    out_dir = args.out or tempfile.mkdtemp(prefix="evaluate-defects-")
    jobs = args.jobs or max(1, min(8, (os.cpu_count() or 2) - 1 or 1))

    tasks = []
    if not args.no_corpus:
        tasks += [("corpus", i) for i in range(len(_cases()))]
    tasks += [("fuzz", args.seed + i) for i in range(args.fuzz)]

    defects, done, effective, runs = [], 0, 0, 0
    oc = pc_ = regress = invalid = 0
    pending = {}
    it = iter(tasks)
    exhausted = False
    ex = cf.ProcessPoolExecutor(max_workers=jobs)
    stop_reason = None

    def submit_more():
        nonlocal exhausted
        while not exhausted and len(pending) < jobs * 2:
            if time.time() - t0 > budget:
                return "time budget"
            if len(defects) >= args.max_defects:
                return "max defects reached"
            try:
                t = next(it)
            except StopIteration:
                exhausted = True
                return None
            pending[ex.submit(run_task, t, args.optimizer, args.seed, out_dir)] = t
        return None

    try:
        while True:
            r = submit_more()
            if r and not stop_reason:
                stop_reason = r
            if not pending:
                break
            if len(defects) >= args.max_defects:
                break  # enough evidence: drop queued work, let running cases finish
            if time.time() - t0 > HARD_STOP:
                stop_reason = "hard stop"
                break
            finished, _ = cf.wait(list(pending), timeout=1.0, return_when=cf.FIRST_COMPLETED)
            for f in finished:
                pending.pop(f)
                try:
                    res = f.result()
                except Exception as e:  # internal evaluator error: report, never a defect
                    print("evaluate: internal error: %r" % (e,), file=sys.stderr)
                    continue
                done += 1
                effective += res["effective"]
                runs += res["runs"]
                oc += res["orig_cycles"]
                pc_ += res["opt_cycles"]
                regress += res["regress"]
                invalid += res["invalid_ds"]
                for d in res["defects"]:
                    defects.append(d)
                    print("DEFECT [%s] %s\n  %s\n  reproduction: %s" % (d["kind"], d["case"], d["message"], d["dir"]),
                          file=sys.stderr)
    finally:
        _stop_pool(ex, hard=(stop_reason == "hard stop"))

    dt = time.time() - t0
    red = (100.0 * (oc - pc_) / oc) if oc else 0.0
    print("evaluate: %d cases (%d effective), %d optimized-vs-original runs, %.1fs%s" % (
        done, effective, runs, dt, (" [stopped: %s]" % stop_reason) if stop_reason else ""), file=sys.stderr)
    print("evaluate: cycles original=%d optimized=%d (%.1f%% fewer); %d runs where optimized cost more; "
          "%d stats-source datasets rejected by VM" % (oc, pc_, red, regress, invalid), file=sys.stderr)
    if defects:
        print("evaluate: FAILED with %d defect(s); reproductions in %s" % (len(defects), out_dir), file=sys.stderr)
        return 1
    if args.out is None:
        shutil.rmtree(out_dir, ignore_errors=True)
    print("evaluate: no defects found", file=sys.stderr)
    return 0


def _stop_pool(ex, hard):
    """Shut the pool down without orphaning workers (which would hold our stdout/stderr open).

    Queued futures are cancelled. Running cases are bounded by per-call timeouts, so normally we
    simply wait for them; on a hard stop the workers are terminated and reaped first.
    """
    if hard:
        procs = list(getattr(ex, "_processes", {}).values())
        ex.shutdown(wait=False, cancel_futures=True)
        for p in procs:
            if p.is_alive():
                p.terminate()
        for p in procs:
            p.join(timeout=5)
    ex.shutdown(wait=True, cancel_futures=True)


if __name__ == "__main__":
    sys.exit(main())
