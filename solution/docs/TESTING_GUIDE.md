# Testing guide

A reproducible, copy-pasteable walkthrough. Every command is run **from the bundle root**
(the folder containing `bin/`, `docs/`, `examples/`, `optimize`, `evaluate`, `solution/`).
Numbers below were measured on macOS arm64, 10 cores; yours will differ a little, and the
cycle counts are deterministic while the timings are not.

- [1. Prerequisites](#1-prerequisites)
- [2. Optimize one program by hand](#2-optimize-one-program-by-hand)
- [3. Run the evaluator against our optimizer](#3-run-the-evaluator-against-our-optimizer)
- [4. Check the evaluator itself: valid and buggy optimizers](#4-check-the-evaluator-itself-valid-and-buggy-optimizers)
- [5. Run the unit test suites](#5-run-the-unit-test-suites)
- [6. Reproduce the benchmarks and the latency stress test](#6-reproduce-the-benchmarks-and-the-latency-stress-test)
- [7. Run the pre-submission audit](#7-run-the-pre-submission-audit)
- [8. Everything at once](#8-everything-at-once)
- [9. Debugging reference](#9-debugging-reference)

---

## 1. Prerequisites

Python 3 standard library only: nothing to install, no virtualenv, no third-party packages.

```sh
python3 --version          # 3.9+ (developed on 3.15)
bin/minivm examples/programs/q0001.mini examples/data.json | head -c 80; echo
```

Expected: a line of JSON starting `{"ncols":4,"rows":[[25,1,1002,"Tent 2 / Garden"]...`.

```sh
echo "exit=$?"             # expect exit=0
```

`bin/` is git-ignored and is **not** part of the submission. If `bin/minivm` does not run,
ask for a build; the launcher picks `bin/minivm-<os>-<arch>` and prints a clear error if
there is no build for your platform.

---

## 2. Optimize one program by hand

`./optimize program.mini schema.json` prints an equivalent, cheaper program on stdout.

```sh
./optimize examples/programs/q0004.mini examples/schema.json > /tmp/q0004.opt.mini
echo "exit=$?"                                      # expect exit=0
grep -c . examples/programs/q0004.mini /tmp/q0004.opt.mini   # 123 -> 67 lines
```

Compare results and cycles with the reference VM:

```sh
bin/minivm examples/programs/q0004.mini examples/data.json
bin/minivm /tmp/q0004.opt.mini            examples/data.json
```

Expected: **identical `ncols` and `rows`**, with a lower `cycles`:

```text
{"ncols":2,"rows":[[null,0]],"cycles":18442}     <- original
{"ncols":2,"rows":[[null,0]],"cycles":8066}      <- optimized (-56.3%)
```

(q0004 filters on a Kitchen/central-region/2023 combination that `examples/data.json`
happens not to contain, so the result is a single empty-aggregate row. The point is that
both programs agree, at 56% of the cycles.)

A one-shot version for all eight examples, which also verifies equivalence
(ordered or multiset, per the rules in `ARCHITECTURE.md` section 3):

```sh
python3 solution/scripts/quick.py; echo "exit=$?"
```

Expected (cycle numbers are exact and reproducible; `exit=0`):

```text
q0001    OK     13766 ->   10721   -22.1%  lines  89 ->  47
q0002    OK      3617 ->    3529    -2.4%  lines  41 ->  42
q0003    OK      8562 ->    7842    -8.4%  lines  32 ->  27
q0004    OK     18442 ->    8066   -56.3%  lines 121 ->  67
q0005    OK      5518 ->    4375   -20.7%  lines  79 ->  52
q0006    OK      6338 ->    6100    -3.8%  lines  34 ->  27
q0007    OK      2596 ->    1987   -23.5%  lines  49 ->  31
q0008    OK      1524 ->    1249   -18.0%  lines  31 ->  21
TOTAL      60363 ->   43869  -27.3%
```

`OK` means the optimized result matched the original. Any `DIFF` would print the first
differing row and make the script exit 1.

### Try your own program

```sh
cat > /tmp/mine.mini <<'EOF'
LOAD st, orders.o_status
LOAD nt, orders.o_note
LOAD q,  orders.o_qty
UPPER u, st
CAT   c, u, nt
EQ    m1, c, 'ZZ'
EQ    m2, q, 99
AND   m, m2, m1
IDX   i, m
GATHER x, q, i
OUT   x
EOF
./optimize /tmp/mine.mini examples/schema.json
```

Expected: the cheap INT equality is staged **first** and the expensive `UPPER`/`CAT`/`EQ`
chain only runs on the survivors (945 cycles to 206). You can also optimize against a schema
you produce yourself, which is how `schema.json` is meant to be obtained:

```sh
bin/minivm --schema examples/data.json > /tmp/schema.json
./optimize /tmp/mine.mini /tmp/schema.json | head -5
```

---

## 3. Run the evaluator against our optimizer

`./evaluate OPTIMIZER` hunts for defects in any optimizer with the same interface. Exit 0
means it found none.

```sh
time ./evaluate ./optimize; echo "exit=$?"
```

Expected (about 30 s, well inside the 2-minute limit; `exit=0`):

```text
evaluate: 706 cases (704 effective), 3192 optimized-vs-original runs, 29.1s
evaluate: cycles original=2341458 optimized=1549049 (33.8% fewer); 0 runs where optimized cost more; 0 stats-source datasets rejected by VM
evaluate: no defects found
```

| Exit | Meaning |
|---|---|
| 0 | no defect found |
| 1 | at least one defect; details and a reproduction directory on stderr |
| 2 | usage or environment error (for example `bin/minivm` missing) |

Useful options: `--fuzz N` (random cases after the handcrafted corpus, default 600),
`--seed S` (default 20240607, so runs reproduce), `--jobs J`, `--max-defects K` (default 5),
`--no-corpus`, `--out DIR` (keep reproductions), `--budget SEC` (capped at 105).

A defect report names the dataset and saves everything needed to re-run it:

```sh
D=/path/from/the/report
bin/minivm $D/original.mini  $D/data1.json
bin/minivm $D/optimized.mini $D/data1.json
```

---

## 4. Check the evaluator itself: valid and buggy optimizers

An evaluator that never fires is worthless, and one that fires on correct optimizers is worse.
Both directions are checkable by hand.

**(a) A no-op optimizer must pass** (printing the program unchanged is always correct):

```sh
./evaluate "sh -c 'cat \"\$1\"' noop" --fuzz 40; echo "exit=$?"     # expect exit=0
```

**(b) A valid optimizer that shuffles output order must pass** when the input program does not
specify an order (and must still be checked strictly when it does):

```sh
./evaluate "python3 solution/tests/mutants/mutants.py reorder_valid" --fuzz 60; echo "exit=$?"
./evaluate "python3 solution/tests/mutants/mutants.py dce_rename"    --fuzz 60; echo "exit=$?"
# both expect exit=0
```

**(c) Buggy optimizers must all be caught:**

```sh
for m in drop_filter swap_nf_nl nulleq_flip trim_as_rtrim eq_to_is and_or_swap \
         nuke_wrap topk_off_by_one slice_off_by_one sort_drop_last_key \
         sort_unstable_desc_ties drop_first_filtered_row reverse_always hoist_arith \
         stats_trust_nulls stats_trust_max stats_trust_unique crash garbage empty slow; do
  ./evaluate "python3 solution/tests/mutants/mutants.py $m" --fuzz 20 --max-defects 1 \
    > /dev/null 2>/tmp/m.err
  printf "%-26s exit=%s  %s\n" "$m" "$?" "$(grep -m1 DEFECT /tmp/m.err | cut -c1-60)"
done
```

Expected: **every line shows `exit=1`** with a `DEFECT [...]` reason, in 1–16 s each:

```text
drop_filter                exit=1  DEFECT [result_mismatch] stats_min_filter_lt
swap_nf_nl                 exit=1  DEFECT [result_mismatch] stats_sorted_assumption
...
hoist_arith                exit=1  DEFECT [optimized_program_error] div_guarded_by_filter
stats_trust_nulls          exit=1  DEFECT [result_mismatch] stats_nulls_isnull
crash                      exit=1  DEFECT [optimizer_crash] stats_max_filter
garbage                    exit=1  DEFECT [optimized_program_error] stats_max_filter
empty                      exit=1  DEFECT [optimizer_empty] stats_max_filter
slow                       exit=1  DEFECT [optimizer_timeout] stats_min_filter_lt
```

What each mock does, and why it is a defect:

| Mode | Injected bug |
|---|---|
| `drop_filter` | `IDX` replaced by `IOTA` (filter removed) |
| `swap_nf_nl` | NULL placement flipped in sort keys |
| `nulleq_flip` | `NULLEQ` added to / removed from joins |
| `trim_as_rtrim` | `TRIM` treated as `RTRIM` (leading spaces kept) |
| `eq_to_is` | `EQ` replaced by `IS`, so NULL = NULL becomes TRUE |
| `and_or_swap` | `AND` replaced by `OR` |
| `nuke_wrap` | `WRAP` dropped (no 32-bit wrap) |
| `topk_off_by_one` / `slice_off_by_one` | `TOPK n-1` / `SLICE n+1` |
| `sort_drop_last_key` | tie-breaker key removed |
| `sort_unstable_desc_ties` | direction of the last sort key flipped |
| `drop_first_filtered_row` | off-by-one filter |
| `reverse_always` | output reversed even when the program sorts |
| `hoist_arith` | arithmetic hoisted above its guarding filter, so it errors on rows the original never evaluated |
| `stats_trust_nulls` / `stats_trust_max` / `stats_trust_unique` | sample `stats` treated as hard constraints |
| `crash` / `garbage` / `empty` / `slow` | exit 3 / non-program output / no output / 5 s sleep |

---

## 5. Run the unit test suites

```sh
python3 -m unittest -v solution.tests.test_optimizer     # 46 tests, about 17 s
python3 -m unittest -v solution.tests.test_evaluator     # 10 tests, about 52 s
```

Expected: `OK` from the first, and `OK (skipped=1)` from the second (one opt-in slow test).
To include it:

```sh
FULL_EVAL=1 python3 -m unittest -v solution.tests.test_evaluator    # about 73 s
```

Both together:

```sh
python3 -m unittest solution.tests.test_optimizer solution.tests.test_evaluator
# expect: Ran 56 tests ... OK (skipped=1), about 69 s
```

### What the optimizer suite covers

| Class | Checks |
|---|---|
| `TestParser` | all examples parse; emit is idempotent; literal spelling preserved (`'it''s'`, `1.00`, `.5`, `#2024-01-31#`); case/comments/whitespace; `NULLEQ`, `HJOIN l, l`; **15 invalid programs rejected**, each also rejected by `bin/minivm` |
| `TestRoundTripSemantics` | overwritten registers and shared join registers survive SSA renaming; all 8 examples re-emitted (never a silent fallback) with identical results and no cycle regression |
| `TestAnalysis` | nullability from `not_null`/`key` only, never `stats` (also enforced by grepping the source); type rules; `GSUM` over `GALL` vs `GROUP`; error-safety (literal vs register divisor, INT bit bounds from `check`, STR in arithmetic, provable vs arbitrary `GATHER` indices, `DATEADD`); output-order detection |
| `TestCost` | within 6% where no selectivity is involved; the `docs/cycles.md` worked example (39 cycles); all 8 examples within 15%; only `cost.py` reads `stats` |
| `TestSafetyWrapper` | verbatim fallback on an unknown opcode, on the deadline, and on a malformed or missing schema; median latency under 100 ms |
| `TestPasses` | DCE, dead erroring instruction removal, copy propagation, CSE (symmetric ops only), `x = x` folded **only** under `not_null`, `FALSE AND x`, `ISNULL`/`NVL` on non-NULL columns, `check` tautologies, **NUM scale never altered**, INT identities, string idempotence |
| `TestFilterPasses` | cheap selective filter staged before an expensive string filter; filter moved before `SORT`; **not** moved when sorted columns are needed elsewhere; `TOPK` prefix semantics preserved |
| `TestLateMaterialization` | gather chains composed; join-chain columns materialized once; unused columns never gathered |
| `TestPlanPasses` | `SORT`+`SLICE` to `TOPK`; `SORT` kept when the full order is used; redundant `SORT` removed via the `sorted` constraint, but **not** for `DESC`, non-prefix keys or `NL`; `NLJOIN` to `HJOIN` but never the reverse |
| `TestEvaluatePasses` | `./evaluate ./optimize --fuzz 100` exits 0 |

Every pass-level test asserts identical results **and** no cycle regression on top of its
specific structural claim.

### What the evaluator suite covers

| Test | Checks |
|---|---|
| `TestNoFalsePositives` | 4 valid optimizers exit 0 (starter `./optimize`, `cat "$1"`, output reordering when order is unspecified, DCE + full register renaming) |
| `TestCatchesBugs` | all 21 buggy mocks exit non-zero with a `DEFECT` line |
| `TestCorpus` | every handcrafted case succeeds on at least one dataset, and the corpus covers **all 57 opcodes** |
| `TestComparator` | `1.0` = `1.00`; 1e-6 relative tolerance; exact ints; type mismatches; trailing spaces; `007` vs `7`; ordered vs bag; bag with tolerance |
| `TestOrderAnalysis` | sort reaching / not reaching `OUT`, through a group, register overwrite, `SLICE` without a sort; quote-aware parsing of `;` and `,` inside literals |
| `TestFullDefaultRun` (opt-in) | `./evaluate ./optimize` with defaults exits 0 under 120 s |

---

## 6. Reproduce the benchmarks and the latency stress test

**Cycle benchmarks** (rewrites `solution/docs/BENCHMARKS.md`):

```sh
python3 solution/scripts/benchmark.py --fuzz 300; echo "exit=$?"
```

Three suites: the 8 examples, 10 synthetic query shapes, and 300 generated programs that are
optimized against **one** dataset's stats and then measured on a **different** dataset, so
stats-based choices are judged on unseen data. Expected summary (`exit=0`):

```text
| Suite     | Programs | Cycles before | Cycles after | Reduction |
| examples  |        8 |         60363 |        43869 |     27.3% |
| synthetic |       10 |         12732 |         7464 |     41.4% |
| fuzz      |      298 |        372189 |       256936 |     31.0% |
| all       |      316 |        445284 |       308269 |     30.8% |

| Programs | Median | p95   | Max    | Limit   |
|      318 |  53 ms | 61 ms | 212 ms | 1000 ms |
...
## Problems
None: every optimized program matched its original.
```

The script exits 1 if any optimized program errors or mismatches.

**Latency stress test** (worst-case program shapes, including the VM's 20,000-instruction
limit, over a 40-table x 40-column synthetic schema):

```sh
python3 solution/scripts/stress.py; echo "exit=$?"
```

Expected (`exit=0`, every case under the 1 s limit):

```text
case                     instrs  median ms     max ms  result
and_tree_1k                1004        121        123  rewritten
and_tree_4k                4004        233        236  rewritten
deep_join_chain_39          193         84         95  rewritten
gather_chain_1k            1001         82         83  rewritten
gather_chain_20k          19991        303        307  rewritten
gather_chain_5k            5001        133        136  rewritten
many_sorts_300             1204        145        147  rewritten
string_pipeline_2k         2065        120        123  rewritten
wide_group_40                83         70         72  rewritten

runs=27  median=123 ms  p95=303 ms  p99=307 ms  max=307 ms  (limit 1000 ms)
deadline path (MINIVM_OPT_BUDGET=0.05 on 19991 instructions): 122 ms, original printed verbatim
all cases under the 1 s limit
```

`rewritten` means the optimizer produced a changed program rather than falling back. The last
line forces the internal deadline to prove the safety path works at scale.

**Cost-model accuracy and fallback rate:**

```sh
python3 solution/scripts/check_infra.py --fuzz 200
```

Expected: `re-emitted: N   verbatim fallback on valid programs: 0`, latency percentiles, and
`cost estimate / actual` ratios (the 8 examples land between 0.90 and 1.02).

---

## 7. Run the pre-submission audit

```sh
python3 solution/scripts/audit_submission.py; echo "exit=$?"
```

29 checks, grouped: no binary file in the working tree **or anywhere in git history** (by
extension and by content sniffing every blob), `./optimize` and `./evaluate` executable and
running cleanly from the repo root, starter `docs/` and `examples/` untouched since the
baseline commit, every new file confined to `solution/` (plus the four allowed root files),
all required documents and work logs present and non-trivial, the `ARCHITECTURE.md` File
Inventory covering every new file, and the git remote, branch and cleanliness. It finishes by
printing `git status`, `git log --oneline` and the full list of files we added.

Expected ending (`exit=0`):

```text
29 checks, 29 passed, 0 failed
...
AUDIT PASSED: safe to push (`git push -u origin main`)
```

Use `--quick` to skip the two execution checks.

---

## 8. Everything at once

```sh
set -e
python3 solution/scripts/quick.py
./evaluate ./optimize
python3 -m unittest solution.tests.test_optimizer solution.tests.test_evaluator
python3 solution/scripts/benchmark.py --fuzz 300 > /dev/null
python3 solution/scripts/stress.py
python3 solution/scripts/audit_submission.py
echo "ALL CHECKS PASSED"
```

Total runtime is about 4 minutes, dominated by the evaluator and the benchmark suite.

---

## 9. Debugging reference

```sh
MINIVM_OPT_DEBUG=1 ./optimize prog.mini schema.json     # report a fallback and its cause
./optimize --report prog.mini schema.json               # per-instruction analysis + estimated cycles
MINIVM_OPT_BUDGET=0 ./optimize prog.mini schema.json    # force the deadline path (prints the original)
```

`--report` columns: source line, opcode, then each destination with its possible types, `!`
(never NULL) or `?` (may be NULL), `ord` (a `SORT`/`TOPK` result reaches it), `pos` (a position
column with proven provenance), and `safe` or `MAY-ERROR: <reason>`. It ends with whether
output order is required and the estimated total cycles.

To watch each pass in isolation (note both `solution/optimizer` and `solution/evaluator`
contain a `cli.py`, so load the optimizer's by path):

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

### Measured summary

| Run | Result |
|---|---|
| `./evaluate ./optimize` | 706 cases, **0 defects**, 33.8% fewer cycles, 0 runs where the optimized program cost more, about 30 s |
| `benchmark.py --fuzz 300` | 316 programs, **30.8% fewer cycles**, 0 made slower, 0 mismatches |
| `stress.py` | up to 19,991 instructions: p99 **307 ms** against the 1 s limit; deadline fallback 122 ms |
| `quick.py` | examples 60363 -> 43869 (-27.3%); best q0004 -56.3%, worst q0002 -2.4% |
| `test_optimizer.py` | 46 tests, about 17 s |
| `test_evaluator.py` | 10 tests, about 52 s (73 s with `FULL_EVAL=1`) |
| `audit_submission.py` | 29 checks |
