# START HERE

Reviewer landing page for this MiniVM take-home. (The starter bundle's own `docs/README.md`
documents the VM itself and is deliberately left untouched.)

## Executive summary

Two deliverables, both implemented in **pure Python 3 standard library** (nothing to install):

- **`./optimize program.mini schema.json`** rewrites a MiniVM program so it returns the same
  results in fewer cycles. Five rewrite pass families run in a fixed-point loop over an SSA IR,
  guided by an analytical implementation of `docs/cycles.md`. **30.8% fewer cycles across 316
  benchmark programs**, zero made slower, p99 latency 307 ms against the 1 s limit.
- **`./evaluate OPTIMIZER`** hunts for defects in *any* optimizer with that interface, using a
  handcrafted adversarial corpus plus schema-aware fuzzing. It finds **0 defects in our
  optimizer across 706 cases in 30 s**, and it catches **all 21** deliberately broken mock
  optimizers while never flagging a correct one.

The evaluator was built **first**, before any optimizer existed, so every later change was
judged by an independent checker rather than by its own author. That paid off: it caught a real
defect in the optimizer's pass framework (see [AI_USAGE.md](solution/docs/AI_USAGE.md)).

### Results

From [`solution/docs/BENCHMARKS.md`](solution/docs/BENCHMARKS.md), regenerate with
`python3 solution/scripts/benchmark.py --fuzz 300`:

| Suite | Programs | Cycles before | Cycles after | Reduction |
|---|---|---|---|---|
| examples (the 8 starter programs) | 8 | 60,363 | 43,869 | **27.3%** |
| synthetic (10 hand-written query shapes) | 10 | 12,732 | 7,464 | **41.4%** |
| fuzz (optimized on one dataset's stats, measured on another) | 298 | 372,189 | 256,936 | **31.0%** |
| **all** | **316** | **445,284** | **308,269** | **30.8%** |

Per starter program (`python3 solution/scripts/quick.py`):

| Program | Before | After | Reduction |
|---|---|---|---|
| q0004 | 18,442 | 8,066 | 56.3% |
| q0007 | 2,596 | 1,987 | 23.5% |
| q0001 | 13,766 | 10,721 | 22.1% |
| q0005 | 5,518 | 4,375 | 20.7% |
| q0008 | 1,524 | 1,249 | 18.0% |
| q0003 | 8,562 | 7,842 | 8.4% |
| q0006 | 6,338 | 6,100 | 3.8% |
| q0002 | 3,617 | 3,529 | 2.4% |

Correctness, safety and latency:

| Check | Result |
|---|---|
| `./evaluate ./optimize` | 706 cases, **0 defects**, 33.8% fewer cycles, 0 runs where the optimized program cost more, 30 s (limit 2 min) |
| Programs made slower | **0 of 316** benchmark programs, **0 of 3,192** evaluator runs |
| Optimizer latency | median 53 ms, p95 61 ms; on worst-case 20,000-instruction programs p99 **307 ms** (limit 1,000 ms) |
| Unit tests | 56 tests: 46 optimizer, 10 evaluator |
| Submission audit | 29 checks (no binaries anywhere in git, wrappers run, starter files untouched) |

### Engineering principles

1. **Correctness before speed.** A wrong rewrite is worse than no rewrite. Every pass states its
   precondition, and when it cannot be proven the pass does not fire.
2. **Hard constraints are not statistics.** `key`, `not_null`, `refs`, `check` and `sorted` hold
   for every dataset and may justify a rewrite. `stats` describe one sample and may only steer
   cost decisions, never legality. The two are separated in code, enforced by a test that greps
   the sources, and attacked by the evaluator from the other side.
3. **Never introduce an error.** MiniVM checks types row by row, so whether a program errors
   depends on its data. Rewrites may only *remove* rows from an instruction's input.
4. **Order matters only where the program says so.** A `SORT`/`TOPK` result reaching `OUT` means
   sequence comparison, ties included; otherwise multiset.
5. **Asymmetric risk, not expected value.** Where an estimate can be wrong, choose by bounded
   downside: the optimizer switches joins toward the linear `HJOIN` but never toward the
   quadratic `NLJOIN`, even when the sample says nested loops are cheaper. This was measured, and
   it gave both a better result and zero regressions.
6. **Fail safe.** On any doubt — parse error, unknown construct, deadline, bad schema, estimated
   cost regression — `./optimize` prints the original program verbatim and exits 0.
7. **Commit incrementally, log everything.** Ten commits, each with its measured effect; every
   prompt, reply, command and output is in `solution/logs/`.

## Quick start

From this folder (the bundle root):

```sh
# 1. Optimize one program and compare against the reference VM
./optimize examples/programs/q0004.mini examples/schema.json > /tmp/q.mini
bin/minivm examples/programs/q0004.mini examples/data.json   # cycles: 18442
bin/minivm /tmp/q.mini                 examples/data.json   # cycles:  8066, same rows

# 2. Before/after cycles on all 8 examples, with equivalence checking
python3 solution/scripts/quick.py

# 3. Hunt for defects in the optimizer (exit 0 = none found, about 30 s)
./evaluate ./optimize; echo "exit=$?"

# 4. Test suites (optimizer about 17 s, evaluator about 52 s)
python3 -m unittest solution.tests.test_optimizer solution.tests.test_evaluator

# 5. Benchmarks, latency stress test, and the pre-push audit
python3 solution/scripts/benchmark.py --fuzz 300
python3 solution/scripts/stress.py
python3 solution/scripts/audit_submission.py
```

Prove the evaluator actually fires (and does not fire on correct optimizers):

```sh
./evaluate "python3 solution/tests/mutants/mutants.py drop_filter" --fuzz 20   # exit 1 + DEFECT
./evaluate "python3 solution/tests/mutants/mutants.py reorder_valid" --fuzz 60 # exit 0
```

`bin/` is git-ignored and is not part of the submission. If `bin/minivm` does not run on your
machine, ask for a build.

## Repository map

```text
.                               ORIGIN     ROLE
├── optimize                    replaced   thin wrapper -> solution/optimizer/cli.py
├── evaluate                    replaced   thin wrapper -> solution/evaluator/cli.py
├── START_HERE.md               new        this file
├── AGENTS.md                   new        standing rules for the AI agent
├── .gitignore                  new        keeps bin/ and all binaries out of git
├── bin/                        starter    VM launcher + binaries (git-ignored, never committed)
├── docs/                       starter    VM documentation (untouched)
├── examples/                   starter    schema.json, data.json, programs/, expected/ (untouched)
└── solution/                   new        everything we wrote
    ├── optimizer/              syntax, ir, schema, analysis, cost, cli + passes/
    ├── evaluator/              cli, runner, compare, mini, datagen, proggen, corpus
    ├── tests/                  test_optimizer.py, test_evaluator.py, mutants/
    ├── scripts/                quick, benchmark, stress, check_infra, audit_submission
    ├── docs/                   ARCHITECTURE, TESTING_GUIDE, PLAN, AI_USAGE, BENCHMARKS
    └── logs/                   conversation_log.txt, terminal_logs.txt
```

The full per-file inventory, separating starter files from ours, is in
[ARCHITECTURE.md section 6](solution/docs/ARCHITECTURE.md#6-folder-structure-and-file-inventory).

## Index

| Document | What is in it |
|---|---|
| [solution/docs/ARCHITECTURE.md](solution/docs/ARCHITECTURE.md) | Opcode catalog with NULL/error/cycle rules, the order-preservation rule, evaluator and optimizer design, every pass with its legality argument, full file inventory |
| [solution/docs/TESTING_GUIDE.md](solution/docs/TESTING_GUIDE.md) | Step-by-step reproduction of every claim here, with expected output and exit codes |
| [solution/docs/BENCHMARKS.md](solution/docs/BENCHMARKS.md) | Generated benchmark report: per-suite and per-program cycles, latency percentiles |
| [solution/docs/PLAN.md](solution/docs/PLAN.md) | **Requirement 2**: what I would do with a few days and unlimited compute (SMT-verified rewrites, Cascades/e-graph search, correlated estimation, coverage-guided fuzzing, portfolio + CI) |
| [solution/docs/AI_USAGE.md](solution/docs/AI_USAGE.md) | **Requirement 3**: AI models and spend, workflow, key decisions per phase, and what each verification mechanism caught |
| [solution/logs/conversation_log.txt](solution/logs/conversation_log.txt) | Every prompt and reply, per phase, unedited |
| [solution/logs/terminal_logs.txt](solution/logs/terminal_logs.txt) | Every command and its output, including each failure and its fix |
| [AGENTS.md](AGENTS.md) | The standing rules the agent worked under |

### Where to look first

- **Is it correct?** [`./evaluate` design](solution/docs/ARCHITECTURE.md#4-architecture-of-evaluate)
  and the [order-preservation rule](solution/docs/ARCHITECTURE.md#3-when-output-order-must-be-preserved).
- **What does it actually rewrite?** [Passes as implemented](solution/docs/ARCHITECTURE.md#52-passes-as-implemented-phase-3),
  one subsection per pass with its legality argument and measured effect.
- **How did the work go?** `solution/logs/terminal_logs.txt` records every failure and fix,
  including the two real bugs and the two cases where my first approach measured worse.
