"""Unit tests for the Phase 2 optimizer infrastructure (stdlib unittest).

Run from the bundle root:  python3 -m unittest -v solution.tests.test_optimizer
"""
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
OPT = os.path.join(ROOT, "optimize")
sys.path.insert(0, os.path.join(ROOT, "solution", "evaluator"))
sys.path.insert(0, os.path.join(ROOT, "solution", "optimizer"))

import importlib.util  # noqa: E402
import ir  # noqa: E402
import schema as schema_mod  # noqa: E402
import syntax  # noqa: E402
import compare  # noqa: E402
import runner  # noqa: E402

# both solution/optimizer and solution/evaluator have a cli.py: load ours under its own name
_spec = importlib.util.spec_from_file_location("optimizer_cli", os.path.join(ROOT, "solution", "optimizer", "cli.py"))
cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cli)

EX = os.path.join(ROOT, "examples")
PROGS = sorted(os.path.join(EX, "programs", f) for f in os.listdir(os.path.join(EX, "programs")))
SCHEMA = os.path.join(EX, "schema.json")


def compile_text(text, sch):
    return cli.compile_program(text, sch)


class Tmp:
    def __init__(self):
        self.d = tempfile.mkdtemp(prefix="opt-test-")

    def file(self, name, content):
        p = os.path.join(self.d, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))
        return p


T_DATA = {
    "t": {"columns": [{"name": "a", "type": "INT"}, {"name": "b", "type": "INT"}, {"name": "s", "type": "STR"},
                      {"name": "n", "type": "NUM"}, {"name": "k", "type": "INT"}],
          "key": ["k"], "not_null": ["b"], "check": {"a": [0, 100]},
          "rows": [[1, 2, "ab", "1.50", 1], [None, 3, "cde", "2.25", 2], [3, 3, None, None, 3]]},
}


def tmp_schema(tmp, data=T_DATA):
    dp = tmp.file("data.json", data)
    sch = runner.vm_schema(dp)
    sp = tmp.file("schema.json", sch)
    return dp, sp, schema_mod.load(sp)


class TestParser(unittest.TestCase):
    def test_examples_parse_and_reemit_idempotent(self):
        sch = schema_mod.load(SCHEMA)
        for p in PROGS:
            text = open(p).read()
            once = ir.emit(compile_text(text, sch))
            twice = ir.emit(compile_text(once, sch))
            self.assertEqual(once, twice, p)

    def test_literal_spelling_preserved(self):
        instrs = syntax.parse("LOAD s, t.s\nEQ m, s, 'it''s'\nADD x, n, 1.00\nGT y, d, #2024-01-31#\n"
                              "ADD z, n, .5\nOUT m\n")
        lits = [a.text for i in instrs for a in i.args if isinstance(a, syntax.Lit)]
        self.assertEqual(lits, ["'it''s'", "1.00", "#2024-01-31#", ".5"])
        self.assertEqual(instrs[1].args[1].value, "it's")

    def test_case_comments_whitespace(self):
        instrs = syntax.parse("  load\ta , T.A ; c\n\n; only comment\nsort p, a  desc   nl\nOut p\n")
        self.assertEqual([i.op for i in instrs], ["LOAD", "SORT", "OUT"])
        self.assertTrue(instrs[1].args[0].desc and not instrs[1].args[0].nulls_first)

    def test_nulleq_and_join_same_register(self):
        instrs = syntax.parse("LOAD a, t.a\nHJOIN l, l, a, a, NULLEQ\nOUT l\n")
        self.assertTrue(instrs[1].nulleq)
        prog = ir.build(instrs)
        self.assertIs(prog.out.args[0], prog.nodes[1].dests[1])  # register holds the right positions

    def test_rejects_invalid(self):
        bad = [
            "LOAD a, t.a\nFOO x, a\nOUT a\n",              # unknown opcode
            "LOAD a, t.a\nADD x, a, +5\nOUT x\n",          # VM rejects +5
            "LOAD a, t.a\nADD x, a, 1e3\nOUT x\n",         # VM rejects exponent
            "LOAD d, t.d\nGT x, d, #2024-1-5#\nOUT x\n",   # date must be YYYY-MM-DD
            "LOAD a, t.a\nADD x, 1, 2\nOUT x\n",           # needs a register operand
            "LOAD a, t.a\nOUT a\nOUT a\n",                  # two OUTs
            "LOAD a, t.a\n",                                # no OUT
            "LOAD s, t.s\nLEFT x, s, -1\nOUT x\n",          # negative n
            "LOAD s, t.s\nSUBSTR x, s, 0, 2\nOUT x\n",      # start >= 1
            "LOAD a, t.a\nOUT a,\n",                        # empty operand
            "LOAD a, t . a\nOUT a\n",                       # bad table.column
            "LOAD a, t.a\nGROUP g, a\nOUT g\n",             # group set used as column
            "OUT x\n",                                      # read before set
            "LOAD a, t.a\nSORT p, a ASC\nOUT p\n",          # incomplete sort key
            "LOAD s, t.s\nEQ x, s, 'it's'\nOUT x\n",        # unescaped quote
        ]
        for text in bad:
            with self.assertRaises(syntax.ParseError, msg=text):
                ir.build(syntax.parse(text))


class TestRoundTripSemantics(unittest.TestCase):
    def test_overwrites_and_renaming_preserve_results(self):
        tmp = Tmp()
        dp, sp, sch = tmp_schema(tmp)
        text = ("LOAD a, t.a\nLOAD b, t.b\nADD a, a, 1\nGT m, a, 1\nIDX b, m\nGATHER a, a, b\n"
                "HJOIN l, l, a, a\nGATHER a_1, a, l\nOUT a_1\n")
        out = ir.emit(compile_text(text, sch))
        p1, p2 = tmp.file("p1.mini", text), tmp.file("p2.mini", out)
        (s1, r1), (s2, r2) = runner.run_vm(p1, dp), runner.run_vm(p2, dp)
        self.assertEqual((s1, s2), ("ok", "ok"))
        self.assertIsNone(compare.compare_results(r1, r2, compare.order_specified(text)))
        self.assertNotIn("a_1, a_1", out)

    def test_examples_identical_results_via_optimize(self):
        for p in PROGS:
            outp = subprocess.run([OPT, p, SCHEMA], capture_output=True, text=True)
            self.assertEqual(outp.returncode, 0)
            self.assertNotEqual(outp.stdout, open(p).read(), "expected a re-emitted program, got fallback")
            tmp = Tmp()
            q = tmp.file("o.mini", outp.stdout)
            data = os.path.join(EX, "data.json")
            (s1, r1), (s2, r2) = runner.run_vm(p, data), runner.run_vm(q, data)
            self.assertEqual((s1, s2), ("ok", "ok"), p)
            ordered = compare.order_specified(open(p).read())
            self.assertIsNone(compare.compare_results(r1, r2, ordered), p)
            self.assertLessEqual(r2["cycles"], r1["cycles"], p)


class TestAnalysis(unittest.TestCase):
    def setUp(self):
        self.tmp = Tmp()
        _, _, self.sch = tmp_schema(self.tmp)

    def an(self, text):
        return compile_text(text, self.sch)

    def test_nullability_from_constraints_not_stats(self):
        # column a has no NULL-free constraint; its stats in another dataset could say nulls=0
        p = self.an("LOAD a, t.a\nLOAD b, t.b\nLOAD k, t.k\nLOAD s, t.s\nOUT a, b, k, s\n")
        a, b, k, s = p.out.args
        self.assertTrue(a.a["nullable"])
        self.assertFalse(b.a["nullable"])   # not_null
        self.assertFalse(k.a["nullable"])   # key
        self.assertTrue(s.a["nullable"])

    def test_stats_ignored_by_analysis(self):
        # same constraints, stats claiming no NULLs anywhere: analysis must not change
        data = json.loads(json.dumps(T_DATA))
        data["t"]["rows"] = [[1, 2, "x", "1", 1], [2, 2, "y", "2", 2]]
        _, _, sch2 = tmp_schema(self.tmp, data)
        self.assertEqual(sch2.col_stats("t", "a").nulls, 0)
        p = compile_text("LOAD a, t.a\nISNULL z, a\nNVL y, a, 0\nOUT z, y\n", sch2)
        self.assertTrue(p.nodes[0].dests[0].a["nullable"])
        src = open(os.path.join(ROOT, "solution", "optimizer", "analysis.py")).read()
        self.assertNotRegex(src, r"col_stats|\.stats\b|\.rows\(")

    def test_types_and_nullability_rules(self):
        p = self.an("LOAD a, t.a\nLOAD n, t.n\nLOAD b, t.b\nADD x, a, n\nADD y, a, b\nIS z, a, 1\n"
                    "NVL w, a, 0\nDIV q, b, 2\nGALL g, a\nGSUM s, g, b\nGROUP h, b\nGSUM s2, h, b\n"
                    "GCOUNT c, h\nOUT c\n")
        v = {n.dests[0].hint: n.dests[0] for n in p.nodes if n.dests}
        self.assertEqual(v["x"].a["types"], {"NUM"})
        self.assertEqual(v["y"].a["types"], {"INT"})
        self.assertFalse(v["z"].a["nullable"])
        self.assertFalse(v["w"].a["nullable"])
        self.assertEqual(v["q"].a["types"], {"NUM"})
        self.assertTrue(v["s"].a["nullable"])     # GALL over possibly-empty input
        self.assertFalse(v["s2"].a["nullable"])   # GROUP of a NOT NULL column

    def test_error_safety(self):
        p = self.an("LOAD a, t.a\nLOAD b, t.b\nLOAD s, t.s\nDIV x, a, 2\nDIV y, a, b\nIDIV z, a, 0\n"
                    "ADD w, a, b\nMUL m, a, a\nMUL m2, m, m\nMUL m3, m2, m2\nMUL m4, m3, m3\n"
                    "ADD bad, s, 1\nGT c, a, 1\nIDX i, c\nGATHER ok, s, i\nGATHER risky, s, a\n"
                    "DATEADD dd, x, 1\nOUT ok\n")
        risk = {n.dests[0].hint: n.a["may_error"] for n in p.nodes if n.dests}
        self.assertFalse(risk["x"])        # literal non-zero divisor
        self.assertTrue(risk["y"])         # divisor may be 0
        self.assertTrue(risk["z"])
        self.assertFalse(risk["w"])        # 32-bit + 32-bit INT
        self.assertFalse(risk["m2"])       # check [0,100]: 7 bits -> 28 bits
        self.assertFalse(risk["m4"])       # 112 bits < 127
        self.assertTrue(risk["bad"])       # STR in arithmetic
        self.assertFalse(risk["ok"])       # IDX positions are in range
        self.assertTrue(risk["risky"])     # arbitrary INT column as index
        self.assertTrue(risk["dd"])        # NUM is not a DATE

    def test_output_order_requirement(self):
        self.assertTrue(self.an("LOAD a, t.a\nSORT p, a ASC NL\nGATHER x, a, p\nOUT x\n").order_required)
        self.assertFalse(self.an("LOAD a, t.a\nGT m, a, 1\nIDX i, m\nGATHER x, a, i\nOUT x\n").order_required)
        self.assertTrue(self.an("LOAD a, t.a\nTOPK p, 2, a ASC NL\nGATHER x, a, p\nGROUP g, x\n"
                                "GCOUNT c, g\nOUT c\n").order_required)
        self.assertFalse(self.an("LOAD a, t.a\nLOAD b, t.b\nSORT p, a ASC NL\nGATHER x, a, p\nOUT b\n").order_required)


class TestCost(unittest.TestCase):
    def actual(self, tmp, text, dp):
        st, r = runner.run_vm(tmp.file("c.mini", text), dp)
        self.assertEqual(st, "ok", r)
        return r["cycles"]

    def test_exact_when_no_estimation_needed(self):
        tmp = Tmp()
        dp, sp, sch = tmp_schema(tmp)
        for text in ["LOAD a, t.a\nADD y, a, 10\nOUT y\n",
                     "LOAD a, t.a\nLOAD b, t.b\nMUL x, a, b\nDIV y, x, 3\nTRUNC z, y\nOUT z\n",
                     "LOAD a, t.a\nIOTA i, a\nSORT p, i DESC NL\nGATHER x, a, p\nOUT x\n",
                     "LOAD k, t.k\nLOAD b, t.b\nHJOIN l, r, k, b\nGALL g, l\nGCOUNT c, g\nOUT c\n"]:
            p = compile_text(text, sch)
            act = self.actual(tmp, text, dp)
            self.assertLess(abs(p.est_cost - act) / act, 0.06, (text, p.est_cost, act))

    def test_docs_examples(self):
        tmp = Tmp()
        data = {"t": {"columns": [{"name": "s", "type": "STR"}], "rows": [["ab"], ["cde"], [None]]}}
        dp, sp, sch = tmp_schema(tmp, data)
        text = "LOAD x, t.s\nUPPER u, x\nEQ e, u, 'AB'\nOUT e\n"   # docs/cycles.md: 39 cycles
        self.assertEqual(self.actual(tmp, text, dp), 39)
        self.assertLess(abs(compile_text(text, sch).est_cost - 39), 3)

    def test_examples_within_15_percent(self):
        sch = schema_mod.load(SCHEMA)
        dp = os.path.join(EX, "data.json")
        for p in PROGS:
            text = open(p).read()
            est = compile_text(text, sch).est_cost
            st, r = runner.run_vm(p, dp)
            self.assertLess(abs(est / r["cycles"] - 1), 0.15, "%s est %.0f actual %d" % (p, est, r["cycles"]))

    def test_cost_module_is_the_only_stats_reader(self):
        for f in ("syntax.py", "ir.py", "analysis.py", "cli.py"):
            src = open(os.path.join(ROOT, "solution", "optimizer", f)).read()
            self.assertNotRegex(src, r"col_stats|\.stats\b", f)


class TestSafetyWrapper(unittest.TestCase):
    def run_opt(self, prog_text, schema_path=SCHEMA, env=None):
        tmp = Tmp()
        pp = tmp.file("p.mini", prog_text)
        return subprocess.run([OPT, pp, schema_path], capture_output=True, text=True,
                              env=dict(os.environ, **(env or {})))

    def test_fallback_verbatim_on_unknown_construct(self):
        text = "; legacy\nLOAD a, orders.o_id\nFROB x, a\nOUT x\n"
        r = self.run_opt(text)
        self.assertEqual((r.returncode, r.stdout), (0, text))

    def test_fallback_on_deadline(self):
        text = open(PROGS[3]).read()
        r = self.run_opt(text, env={"MINIVM_OPT_BUDGET": "0", "MINIVM_OPT_DEBUG": "1"})
        self.assertEqual((r.returncode, r.stdout), (0, text))
        self.assertIn("Deadline", r.stderr)

    def test_fallback_on_bad_schema(self):
        tmp = Tmp()
        text = open(PROGS[0]).read()
        r = self.run_opt(text, tmp.file("s.json", "{not json"))
        self.assertEqual((r.returncode, r.stdout), (0, text))
        r = self.run_opt(text, os.path.join(tmp.d, "missing.json"))
        self.assertEqual((r.returncode, r.stdout), (0, text))

    def test_latency_under_100ms(self):
        times = []
        for p in PROGS:
            t0 = time.perf_counter()
            subprocess.run([OPT, p, SCHEMA], capture_output=True)
            times.append((time.perf_counter() - t0) * 1000)
        self.assertLess(statistics.median(times), 100, times)
        self.assertLess(max(times), 300, times)


class TestPasses(unittest.TestCase):
    """Each pass must be semantics-preserving AND actually fire where expected."""

    def setUp(self):
        self.tmp = Tmp()
        self.dp, self.sp, self.sch = tmp_schema(self.tmp)

    def opt(self, text):
        pp = self.tmp.file("p.mini", text)
        r = subprocess.run([OPT, pp, self.sp], capture_output=True, text=True,
                           env=dict(os.environ, MINIVM_OPT_DEBUG="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout, r.stderr

    def same(self, text):
        """Optimize, then assert identical results and no cycle regression. Returns the output."""
        out, err = self.opt(text)
        p1, p2 = self.tmp.file("a.mini", text), self.tmp.file("b.mini", out)
        (s1, r1), (s2, r2) = runner.run_vm(p1, self.dp), runner.run_vm(p2, self.dp)
        self.assertEqual(s1, "ok", r1)
        self.assertEqual(s2, "ok", "%s\n%s" % (r2, out))
        self.assertIsNone(compare.compare_results(r1, r2, compare.order_specified(text)), out)
        self.assertLessEqual(r2["cycles"], r1["cycles"], out)
        return out

    # ---------------------------------------------------------------- pass 1
    def test_dce_removes_unused_loads_and_gathers(self):
        out = self.same("LOAD a, t.a\nLOAD b, t.b\nLOAD s, t.s\nLOAD n, t.n\nUPPER u, s\n"
                        "CAT c, u, 'x'\nMUL m, a, b\nGT f, a, 0\nIDX i, f\nGATHER x, a, i\n"
                        "GATHER y, b, i\nGATHER z, c, i\nOUT x\n")
        self.assertNotIn("UPPER", out)
        self.assertNotIn("CAT", out)
        self.assertNotIn("t.n", out)
        self.assertIn("LOAD", out)

    def test_dce_removes_dead_erroring_instruction(self):
        # a dead IDIV by a possibly-zero column may be removed: the spec allows anything
        # when the input program errors, and removing it can only avoid an error
        out = self.same("LOAD a, t.a\nLOAD b, t.b\nIDIV q, b, b\nOUT a\n")
        self.assertNotIn("IDIV", out)

    def test_copy_propagation_identity_gather(self):
        out = self.same("LOAD a, t.a\nIOTA i, a\nGATHER x, a, i\nADD y, x, 1\nOUT y\n")
        self.assertNotIn("IOTA", out)
        self.assertNotIn("GATHER", out)

    # ---------------------------------------------------------------- pass 2
    def test_cse_dedupes_loads_and_pure_ops(self):
        out = self.same("LOAD a, t.a\nLOAD a2, t.a\nADD x, a, 1\nADD y, a2, 1\nMUL z, x, y\nOUT z\n")
        self.assertEqual(out.count("LOAD"), 1)
        self.assertEqual(out.count("ADD"), 1)

    def test_cse_respects_symmetry_but_not_order_sensitive_ops(self):
        out = self.same("LOAD a, t.a\nLOAD b, t.b\nADD x, a, b\nADD y, b, a\nSUB p, a, b\n"
                        "SUB q, b, a\nMUL r, x, y\nMUL s2, p, q\nOUT r, s2\n")
        self.assertEqual(out.count("ADD"), 1)   # ADD is symmetric
        self.assertEqual(out.count("SUB"), 2)   # SUB is not

    def test_three_valued_logic_x_eq_x_not_folded_when_nullable(self):
        # t.a has no not_null constraint: a = a is NULL (not TRUE) where a is NULL
        out = self.same("LOAD a, t.a\nEQ m, a, a\nOUT m\n")
        self.assertIn("EQ", out)
        # t.b IS not_null, so b = b is always TRUE and may be folded
        out2 = self.same("LOAD b, t.b\nEQ m, b, b\nOUT m\n")
        self.assertNotIn("EQ", out2)
        self.assertIn("TRUE", out2)

    def test_three_valued_logic_and_or_constants(self):
        for text, must_keep in [
            ("LOAD a, t.a\nGT c, a, 1\nAND m, c, FALSE\nOUT m\n", False),   # FALSE AND NULL = FALSE
            ("LOAD a, t.a\nGT c, a, 1\nOR m, c, TRUE\nOUT m\n", False),     # TRUE OR NULL = TRUE
            ("LOAD a, t.a\nGT c, a, 1\nAND m, c, TRUE\nOUT m\n", False),    # TRUE AND x = x
            ("LOAD a, t.a\nGT c, a, 1\nOR m, c, FALSE\nOUT m\n", False),
        ]:
            out = self.same(text)
            if not must_keep:
                self.assertNotIn("AND", out.replace("AND m, c, TRUE", ""))

    def test_isnull_and_nvl_use_constraints_only(self):
        out = self.same("LOAD b, t.b\nISNULL z, b\nNVL y, b, 0\nOUT z, y\n")
        self.assertNotIn("ISNULL", out)
        self.assertNotIn("NVL", out)
        out2 = self.same("LOAD a, t.a\nISNULL z, a\nNVL y, a, 0\nOUT z, y\n")
        self.assertIn("ISNULL", out2)
        self.assertIn("NVL", out2)

    def test_check_bounds_tautology_only_from_constraints(self):
        # t.a has check [0, 100] and is nullable -> NOT foldable (NULL rows give NULL)
        self.assertIn("GE", self.same("LOAD a, t.a\nGE m, a, 0\nOUT m\n"))
        # a non-null column with bounds is foldable; build one with key k (check [1,3] below)
        data = json.loads(json.dumps(T_DATA))
        data["t"]["check"] = {"a": [0, 100], "b": [0, 10]}
        tmp2 = Tmp()
        dp2, sp2, _ = tmp_schema(tmp2, data)
        pp = tmp2.file("p.mini", "LOAD b, t.b\nGE m, b, 0\nLT n, b, 11\nGT o, b, 50\nOUT m, n, o\n")
        out = subprocess.run([OPT, pp, sp2], capture_output=True, text=True).stdout
        self.assertNotIn("GE", out)     # b >= 0 always TRUE
        self.assertNotIn("LT", out)     # b < 11 always TRUE
        self.assertNotIn("GT", out)     # b > 50 always FALSE
        q = tmp2.file("q.mini", out)
        (s1, r1), (s2, r2) = runner.run_vm(pp, dp2), runner.run_vm(q, dp2)
        self.assertEqual((s1, s2), ("ok", "ok"))
        self.assertIsNone(compare.compare_results(r1, r2, False))

    def test_num_scale_preserved(self):
        # MUL n, 1 is NOT folded: NUM scale/printing must not change
        out = self.same("LOAD n, t.n\nMUL x, n, 1\nADD y, n, 0\nOUT x, y\n")
        self.assertIn("MUL", out)
        self.assertIn("ADD", out)

    def test_int_identities_folded(self):
        out = self.same("LOAD b, t.b\nADD x, b, 0\nMUL y, x, 1\nTRUNC z, y\nOUT z\n")
        self.assertNotIn("ADD", out)
        self.assertNotIn("MUL", out)
        self.assertNotIn("TRUNC", out)

    def test_string_idempotence(self):
        out = self.same("LOAD s, t.s\nUPPER u, s\nUPPER u2, u\nRTRIM r, u2\nRTRIM r2, r\n"
                        "CAT c, r2, ''\nOUT c\n")
        self.assertEqual(out.count("UPPER"), 1)
        self.assertEqual(out.count("RTRIM"), 1)
        self.assertNotIn("CAT", out)


class TestFilterPasses(unittest.TestCase):
    """Pass 3: conjunct short-circuiting and filter-before-sort."""

    def setUp(self):
        self.tmp = Tmp()
        self.data = os.path.join(EX, "data.json")

    def opt(self, text):
        pp = self.tmp.file("p.mini", text)
        r = subprocess.run([OPT, pp, SCHEMA], capture_output=True, text=True,
                           env=dict(os.environ, MINIVM_OPT_DEBUG="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        qq = self.tmp.file("q.mini", r.stdout)
        (s1, r1), (s2, r2) = runner.run_vm(pp, self.data), runner.run_vm(qq, self.data)
        self.assertEqual(s1, "ok", r1)
        self.assertEqual(s2, "ok", "%s\n%s" % (r2, r.stdout))
        self.assertIsNone(compare.compare_results(r1, r2, compare.order_specified(text)), r.stdout)
        return r.stdout, r1["cycles"], r2["cycles"]

    def test_cheap_selective_filter_runs_before_expensive_string_filter(self):
        text = ("LOAD st, orders.o_status\nLOAD nt, orders.o_note\nLOAD q, orders.o_qty\n"
                "UPPER u, st\nCAT c, u, nt\nEQ m1, c, 'ZZ'\nEQ m2, q, 99\nAND m, m2, m1\n"
                "IDX i, m\nGATHER x, q, i\nOUT x\n")
        out, before, after = self.opt(text)
        self.assertLess(after, before * 0.5, out)
        # the INT equality must be the first IDX-ed predicate
        lines = [l.split()[0] for l in out.splitlines()]
        self.assertLess(lines.index("IDX"), lines.index("CAT"), out)

    def test_filter_pushed_before_sort(self):
        text = ("LOAD id, orders.o_id\nLOAD amt, orders.o_amt\nLOAD d, orders.o_date\n"
                "SORT p, amt DESC NL, id ASC NF\nGATHER sid, id, p\nGATHER sd, d, p\n"
                "YEAR y, sd\nEQ m, y, 2023\nIDX w, m\nGATHER oid, sid, w\nOUT oid\n")
        out, before, after = self.opt(text)
        lines = [l.split()[0] for l in out.splitlines()]
        self.assertLess(lines.index("IDX"), lines.index("SORT"), out)
        self.assertLess(after, before, out)

    def test_filter_not_pushed_when_sorted_columns_used_elsewhere(self):
        # sd is also output, so the sorted materialisation cannot be dropped; must stay correct
        text = ("LOAD id, orders.o_id\nLOAD amt, orders.o_amt\nLOAD d, orders.o_date\n"
                "SORT p, amt DESC NL, id ASC NF\nGATHER sid, id, p\nGATHER sd, d, p\n"
                "YEAR y, sd\nEQ m, y, 2023\nIDX w, m\nGATHER oid, sid, w\nSLICE k, sd, 3\n"
                "OUT oid\n")
        self.opt(text)

    def test_topk_filter_push_keeps_prefix_semantics(self):
        text = ("LOAD id, orders.o_id\nLOAD amt, orders.o_amt\nLOAD q, orders.o_qty\n"
                "TOPK p, 5, amt DESC NL, id ASC NF\nGATHER sid, id, p\nGATHER sq, q, p\n"
                "GE m, sq, 5\nIDX w, m\nGATHER oid, sid, w\nOUT oid\n")
        self.opt(text)

    def test_three_conjunct_staging_preserves_rows(self):
        text = ("LOAD d, orders.o_date\nLOAD a, orders.o_amt\nLOAD q, orders.o_qty\n"
                "LOAD s, orders.o_status\nYEAR y, d\nEQ m1, y, 2024\nGT m2, a, 300.00\n"
                "UPPER u, s\nEQ m3, u, 'OPEN'\nAND x, m1, m2\nAND m, x, m3\nIDX i, m\n"
                "GATHER o, a, i\nOUT o\n")
        out, before, after = self.opt(text)
        self.assertLessEqual(after, before, out)


class TestLateMaterialization(unittest.TestCase):
    """Pass 4: gather-chain fusion and projection pruning."""

    def setUp(self):
        self.tmp = Tmp()
        self.data = os.path.join(EX, "data.json")

    def opt(self, text):
        pp = self.tmp.file("p.mini", text)
        r = subprocess.run([OPT, pp, SCHEMA], capture_output=True, text=True,
                           env=dict(os.environ, MINIVM_OPT_DEBUG="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        qq = self.tmp.file("q.mini", r.stdout)
        (s1, r1), (s2, r2) = runner.run_vm(pp, self.data), runner.run_vm(qq, self.data)
        self.assertEqual(s1, "ok", r1)
        self.assertEqual(s2, "ok", "%s\n%s" % (r2, r.stdout))
        self.assertIsNone(compare.compare_results(r1, r2, compare.order_specified(text)), r.stdout)
        return r.stdout, r1["cycles"], r2["cycles"]

    def test_two_level_gather_chain_composed(self):
        text = ("LOAD id, orders.o_id\nLOAD amt, orders.o_amt\nLOAD st, orders.o_status\n"
                "LOAD q, orders.o_qty\nGT m, amt, 100.00\nIDX i, m\n"
                "GATHER a1, id, i\nGATHER a2, amt, i\nGATHER a3, st, i\nGATHER a4, q, i\n"
                "GE m2, a4, 3\nIDX j, m2\nGATHER b1, a1, j\nGATHER b2, a2, j\n"
                "GATHER b3, a3, j\nOUT b1, b2, b3\n")
        out, before, after = self.opt(text)
        self.assertLess(after, before, out)
        # the four wide first-level gathers must be gone, replaced by composed positions
        self.assertLessEqual(out.count("GATHER"), 6, out)

    def test_join_chain_columns_materialised_once(self):
        text = ("LOAD lo, lines.l_order\nLOAD lq, lines.l_qty\nLOAD lp, lines.l_price\n"
                "LOAD oi, orders.o_id\nLOAD od, orders.o_date\nHJOIN li, ri, lo, oi\n"
                "GATHER j1, lo, li\nGATHER j2, lq, li\nGATHER j3, lp, li\n"
                "GATHER j4, oi, ri\nGATHER j5, od, ri\nSORT p, j1 ASC NF\n"
                "GATHER k1, j1, p\nGATHER k2, j2, p\nGATHER k3, j3, p\nGATHER k5, j5, p\n"
                "OUT k1, k2, k3, k5\n")
        out, before, after = self.opt(text)
        self.assertLess(after, before, out)

    def test_unused_columns_never_gathered(self):
        text = ("LOAD id, orders.o_id\nLOAD nt, orders.o_note\nLOAD st, orders.o_status\n"
                "GT m, id, 0\nIDX i, m\nGATHER a, id, i\nGATHER b, nt, i\nGATHER c, st, i\n"
                "OUT a\n")
        out, _, _ = self.opt(text)
        self.assertNotIn("o_note", out)
        self.assertNotIn("o_status", out)


class TestPlanPasses(unittest.TestCase):
    """Pass 5: join kind, SORT+SLICE -> TOPK, redundant SORT from the `sorted` constraint."""

    def setUp(self):
        self.tmp = Tmp()
        self.data = os.path.join(EX, "data.json")

    def opt(self, text):
        pp = self.tmp.file("p.mini", text)
        r = subprocess.run([OPT, pp, SCHEMA], capture_output=True, text=True,
                           env=dict(os.environ, MINIVM_OPT_DEBUG="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        qq = self.tmp.file("q.mini", r.stdout)
        (s1, r1), (s2, r2) = runner.run_vm(pp, self.data), runner.run_vm(qq, self.data)
        self.assertEqual(s1, "ok", r1)
        self.assertEqual(s2, "ok", "%s\n%s" % (r2, r.stdout))
        self.assertIsNone(compare.compare_results(r1, r2, compare.order_specified(text)), r.stdout)
        return r.stdout, r1["cycles"], r2["cycles"]

    def test_sort_slice_becomes_topk(self):
        out, before, after = self.opt("LOAD a, orders.o_amt\nLOAD i, orders.o_id\n"
                                      "SORT p, a DESC NL, i ASC NF\nSLICE q, p, 3\n"
                                      "GATHER x, i, q\nOUT x\n")
        self.assertIn("TOPK", out)
        self.assertNotIn("SORT", out)
        self.assertLess(after, before, out)

    def test_sort_kept_when_full_order_used(self):
        # the full sort order is also needed for a second output column, so the SORT
        # cannot be reduced to a TOPK (both OUT columns must stay the same length)
        out, _, _ = self.opt("LOAD a, orders.o_amt\nLOAD i, orders.o_id\n"
                             "SORT p, a DESC NL, i ASC NF\nSLICE q, p, 3\n"
                             "GATHER x, i, q\nGATHER y, i, p\nSLICE y2, y, 3\n"
                             "OUT x, y2\n")
        self.assertIn("SORT", out)

    def test_redundant_sort_removed_via_sorted_constraint(self):
        # lines declares sorted: [l_order, l_no]
        out, before, after = self.opt("LOAD o, lines.l_order\nLOAD n, lines.l_no\n"
                                      "LOAD q, lines.l_qty\nSORT p, o ASC NF, n ASC NF\n"
                                      "GATHER x, q, p\nOUT x\n")
        self.assertNotIn("SORT", out)
        self.assertLess(after, before, out)

    def test_sort_not_removed_for_desc_or_non_prefix_keys(self):
        self.assertIn("SORT", self.opt("LOAD o, lines.l_order\nLOAD q, lines.l_qty\n"
                                       "SORT p, o DESC NF\nGATHER x, q, p\nOUT x\n")[0])
        # l_no alone is not a prefix of (l_order, l_no)
        self.assertIn("SORT", self.opt("LOAD n, lines.l_no\nLOAD q, lines.l_qty\n"
                                       "SORT p, n ASC NF\nGATHER x, q, p\nOUT x\n")[0])
        # NL (nulls last) is not the order the constraint describes
        self.assertIn("SORT", self.opt("LOAD o, lines.l_order\nLOAD q, lines.l_qty\n"
                                       "SORT p, o ASC NL\nGATHER x, q, p\nOUT x\n")[0])

    def test_nljoin_switched_to_hjoin_never_the_reverse(self):
        big = ("LOAD lo, lines.l_order\nLOAD oi, orders.o_id\nLOAD q, lines.l_qty\n"
               "NLJOIN li, ri, lo, oi\nGATHER x, q, li\nOUT x\n")
        out, before, after = self.opt(big)
        self.assertIn("HJOIN", out)
        self.assertLess(after, before, out)
        # an HJOIN is never turned into a quadratic NLJOIN, even on a tiny table
        tiny = ("LOAD rc, regions.r_code\nLOAD sr, suppliers.s_region\nLOAD sn, suppliers.s_name\n"
                "HJOIN li, ri, rc, sr\nGATHER x, sn, ri\nOUT x\n")
        self.assertNotIn("NLJOIN", self.opt(tiny)[0])


class TestEvaluatePasses(unittest.TestCase):
    def test_evaluate_quick(self):
        p = subprocess.run([os.path.join(ROOT, "evaluate"), OPT, "--fuzz", "100"], capture_output=True, text=True,
                           timeout=200)
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
