# MiniVM Optimizer and Evaluator: Architecture

Source of truth for the VM semantics is `docs/` (starter bundle). This document condenses it
for implementers and states the architecture of `./optimize` and `./evaluate`.

**How to read this document.** Sections 1-3 are the semantics the whole design rests on
(opcodes, costs, and the order-preservation rule). Sections 4 and 5 give the *design intent*
written in Phase 0, each followed by an **"As implemented"** subsection describing what was
actually built and measured: [4.1](#41-as-implemented-phase-1) for the evaluator,
[5.1](#51-as-implemented-phase-2-infrastructure-no-rewrite-passes-yet) for the optimizer's
infrastructure and [5.2](#52-passes-as-implemented-phase-3) for the rewrite passes. Where the
design and the implementation differ, the "As implemented" text wins and says why. Section 6 is
the complete file inventory, section 8 records what was verified empirically against
`bin/minivm`.

## System overview

```text
                       ./optimize                                  ./evaluate
                 (solution/optimizer/)                       (solution/evaluator/)

  program.mini ->  syntax.py   strict parser                corpus.py    handcrafted cases
  schema.json  ->  ir.py       SSA/DAG IR + printer         datagen.py   constraint-respecting
                   schema.py   constraints | stats                       data + schema fuzzer
                   analysis.py types, NULLs, row spaces,    proggen.py   typed program fuzzer
                               error-safety, order need             |
                   cost.py     cycles.md estimator (stats)          v
                        |                                    program + N datasets
                        v                                           |
                   passes/  dce -> fold -> filters ->               |  OPTIMIZER prog schema
                            latemat -> plans                        v
                            (fixed-point, keeps cheapest)    runner.py   bin/minivm x2
                        |                                           |
                        v                                           v
                   cli.py   0.80 s budget, re-check,         compare.py  ordered vs multiset,
                            fallback to original                         1e-6 NUM tolerance
                        |                                           |
                        v                                           v
                   optimized program (stdout)                cli.py  process pool, 105 s
                                                                     budget, verdicts,
                                                                     exit 0 / 1 / 2
```

## 1. Execution model

- A program is straight-line, at most 20,000 instructions, one instruction per line, `;` comments, case-insensitive opcodes and keywords, case-sensitive registers. The last instruction is the only `OUT`.
- A register holds a **column** (vector of values) or a **group set**. Registers can be overwritten, so the optimizer must rename into SSA.
- Operands: register, literal (`42`, `12.50`, `'it''s'`, `#2024-01-31#`, `NULL`, `TRUE`, `FALSE`), `table.column` (LOAD only), sort key (`reg ASC|DESC NF|NL`), `NULLEQ`.
- Types: INT (128-bit), NUM (decimal, under 1e28, at most 28 fractional digits, mantissa at most 2^96-1, rounded half-even), STR (compared by bytes), DATE, BOOL. NULL is its own value.
- Element-wise rules: all register operands have equal length; at least one operand is a register; the result is NULL when any operand is NULL (checked before any type or zero-division error); type errors occur only at rows where the operand is used, so **whether a program errors can depend on data**.
- Limits: 4,000,000 values per register, 64,000,000 total, about 300,000,000 cycles of work, 10,000 rows per table.
- Error (including any limit) means exit 1 with no output.
- Cost: every instruction costs 4 plus the amounts below. A literal operand counts at every element.

### Ordering and comparison
INT and NUM compare numerically and exactly (1 equals 1.00, but they print differently). STR compares by bytes with no case folding and trailing spaces count. DATE by date. FALSE < TRUE. Any other type mix is an error (at non-NULL rows).

## 2. Opcode catalog

Notation: `S` = string bytes of a value (0 if not STR or NULL). "per elem" = per element of the result. Total cost of an instruction = 4 + the listed cost.

### 2.1 Arithmetic (element-wise, NULL in gives NULL out)

| Op | Semantics | Errors | Cycles per elem |
|---|---|---|---|
| `ADD` `SUB` `MUL d,a,b` | INT if both INT, else NUM (half-even rounding) | `numeric overflow` outside INT/NUM range; INT operand above 2^96-1 in magnitude when the other is NUM | 1 + S(operands) + S(result) |
| `DIV d,a,b` | NUM quotient, even for INT/INT | `b`=0 (only at non-NULL rows); overflow; INT operand above 2^96-1 | 6 + S |
| `IDIV d,a,b` | INT quotient truncated toward zero; both INT | `b`=0; quotient out of INT range; non-INT | 6 + S |
| `MOD d,a,b` | INT remainder, sign of `a`; both INT | `b`=0; non-INT | 6 + S |
| `NEG d,a` | `-a` | result out of range | 1 + S |
| `WRAP d,a` | INT wrapped to 32-bit two's complement | non-INT | 1 + S |
| `TRUNC d,a` | NUM truncated toward zero to INT; INT unchanged | other types | 2 + S |

### 2.2 Logic and comparison

| Op | Semantics | NULL rule | Errors | Cycles per elem |
|---|---|---|---|---|
| `EQ NE LT LE GT GE d,a,b` | BOOL comparison | NULL if either NULL | incomparable type mix | 1 + bytes of the **shorter** operand |
| `IS d,a,b` | equal, or both NULL | never NULL | incomparable non-NULL mix | 1 + shorter bytes |
| `AND`/`OR d,a,b` | three-valued logic (`FALSE AND NULL` = FALSE, `TRUE OR NULL` = TRUE) | per truth table, symmetric | non-BOOL operand | 1 + S |
| `NOT d,a` | BOOL negation | NULL stays NULL | non-BOOL | 1 + S |
| `ISNULL d,a` | TRUE where NULL | never NULL | none | 1 (no string bytes) |
| `NVL d,a,b` | `a`, or `b` where `a` is NULL; types may differ | | none | 1 (no string bytes) |
| `IF d,c,a,b` | `a` where `c` is TRUE, else `b` (also where `c` is NULL) | NULL `a`/`b` passed through | `c` not BOOL | 1 (no string bytes) |
| `NULLIF d,a,b` | NULL where `a IS b`, else `a` | | incomparable non-NULL mix | 1 (no string bytes) |
| `NULLIFE d,a` | NULL where `a` is `''`, else `a` | NULL stays NULL | `a` not STR | 1 (no string bytes) |

Note: `AND`/`OR` evaluate both operands over every row, so there is no short-circuit saving. Cost is reduced only by shrinking row counts (filter earlier) or by reducing string bytes.

### 2.3 Strings (character counts for lengths, byte counts for cost)

| Op | Semantics | Cycles per elem |
|---|---|---|
| `UPPER d,s` | Unicode full case mapping (`straße` becomes `STRASSE`, so length can change) | 1 + S(s) + S(result) |
| `RTRIM` / `TRIM d,s` | strip trailing / leading and trailing `' '` only | 1 + S(s) + S(result) |
| `LEFT d,s,n` | first `n` characters (`n` is a non-negative literal) | 1 + S(s) + S(result) |
| `SUBSTR d,s,start,len` | `len` chars from 1-based `start` (`start` at least 1, literals) | 1 + S(s) + S(result) |
| `LEN d,s` | INT, characters | 1 + S(s) |
| `CAT d,a,b` | concatenation (literals count) | 1 + S(a) + S(b) + S(result) |

### 2.4 Dates (all NULL-propagating)

| Op | Semantics | Errors | Cycles per elem |
|---|---|---|---|
| `YEAR MONTH DAY d,x` | INT date parts | non-DATE | 2 |
| `DOW d,x` | 1 = Monday ... 7 = Sunday | non-DATE | 2 |
| `DATEADD d,x,n` | `x` plus `n` days | result outside years 1..9999 | 2 |
| `DATEDIFF d,x,y` | INT days from `y` to `x` | non-DATE | 2 |

### 2.5 Columns

| Op | Semantics | Errors | Cycles |
|---|---|---|---|
| `LOAD d,t.c` | stored column; `''` is not NULL | unknown table/column | 1 per value |
| `FILL d,lit,s` | literal repeated `len(s)` times | `lit` not a literal | 1 per value |
| `IOTA d,s` | positions `0..len(s)-1` | | 1 per value |
| `IDX d,s` | ascending positions where BOOL `s` is TRUE (FALSE and NULL dropped) | non-BOOL (verified in section 8) | 1 per **input** value |
| `GATHER d,s,i` | `d[k] = s[i[k]]`, length of `i` | index not INT or out of range | 1 per value produced |
| `SLICE d,s,n` | first `n` values (`n` a literal) | | 1 per value produced |
| `OUT s,...` | the result; all columns the same length | not last, or more than one `OUT` | 0 beyond base 4 |

### 2.6 Sorting

`SORT d, key...` returns positions in **stable** order. `TOPK d, n, key...` returns the first `n` positions of that same order (so `TOPK` equals `SORT` then `SLICE`, ties included). A key is `reg ASC|DESC NF|NL`; all three parts are required. `NF`/`NL` place NULLs first/last regardless of direction. All key columns must be the same length. The comparison rule for a key is the Ordering rule above.

| Op | Cycles |
|---|---|
| `SORT` | 2 per row + sum of comparisons of a **stable top-down merge sort** |
| `TOPK` | 2 per row + comparisons of a bounded insertion buffer (each row vs the current n-th, then binary-search placement) + 1 per buffered row shifted |
| one row comparison | for each key examined until one differs: 2 + bytes of the shorter string |

### 2.7 Joins

`NLJOIN`/`HJOIN li, ri, lk, rk [, NULLEQ]` return all pairs `(i,j)` with `lk[i] = rk[j]`, **ordered by `i` then `j`**. A NULL key matches nothing unless `NULLEQ`. A non-NULL left key incomparable with a non-NULL right key is an error. `HJOIN` is identical to `NLJOIN` in results and errors. If `li` and `ri` are the same register, it holds the positions into `rk`.

| Op | Cycles |
|---|---|
| `NLJOIN` | per pair of rows (|L| x |R|): 1 + bytes of the shorter string key; plus 2 per output pair |
| `HJOIN` | per row of either side: 6 + its key's string bytes; plus 2 per output pair |

So `NLJOIN` wins only when `|L| x |R|` is below about `6 (|L| + |R|)` for small non-string keys. Otherwise `HJOIN` is cheaper. The work limit consumes `HJOIN` and `GROUP` faster than their cycles suggest, so huge hash joins can fail.

### 2.8 Grouping

Group set: groups are numbered from 0 in **order of first appearance**. `GROUP g, k...` treats NULL = NULL, and 1 = 1.00.

| Op | Semantics | NULL rule | Cycles |
|---|---|---|---|
| `GROUP g,k...` | group set; keys must be comparable | NULL equals NULL | 6 per row + string bytes of its keys |
| `GALL g,s` | one group of every row, even if empty | | 1 per row |
| `GID d,g` | group number per row | | 1 per row |
| `GFIRST d,g` | per-group position of first row | NULL for an empty GALL | 1 per row |
| `GCOUNT d,g` | rows per group | | 2 per row |
| `GCOUNTV d,g,s` | non-NULL values of `s` per group | | 2 per row |
| `GSUM d,g,s` | INT if all INT else NUM; exact, rounded once; only the final total is range-checked | NULL for a group with no non-NULL values | 2 per row |
| `GMIN`/`GMAX d,g,s` | least/greatest non-NULL; the **first of equals** (of `1`, `1.0`, `1.00`) | NULL if none | 2 per row + bytes of each non-NULL string |

Aggregate columns have one value per group (position `k` = group `k`) and `s` must have the same length as the group set's rows. `GMIN`/`GMAX` "first of equals" means the printed NUM scale can depend on row order. Reordering input rows before a `GMIN`/`GMAX` can change the printed digits (still equal within tolerance, but see section 3).

## 3. When output order must be preserved

The spec: "Order doesn't matter unless the input program specifies it". Operationally, an optimizer must preserve the order of the result rows when the original's final row order is *determined* by an instruction, and may otherwise change it.

**Rule implemented by the evaluator (`compare.order_specified`, Phase 1):** a forward dataflow pass over the **original** program marks the destination of every `SORT`/`TOPK` as *ordered*. Any instruction that reads an ordered register makes its destinations ordered, and a destination recomputed from unordered sources only (or re-`LOAD`ed) becomes unordered again. The result is compared:

1. **as a sequence** when any `OUT` operand is ordered, i.e. a `SORT`/`TOPK` result reaches the output (directly via `GATHER`, or through later joins, groups or expressions). The order is fully specified, **including tie order**: the sort is stable, so ties keep input order.
2. **as a multiset (bag)** otherwise: filter, join and group pipelines with no sort reaching `OUT`.

Order-dependent *selection* without a sort (`SLICE` of unsorted rows, `GMIN`/`GMAX` first-of-equals) is compared as a bag. The bag check still demands exactly the same rows, so an optimizer that changes *which* rows a `SLICE` keeps is caught. Only the presentation order is free. This is the zero-false-positive choice: a bag match is necessary in every case, and a sequence match is demanded only where the program explicitly sorts.

Corollaries for the optimizer:
- `GROUP` output order is first-appearance order. If the program doesn't sort afterward, the group order is free, but group *membership* must be identical.
- Join output order is by `(i, j)`. Swapping join sides or changing join order is legal when no sort reaches `OUT`, or when the sort's keys plus stable input order still give the same sequence. Tie order after a sort depends on the pre-sort row order, so reorderings upstream of a sort must preserve the relative order of rows with equal keys.
- Cell comparison: INT (JSON integer) exact; NUM and INT/NUM mixes within 1e-6 relative using exact `Decimal` (`"1.0"` equals `"1.00"`); STR/DATE/BOOL/NULL exact; `ncols` and row counts equal. Digit-only strings are ambiguous (an INT beyond int64 prints as a string, as does an integral NUM), so they get the NUM tolerance rather than risking a false positive. Strings with leading zeros (`"007"`) are always compared exactly.

## 4. Architecture of `./evaluate`

> **Design intent (Phase 0).** What was actually built, and the two components deferred, are
> in [4.1](#41-as-implemented-phase-1).

Contract: `./evaluate OPTIMIZER` where `OPTIMIZER program.mini schema.json` prints a program. Exit 0 = no defects, 1 = at least one defect, 2 = usage/environment error. Hard budget 2 minutes (no new cases after 105 s, hard stop at 117 s). Uses `bin/minivm`. Language: Python 3 standard library only.

```text
        +--------------------+      +---------------------+
        | Schema/Data Fuzzer |----->| tables.json + schema |
        +--------------------+      +----------+----------+
        +--------------------+                 |
        | Program Generator  |---------+       v
        |  (typed grammar +  |         |   +-----------+    original.mini
        |   SQL-ish templates|         +-->| Case pool |-----------------+
        |   + curated attack |             +-----------+                 |
        |   corpus + examples|                                          v
        +--------------------+                              OPTIMIZER prog schema -> opt.mini
                                                                          |
                 bin/minivm orig data -> R0 or ERR      bin/minivm opt data -> R1 or ERR
                                          \                     /
                                           v                   v
                                     Comparator (ordered vs bag, 1e-6)
                                                  |
                                    Verdict + minimizer + report
```

Components (see File Inventory):

1. **Reference runner**: wraps `bin/minivm`, parses JSON, exposes `(result | error)` and cycles, with per-call timeouts.
2. **Schema/data fuzzer**: builds random table sets that satisfy declared constraints (`key` uniqueness and non-NULL, `not_null`, `refs` with matching types, `check` bounds, `sorted` order). It emits datasets biased toward trouble: NULLs, empty tables, one row, duplicate keys in non-key columns, `''` vs NULL, trailing/leading spaces, mixed case, non-ASCII (`ß`, `ë`), NUM scale variants (`1.0` vs `1.00`), boundaries (2^96, 1e28 limits, INT 32-bit limits, dates 0001-01-01 and 9999-12-31), skewed `common` values. Each schema gets several independent datasets, because the optimizer sees only one schema but must be right for all datasets of that schema. The data's `--schema` stats are regenerated per dataset only for the optimizer input. Datasets for checking must come from **the same constraints but different stats**, which is what catches stats-based unsound rewrites.
3. **Program generator**:
   - a **typed random generator** (every opcode, all operand shapes, correct literal types, valid sort keys, group sets only where legal) that tracks register type and row-space so most programs are valid;
   - **SQL-shaped templates** (filter, join chain, group-aggregate, top-n per group, correlated subquery via NLJOIN, string normalization pipelines like `NULLIFE -> RTRIM -> UPPER -> GROUP`) reflecting the example programs;
   - **mutation** of the 8 example programs (register renaming, reordering independent lines, inserting dead code, swapping join orders);
   - a **targeted adversarial corpus** with one case per known risk: NULL handling in joins/`NULLEQ`; `GROUP` NULL=NULL; `1` vs `1.00` keys; `IDX` dropping NULL; `AND`/`OR` three-valued logic; stable sort ties and `NF/NL` with `DESC`; `TOPK` ties; `SLICE` without sort; `GMIN` first-of-equals; empty `GALL`; `DIV` by zero reachable only on rows a filter removes (checks "don't introduce errors"); type errors reachable only on some rows; order-dependence after joins; `UPPER` on `ß`; `LEFT` splitting multi-byte characters; overwritten registers (SSA renaming); `refs` with NULL foreign keys; stats-only facts (a column that is unique or never NULL *in this sample* but not by constraint).
4. **Comparator**: implements section 3. Builds on exact decimals (`Decimal` with a precision of at least 60) and parses the `INT`-as-string form for large values.
5. **Verdict logic (zero false positives)**:
   - original errors on a dataset: **ignore** (anything goes);
   - original OK and optimized prints a syntactically invalid program, crashes, times out, or exits non-zero: **defect**;
   - original OK and optimized errors in `bin/minivm`: **defect** (optimizer introduced an error);
   - both OK and results differ by section 3 rules: **defect**;
   - optimized costs more cycles than the original: **warning** only (reported, not a failure);
   - optimizer exceeds 1.0 s wall time: **warning**, and a defect only when above a generous margin (default 3x) so a loaded machine can't cause a false positive.
6. **Minimizer**: delta-debugs a failing program (delete lines, simplify operands) and data (drop rows) so the report is small, and re-verifies determinism before reporting.
7. **Scheduler**: runs cases across a process pool until the deadline, with the curated corpus first and fuzzing after, and prints a summary (cases run, defects, warnings, seed). The seed is fixed by default and can be overridden, so failures reproduce.
8. **Self-verification suite** (under `solution/tests/`): the evaluator must pass the identity optimizer (zero false positives), pass our real optimizer, and **catch every mutant optimizer** in a catalog of deliberately wrong optimizers (drops a filter, changes `NF` to `NL`, drops `NULLEQ`, reorders ties, replaces `HJOIN` NULL handling, unstable sort, pushes `DIV` ahead of its guarding filter, treats a sample-only statistic as a constraint, loses the `1.00` vs `1` group merge, and so on).

### 4.1 As implemented (Phase 1)

Code: `solution/evaluator/`, entry point `cli.py`, wrapper `./evaluate`. Python 3 stdlib only.

- **Case** = program + list of table sets that share one set of declared constraints. The optimizer is shown `bin/minivm --schema` of dataset 0 (constraints plus *its* stats). Original and optimized programs are then run on **every** dataset. Corpus cases add `gen` generated datasets from the same constraints (profiles `empty`, `tiny`, `plain`, `nulls`, `dups`, `edge`, `big`). Fuzz cases use four datasets with different profiles, so the stats the optimizer saw are routinely false for the other datasets.
- **Verdicts**:
  - The original errors on a dataset: that dataset is ignored.
  - The original errors on all datasets: the case is skipped and the optimizer is not called.
  - The original succeeds somewhere and the optimizer crashes, exits non-zero, prints nothing, or exceeds **1.5 s**: defect. A timeout is retried once, so a CPU-contended first attempt can't cause a false positive.
  - The optimized program errors in the VM (including invalid syntax) on a dataset where the original succeeded: defect.
  - The results differ (section 3): defect.
  - Higher cycles than the original are counted in the summary, never a defect.
- **Datasets**: only dataset 0 (the stats source) goes through `--schema`. The other datasets are validated implicitly, because the VM re-checks constraints on load. A dataset the generator got wrong just makes the original error, so it can't produce a defect.
- **Scheduling**: tasks are corpus cases first (handcrafted plus the 8 starter examples), then `--fuzz N` seeded fuzz cases (default 600, seed 20240607). A rolling window of `2 x jobs` futures runs on a `ProcessPoolExecutor` (default `min(8, cpus-1)` workers). New work stops at **105 s** (`--budget`), or once `--max-defects` (default 5) is reached. At **117 s**, workers are terminated and reaped. The pool always shuts down with `cancel_futures=True` and is waited on, and `main()` returns normally (no `os._exit`), so no orphan worker holds stdout/stderr open and no semaphores leak.
- **Speed**: the native `bin/minivm-<os>-<arch>` is called directly, skipping the launcher's `uname`/`xattr` overhead (about 40 ms down to 7 ms per call). If it can't be executed directly, the evaluator falls back to `bin/minivm`. A default run does 703 cases and about 3,200 compared runs in about **24 s** on a 10-core Mac.
- **Diagnostics**: every defect prints `DEFECT [kind] case` plus the first differing row or the error text to stderr. It also saves `original.mini`, `optimized.mini`, `schema.json` and all `data*.json` to a reproduction directory (`--out`, default a temp dir).
- **Not yet implemented**: a delta-debugging minimizer and an example-program mutation fuzzer (planned).
- **Program generator** (`proggen.py`): typed, row-space-aware pipelines over filter, join (`HJOIN`/`NLJOIN`, optional `NULLEQ`, self-joins), compute (every element-wise opcode, `FILL`, `IOTA`), `GROUP`/`GALL` with all aggregates and `GID`, `SORT`/`TOPK`, and `SLICE`. It adds legacy cruft such as unused loads and gather-everything filters, and reuses dead registers to exercise overwrites. About 99% of the generated programs are valid on generated data.
- **Schema fuzzer** (`datagen.random_spec`): 1 to 3 tables with INT/NUM/STR/DATE columns, random `key`, `not_null`, `refs` (including self-references), `check` and `sorted`. The starter `examples/schema.json` is used for about 35% of fuzz cases.
- **Corpus** (`corpus.py`): about 95 handcrafted cases covering every opcode, plus the 8 starter examples. The suite test asserts that every case is effective and that every opcode is covered. Categories: stats vs constraints (max/min/nulls/distinct/sortedness/common values), three-valued logic, sorting and ties, grouping (NULL keys, `1` vs `1.00`, empty `GALL`), arithmetic (128-bit, `WRAP`, guarded division, rounding), strings (`ß`, trailing spaces, multi-byte `LEFT`), dates (including 0001-01-01 and 9999-12-31), column ops, joins, and `p`/`c` key/refs/check/sorted cases.

## 5. Architecture of `./optimize`

> **Design intent (Phase 0).** This section is the plan as written before implementation.
> Items 6.3-6.6 below list passes by intended ROI; the subset actually built, with legality
> arguments and measured effect, is in [5.2](#52-passes-as-implemented-phase-3), and the
> rewrites deliberately **not** built are named at the end of that section.

Contract: `./optimize program.mini schema.json` prints an optimized program on stdout, exits 0, and finishes in under 1 second. If anything goes wrong (parse error, unknown construct, internal error, deadline) it prints the **original program unchanged**. Language: Python 3 standard library only.

```text
program.mini --> Parser --> SSA/DAG IR --> Analyses --> Pass pipeline --> Cost model gate --> Emitter --> stdout
schema.json ---> Schema model (constraints | stats) ----^            ^
                                                                      |
                                                  0.80 s watchdog (fall back to best verified so far)
```

1. **Parser.** Tokenizes lines, handles comments, case-insensitivity, string/date/NUM literals (kept exact as `Decimal`/`int`), sort keys, `NULLEQ`. Rejects unknown syntax by passing the program through unchanged.
2. **SSA/DAG IR.** Registers are renamed so each value has one definition, and instructions become nodes with typed edges. Every column value carries a **row-space** annotation (which base table, which chain of `IDX` filters, `GATHER` permutations, `SORT` orderings), plus a symbolic length. Group sets are first-class values. Node ordering for emission is a topological order that keeps `OUT` last.
3. **Schema model, strictly separated.**
   - `Constraints` (legality): `key`, `not_null`, `refs`, `check`, `sorted`, column types. Only these may justify a rewrite.
   - `Stats` (cost only): `rows`, `nulls`, `distinct`, `min/max`, `avg_bytes`, `common`, `histogram`. Used for cardinality and selectivity estimates, join order, and plan choice. A rewrite must be **correct if the stats were arbitrary**. It may only be *slower* if they are wrong.
4. **Analyses.** Liveness, column-use sets, value-range and nullability (from constraints), uniqueness (from `key`), sortedness (from `sorted` and from prior `SORT`), row-space equivalences, order-sensitivity (section 3), and a **may-error** analysis (which nodes could raise for some row) so we never evaluate a fallible op over rows the original never reached.
5. **Analytical cycle cost estimator.** Mirrors `docs/cycles.md` exactly: per-node formula in terms of row counts and average string bytes from stats; join and group output sizes from `distinct`/`common`/`refs`; filter selectivity from `min/max/histogram/common`; sort and `TOPK` comparison costs from n log n with key-prefix equality estimates. It is validated against `bin/minivm` cycle counts on the examples and fuzz programs (target: within a few percent on cycles, exact on trivial programs). Passes consult it to accept or reject each rewrite; when the estimate is uncertain the rewrite must be a **provable win**, not a bet.
6. **Passes, ordered by expected ROI** (each has a precondition list, an equivalence argument, and an evaluator mutant):
   1. Dead code and dead column elimination (unused `LOAD`/`GATHER`/computations; legacy programs gather every column, so this is the largest and safest win).
   2. Common-subexpression elimination, and `GATHER(GATHER(s,i),j)` fused to `GATHER(s,GATHER(i,j))`; redundant identity gathers.
   3. **Filter pushdown / early filtering (late materialization).** Compute predicates on only the needed columns, `IDX` once, then gather only live columns. Move filters before joins and before wide gathers; combine conjunct filters; order conjuncts cheapest-and-most-selective first by applying the first as `IDX` and later ones on the gathered subset (subject to the may-error rule).
   4. **Join rewrite.** Choose `NLJOIN` vs `HJOIN` by estimated cost; make the smaller side the build/driver where the order rule allows; push filters below joins; eliminate a join whose output columns on the dimension side are unused when `refs` + `not_null` + `key` prove every left row has exactly one match (only for the matching rows, with NULL foreign keys dropped, so it is *not* a no-op unless `not_null` holds or an `IS NOT NULL` filter is kept); reorder multi-join chains by estimated size while restoring order if required.
   5. **Sort optimization.** Drop a `SORT` already satisfied by `sorted`/`key`/earlier sort; drop the sort key tail past a unique key; replace `SORT` + `SLICE` with `TOPK` for small `n` and the reverse for large `n` (cost-based); sort once after filtering and projecting instead of sorting wide data early; sort a narrow key and gather late.
   6. **Group/aggregate rewrite.** `GROUP` on a `key`-covering column set is the identity grouping (replace with `IOTA`-based forms); drop redundant keys functionally determined by another key; share one `GROUP` among aggregates; replace `GID`+`GATHER` patterns; correlated "count of better rows" `NLJOIN` plans replaced by a sort/`GROUP` form only when proven equivalent.
   7. **Expression simplification and strength reduction.** Constant folding; fold `check`-bound and `min/max`-free tautologies only with **constraint** ranges (never stats); `NVL` over a `not_null` column; `IS` vs `EQ` when NULL-free; drop `NULLIFE`/`RTRIM`/`TRIM`/`UPPER` chains that are redundant or can be reordered (apply `LEFT`/`SUBSTR` or length-reducing ops before `UPPER` only when safe given Unicode case mapping, and run string transforms on the deduplicated or filtered rows); `DIV` by literal where `MUL` is exact is **not** assumed equivalent because rounding differs; cheaper operand order for comparisons (cost uses the shorter operand).
   8. **Cost-based plan choice**: each candidate plan fragment is costed; the pipeline keeps the cheapest valid version, with the original as the always-available baseline.
7. **Verification inside the optimizer (cheap).** Structural validity checks on the emitted program (types, register definitions, single `OUT`, limits), and a no-regression guard: if estimated cost of the result is not below the original's, emit the original.
8. **Safety guard: 0.80 s.** A monotonic deadline is checked between passes and inside long loops. On expiry, stop and emit the best valid program produced so far (passes are individually valid transformations, so every intermediate is valid), otherwise the original. A top-level exception handler does the same. Imports and startup stay light so interpreter startup is not a significant part of the budget.

### 5.1 As implemented (Phase 2: infrastructure, no rewrite passes yet)

Code: `solution/optimizer/`, entry `cli.py`, wrapper `./optimize`. Python 3 stdlib only.

```text
program.mini --syntax.parse--> [Instr] --ir.build--> SSA Program --analysis.analyze--> facts
                                                              \--cost.estimate (stats)--> est_cost
   PASSES (empty in Phase 2) --> ir.emit --> re-compile + sanity checks --> stdout
   any exception / Deadline / failed check  ------------------------------> original text verbatim
```

- **`syntax.py`: strict parser.** It holds a signature table for all 57 opcodes, with operand kinds: destination, group destination, register-or-literal (element-wise), column register, group register, literal, int >= 0, int >= 1, `table.column`, sort key, optional `NULLEQ`. It is quote-aware for comments and commas, case-insensitive for opcodes and keywords, and requires at least one register in element-wise instructions. It mirrors VM-verified literal rules: `.5` and `5.` are NUM; `+5`, `1e3` and `#2024-1-5#` are rejected; INT literals must fit 128 bits. Each literal keeps its **source text**, so re-emission never changes NUM scale (`1.00`) or string escapes. Anything else raises `ParseError`, which causes a fallback.
- **`ir.py`: SSA/DAG IR and printer.** Each definition is a fresh `Value`, so overwritten registers are explicit. Each `Node` holds Values plus literal operands, and def-use lists are maintained. Reading a register before it is set, or using a group set where a column is expected (or the reverse), raises `ParseError`. In `HJOIN l, l, ...` the register holds the right-side positions. The printer keeps the original register names where they are unambiguous and uses `name_k` otherwise (collision-free), with one aligned instruction per line. Comments are dropped.
- **`schema.py`: constraints vs stats.** `TableConstraints` holds `key` (which implies not-null and unique), `not_null`, `refs`, `check` (typed bounds) and `sorted`. `TableStats`/`ColumnStats` hold `rows`, `nulls`, `distinct`, `min`/`max`, `avg_bytes`, `common` and `histogram`. Accessors are split into hard facts (`not_null`, `check_bounds`) and estimates (`col_stats`, `rows`). A unit test enforces that `syntax`, `ir`, `analysis` and `cli` never touch stats.
- **`analysis.py`: static facts (constraints and opcode rules only).**
  - **Types:** a set of possible non-NULL types per value.
  - **Nullability:** `LOAD` is nullable unless `not_null`/`key`. `IS`/`ISNULL` are never NULL. `NVL` is nullable only if both operands are. `GSUM`/`GMIN`/`GMAX` are non-NULL only over a `GROUP` of a non-NULL column; `GALL` can be empty.
  - **Row spaces (length classes):** spaces are `table`, `filter` (IDX), `sorted` (same length as its parent), `slice`/`topk`, `join`, `groups` and `one`. Every element-wise op, `OUT`, aggregate and sort key list is checked for provably equal lengths.
  - **Position provenance (`pos_into`):** this makes `GATHER` provably in range for IDX/SORT/TOPK/join/IOTA/GFIRST/GID positions and their compositions.
  - **Error-safety (`may_error` with a reason) for every node:**
    - type errors via type sets;
    - division by a possibly-zero register;
    - INT overflow via bit bounds: 32-bit columns, `check` bounds, literal sizes, `+1` bit for ADD, sum of bits for MUL, plus 22 bits for `GSUM`;
    - NUM overflow via log10 magnitude bounds;
    - the 2^96 INT-meets-NUM rule;
    - `DATEADD` range;
    - unprovable `GATHER` indices;
    - unknown columns.
  - **Output order requirement:** the same dataflow rule as the evaluator (a `SORT`/`TOPK` result reaching `OUT`).
- **`cost.py`: the only stats reader.**
  - **Formulas:** all `docs/cycles.md` formulas, with base 4, per-element bases and string-byte rules (shorter operand for comparisons, none for NVL-like ops, operands plus result otherwise). `SORT` cost is `2n` plus about `n log2 n - 1.25n` merge comparisons times the expected key-comparison cost (later keys weighted by the probability of a tie on earlier keys). `TOPK` cost follows the bounded insertion buffer model, plus shifts. `NLJOIN` is `L*R*(1+bytes) + 2*out`, `HJOIN` is `(L+R)*6 + bytes + 2*out`, and `GROUP`/aggregate costs are per row.
  - **Estimates:** row counts come from `rows`. Selectivity comes from `common` (equality), the histogram (ranges, with repeated bounds handled), min/max, and `distinct` (column vs column). `YEAR(d) = y` is estimated from the date histogram, and month/day/dow use a 1/12, 1/30, 1/7 prior. String transforms (`UPPER`, `RTRIM`, `TRIM`, `NULLIFE`, `LEFT`, `SUBSTR`) are replayed on `common` values. Join output is `L*R*(1-nL)(1-nR)/max(dL,dR)` (plus the NULL pairs under `NULLEQ`). Group counts are the product of key distinct counts, capped at the row count.
  - **Accuracy** (estimate / actual on the stats-source data): the 8 examples land at 0.90 to 1.02. Across 599 fuzz programs the median is 1.04, p10 0.81 and p90 1.58.
- **`cli.py`: safety wrapper.**
  - **Budget:** 0.80 s wall clock from process start, enforced by cooperative `check_deadline()` between stages plus a `SIGALRM` backstop on POSIX. `MINIVM_OPT_BUDGET` overrides it for tests only.
  - **Fallback:** any exception (parse error, unknown construct, deadline, bad or missing schema, failed sanity check) prints the original program verbatim, and the process exits 0.
  - **Sanity checks before printing:** the emitted program is re-parsed and re-analyzed. The OUT arity must be unchanged, the program must stay under 20,000 instructions, and the estimated cost must not regress.
  - **Debug:** `--report` prints per-instruction types, nullability, ordered/position flags, may-error reasons and the estimated total. `MINIVM_OPT_DEBUG=1` explains fallbacks on stderr.
- **Measured:**
  - **Startup:** Python startup is about 26 ms plus about 10 ms of our imports. The optimize work itself is about 2 ms for the 123-line q0004.
  - **Latency:** end to end, median about 50 ms and p95 about 56 ms over 607 programs, with one 126 ms outlier.
  - **Correctness:** `./evaluate ./optimize` finds 0 defects in 703 cases (29.8 s).

### 5.2 Passes as implemented (Phase 3)

Pipeline order (`cli.load_passes`), run in a fixed-point loop of at most 4 rounds:
`dce -> fold -> filters -> latemat -> plans`. Each pass returns a **new** Program built by
`passes/util.rebuild` (emit, re-parse, re-analyze, re-cost), so facts and costs always
describe the code that will be printed.

The loop keeps the cheapest plan seen, snapshotted **as text** at the moment it is
accepted. Passes rewrite the IR in place, so holding a Program object would let a later
pass mutate the plan we meant to keep. (That was a real defect the evaluator caught:
it produced programs where two live values were emitted with the same register name.)
Ties go to the newer plan, since an equal-cost simplification can enable later passes.

| Pass | File | Rewrites |
|---|---|---|
| 1 | `passes/dce.py` | Dead-code elimination (fixpoint), unused `LOAD` removal, and copy propagation of `GATHER` through an identity `IOTA` |
| 2 | `passes/fold.py` | Three-valued-logic and algebraic identities, `check`-bound tautologies, CSE/GVN |
| 3 | `passes/filters.py` | Cost-ordered conjunct staging, filter before `SORT` |
| 4 | `passes/latemat.py` | Gather-chain fusion (late materialization), projection pruning |
| 5 | `passes/plans.py` | `NLJOIN` to `HJOIN`, `SORT`+`SLICE` to `TOPK`, redundant `SORT` removal |

`passes/relocate.py` is the shared primitive: it finds the *boundary* of an element-wise
subgraph and re-emits that subgraph over a different set of rows. Relocation only ever
*removes* rows from an instruction's input, so it cannot introduce an error the original
program would not hit.

**Pass 1 (DCE, copy propagation).** The largest win: legacy programs gather every column
at every stage and output a few. Removing an instruction that might error is sound, because
the spec allows any behavior when the input program errors, and removal can only turn an
erroring program into a working one.

**Pass 2 (folding, simplification, CSE).** Legality notes:
- `x = x` is NULL where x is NULL, so it folds to TRUE only when `not_null`/`key` proves
  x non-NULL. `IS` is never NULL, so `x IS x` always folds.
- `FALSE AND x` is FALSE and `TRUE OR x` is TRUE even for NULL x; `TRUE AND x` is x.
- `IS NULL` becomes `ISNULL`: same result, and `ISNULL` pays no string bytes.
- Arithmetic identities apply to INT only. `MUL n, 1` on a NUM is left alone, because
  NUM keeps its printed scale and the rewrite must not change the spelling of a value.
- `check` bounds give tautologies and contradictions (`q >= 1` where `check` is `[1,10]`),
  but only for non-NULL columns, and never from `stats`.
- A folded comparison becomes `FILL`, whose length operand is rebased to the earliest
  column of the same row space, so the predicate it replaced can die.
- CSE is value numbering over pure ops, normalising symmetric operands (`ADD`, `MUL`,
  `AND`, `OR`, `EQ`, `NE`, `IS`), which also removes duplicate `LOAD`s.

**Pass 3 (filters).** `IDX` over an `AND` tree evaluates every conjunct on every row.
The pass stages the filters instead, ordering conjuncts by `cost / (1 - selectivity)` from
the cost model, composing positions with `GATHER`. Since `AND` is TRUE only when both sides
are TRUE, staged filtering selects exactly the same rows in the same order, and later
conjuncts run on fewer rows. On a synthetic case (cheap INT equality plus an expensive
`UPPER`/`CAT`/`EQ` chain) this is 985 to 273 cycles. The pass also moves a filter from
after a `SORT` to before it, because a stable sort and a filter commute.
**`TOPK` is excluded**: `filter(TOPK_n(X))` keeps a subset of those n rows, while
`TOPK_n(filter(X))` refills the buffer from the survivors, so they select different rows.
A unit test caught this, and three `TOPK`-then-filter cases were added to the evaluator
corpus to close the gap.

**Pass 4 (late materialization).** `GATHER(GATHER(c,k),i)` becomes `GATHER(c, GATHER(k,i))`:
by definition `d[t] = c[k[i[t]]]`. A `GATHER` costs 1 per value produced and pays no string
bytes, so N columns through L stages collapse to one shared composed index per stage plus
one gather per column at the final (smallest) cardinality. Value numbering shares the
composed index and DCE deletes the wide intermediates, which is also projection pruning.
Index validity is preserved: `k` indexes `c` and `i` indexes `k`.

**Pass 5 (plans).**
- `NLJOIN` to `HJOIN` by cost, **never the reverse**. The docs state the two give identical
  results, errors included, so the choice is purely cost. The risks are asymmetric: `HJOIN`
  is linear in `|L| + |R|`, so if the sample understates the data it loses a few cycles on
  tiny inputs, while `NLJOIN` is quadratic and would blow up (the VM allows 10,000 rows per
  table, i.e. up to 1e8 row pairs). A 2x predicted margin is required on top. Measured:
  the one-way rule gives **33.8% fewer cycles with 0 regressions**, while the symmetric
  rule reached 33.4% but made 56 of 3,192 runs slower.
- On build-side selection: MiniVM's `HJOIN` costs 6 plus key bytes *per row of either side*,
  so the cost is symmetric and there is no cheaper build side to choose. Swapping inputs
  would only change the output order (pairs are ordered by left then right position)
  without saving a cycle, so the pass does not do it.
- `SORT` + `SLICE` fused to `TOPK`, which is exact (`TOPK` is defined as the first n of the
  same order, ties included) and gated on a plain cost comparison.
- A `SORT` whose keys are an `ASC NF` prefix of a table's `sorted` columns, read directly
  from that table, becomes `IOTA`: a stable sort of already-ordered rows is the identity.
  Copy propagation and DCE then erase it entirely.

**Results** (see `BENCHMARKS.md`): 30.8% fewer cycles over 316 programs, 0 made slower,
0 mismatches, p95 optimizer latency 61 ms. `./evaluate ./optimize`: 33.8% fewer cycles over
706 cases, 0 defects.

**Not implemented** (candidates, in `PLAN.md` terms): pushing filters *below* a join into
its base tables, join reordering, eliminating a join proven 1-to-1 by `key` + `refs` +
`not_null` when the dimension columns are unused, and `GROUP`-key filter pushdown.

## 6. Folder structure and file inventory

```text
solution/
  optimizer/  evaluator/  tests/  scripts/  docs/  logs/
```

| Path | Origin | Purpose |
|---|---|---|
| `optimize` | starter, **replaced (Phase 2)** | Thin wrapper: `exec python3 "$(dirname "$0")/solution/optimizer/cli.py" "$@"` |
| `evaluate` | starter, **replaced (Phase 1)** | Thin wrapper: `exec python3 "$(dirname "$0")/solution/evaluator/cli.py" "$@"` |
| `bin/minivm` and `bin/minivm-*` | starter | VM launcher and binaries; **git-ignored, never committed** |
| `docs/README.md`, `language.md`, `running.md`, `values.md`, `cycles.md` | starter | VM documentation (untouched) |
| `docs/instructions/*.md` (arithmetic, columns, dates, grouping, joins, logic, sorting, strings, README) | starter | Per-opcode reference (untouched) |
| `examples/schema.json`, `examples/data.json` | starter | Example schema/stats and table data |
| `examples/programs/q0001.mini` ... `q0008.mini` | starter | Example legacy programs (also evaluator corpus cases) |
| `examples/expected/q0001.json` ... `q0008.json` | starter | Expected outputs of the examples |
| `.gitignore` | new (Phase 0) | Keeps `bin/`, binaries, caches, `.DS_Store` out of git |
| `AGENTS.md` | new (Phase 0) | Project rules for AI agents |
| `START_HERE.md` | new (Phase 0) | Entry-point guide |
| `solution/__init__.py`, `solution/tests/__init__.py` | new (Phase 1) | Empty; let `python3 -m unittest solution.tests.test_evaluator` import the tests |
| `solution/docs/ARCHITECTURE.md` | new (Phase 0) | This document |
| `solution/docs/TESTING_GUIDE.md` | new (Phase 1) | How to run the evaluator, its options, and the self-verification suite |
| `solution/logs/session_raw.jsonl` | new (Phase 0, updated through Phase 4) | The complete, unedited raw agent session transcript (every prompt, reply and tool call), copied byte-for-byte from the conversation history file. Not a hand-written summary. |
| `solution/evaluator/cli.py` | new (Phase 1) | Entry point: case building, process-pool scheduler, time budget, verdicts, report, exit codes |
| `solution/evaluator/runner.py` | new (Phase 1) | `bin/minivm` (native binary preferred) and optimizer invocation with timeouts and retry |
| `solution/evaluator/compare.py` | new (Phase 1) | Order-specified dataflow analysis; ordered and multiset comparison with 1e-6 NUM tolerance |
| `solution/evaluator/mini.py` | new (Phase 1) | Quote-aware program line parser and opcode list |
| `solution/evaluator/datagen.py` | new (Phase 1) | Constraint-respecting data generator (7 profiles) and random schema generator |
| `solution/evaluator/proggen.py` | new (Phase 1) | Typed, row-space-aware random program generator |
| `solution/evaluator/corpus.py` | new (Phase 1) | Handcrafted adversarial cases and the starter example programs |
| `solution/tests/test_evaluator.py` | new (Phase 1) | Self-verification: valid optimizers pass, 21 buggy optimizers caught, corpus effectiveness and opcode coverage, comparator and order-analysis unit tests |
| `solution/tests/mutants/mutants.py` | new (Phase 1) | Mock optimizers: 3 valid (identity, reorder when order is unspecified, DCE+rename) and 21 buggy |
| `solution/docs/PLAN.md` | new (Phase 4) | Written plan: SMT-verified rewrites, Cascades/e-graph search, correlated estimation, coverage-guided fuzzing, portfolio + CI |
| `solution/docs/AI_USAGE.md` | new (Phase 4) | AI models and spend (`[TODO]` placeholders for manual entry), workflow, key decisions per phase, what each verification mechanism caught |
| `solution/docs/BENCHMARKS.md` | new (Phase 3) | Generated benchmark report: cycles before/after per suite and program, latency percentiles |
| `solution/evaluator/minimize.py` | not implemented | Delta-debugging of failures; deliberately deferred, see `PLAN.md` section 4 |
| `solution/optimizer/cli.py` | new (Phase 2) | Entry point: 0.80 s budget (cooperative plus SIGALRM), pipeline, sanity checks, verbatim fallback, `--report` |
| `solution/optimizer/syntax.py` | new (Phase 2) | Strict parser: opcode signature table, literal rules, exact literal text |
| `solution/optimizer/ir.py` | new (Phase 2) | SSA/DAG IR (Value/Node/Program), builder, collision-free naming, pretty-printer |
| `solution/optimizer/schema.py` | new (Phase 2) | Schema loader: hard constraints vs stats, kept strictly separate |
| `solution/optimizer/analysis.py` | new (Phase 2) | Types, nullability, row spaces, position provenance, error-safety, output-order requirement |
| `solution/optimizer/cost.py` | new (Phase 2) | Analytical cycle estimator (cycles.md) with stats-based cardinality and selectivity |
| `solution/optimizer/passes/util.py` | new (Phase 3) | rebuild (emit/re-parse/re-analyze), liveness, dead-code sweep |
| `solution/optimizer/passes/relocate.py` | new (Phase 3) | Expression boundary/clone primitive: recompute a subgraph over different rows |
| `solution/optimizer/passes/dce.py` | new (Phase 3) | Pass 1: DCE, unused LOADs, copy propagation |
| `solution/optimizer/passes/fold.py` | new (Phase 3) | Pass 2: constant folding, algebraic and 3VL identities, CSE/GVN |
| `solution/optimizer/passes/filters.py` | new (Phase 3) | Pass 3: cost-ordered conjunct staging, filter before SORT |
| `solution/optimizer/passes/latemat.py` | new (Phase 3) | Pass 4: gather-chain fusion, projection pruning |
| `solution/optimizer/passes/plans.py` | new (Phase 3) | Pass 5: join kind, SORT+SLICE to TOPK, redundant SORT removal |
| `solution/tests/test_optimizer.py` | new (Phase 2, extended Phase 3) | 46 tests: parser (accept/reject/idempotence/literal text), round-trip semantics, analysis facts, cost accuracy, stats isolation, safety wrapper, latency, quick evaluate; plus 25 pass-level tests (DCE/copy propagation, 3VL folding, CSE, filter staging, filter-before-SORT, TOPK exclusion, gather fusion, join kind, sorted-constraint SORT removal) |
| `solution/scripts/check_infra.py` | new (Phase 2) | Round-trip/fallback rate, latency percentiles, estimate-vs-actual over examples and N fuzz programs |
| `solution/scripts/benchmark.py` | new (Phase 3) | Benchmarks examples, 10 synthetic query shapes and N fuzz programs (optimized on one dataset's stats, measured on another); writes BENCHMARKS.md |
| `solution/scripts/quick.py` | new (Phase 3) | Fast per-example before/after cycles with equivalence check |
| `solution/scripts/stress.py` | new (Phase 4) | Latency stress test: 9 worst-case program shapes up to 19,991 instructions over a 40x40 synthetic schema, plus the forced-deadline fallback path |
| `solution/scripts/audit_submission.py` | new (Phase 4) | Strict pre-push audit: 29 checks over binaries (working tree and full history, by extension and content sniff), wrapper permissions and execution, starter files untouched, new files confined to `solution/`, required docs and logs, inventory completeness, git remote/branch/cleanliness |

## 7. Verification that `bin/minivm` runs locally

Run on macOS arm64 (the launcher selected `bin/minivm-macos-aarch64`) with the program from the PDF:

```sh
$ bin/minivm /tmp/big.mini examples/data.json
{"ncols":1,"rows":[["892.43"],["373.82"], ... ],"cycles":136}
```

This yields 26 rows and 136 cycles, matching `docs/README.md`. All eight example programs also run (rows / cycles): q0001 4/13766, q0002 7/3617, q0003 12/8562, q0004 1/18442, q0005 2/5518, q0006 30/6338, q0007 3/2596, q0008 3/1524. These cycle counts are the baseline the optimizer will be benchmarked against.

## 8. Empirical findings and open questions

Confirmed against `bin/minivm` in Phase 1:
- `IDX` on a non-BOOL column is an error (`IDX needs BOOL values, got INT`).
- `GATHER` with a NULL index is an error (`index must be an INT, got NULL`).
- `SLICE n=0` and `TOPK n=0` give empty results. `FILL` accepts NULL, DATE, BOOL and STR literals.
- `NULLEQ` is a separate comma-separated operand (`HJOIN l, r, a, b, NULLEQ`).
- A NUM sum of an INT and NUM prints without forced decimals (`2 + 3.0` can print `"5"`).
- Stored NUM values must be below 1e28 (`2^96-1` is rejected even though its mantissa fits).

Still open:
- Exact precision of `GSUM` when mixing INT and NUM, and range-check behavior near 2^96.
- Whether the work limit can trigger on the optimized plan but not the original (e.g. a large `HJOIN`): the optimizer must not worsen worst-case work.
- Interpreter startup cost for `./optimize` under the 1 s limit: resolved in Phase 2 (about 36 ms including imports).
