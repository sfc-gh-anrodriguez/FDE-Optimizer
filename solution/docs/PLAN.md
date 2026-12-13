# Plan: what I would do with a few days and unlimited compute and tokens

This answers requirement 2 of the one-pager. The current submission is roughly 2–3 hours of
my own time plus AI assistance: it ships a correct optimizer (5 pass families, 30.8% fewer
cycles over 316 programs) and an evaluator that finds no defects in it while catching all 21
of my deliberately broken mock optimizers. What follows is what I would build next, in the
order I would build it, with the reasoning for each choice.

The guiding principle stays the same: **the bottleneck is confidence, not ideas.** I already
have a backlog of rewrites I did not ship because I could not convince myself they were
sound in the time available (filter pushdown below joins, join elimination, join reordering).
With unlimited compute, the highest-value investment is machinery that makes a rewrite
*provably* safe, because that unlocks the whole backlog.

---

## 1. Formal equivalence verification with an SMT solver

**Why first.** Every pass I wrote carries a hand-written legality argument in a docstring.
Those arguments are where defects live: my own `TOPK` bug (filtering does not commute with
`TOPK`) slipped past the evaluator and was caught only because I happened to write the unit
test. Hand-proofs do not scale to the pass set I want.

**What I would build.** Encode MiniVM's element-wise semantics in Z3 and prove rewrites
exhaustively rather than testing them:

- **Value encoding.** Each cell is a pair `(is_null: Bool, value: Sort)`, which makes
  three-valued logic explicit instead of implicit. INT is a 128-bit bitvector (matching the
  documented range); BOOL is `Bool`; DATE is a bounded integer day count; STR is Z3's
  sequence/string sort for the comparison and concatenation ops, with an uninterpreted
  function for `UPPER` constrained by the properties I rely on (idempotence, length
  monotonicity) rather than a full Unicode case-mapping model.
- **NUM is the interesting one.** NUM is a 96-bit-mantissa decimal with a scale and
  half-even rounding, and a NUM *keeps its printed scale*, which is why I refused to fold
  `MUL n, 1`. I would model it as `(mantissa: BV96, scale: 0..28)` with explicit rounding
  semantics, so a pass can prove not just value equality but *spelling* equality. That
  distinction is exactly what the 1e-6 tolerance in the evaluator papers over, and what an
  optimizer must not get wrong when the result is printed.
- **Pass obligations.** For each element-wise rewrite, emit the obligation
  `forall inputs: original(inputs) == rewritten(inputs)` (including NULL cases) and discharge
  it with Z3. For rewrites gated on constraints, add the constraint as a hypothesis:
  `not_null(x) => (x = x) == TRUE`. A pass that cannot discharge its obligation does not ship.
- **Table-level rewrites need a different tool.** Filter/join/sort reordering is not a scalar
  identity; it is a relational one. I would prove those with bounded model checking: encode
  tables as fixed-length arrays of rows for `n = 0..4`, and verify the rewrite as a bag or
  sequence equality for all small instances. Small-model exhaustion catches essentially every
  reordering bug in practice, including the `TOPK` one.
- **Payoff.** With obligations discharged mechanically I would ship the backlog: predicate
  pushdown through joins to base tables, join elimination via `key` + `refs` + `not_null`,
  and `GROUP`-key pushdown. On q0004 the filters still run after four joins, which is the
  single largest remaining win in the examples.

**Honest limit.** SMT proves the rewrite rule, not my implementation of it. The `TOPK` bug
would have been caught by this, but the register-name collision bug (two live values emitted
under one name) would not, because that was a bug in the *emitter*, not the rule. So this
complements the evaluator rather than replacing it, and the differential fuzzer stays the
last line of defence.

---

## 2. Cost-based search: Cascades/Volcano plus e-graphs

**Why.** My pipeline is a fixed-point loop over a fixed pass order that keeps the cheapest
plan. That is a greedy, order-dependent search, and I hit its limits twice in Phase 3: late
materialization destroyed the shape that filter-before-`SORT` needed, so I had to hand-order
the passes, and the first version discarded equal-cost simplifications that would have
enabled later wins. Both are classic phase-ordering problems.

**What I would build.**

- **Equality saturation (e-graphs, egg-style).** Instead of destructively applying rewrites,
  insert every equivalent form into an e-graph and extract the cheapest at the end. This
  removes pass ordering as a concern entirely: `filters` and `latemat` would both apply, and
  extraction picks the best combination instead of whichever ran last. MiniVM IR is a good
  fit, since it is straight-line and pure, with no control flow or aliasing to model.
  The subtlety is that extraction must be *row-space aware*: two nodes are only equivalent
  within the same row space, and the cost of a node depends on the cardinality of that space,
  so the e-class analysis has to carry cardinality, not just a scalar cost.
- **Cascades-style join enumeration.** For join order I would use memoised dynamic
  programming over connected subsets (DPccp) with the real `cycles.md` cost model, plus
  interesting-order tracking so that a plan whose output already satisfies a downstream
  `SORT` can win even if its local cost is higher. This is where `sorted` constraints and
  the `SORT`-elimination rewrite would start paying off compositionally instead of only when
  they happen to line up. The complication specific to MiniVM is that join output order is
  defined (by left then right position), so reordering is only free when no sort reaches
  `OUT`; the enumerator must treat "output order" as a physical property, exactly as a real
  optimizer treats sort order.
- **Budget.** Search is where unlimited compute actually helps, but the 1 s per-program limit
  does not move. So I would make the search anytime: keep the greedy plan as the incumbent,
  explore while the budget lasts, and return the best found. The current text-snapshot of the
  best plan is already the right shape for that.

---

## 3. Better cardinality and selectivity estimation

**Why.** My estimator is within 0.90–1.02 of actual cycles on the eight examples but has a
10th–90th percentile spread of 0.81–1.58 across fuzzed programs. Every plan choice rides on
those numbers, and I already had to defend against them being wrong: choosing joins by
expected cost made 56 of 3,192 runs *slower*, which is why the rule is now one-way towards
the linear `HJOIN`. Better estimates would let me take wins I currently refuse.

**What I would build.**

- **Multi-column correlation.** `schema.json` gives per-column histograms and `common`
  values, so I currently assume independence and multiply selectivities. That is wrong in the
  obvious direction for correlated predicates (`o_date` year and `o_status`, say). With
  unlimited compute I would sample the actual data once per schema and fit per-table sketches
  (count-min for heavy hitters, HyperLogLog for distinct counts, and small two-dimensional
  summaries for the column pairs that programs actually filter on together), then fall back
  to independence only where no sketch exists.
- **Join-size estimation.** Replace `|L| x |R| / max(distinct)` with proper per-value
  frequency convolution over the join key's heavy hitters, so skew is modelled rather than
  averaged. `refs` plus `key` plus `not_null` also give *exact* answers in the common
  star-schema case (every left row has exactly one match), and I should use them as hard
  bounds rather than estimates.
- **Calibration as a first-class artifact.** I would turn the estimate-versus-actual check I
  already have into a regression fit: run thousands of generated programs, record predicted
  and actual cycles per instruction class, and fit correction factors (particularly for the
  sort-comparison and `TOPK` buffer models, which are the least directly specified parts of
  `cycles.md`). The goal is not a lower median error but a *tighter tail*, since the tail is
  what produces bad plan choices.
- **Robust decisions under uncertainty.** Carry a confidence interval, not a point estimate,
  and choose plans by worst-case regret rather than expected cost. That is a generalisation
  of the asymmetric join rule I arrived at empirically: prefer the plan whose downside is
  bounded when the estimate is wrong. I would rather encode that principle once than
  rediscover it per pass.

---

## 4. Coverage-guided grammar fuzzing and shrinking in `./evaluate`

**Why.** The evaluator is the reason I trust the optimizer, and it is where I would spend
compute most directly. Today it is random generation plus a handcrafted corpus. Two gaps are
measurable: it missed the `TOPK` bug, and its programs are generated blind to what the
optimizer actually does.

**What I would build.**

- **Coverage feedback.** Instrument the optimizer to report which passes and which legality
  branches fired (`sys.monitoring` or a simple counter per rewrite site), and keep a corpus
  of programs that reach new branches, mutating from there. This turns "random programs" into
  "programs that exercise the rewrite I just wrote". A pass whose guard clause is never
  exercised by any generated program is a loud signal on its own.
- **Targeted generation per pass.** Each pass declares the shape it matches, and the
  generator synthesises programs around that shape plus near-misses (the `TOPK`-versus-`SORT`
  distinction is exactly a near-miss family). I added three `TOPK`-then-filter cases to the
  corpus by hand after the fact; this would have generated them.
- **Delta-debugging and shrinking.** This is the one component from my own Phase 1
  architecture that I did not build, and it is sorely missed: my defect reports are whole
  fuzz programs and whole datasets, and I diagnosed both real bugs by hand. I would implement
  ddmin over instructions *and* over data rows, re-verifying determinism, so a report is a
  handful of lines. Shrinking also deduplicates: many random failures collapse to the same
  minimal case.
- **Mutation-score as the quality metric.** I already have 21 mock buggy optimizers and the
  suite asserts all are caught. I would scale that to a generated mutant population
  (systematically perturb every rewrite: flip a comparison, drop a guard, change `NF` to
  `NL`, weaken a constraint check) and track the *kill rate* as the evaluator's headline
  metric. An evaluator that cannot kill a mutant has a coverage hole, and that is a far more
  honest measure of a checker than "it found no defects".
- **Cross-checking with a reference interpreter.** I would write an independent Python
  implementation of MiniVM's semantics from the docs, and differential-test it against
  `bin/minivm`. Disagreements mean I misread the spec, which is the failure mode no amount of
  optimizer-versus-optimizer testing can catch. It would also let the evaluator check
  *intermediate* register values, not just program output, which localises defects enormously.

---

## 5. Parallel portfolio optimization and CI benchmark tracking

**Why.** Plan choice under a 1 s budget is a good fit for a portfolio, and a performance
project without regression tracking silently decays.

**What I would build.**

- **Portfolio search.** Run several configurations concurrently (pass orders, aggressive
  versus conservative stats thresholds, search strategies), verify each candidate's estimated
  cost, and emit the cheapest that passes the sanity checks. With the per-program budget
  fixed, parallelism is the only way to buy more search. I would also cache plans by a hash
  of `(program, schema constraints)` so repeated optimizations in a batch are free.
- **Verified self-check before printing.** With unlimited compute I would go further than my
  current estimate-based guard: for small schemas, actually *run* both the original and the
  optimized program on generated data inside the optimizer's own budget, and fall back if
  they disagree. That makes `./optimize` self-validating on a sample, not just internally
  consistent.
- **CI benchmark regression tracking.** Make `benchmark.py` output machine-readable, commit a
  baseline, and have CI fail on a cycle regression beyond noise on any suite, or a latency
  p99 above a threshold. Track per-pass attribution (cycles saved per pass, how often each
  fires, how often its guard blocks it) so a pass that stops paying for itself is visible.
  I would also run the evaluator with a fresh random seed on every CI run, so the corpus
  keeps growing from real failures rather than staying at whatever I thought of.
- **Nightly deep fuzzing.** The 2-minute limit is a property of `./evaluate` as a tool, not
  of my confidence in the optimizer. I would run the same machinery for hours nightly across
  many seeds and schema shapes, and treat any defect as a release blocker.

---

## What I would *not* spend the time on

- **Micro-optimising the optimizer's own runtime.** It is at 123 ms median and 307 ms p99 on
  worst-case 20,000-instruction programs, against a 1 s limit, and about 36 ms of that is
  interpreter startup. There is no pressure here, and anytime search (section 2) is a better
  use of the headroom.
- **Rewrites that only pay off on the sample data.** I measured the temptation directly: the
  symmetric join rule looked better on the examples (33.4% versus 33.8% is close, and on the
  8 examples alone the risky rule won) while being worse on unseen data shapes. The brief
  says the optimizer must work on programs and data we have not seen, so sample-only wins are
  a trap.
- **Broadening the opcode coverage of passes for its own sake.** The cost model says where
  the cycles are: wide `GATHER` chains, string bytes, and join/group row counts. Passes that
  do not touch those do not matter, however elegant.
