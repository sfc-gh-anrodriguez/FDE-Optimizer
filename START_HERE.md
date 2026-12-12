# START HERE

Entry point for this MiniVM take-home. (The starter bundle's own `docs/README.md` documents the VM itself and is left untouched.)

> Status: **Phase 2 complete.** `./evaluate` is a differential tester (handcrafted adversarial corpus plus schema-aware fuzzing, self-verified against 4 valid and 21 buggy mock optimizers). `./optimize` now has its full infrastructure: strict parser, SSA IR, pretty-printer, constraint-only static analysis, stats-based cycle estimator, and a 0.80 s safety wrapper with verbatim fallback. It round-trips programs and applies **no rewrite passes yet** (Phase 3).

## Executive summary

The task has two deliverables:

- **`./optimize program.mini schema.json`** prints an equivalent MiniVM program that costs fewer cycles. It must be correct on *any* data satisfying the schema's constraints, finish in at most 1 second, and may do anything if the input program errors.
- **`./evaluate OPTIMIZER`** hunts for defects in any optimizer with the same interface. It exits 0 when it finds none and non-zero otherwise, within 2 minutes.

Engineering principles:

1. **Correctness before speed.** A wrong rewrite is worse than no rewrite. Every pass has a stated precondition, and when a precondition can't be proven the pass doesn't fire.
2. **Hard constraints vs. stats.** `key`, `not_null`, `refs`, `check` and `sorted` hold for every dataset and may justify rewrites. `stats` describe only the sample and may only steer cost decisions, never legality.
3. **Don't introduce errors.** Type errors are data-dependent and row-by-row. A rewrite may remove work from rows but must not evaluate an instruction on rows the original never evaluated it on, unless it provably can't fail.
4. **Respect order only where the program specifies it.** Otherwise results are compared as multisets (see ARCHITECTURE section 3).
5. **Safety guard.** The optimizer has a 0.80 s internal deadline and falls back to the best verified program so far, or the original.
6. **The evaluator must have zero false positives.** It only flags a defect when the original program succeeds and the optimized result differs under the stated rules. It is itself tested against known-bad "mutant" optimizers.
7. **Commit incrementally, log everything.** Each verified milestone is a commit, and prompts and terminal output are appended to `solution/logs/`.

## Quick start

Run from this folder (the bundle root):

```sh
# Run a program on data with the reference VM
bin/minivm examples/programs/q0001.mini examples/data.json

# Produce the schema (constraints + stats) a program will be optimized against
bin/minivm --schema examples/data.json > /tmp/schema.json

# Optimize one program (Phase 2: parse -> analyze -> re-emit; no rewrites yet)
./optimize examples/programs/q0001.mini examples/schema.json
./optimize --report examples/programs/q0001.mini examples/schema.json   # analysis + cost estimate

# Evaluate an optimizer: exit 0 = no defects, 1 = defects (details on stderr)
./evaluate ./optimize; echo "exit=$?"

# Self-verification of the evaluator (about 50 s)
python3 -m unittest -v solution.tests.test_evaluator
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
| [solution/docs/BENCHMARKS.md](solution/docs/BENCHMARKS.md) | cycle reductions per example program | planned |
| [solution/logs/](solution/logs/) | `conversation_log.txt`, `terminal_logs.txt` | in progress |
