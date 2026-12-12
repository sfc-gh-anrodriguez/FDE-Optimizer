"""Self-verification of ./evaluate (stdlib unittest).

Run:  python3 -m unittest -v solution.tests.test_evaluator      (from the bundle root, ~1 minute)
      FULL_EVAL=1 python3 -m unittest -v solution.tests.test_evaluator   (adds the full default run)

Guarantees checked:
  * zero false positives: no-op, valid output-reorder (order unspecified), and DCE+rename optimizers pass;
  * every buggy mock optimizer (and crash / garbage / empty / slow) is caught;
  * the handcrafted corpus is effective (originals succeed) and covers every opcode;
  * comparator and order-analysis unit tests.
"""
import os
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
EVAL = os.path.join(ROOT, "evaluate")
MUT = os.path.join(HERE, "mutants", "mutants.py")
sys.path.insert(0, os.path.join(ROOT, "solution", "evaluator"))

import compare  # noqa: E402
import corpus  # noqa: E402
import mini  # noqa: E402
import runner  # noqa: E402

FAST = ["--fuzz", "20", "--max-defects", "1", "--jobs", "2"]


def run_eval(optimizer, *extra):
    t0 = time.time()
    p = subprocess.run([EVAL, optimizer] + list(extra), capture_output=True, text=True, timeout=200)
    return p.returncode, time.time() - t0, p.stderr


def mutant(mode):
    return "python3 %s %s" % (MUT, mode)


@unittest.skipUnless(os.environ.get("FULL_EVAL"), "set FULL_EVAL=1 for the full default-settings run")
class TestFullDefaultRun(unittest.TestCase):
    def test_noop_default_settings_and_runtime(self):
        rc, dt, err = run_eval(os.path.join(ROOT, "optimize"))
        self.assertEqual(rc, 0, err)
        self.assertLess(dt, 120, "evaluate must finish within 2 minutes")
        print("\n  no-op full default run: %.1fs" % dt)


VALID = {
    "noop_starter_optimize": (os.path.join(ROOT, "optimize"), "--fuzz", "20", "--jobs", "3"),
    # literally `cat "$1"` (a bare `cat` would also print schema.json and is rightly flagged)
    "noop_cat": ("sh -c 'cat \"$1\"' noop", "--fuzz", "20", "--jobs", "3"),
    "reorder_when_order_unspecified": (mutant("reorder_valid"), "--fuzz", "20", "--jobs", "3"),
    "dce_and_rename": (mutant("dce_rename"), "--fuzz", "20", "--jobs", "3"),
}

BUGGY = [
    "drop_filter", "swap_nf_nl", "nulleq_flip", "trim_as_rtrim", "eq_to_is", "and_or_swap",
    "nuke_wrap", "topk_off_by_one", "slice_off_by_one", "sort_drop_last_key",
    "sort_unstable_desc_ties", "drop_first_filtered_row", "reverse_always", "hoist_arith",
    "stats_trust_nulls", "stats_trust_max", "stats_trust_unique",
    "crash", "garbage", "empty", "slow",
]
# evaluators run concurrently below, so each one gets few workers


def _parallel(runs, width):
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(width) as tp:
        futs = {k: tp.submit(run_eval, *v) for k, v in runs.items()}
        return {k: f.result() for k, f in futs.items()}


class TestNoFalsePositives(unittest.TestCase):
    def test_valid_optimizers_pass(self):
        for name, (rc, dt, err) in _parallel(VALID, 4).items():
            with self.subTest(optimizer=name):
                self.assertEqual(rc, 0, "FALSE POSITIVE on valid optimizer %s\n%s" % (name, err))
                print("\n  valid %-32s rc=%d %.1fs" % (name, rc, dt), end="")


class TestCatchesBugs(unittest.TestCase):
    def test_buggy_optimizers_caught(self):
        res = _parallel({m: (mutant(m), *FAST) for m in BUGGY}, 5)
        for name, (rc, dt, err) in res.items():
            with self.subTest(optimizer=name):
                self.assertNotEqual(rc, 0, "evaluator MISSED buggy optimizer %s\n%s" % (name, err))
                self.assertIn("DEFECT", err)
                first = next((l for l in err.splitlines() if l.startswith("DEFECT")), "")
                print("\n  buggy %-26s rc=%d %.1fs  %s" % (name, rc, dt, first[:70]), end="")


class TestCorpus(unittest.TestCase):
    def test_every_case_effective_and_opcode_coverage(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "evaluator_cli", os.path.join(ROOT, "solution", "evaluator", "cli.py"))
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        used = set()
        dead = []
        for i, c in enumerate(cli._cases()):
            used |= mini.opcodes_used(c["prog"])
            case = cli._build_corpus_case(i, 1)
            ok = False
            import tempfile
            import json
            with tempfile.TemporaryDirectory() as tmp:
                pp = os.path.join(tmp, "p.mini")
                with open(pp, "w") as fh:
                    fh.write(case["prog"])
                for k, ts in enumerate(case["datasets"]):
                    dp = os.path.join(tmp, "d%d.json" % k)
                    with open(dp, "w") as fh:
                        fh.write(json.dumps(ts))
                    st, _ = runner.run_vm(pp, dp)
                    if st == "ok":
                        ok = True
                        break
            if not ok:
                dead.append(case["name"])
        self.assertEqual(dead, [], "corpus cases whose original never succeeds: %s" % dead)
        self.assertEqual(set(mini.ALL_OPCODES) - used, set(), "opcodes not covered by the corpus")


class TestComparator(unittest.TestCase):
    def res(self, rows, n=None):
        return {"ncols": n if n is not None else len(rows[0]), "rows": rows, "cycles": 1}

    def test_num_scale_and_tolerance(self):
        a, b = self.res([["1.0"], ["2.50"]]), self.res([["1.00"], ["2.5"]])
        self.assertIsNone(compare.compare_results(a, b, True))
        c = self.res([["1000000.0"]])
        self.assertIsNone(compare.compare_results(c, self.res([["1000000.5"]]), True))
        self.assertIsNotNone(compare.compare_results(c, self.res([["1000010.0"]]), True))

    def test_exact_int_and_types(self):
        big = 2 ** 70
        self.assertIsNone(compare.compare_results(self.res([[str(big)]]), self.res([[str(big)]]), True))
        # JSON ints (within int64) are exact; digit-only strings are ambiguous (huge INT vs integral NUM),
        # so they get the NUM tolerance rather than risking a false positive.
        self.assertIsNotNone(compare.compare_results(self.res([[2 ** 62]]), self.res([[2 ** 62 + 1]]), True))
        self.assertIsNotNone(compare.compare_results(self.res([[str(big)]]), self.res([[str(big * 2)]]), True))
        self.assertIsNotNone(compare.compare_results(self.res([[1]]), self.res([[2]]), True))
        self.assertIsNotNone(compare.compare_results(self.res([[1]]), self.res([[True]]), True))
        self.assertIsNotNone(compare.compare_results(self.res([[None]]), self.res([["x"]]), True))
        self.assertIsNotNone(compare.compare_results(self.res([["ab"]]), self.res([["ab "]]), True))
        self.assertIsNotNone(compare.compare_results(self.res([["007"]]), self.res([["7"]]), True))

    def test_ordered_vs_bag(self):
        a, b = self.res([[1], [2], [3]]), self.res([[3], [1], [2]])
        self.assertIsNotNone(compare.compare_results(a, b, True))
        self.assertIsNone(compare.compare_results(a, b, False))
        self.assertIsNotNone(compare.compare_results(self.res([[1], [1], [2]]), self.res([[1], [2], [2]]), False))
        self.assertIsNotNone(compare.compare_results(self.res([[1]], 1), self.res([[1, 2]]), False))
        self.assertIsNotNone(compare.compare_results(self.res([[1], [2]]), self.res([[1]]), False))

    def test_bag_tolerance(self):
        a = self.res([["1000000.0", "x"], ["5", "y"]])
        b = self.res([["5.0", "y"], ["1000000.4", "x"]])
        self.assertIsNone(compare.compare_results(a, b, False))


class TestOrderAnalysis(unittest.TestCase):
    def test_cases(self):
        f = compare.order_specified
        self.assertFalse(f("LOAD a, t.a\nGT m, a, 1\nIDX i, m\nGATHER x, a, i\nOUT x\n"))
        self.assertTrue(f("LOAD a, t.a\nSORT p, a ASC NF\nGATHER x, a, p\nOUT x\n"))
        self.assertTrue(f("LOAD a, t.a\nTOPK p, 2, a ASC NF\nGATHER x, a, p\nOUT x\n"))
        # sort computed but not feeding OUT
        self.assertFalse(f("LOAD a, t.a\nLOAD b, t.b\nSORT p, a ASC NF\nGATHER x, a, p\nOUT b\n"))
        # sort feeding OUT through a group
        self.assertTrue(f("LOAD a, t.a\nSORT p, a ASC NF\nGATHER x, a, p\nGROUP g, x\nGCOUNT n, g\nOUT n\n"))
        # register overwritten with unsorted data
        self.assertFalse(f("LOAD a, t.a\nSORT p, a ASC NF\nGATHER x, a, p\nLOAD x, t.b\nOUT x\n"))
        self.assertFalse(f("LOAD a, t.a\nSLICE x, a, 2\nOUT x\n"))

    def test_quote_aware_parse(self):
        prog = mini.parse_program("LOAD s, t.s\nEQ m, s, 'a;b, c'  ; comment\nOUT m\n")
        self.assertEqual(prog[1], ("EQ", ["m", "s", "'a;b, c'"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
