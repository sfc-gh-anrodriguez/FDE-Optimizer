# AI usage, engineering workflow and key decisions

This answers requirement 3 of the one-pager ("Which AI models you used, and roughly how many
tokens or how much spend") and documents how the work was actually done.

> **[TODO — Angel to fill in manually]**
>
> | Item | Value |
> |---|---|
> | AI model(s) used | `[TODO: e.g. claude-opus-5 via Snowflake Cortex Code]` |
> | Approximate input tokens | `[TODO]` |
> | Approximate output tokens | `[TODO]` |
> | Approximate total tokens | `[TODO]` |
> | Snowflake Cortex credits / USD spend | `[TODO]` |
> | Other tools used | `[TODO: e.g. none / editor / shell only]` |
> | Wall-clock session time | `[TODO]` |
> | My own hands-on time | `[TODO]` |
>
> **[TODO — additional agent session files]** The one-pager asks for the agents' raw session
> files, complete and unedited. Attach them here and list them below:
>
> - `[TODO: path/to/session-file-1]`
> - `[TODO: path/to/session-file-2]`
>
> The two work logs committed in this repository are complete and unedited as produced during
> the session:
>
> - [`solution/logs/conversation_log.txt`](../logs/conversation_log.txt) — every prompt and
>   the assistant's final written reply, per phase, with timestamps (118 lines).
> - [`solution/logs/terminal_logs.txt`](../logs/terminal_logs.txt) — the commands run in each
>   phase with their output, including every failure and what fixed it (329 lines).

---

## Engineering workflow

The work was done as an AI-assisted pairing session in Snowflake Cortex Code, driven phase by
phase. I set the objective and the constraints for each phase, the agent explored, implemented
and measured, and every phase ended with tests, a verification run and a commit. The repo's
`AGENTS.md` holds the standing rules the agent had to follow (folder layout, no binaries in
git, living documentation, logging every phase).

Two workflow choices did most of the work:

1. **The evaluator was built before the optimizer.** Phase 1 shipped `./evaluate` with no
   optimizer in existence, self-verified against 3 valid and 21 deliberately broken mock
   optimizers. Every later phase was therefore measured by an independent checker rather than
   by its own author. This paid for itself twice (see Decisions below).
2. **One pass at a time, each verified and committed separately.** Phase 3's five pass
   families were implemented, unit-tested, run through the full evaluator and committed one
   by one. The git history is the audit trail: nine commits, each with its measured effect in
   the message.

### Phase map

| Phase | Deliverable | Commit |
|---|---|---|
| 0 | Read all docs/examples; git baseline; `START_HERE.md`; `ARCHITECTURE.md` | `94024a8`, `e9cf79d` |
| 1 | `./evaluate`: differential tester, corpus + fuzzers, self-verification suite | `487e041` |
| 2 | `./optimize` infrastructure: parser, SSA IR, analysis, cost model, safety wrapper | `44b4c15` |
| 3 | Five rewrite pass families, one commit each, plus benchmarks | `690bb97` … `3a99d37` |
| 4 | Hardening, stress test, reviewer docs, submission audit | this phase |

Roughly 6,500 lines of Python across `solution/`, plus about 1,450 lines of documentation and
work logs.

---

## Key architectural decisions (Phases 0–4)

Decisions are listed with the reasoning, because the one-pager says the decisions are part of
what is being judged.

### 1. Hard constraints and stats are physically separated (Phase 2)

`schema.json` mixes two very different things: `key`/`not_null`/`refs`/`check`/`sorted` hold
for **every** dataset with that schema, while `stats` describe only the one sample the schema
was taken from. Trusting stats for legality is the classic way to silently break a query.

So `schema.py` exposes them through separate accessors, `analysis.py` (which decides what is
*legal*) never reads stats at all, and `cost.py` (which decides what is *cheaper*) is the only
module that does. A unit test greps the source of `syntax.py`, `ir.py`, `analysis.py` and
`cli.py` to enforce this, and the evaluator attacks it from the other side: it shows the
optimizer the stats of one dataset and then checks the result on several datasets with the
same constraints but deliberately different stats. Three of the 21 mock optimizers are
stats-trusters, and all three are caught.

### 2. Asymmetric risk, not expected value, for stats-based choices (Phase 3)

The most interesting result of the project. Choosing between `NLJOIN` and `HJOIN` by estimated
cost is textbook-correct and the docs guarantee identical results, so it is purely a cost
decision. Measured, it gave 33.4% fewer cycles — and made **56 of 3,192 runs slower**, because
a sample that understates the data sends a quadratic plan into production.

The fix was to make the rule one-way: switch *towards* the linear `HJOIN`, never towards the
quadratic `NLJOIN`, with a 2x predicted margin. Result: **33.8% fewer cycles and zero
regressions**. Better on both axes. The lesson generalises: when an estimate can be wrong,
choose by bounded downside rather than by expected value.

### 3. The evaluator decides "ordered vs bag" by dataflow, not by guessing (Phase 1)

"Order doesn't matter unless the input program specifies it" needs an operational definition.
The evaluator marks the destination of every `SORT`/`TOPK` and propagates that forward: if any
`OUT` operand depends on one, results are compared as sequences (ties included, since the sort
is stable), otherwise as multisets. Order-dependent *selection* without a sort (`SLICE` of
unsorted rows, `GMIN` first-of-equals) is compared as a bag, which still demands exactly the
same rows — so an optimizer that changes *which* rows survive is caught, while one that merely
presents them in another order is not falsely flagged.

### 4. Never introduce an error the original would not hit (Phases 2–3)

MiniVM checks types row by row, so whether a program errors depends on its data. `analysis.py`
therefore computes a `may_error` fact per instruction with a reason (possibly-zero divisor,
INT overflow by bit-width bounds, NUM overflow by magnitude, the 2^96 INT-meets-NUM rule,
unprovable `GATHER` indices). Rewrites may only *remove* rows from an instruction's input,
never add them. The converse direction is explicitly allowed: removing a dead instruction that
would have errored is sound, because the spec says anything goes when the input program errors.

### 5. Fail safe, always (Phase 2)

`./optimize` runs under a 0.80 s budget enforced cooperatively and by `SIGALRM`, re-parses and
re-analyzes its own output before printing, and on *any* doubt — parse error, unknown
construct, deadline, bad schema, estimated-cost regression — prints the original program
verbatim and exits 0. Measured on worst-case 20,000-instruction programs: 307 ms p99, and the
forced-deadline path falls back correctly in 122 ms.

### 6. Pass ordering and the "best plan" snapshot (Phase 3)

Passes run in a fixed-point loop that keeps the cheapest plan. Two non-obvious details came
out of measurement rather than design: equal-cost simplifications must be *kept* (they enable
later passes), and the best plan must be snapshotted **as text**, because passes rewrite the
IR in place and would otherwise mutate the plan being preserved. The second one was a real
defect found by the evaluator.

---

## What the two mechanisms each caught

Worth recording, because it shows why both exist:

| Bug | Found by | Nature |
|---|---|---|
| Best-plan corruption: passes mutate the IR in place, so the preserved plan was being rewritten under us, emitting two live values under one register name | **`./evaluate`** (2 defects on fuzzed programs) | Implementation bug no rule-level proof would catch |
| Filtering does **not** commute with `TOPK` (filtering the top n keeps a subset; taking the top n of the survivors pulls in rows the original dropped) | **Unit test** | Wrong rewrite *rule* — the evaluator missed it, so three `TOPK`-then-filter cases were added to its corpus |
| Fixed-point loop discarded equal-cost folds, so simplifications silently never applied | Unit test | Silent no-op rather than a wrong answer |
| Cost estimator 7.2x off on q0002 (range selectivity with repeated histogram bounds, join output size, `YEAR(d)` filters, transformed strings) | `check_infra.py` measurement | Estimation quality, not correctness |
| Pass 5 regressions from a fresh estimator that did not know join/filter cardinalities | `quick.py` measurement (q0004 got worse) | Measurement caught what tests would not |

---

## Verification status at submission

| Check | Result |
|---|---|
| `./evaluate ./optimize` | 706 cases, **0 defects**, 33.8% fewer cycles, 0 runs where the optimized program cost more, 29 s |
| `benchmark.py --fuzz 300` | 316 programs, **30.8% fewer cycles**, 0 made slower, 0 mismatches |
| `stress.py` | 9 worst-case shapes up to 19,991 instructions: p99 **307 ms** against the 1 s limit |
| `test_evaluator.py` | 10 tests: 4 valid optimizers pass, all 21 buggy ones caught, full opcode coverage |
| `test_optimizer.py` | 46 tests: parser, analysis, cost accuracy, stats isolation, safety wrapper, 25 pass-level legality tests |

See [`BENCHMARKS.md`](BENCHMARKS.md) for per-program numbers, [`ARCHITECTURE.md`](ARCHITECTURE.md)
for the design and legality arguments, [`TESTING_GUIDE.md`](TESTING_GUIDE.md) to reproduce all
of it, and [`PLAN.md`](PLAN.md) for what I would do with more time.
