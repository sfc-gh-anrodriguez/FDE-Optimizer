# MiniVM Optimizer and Evaluator: Architecture

Source of truth for the VM semantics is `docs/` (starter bundle). This document condenses it for implementers and states the architecture of `./optimize` and `./evaluate`. Items marked **[verify]** are not pinned down by the docs and must be confirmed empirically against `bin/minivm` before any pass relies on them.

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
| `IDX d,s` | ascending positions where BOOL `s` is TRUE (FALSE and NULL dropped) | non-BOOL **[verify]** | 1 per **input** value |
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

**Order MUST be preserved (compare as sequences) when any of these sits in the dependency chain that determines the row order of the `OUT` columns:**

1. `SORT` or `TOPK` whose positions are (transitively) gathered into an `OUT` column. The full order is specified, **including tie order** (the sort is stable, so ties keep input order, and the input order itself may come from a join or earlier sort).
2. The set of rows is itself order-dependent: `SLICE` (or `TOPK`) applied to a column or positions whose order is not otherwise fixed, or a `GMIN`/`GMAX` first-of-equals pick. The multiset of rows selected depends on order, so the upstream order must be kept exactly.

**Order MAY change (compare as multisets / bags) when:**

3. No `SORT`/`TOPK` feeds the output and no order-dependent selection (rule 2) exists. For example, filter-gather, join-gather, group-aggregate without a final sort.
4. A sort never relaxes to bag comparison, even if its keys happen to be tie-free in the data: ties are only considered absent when a `key` constraint proves it, and the evaluator compares sorted outputs as sequences regardless.

Corollaries and derived rules:
- `GROUP` output order is first-appearance order. If the program does not sort afterward, the output order is a bag-level freedom, but group *membership* must be identical.
- Join output order is by `(i, j)`. Swapping join sides or switching to a hash plan with another order is legal only if no downstream order-dependent instruction (rule 1 or 2) exists, or the order is restored by an explicit stable sort on `(i, j)`-equivalent keys.
- The evaluator decides "ordered vs bag" by a static dataflow analysis of the **original** program: if `OUT`'s columns depend on a `SORT`/`TOPK`/`SLICE` position chain, compare sequences. Otherwise compare sorted multisets of canonicalized rows. The analysis is deliberately precise rather than defaulting to "ordered": a program is compared as a bag only when no `SORT`/`TOPK`/`SLICE`/`GMIN`/`GMAX` affects its output, and as a sequence otherwise. Because the spec makes the ordered case exact (stable sort, fully specified ties), strict sequence comparison there cannot produce a false positive.
- Number comparison: INT exact; NUM and the INT/NUM mix within 1e-6 relative (using exact decimals first, falling back to relative-difference compare); STR/DATE/BOOL/NULL exact. Column count (`ncols`) must be equal.

## 4. Architecture of `./evaluate`

Contract: `./evaluate OPTIMIZER` where `OPTIMIZER program.mini schema.json` prints a program. Exit 0 = no defects, non-zero = at least one. Hard budget 2 minutes (internal deadline about 100 s). Uses `bin/minivm`. Language: Python 3 standard library only.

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

## 5. Architecture of `./optimize`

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

## 6. Folder structure and file inventory

```text
solution/
  optimizer/  evaluator/  tests/  scripts/  docs/  logs/
```

| Path | Origin | Purpose |
|---|---|---|
| `optimize` | starter (stub) | Becomes a thin wrapper delegating to `solution/optimizer/` |
| `evaluate` | starter (stub) | Becomes a thin wrapper delegating to `solution/evaluator/` |
| `bin/minivm` and `bin/minivm-*` | starter | VM launcher and binaries; **git-ignored, never committed** |
| `docs/README.md`, `language.md`, `running.md`, `values.md`, `cycles.md` | starter | VM documentation (untouched) |
| `docs/instructions/*.md` (arithmetic, columns, dates, grouping, joins, logic, sorting, strings, README) | starter | Per-opcode reference (untouched) |
| `examples/schema.json`, `examples/data.json` | starter | Example schema/stats and table data |
| `examples/programs/q0001.mini` ... `q0008.mini` | starter | Example legacy programs |
| `examples/expected/q0001.json` ... `q0008.json` | starter | Expected outputs of the examples |
| `.gitignore` | new (Phase 0) | Keeps `bin/`, binaries, caches, `.DS_Store` out of git |
| `AGENTS.md` | new (Phase 0) | Project rules for AI agents |
| `START_HERE.md` | new (Phase 0) | Entry-point guide |
| `solution/docs/ARCHITECTURE.md` | new (Phase 0) | This document |
| `solution/logs/conversation_log.txt` | new (Phase 0) | Prompts and replies per phase |
| `solution/logs/terminal_logs.txt` | new (Phase 0) | Commands and outputs per phase |
| `solution/docs/TESTING_GUIDE.md` | planned | How to run tests, evaluator, benchmarks |
| `solution/docs/PLAN.md` | planned | Written plan for "a few days and unlimited compute" |
| `solution/docs/AI_USAGE.md` | planned | Models used and token/spend estimate |
| `solution/docs/BENCHMARKS.md` | planned | Cycle reductions per program |
| `solution/optimizer/parser.py` | planned | Lexer/parser to AST and back (exact literals) |
| `solution/optimizer/ir.py` | planned | SSA/DAG IR with row-space annotations |
| `solution/optimizer/schema.py` | planned | Constraint model vs stats model (strictly separated) |
| `solution/optimizer/analysis.py` | planned | Liveness, nullability, uniqueness, order-sensitivity, may-error |
| `solution/optimizer/cost.py` | planned | Analytical cycle estimator from `cycles.md` |
| `solution/optimizer/passes/*.py` | planned | One module per pass family (dce, cse, pushdown, joins, sort, group, simplify) |
| `solution/optimizer/emit.py` | planned | IR to program text, validity checks |
| `solution/optimizer/main.py` | planned | Entry point with watchdog and fallback |
| `solution/evaluator/runner.py` | planned | `bin/minivm` wrapper |
| `solution/evaluator/datagen.py` | planned | Constraint-respecting schema/data fuzzer |
| `solution/evaluator/proggen.py` | planned | Typed program generator, templates, mutations |
| `solution/evaluator/corpus.py` | planned | Targeted adversarial cases |
| `solution/evaluator/compare.py` | planned | Order analysis and 1e-6 comparator |
| `solution/evaluator/minimize.py` | planned | Delta-debugging of failures |
| `solution/evaluator/main.py` | planned | Scheduler, verdicts, exit codes |
| `solution/tests/test_*.py` | planned | Unit tests |
| `solution/tests/mutants/` | planned | Deliberately wrong optimizers the evaluator must catch |
| `solution/scripts/bench.py` | planned | Cycles before/after on examples and fuzz programs |
| `solution/scripts/audit.py` | planned | Pre-submission audit: no binaries, wrappers run, time limits, logs present |

## 7. Verification that `bin/minivm` runs locally

Run on macOS arm64 (the launcher selected `bin/minivm-macos-aarch64`) with the program from the PDF:

```sh
$ bin/minivm /tmp/big.mini examples/data.json
{"ncols":1,"rows":[["892.43"],["373.82"], ... ],"cycles":136}
```

This yields 26 rows and 136 cycles, matching `docs/README.md`. All eight example programs also run (rows / cycles): q0001 4/13766, q0002 7/3617, q0003 12/8562, q0004 1/18442, q0005 2/5518, q0006 30/6338, q0007 3/2596, q0008 3/1524. These cycle counts are the baseline the optimizer will be benchmarked against.

## 8. Open questions for Phase 1 (to resolve empirically)

- `IDX` on a non-BOOL column, `GATHER` with NULL or negative indices, `SLICE n=0`, `TOPK n=0`, `FILL` with a NULL literal: confirm behavior.
- Exact precision of `GSUM` when mixing INT and NUM, and range-check behavior near 2^96.
- Whether the work limit can trigger on the optimized plan but not the original (e.g. a large `HJOIN`): the optimizer must not worsen worst-case work.
- Interpreter startup cost for `./optimize` under the 1 s limit.
