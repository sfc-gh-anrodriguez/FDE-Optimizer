# Testing Guide

All commands run from the bundle root (the folder with `bin/`, `docs/`, `examples/`). Everything is Python 3 standard library: there is nothing to install. `bin/minivm` must be present; it is git-ignored.

## 1. Running the evaluator

```sh
./evaluate OPTIMIZER            # OPTIMIZER is run as: OPTIMIZER program.mini schema.json
./evaluate ./optimize           # e.g. the starter identity optimizer -> exit 0
```

`OPTIMIZER` is split shell-style, so a command with arguments works: `./evaluate "python3 my_opt.py --fast"`.

| Exit | Meaning |
|---|---|
| 0 | no defect found |
| 1 | at least one defect (details on stderr) |
| 2 | usage or environment error (e.g. `bin/minivm` missing) |

Options (defaults in brackets):

| Option | Purpose |
|---|---|
| `--fuzz N` [600] | number of random fuzz cases after the handcrafted corpus |
| `--seed S` [20240607] | fuzz seed; the same seed reproduces the same cases |
| `--jobs J` [min(8, cpus-1)] | worker processes |
| `--max-defects K` [5] | stop scheduling once K defects are found |
| `--budget SEC` [105] | no new cases after SEC seconds (capped at 105; hard stop at 117) |
| `--no-corpus` | fuzz only |
| `--out DIR` | where to save defect reproductions (default: a temp dir, deleted on a clean run) |

Output (stderr): one `DEFECT [kind] case` block per defect, with the first differing row or the VM/optimizer error and the reproduction path. A summary follows: cases run, effective cases (the original succeeded on at least one dataset), compared runs, elapsed time, and total cycles original vs optimized.

Defect kinds: `result_mismatch`, `optimized_program_error`, `optimizer_crash`, `optimizer_timeout` (over 1.5 s on two tries), `optimizer_empty`.

### Reproducing a defect

Each reproduction directory has `original.mini`, `optimized.mini`, `schema.json` (what the optimizer saw) and `data0.json` ... `dataN.json`. The message names the dataset (`hand1`, `gen-nulls`, `plain`, ...). Dataset labels are listed in order, so `hand0` is `data0.json`.

```sh
D=/path/from/report
bin/minivm $D/original.mini  $D/data1.json
bin/minivm $D/optimized.mini $D/data1.json
```

## 2. Self-verification suite

```sh
python3 -m unittest -v solution.tests.test_evaluator                # about 50 s
FULL_EVAL=1 python3 -m unittest -v solution.tests.test_evaluator    # + one full default run (about 25 s more)
```

What it proves:

| Test | Checks |
|---|---|
| `TestNoFalsePositives.test_valid_optimizers_pass` | 4 valid optimizers exit 0: the starter `./optimize`, literally `cat "$1"`, `reorder_valid` (reverses the output rows when no `SORT`/`TOPK` reaches `OUT`), and `dce_rename` (dead-code elimination plus renaming every register) |
| `TestCatchesBugs.test_buggy_optimizers_caught` | all 21 buggy mock optimizers exit non-zero with a `DEFECT` line (list below) |
| `TestCorpus` | every handcrafted case succeeds on at least one dataset, and the corpus covers all 57 opcodes |
| `TestComparator` | `1.0` = `1.00`, 1e-6 relative tolerance, exact ints, type mismatches, trailing spaces, `007` vs `7`, ordered vs bag, bag with tolerance |
| `TestOrderAnalysis` | sort reaching or not reaching `OUT`, through a group, register overwrite, `SLICE` without a sort; quote-aware parsing of `';'` and `','` inside literals |
| `TestFullDefaultRun` (opt-in) | `./evaluate ./optimize` with default settings exits 0 in under 120 s |

The evaluator runs inside the tests run concurrently (4 valid ones at a time with `--jobs 3`, and 5 buggy ones at a time with `--jobs 2 --fuzz 20 --max-defects 1`), which keeps the suite near 50 s.

Buggy mock optimizers (`solution/tests/mutants/mutants.py MODE program schema`):

| Mode | Bug | Caught by (typical) |
|---|---|---|
| `drop_filter` | `IDX` becomes `IOTA` | stats_min_filter_lt |
| `swap_nf_nl` | NULL placement flipped in sort keys | stats_sorted_assumption |
| `nulleq_flip` | adds/removes `NULLEQ` on joins | stats_distinct_join |
| `trim_as_rtrim` | `TRIM` becomes `RTRIM` | str_ops |
| `eq_to_is` | `EQ` becomes `IS` (NULL = NULL) | eq_self_null |
| `and_or_swap` | `AND` becomes `OR` | not_and_3vl |
| `nuke_wrap` | `WRAP` dropped | wrap_mul |
| `topk_off_by_one` | `TOPK n` becomes `n-1` | topk_ties |
| `slice_off_by_one` | `SLICE n` becomes `n+1` | sort_then_slice |
| `sort_drop_last_key` | loses the tie-breaker key | sort_nf_nl |
| `sort_unstable_desc_ties` | flips direction of the last key | stats_sorted_assumption |
| `drop_first_filtered_row` | off-by-one filter | stats_max_filter |
| `reverse_always` | reverses output even when sorted | stats_sorted_assumption |
| `hoist_arith` | evaluates arithmetic/compares before the guarding filter (introduces errors) | div_guarded_by_filter |
| `stats_trust_nulls` | `ISNULL` is FALSE when stats say `nulls=0` | stats_nulls_isnull |
| `stats_trust_max` | `GT x, c` is FALSE when stats `max <= c` | stats_max_filter |
| `stats_trust_unique` | `GROUP` is identity when stats say distinct = rows | stats_distinct_group |
| `crash`, `garbage`, `empty`, `slow` | exit 3 / non-program output / no output / 5 s sleep | first case |

Valid modes: `identity`, `reorder_valid`, `dce_rename`.

## 3. Quick manual checks

```sh
./evaluate ./optimize; echo "exit=$?"                                           # expect 0, about 25 s
./evaluate "python3 solution/tests/mutants/mutants.py drop_filter" --fuzz 20    # expect DEFECT, exit 1, about 1 s
bin/minivm examples/programs/q0001.mini examples/data.json                       # reference run
```

## 4. Measured timings (macOS arm64, 10 cores)

| Run | Time |
|---|---|
| `./evaluate ./optimize` (defaults: 103 corpus + 600 fuzz = 703 cases, about 3,200 compared runs) | 24.0 s, exit 0 |
| unit suite (`python3 -m unittest -v solution.tests.test_evaluator`) | 51.6 s, 9 tests OK, 1 skipped |
| a buggy optimizer, stopped at the first defect | 1 to 16 s |

## 5. Optimizer (Phase 2: infrastructure)

```sh
./optimize examples/programs/q0001.mini examples/schema.json             # optimized (re-emitted) program
./optimize --report examples/programs/q0008.mini examples/schema.json    # per-instruction analysis + estimated cycles
MINIVM_OPT_DEBUG=1 ./optimize prog.mini schema.json                      # explains any fallback on stderr
python3 -m unittest -v solution.tests.test_optimizer                     # about 11 s, 21 tests
python3 solution/scripts/check_infra.py --fuzz 600                       # round-trip, latency, estimate accuracy
./evaluate ./optimize                                                    # must exit 0
```

`--report` columns: source line, opcode, then each destination with its possible types, `!` (never NULL) or `?` (may be NULL), `ord` (a SORT/TOPK result reaches it), `pos` (a position column with proven provenance), and `safe` or `MAY-ERROR: <reason>`. The report ends with whether output order is required and the estimated total cycles.

What `test_optimizer.py` covers:

| Class | Checks |
|---|---|
| `TestParser` | all examples parse; emit is idempotent; literal spelling kept (`'it''s'`, `1.00`, `.5`, `#2024-01-31#`); case, comments and whitespace; `NULLEQ` and `HJOIN l, l`; 15 invalid programs rejected (each one also rejected by `bin/minivm`) |
| `TestRoundTripSemantics` | overwritten registers and the shared-join-register case give identical VM results after renaming; all 8 examples are re-emitted (no fallback) with identical results |
| `TestAnalysis` | nullability comes from `not_null`/`key` only, never from `stats` (also checked by grepping the source); type rules; `GSUM` over `GALL` vs `GROUP`; error-safety (literal vs register divisor, INT bit bounds from `check`, STR in arithmetic, IDX-proven vs arbitrary GATHER indices, DATEADD); output-order detection |
| `TestCost` | exact (within 6%) where no selectivity is involved; the `docs/cycles.md` example (39 cycles); all 8 examples within 15%; only `cost.py` reads stats |
| `TestSafetyWrapper` | verbatim fallback on an unknown opcode, on the deadline (`MINIVM_OPT_BUDGET=0`), and on a malformed or missing schema; latency median under 100 ms per program |
| `TestEvaluatePasses` | `./evaluate ./optimize --fuzz 100` exits 0 |

Run everything: `python3 -m unittest solution.tests.test_optimizer solution.tests.test_evaluator` (31 tests, about 62 s).

Measured (macOS arm64):

| Run | Result |
|---|---|
| `./evaluate ./optimize` (default, round-trip optimizer) | 703 cases, 0 defects, 29.8 s |
| `check_infra.py --fuzz 600` | 599/599 valid programs re-emitted (0 fallbacks); latency median 51.6 ms, p95 56.3 ms, max 126.5 ms (one outlier); estimate/actual median 1.036, p10 0.81, p90 1.58; examples 0.90 to 1.02 |
| interpreter startup plus imports | about 26 ms + about 10 ms; optimize work about 2 ms for q0004 |

## 6. Optimization passes (Phase 3)

```sh
python3 solution/scripts/quick.py                        # per-example before/after cycles, with equivalence check
python3 solution/scripts/benchmark.py --fuzz 300          # full benchmark; rewrites solution/docs/BENCHMARKS.md
python3 -m unittest -v solution.tests.test_optimizer      # 46 tests, about 17 s
./evaluate ./optimize                                    # must exit 0
```

`quick.py` prints, per example: result verdict, cycles before and after, the percentage
change and the instruction count, then a total. `benchmark.py` runs three suites (the 8
examples, 10 synthetic query shapes, and N fuzz programs optimized against one dataset's
stats but measured on a *different* dataset) and writes the markdown report. Both scripts
fail loudly if any optimized program's result differs from its original.

Pass-level tests (in `test_optimizer.py`), all of which assert identical results and no
cycle regression on top of the specific rewrite:

| Class | Checks |
|---|---|
| `TestPasses` | unused LOADs/gathers removed; a dead erroring instruction removed; identity-gather copy propagation; CSE dedupes LOADs and symmetric ops but not `SUB`; `x = x` folded **only** when `not_null` proves it; `FALSE AND x`, `TRUE OR x`; `ISNULL`/`NVL` folded only on non-NULL columns; `check`-bound tautologies; NUM scale never altered; INT identities folded; string idempotence |
| `TestFilterPasses` | cheap selective INT filter staged before an expensive string filter; filter moved before `SORT`; filter *not* moved when sorted columns are needed elsewhere; `TOPK` prefix semantics preserved; three-conjunct staging |
| `TestLateMaterialization` | two-level gather chains composed; join-chain columns materialized once; unused columns never gathered |
| `TestPlanPasses` | `SORT`+`SLICE` to `TOPK`; `SORT` kept when the full order is used; redundant `SORT` removed via the `sorted` constraint; **not** removed for `DESC`, non-prefix keys, or `NL`; `NLJOIN` to `HJOIN` but never the reverse |

### Debugging a pass

```sh
MINIVM_OPT_DEBUG=1 ./optimize prog.mini schema.json     # reports a fallback and why
./optimize --report prog.mini schema.json               # analysis facts + estimated cycles
MINIVM_OPT_BUDGET=0 ./optimize prog.mini schema.json    # force the deadline path (prints the original)
```

To see each pass in isolation, import them directly (note both `solution/optimizer` and
`solution/evaluator` contain a `cli.py`, so load the optimizer's by path):

```python
import importlib.util, sys
sys.path.insert(0, "solution/optimizer")
import schema as sm, ir
spec = importlib.util.spec_from_file_location("ocli", "solution/optimizer/cli.py")
cli = importlib.util.module_from_spec(spec); spec.loader.exec_module(cli)
sch = sm.load("examples/schema.json")
prog = cli.compile_program(open("examples/programs/q0004.mini").read(), sch)
from passes import dce, fold, filters, latemat, plans
for name, fn in [("dce", dce.run), ("fold", fold.run), ("filters", filters.run),
                 ("latemat", latemat.run), ("plans", plans.run)]:
    prog = fn(prog, sch, lambda: None)
    print("----", name, prog.est_cost); print(ir.emit(prog))
```

### Measured after Phase 3

| Run | Result |
|---|---|
| `./evaluate ./optimize` | 706 cases, **0 defects**, 33.8% fewer cycles, 0 runs where the optimized program cost more, about 35 s |
| `benchmark.py --fuzz 300` | 316 programs, **30.8% fewer cycles**, 0 made slower, 0 mismatches; latency median 53 ms, p95 61 ms, max 212 ms |
| `quick.py` (examples) | 60363 -> 43869 cycles (-27.3%); best q0004 -56.3%, worst q0002 -2.4% |
| `test_optimizer.py` | 46 tests, about 17 s |
