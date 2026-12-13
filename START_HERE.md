# START HERE

Entry point for this MiniVM take-home. (The starter bundle's own `docs/README.md` documents the VM itself and is left untouched.)

> Status: **Phase 3 complete.** `./optimize` applies 5 rewrite pass families in a fixed-point loop and makes programs **30.8% cheaper** across 316 benchmark programs (examples -27.3%, q0004 -56.3%), with **0 programs made slower** and p95 latency 61 ms. `./evaluate ./optimize` finds **0 defects** in 706 cases while confirming 33.8% fewer cycles.

## Executive summary

The task has two deliverables:

- **`./optimize program.mini schema.json`** prints an equivalent MiniVM program that costs fewer cycles. It must be correct on *any* data satisfying the schema's constraints, finish in at most 1 second, and may do anything if the input program errors.
- **`./evaluate OPTIMIZER`** hunts for defects in any optimizer with the same interface. It exits 0 when it finds none and non-zero otherwise, within 2 minutes.

Engineering principles:

1. **Correctness before speed.** A wrong rewrite is worse than no rewrite. Every pass has a stated precondition, and when a precondition can't be proven the pass doesn't fire.
2. **Hard constraints vs. stats.** `key`, `not_null`, `refs`, `check` and `sorted` hold for every dataset and may justify rewrites. `stats` describe only the sample and may only steer cost decisions, never legality.
3. **Don't introduce errors.** Type errors are data-dependent and row-by-row. A rewrite may remove work from rows but must not evaluate an instruction on rows the original never evaluated it on, unless it provably can't fail.
4. **Respect order only where the program specifies it.** Otherwise results are compared as multisets (see ARCHITECTURE section 3).
5. **Safety guard.** The optimizer has a 0.80 s internal deadline and falls back to the best plan verified so far, or the original program verbatim.
6. **Asymmetric risk, not just expected value.** Decisions that rest on `stats` are made one-way where the downside is unbounded: the optimizer will switch a join to `HJOIN` (linear) but never to `NLJOIN` (quadratic), even when the sample says nested loops are cheaper. This gave both a better result and zero regressions.
7. **The evaluator must have zero false positives.** It only flags a defect when the original program succeeds and the optimized result differs under the stated rules. It is itself tested against known-bad "mutant" optimizers.
8. **Commit incrementally, log everything.** Each verified milestone is a commit, and prompts and terminal output are appended to `solution/logs/`.

## Quick start

Run from this folder (the bundle root):

```sh
# Run a program on data with the reference VM
bin/minivm examples/programs/q0001.mini examples/data.json

# Produce the schema (constraints + stats) a program will be optimized against
bin/minivm --schema examples/data.json > /tmp/schema.json

# Optimize one program
./optimize examples/programs/q0001.mini examples/schema.json
./optimize --report examples/programs/q0001.mini examples/schema.json   # analysis + cost estimate

# Evaluate an optimizer: exit 0 = no defects, 1 = defects (details on stderr)
./evaluate ./optimize; echo "exit=$?"

# Before/after cycles on the 8 examples, and the full benchmark report
python3 solution/scripts/quick.py
python3 solution/scripts/benchmark.py --fuzz 300

# Test suites (evaluator about 50 s, optimizer about 17 s)
python3 -m unittest -v solution.tests.test_evaluator
python3 -m unittest -v solution.tests.test_optimizer
```

`bin/` is never committed. If `bin/minivm` doesn't run on your machine, ask for a build.

## Repository map

```text
.
├── AGENTS.md                  NEW  project rules for AI agents
├── START_HERE.md              NEW  this file
├── .gitignore                 NEW  protects bin/ and binaries
├── optimize                   thin wrapper -> solution/optimizer/cli.py (Phase 2)
├── evaluate                   thin wrapper -> solution/evaluator/cli.py (Phase 1)
├── bin/                       STARTER VM launcher + binaries (git-ignored, never committed)
├── docs/                      STARTER VM documentation (untouched)
├── examples/                  STARTER schema.json, data.json, programs/*.mini, expected/*.json
└── solution/                  NEW  everything we create
    ├── optimizer/             optimizer source
    ├── evaluator/             evaluator source
    ├── tests/                 unit tests + evaluator self-verification
    ├── scripts/               benchmarking and pre-submission audit
    ├── docs/                  ARCHITECTURE, TESTING_GUIDE, PLAN, AI_USAGE, BENCHMARKS
    └── logs/                  conversation_log.txt, terminal_logs.txt
```

## Navigation

| Document | Purpose | Status |
|---|---|---|
| [solution/docs/ARCHITECTURE.md](solution/docs/ARCHITECTURE.md) | opcode catalog, order rules, optimizer and evaluator design, file inventory | updated (Phase 1) |
| [solution/docs/TESTING_GUIDE.md](solution/docs/TESTING_GUIDE.md) | how to run the evaluator, its options, the self-verification suite, and reproducing defects | written (Phase 1) |
| [solution/docs/PLAN.md](solution/docs/PLAN.md) | written plan: what we'd do with days and unlimited compute | planned |
| [solution/docs/AI_USAGE.md](solution/docs/AI_USAGE.md) | models used and approximate token and spend | planned |
| [solution/docs/BENCHMARKS.md](solution/docs/BENCHMARKS.md) | generated benchmark report: cycles before/after per suite and program, latency | generated (Phase 3) |
| [solution/logs/](solution/logs/) | `conversation_log.txt`, `terminal_logs.txt` | in progress |
