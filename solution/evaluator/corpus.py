"""Targeted, handcrafted adversarial cases.

Each case: name, program text, datasets (table sets that all satisfy the SAME declared
constraints but have very different stats). The optimizer is shown the schema (constraints +
stats) of datasets[0] only; the original and optimized programs are then compared on every
dataset (plus `gen` extra constraint-respecting generated ones). An optimizer that trusts
stats of datasets[0] instead of declared constraints therefore gets caught.
"""
import json
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def tb(cols, rows, **cons):
    d = {"columns": [{"name": c.split(":")[0], "type": c.split(":")[1]} for c in cols]}
    d.update(cons)
    d["rows"] = rows
    return d


N = None
T_COLS = ["a:INT", "b:INT", "s:STR", "d:DATE", "n:NUM"]
T0 = [[1, 10, "open", "2024-01-05", "1.50"], [2, 20, "closed", "2024-02-10", "2.25"],
      [3, 30, "shipped", "2024-03-15", "3.00"], [4, 40, "Open", "2024-04-20", "4.75"],
      [5, 50, "closed ", "2024-05-25", "5.10"]]
T1 = [[N, 0, N, N, N], [100000, 0, "", "2023-12-31", "1.0"], [100000, -7, "  x ", "2024-02-29", "1.00"],
      [7, 0, "ß", "2022-06-15", "-3.5"], [7, 3, "Zoë ", "2024-01-31", "-3.50"],
      [-5, 3, "AB", "2023-03-01", "0"], [2147483647, -2147483648, "ab", "2024-12-31", "99999.999"],
      [N, 3, "ab ", "2024-01-01", N], [0, N, "Ab", "2020-02-29", "2.5"], [7, 0, "ß", "2022-06-15", "-3.5"]]
T3 = [[N] * 5, [N] * 5, [N] * 5]
T4 = [[1, 1, "a", "2024-06-01", "1"]]
T5 = [[1, 1, "a", "0001-01-01", "1"], [2, 2, "b", "9999-12-31", "2"], [3, 0, "c", "2024-02-29", "3"],
      [4, 0, "d", "1970-01-01", "4"]]


def tsets(rows_list, cols=T_COLS, name="t", **cons):
    return [{name: tb(cols, rows, **cons)} for rows in rows_list]


STD = tsets([T0, T1, [], T3, T4])

P_COLS = ["id:INT", "name:STR", "w:NUM"]
C_COLS = ["cid:INT", "pid:INT", "q:INT"]
PC_P = dict(key=["id"], not_null=["name"], check={"w": [0, 100]})
PC_C = dict(key=["cid"], refs={"pid": "p.id"}, not_null=["q"], check={"q": [1, 10]}, sorted=["cid"])


def pc(p_rows, c_rows):
    return {"p": tb(P_COLS, p_rows, **PC_P), "c": tb(C_COLS, c_rows, **PC_C)}


PC_SETS = [
    pc([[1, "alpha", "10.5"], [2, "beta", "20"], [3, "gamma", "30.25"]],
       [[1, 1, 2], [2, 1, 5], [3, 2, 5], [4, 3, 1], [5, 2, 3]]),
    pc([[10, "x", N], [11, "Y ", "100"], [12, "", "0"], [13, "alpha", "10.50"], [14, "y", "50.0"]],
       [[1, N, 10], [2, 10, 10], [3, 10, 1], [4, N, 7], [5, 12, 9], [6, 12, 9], [7, 14, 10]]),
    pc([], []),
    pc([[1, "solo", "1"]], []),
    pc([[1, "solo", "1"], [2, "duo", "2"]], [[1, 1, 1], [2, 1, 1], [3, 1, 1], [4, 2, 1]]),
]

CASES = []


def case(name, prog, datasets=None, gen=3):
    CASES.append(dict(name=name, prog=prog.strip() + "\n", datasets=datasets if datasets is not None else STD, gen=gen))


# ---------------------------------------------------------------- stats vs constraints
case("stats_max_filter", """
LOAD a, t.a
GT m, a, 100
IDX i, m
GATHER x, a, i
OUT x""")
case("stats_min_filter_lt", """
LOAD a, t.a
LT m, a, 0
IDX i, m
GATHER x, a, i
OUT x""")
case("stats_nulls_isnull", """
LOAD a, t.a
LOAD b, t.b
ISNULL z, a
IDX i, z
GATHER x, b, i
OUT x""")
case("stats_nulls_nvl", """
LOAD a, t.a
NVL x, a, -1
OUT x""")
case("stats_nulls_isnot", """
LOAD s, t.s
ISNULL z, s
NOT w, z
IDX i, w
GATHER x, s, i
OUT x""")
case("stats_distinct_group", """
LOAD a, t.a
GROUP g, a
GCOUNT n, g
GFIRST f, g
GATHER k, a, f
OUT k, n""")
case("stats_distinct_join", """
LOAD a, t.a
LOAD b, t.b
HJOIN l, r, a, b
GATHER x, a, l
GATHER y, b, r
OUT x, y""")
case("stats_sorted_assumption", """
LOAD b, t.b
LOAD a, t.a
SORT p, b ASC NF
GATHER x, a, p
GATHER y, b, p
OUT x, y""")
case("stats_common_value_filter", """
LOAD s, t.s
EQ m, s, 'closed'
IDX i, m
GATHER x, s, i
OUT x""")
case("stats_empty_table_group", """
LOAD a, t.a
GROUP g, a
GCOUNT n, g
OUT n""")

# ---------------------------------------------------------------- three-valued logic and NULLs
case("eq_self_null", """
LOAD a, t.a
EQ m, a, a
IDX i, m
GATHER x, a, i
OUT x""")
case("not_and_3vl", """
LOAD a, t.a
LOAD b, t.b
GT x, a, 2
LT y, b, 5
AND z, x, y
NOT w, z
OR o, x, y
OUT x, y, z, w, o""")
case("not_and_filter", """
LOAD a, t.a
LOAD b, t.b
GT x, a, 2
LT y, b, 5
AND z, x, y
NOT w, z
IDX i, w
GATHER r, a, i
OUT r""")
case("is_vs_eq", """
LOAD a, t.a
LOAD b, t.b
IS x, a, b
EQ y, a, b
NE z, a, b
LE u, a, b
GE v, a, b
OUT x, y, z, u, v""")
case("nvl_if_nullif", """
LOAD a, t.a
LOAD b, t.b
LOAD s, t.s
NVL x, a, b
GT c, a, 3
IF y, c, a, b
NULLIF z, a, b
NULLIFE w, s
OUT x, y, z, w""")
case("if_null_cond", """
LOAD a, t.a
GT c, a, 5
IF y, c, 'big', 'small'
OUT y""")
case("or_filter_null", """
LOAD a, t.a
LOAD b, t.b
GT x, a, 2
EQ y, b, 0
OR m, x, y
IDX i, m
GATHER r, a, i
GATHER q, b, i
OUT r, q""")
case("filter_chain", """
LOAD a, t.a
LOAD b, t.b
LOAD s, t.s
GT m, a, 0
IDX i, m
GATHER a2, a, i
GATHER b2, b, i
GATHER s2, s, i
NE m2, b2, 0
IDX j, m2
GATHER a3, a2, j
GATHER s3, s2, j
OUT a3, s3""")
case("filter_and_range", """
LOAD a, t.a
GE m1, a, 2
LE m2, a, 7
AND m, m1, m2
IDX i, m
GATHER x, a, i
OUT x""")
case("cmp_int_num", """
LOAD a, t.a
LOAD n, t.n
EQ x, a, n
LT y, n, a
GE z, n, 1
OUT x, y, z""")
case("isnull_notnull_mix", """
LOAD a, t.a
LOAD n, t.n
ISNULL x, a
ISNULL y, n
AND z, x, y
OUT x, y, z""")

# ---------------------------------------------------------------- sorting
case("sort_nf_nl", """
LOAD a, t.a
LOAD b, t.b
SORT p, a DESC NL, b ASC NF
GATHER x, a, p
GATHER y, b, p
OUT x, y""")
case("sort_asc_nl_desc_nf", """
LOAD a, t.a
LOAD b, t.b
SORT p, a ASC NL, b DESC NF
GATHER x, a, p
GATHER y, b, p
OUT x, y""")
case("sort_ties_stable", """
LOAD a, t.a
LOAD b, t.b
SORT p, b ASC NF
GATHER x, a, p
OUT x""")
case("sort_strings", """
LOAD s, t.s
LOAD a, t.a
SORT p, s DESC NF
GATHER x, s, p
GATHER y, a, p
OUT x, y""")
case("sort_num_dates", """
LOAD n, t.n
LOAD d, t.d
LOAD a, t.a
SORT p, n ASC NL, d DESC NL
GATHER x, n, p
GATHER y, d, p
GATHER z, a, p
OUT x, y, z""")
case("topk_ties", """
LOAD a, t.a
LOAD b, t.b
TOPK p, 3, b ASC NL
GATHER x, a, p
GATHER y, b, p
OUT x, y""")
case("topk_zero", """
LOAD a, t.a
TOPK p, 0, a ASC NL
GATHER x, a, p
OUT x""")
case("topk_large", """
LOAD a, t.a
LOAD b, t.b
TOPK p, 1000, a DESC NL, b ASC NF
GATHER x, a, p
GATHER y, b, p
OUT x, y""")
case("topk_then_filter", """
LOAD a, t.a
LOAD b, t.b
TOPK p, 3, b ASC NL, a ASC NF
GATHER sa, a, p
GATHER sb, b, p
GE m, sa, 2
IDX w, m
GATHER x, sa, w
GATHER y, sb, w
OUT x, y""")
case("topk_then_filter_then_slice", """
LOAD a, t.a
LOAD b, t.b
TOPK p, 4, a DESC NL
GATHER sa, a, p
GATHER sb, b, p
ISNULL z, sa
NOT nz, z
IDX w, nz
GATHER x, sa, w
SLICE k, x, 2
OUT k""")
case("sort_then_filter_then_topk", """
LOAD a, t.a
LOAD b, t.b
SORT p, b ASC NL, a ASC NF
GATHER sa, a, p
GATHER sb, b, p
GE m, sb, 3
IDX w, m
GATHER x, sa, w
TOPK q, 2, x ASC NL
GATHER o, x, q
OUT o""")
case("sort_then_slice", """
LOAD a, t.a
LOAD b, t.b
SORT p, b DESC NL, a ASC NL
SLICE q, p, 2
GATHER x, a, q
GATHER y, b, q
OUT x, y""")
case("slice_unsorted", """
LOAD a, t.a
SLICE x, a, 3
OUT x""")
case("slice_after_filter", """
LOAD a, t.a
GT m, a, 1
IDX i, m
GATHER x, a, i
SLICE y, x, 2
OUT y""")
case("double_sort", """
LOAD a, t.a
LOAD b, t.b
SORT p, b ASC NL
GATHER a2, a, p
GATHER b2, b, p
SORT q, a2 DESC NL
GATHER x, a2, q
GATHER y, b2, q
OUT x, y""")
case("sort_perm_compose", """
LOAD a, t.a
SORT p, a ASC NL
GATHER b, a, p
SORT q, b DESC NL
GATHER c, b, q
GATHER d, p, q
OUT c, d""")
case("sort_after_filter", """
LOAD a, t.a
LOAD s, t.s
GT m, a, 0
IDX i, m
GATHER a2, a, i
GATHER s2, s, i
SORT p, s ASC NF, a DESC NL
GATHER x, a2, p
GATHER y, s2, p
OUT x, y""")

# ---------------------------------------------------------------- grouping
case("group_nulls", """
LOAD s, t.s
GROUP g, s
GFIRST f, g
GATHER k, s, f
GCOUNT n, g
OUT k, n""")
case("group_num_scale", """
LOAD n, t.n
GROUP g, n
GFIRST f, g
GATHER k, n, f
GCOUNT c, g
GMIN lo, g, n
GMAX hi, g, n
OUT k, c, lo, hi""")
case("group_int_num_mix", """
LOAD a, t.a
LOAD n, t.n
GROUP g, a
GFIRST f, g
GATHER k, a, f
GSUM sn, g, n
GSUM sa, g, a
GCOUNTV cv, g, n
OUT k, sn, sa, cv""")
case("gall_aggregates", """
LOAD a, t.a
GALL g, a
GCOUNT c, g
GSUM s, g, a
GMIN lo, g, a
GMAX hi, g, a
GFIRST f, g
GCOUNTV v, g, a
OUT c, s, lo, hi, f, v""")
case("group_gid", """
LOAD a, t.a
GROUP g, a
GID d, g
OUT d""")
case("group_two_keys", """
LOAD a, t.a
LOAD b, t.b
GROUP g, a, b
GFIRST f, g
GATHER x, a, f
GATHER y, b, f
GCOUNT n, g
OUT x, y, n""")
case("group_sum_by", """
LOAD a, t.a
LOAD b, t.b
GROUP g, b
GFIRST f, g
GATHER k, b, f
GSUM s, g, a
GMAX m, g, a
OUT k, s, m""")
case("group_str_minmax", """
LOAD s, t.s
LOAD a, t.a
GROUP g, a
GFIRST f, g
GATHER k, a, f
GMIN lo, g, s
GMAX hi, g, s
OUT k, lo, hi""")
case("group_normalised_ordered", """
LOAD s, t.s
LOAD a, t.a
NULLIFE xk, s
RTRIM kt, xk
UPPER k, kt
GROUP g, k
GMIN rep, g, xk
GCOUNT c, g
GSUM tot, g, a
LEFT sl, rep, 10
RTRIM st, sl
UPPER sk, st
SORT q, c DESC NL, sk ASC NF
GATHER o1, rep, q
GATHER o2, c, q
GATHER o3, tot, q
OUT o1, o2, o3""")
case("group_after_filter_sorted_by_count", """
LOAD b, t.b
LOAD a, t.a
GE m, a, 0
IDX i, m
GATHER b2, b, i
GROUP g, b2
GFIRST f, g
GATHER k, b2, f
GCOUNT c, g
SORT p, c DESC NL, k ASC NF
GATHER x, k, p
GATHER y, c, p
OUT x, y""")

# ---------------------------------------------------------------- arithmetic, errors, precision
case("div_guarded_by_filter", """
LOAD a, t.a
LOAD b, t.b
NE m, b, 0
IDX i, m
GATHER a2, a, i
GATHER b2, b, i
IDIV q, a2, b2
MOD r, a2, b2
DIV d, a2, b2
OUT q, r, d""")
case("div_null_divisor", """
LOAD a, t.a
LOAD b, t.b
GT m, b, 5
IDX i, m
GATHER a2, a, i
GATHER b2, b, i
DIV d, a2, b2
OUT d""")
case("type_err_guarded", """
LOAD s, t.s
ISNULL n, s
IDX i, n
GATHER s2, s, i
ADD x, s2, 1
OUT x""")
case("str_cmp_type_guarded", """
LOAD a, t.a
LOAD s, t.s
GT m, a, 1000000
IDX i, m
GATHER s2, s, i
GATHER a2, a, i
LT z, s2, a2
OUT z""")
case("arith_big_int", """
LOAD a, t.a
MUL b, a, a
MUL c, b, b
ADD d, c, c
NEG e, d
OUT c, d, e""")
case("wrap_mul", """
LOAD a, t.a
MUL b, a, 65536
WRAP c, b
WRAP w, a
OUT c, w""")
case("num_precision", """
LOAD a, t.a
LOAD n, t.n
DIV x, a, 3
DIV y, n, 7
MUL z, n, n
ADD w, a, n
SUB u, n, a
TRUNC t, n
OUT x, y, z, w, u, t""")
case("idiv_mod_sign", """
LOAD a, t.a
LOAD b, t.b
IDIV x, a, -3
MOD y, a, -3
MOD z, b, 4
IDIV w, b, 4
OUT x, y, z, w""")
case("trunc_neg", """
LOAD n, t.n
TRUNC x, n
NEG y, n
OUT x, y""")
case("literal_arith", """
LOAD a, t.a
ADD x, a, 0
MUL y, a, 1
SUB z, a, 0
ADD w, 0, a
OUT x, y, z, w""")

# ---------------------------------------------------------------- strings and dates
case("str_ops", """
LOAD s, t.s
UPPER u, s
TRIM t, s
RTRIM r, s
LEFT l, s, 2
SUBSTR b, s, 2, 3
LEN n, s
CAT c, s, '!'
OUT u, t, r, l, b, n, c""")
case("str_cat_null_len", """
LOAD s, t.s
LOAD a, t.a
CAT c, s, s
LEN n, c
CAT d, 'x', s
OUT c, n, d""")
case("str_cmp_spaces", """
LOAD s, t.s
EQ a, s, 'ab'
EQ b, s, 'ab '
LT c, s, 'ab'
GT d, s, 'AB'
IS e, s, 'ab'
NE f, s, ''
OUT a, b, c, d, e, f""")
case("str_trim_chain_filter", """
LOAD s, t.s
TRIM t, s
EQ m, t, 'ab'
IDX i, m
GATHER x, s, i
OUT x""")
case("str_upper_filter", """
LOAD s, t.s
UPPER u, s
EQ m, u, 'AB'
IDX i, m
GATHER x, s, i
OUT x""")
case("str_left_multibyte", """
LOAD s, t.s
LEFT l, s, 3
SUBSTR b, s, 3, 1
UPPER u, l
LEN n, u
OUT l, b, u, n""")
case("str_nullife_group", """
LOAD s, t.s
NULLIFE x, s
GROUP g, x
GFIRST f, g
GATHER k, x, f
GCOUNT n, g
OUT k, n""")
case("date_ops", """
LOAD d, t.d
YEAR y, d
MONTH m, d
DAY dd, d
DOW w, d
DATEADD a, d, 0
DATEADD b, d, -7
DATEDIFF c, d, #2024-01-01#
OUT y, m, dd, w, a, b, c""")
case("date_filter_year", """
LOAD d, t.d
LOAD a, t.a
YEAR y, d
EQ m, y, 2024
IDX i, m
GATHER x, a, i
OUT x""")
case("date_cmp_sort", """
LOAD d, t.d
LOAD a, t.a
GE m, d, #2023-01-01#
IDX i, m
GATHER d2, d, i
GATHER a2, a, i
SORT p, d2 DESC NL, a2 ASC NL
GATHER x, d2, p
GATHER y, a2, p
OUT x, y""")
case("date_edges", """
LOAD d, t.d
YEAR y, d
DOW w, d
DATEADD a, d, 0
DATEDIFF c, d, #0001-01-01#
LT m, d, #1970-01-01#
OUT y, w, a, c, m""", datasets=[{"t": tb(T_COLS, T5)}, {"t": tb(T_COLS, T5[:2])}, {"t": tb(T_COLS, [])}])

# ---------------------------------------------------------------- column ops
case("fill_iota_idx", """
LOAD a, t.a
IOTA i, a
FILL f, 7.50, a
GT m, i, 1
IDX j, m
GATHER x, f, j
GATHER y, i, j
OUT x, y""")
case("fill_str_null", """
LOAD a, t.a
FILL f, 'k', a
FILL g, NULL, a
FILL h, #2024-02-29#, a
FILL v, TRUE, a
OUT f, g, h, v""")
case("gather_dup_reorder", """
LOAD a, t.a
IOTA i, a
SORT p, a DESC NL
GATHER q, i, p
GATHER x, a, q
OUT x, q""")
case("idx_notnull_bool", """
LOAD a, t.a
GT m, a, 3
NOT n, m
IDX i, n
GATHER x, a, i
OUT x""")
case("out_same_twice", """
LOAD a, t.a
OUT a, a""")
case("dead_code", """
LOAD a, t.a
LOAD b, t.b
LOAD s, t.s
ADD x, a, b
UPPER u, s
GATHER y, a, a
OUT a""", datasets=[{"t": tb(T_COLS, [[1, 1, "a", "2024-06-01", "1"], [0, 1, "b", "2024-06-02", "2"]])},
                    {"t": tb(T_COLS, [[2147483647, 1, "a", "2024-06-01", "1"], [0, 0, N, N, N]])}])
case("register_overwrite", """
LOAD a, t.a
LOAD b, t.b
ADD a, a, 1
GT m, a, 3
IDX b, m
GATHER a, a, b
OUT a""")

# ---------------------------------------------------------------- joins on t
case("self_join_nljoin", """
LOAD a, t.a
LOAD b, t.b
NLJOIN l, r, a, a
GATHER x, b, l
GATHER y, b, r
OUT x, y""")
case("self_join_nulleq", """
LOAD a, t.a
LOAD b, t.b
HJOIN l, r, a, a, NULLEQ
GATHER x, b, l
GATHER y, b, r
OUT x, y""")
case("nljoin_nulleq", """
LOAD a, t.a
LOAD b, t.b
NLJOIN l, r, b, b, NULLEQ
GATHER x, a, l
GATHER y, a, r
OUT x, y""")
case("hjoin_str_keys", """
LOAD s, t.s
LOAD a, t.a
HJOIN l, r, s, s
GATHER x, a, l
GATHER y, a, r
OUT x, y""")
case("join_int_num_keys", """
LOAD a, t.a
LOAD n, t.n
HJOIN l, r, a, n
GATHER x, a, l
GATHER y, n, r
OUT x, y""")
case("join_same_reg", """
LOAD a, t.a
LOAD b, t.b
HJOIN l, l, a, b
GATHER x, b, l
OUT x""")
case("join_ordered_sort", """
LOAD a, t.a
LOAD b, t.b
HJOIN l, r, a, b
GATHER x, a, l
GATHER y, b, r
SORT p, x ASC NL, y DESC NL
GATHER u, x, p
GATHER v, y, p
OUT u, v""")
case("join_multikey_via_filter", """
LOAD a, t.a
LOAD b, t.b
LOAD s, t.s
HJOIN l, r, a, a
GATHER b1, b, l
GATHER b2, b, r
GATHER s1, s, l
GATHER s2, s, r
EQ m, b1, b2
IDX i, m
GATHER x, s1, i
GATHER y, s2, i
OUT x, y""")
case("join_then_group", """
LOAD a, t.a
LOAD b, t.b
HJOIN l, r, a, b
GATHER x, a, l
GROUP g, x
GFIRST f, g
GATHER k, x, f
GCOUNT n, g
OUT k, n""")
case("correlated_better_rows", """
LOAD b, t.b
LOAD a, t.a
NLJOIN l, r, b, b
GATHER x, a, l
GATHER y, a, r
LT m, y, x
IDX i, m
GATHER l2, l, i
GROUP g, l2
GFIRST f, g
GATHER k, l2, f
GCOUNT n, g
OUT k, n""")

# ---------------------------------------------------------------- constraint-aware (p, c)
PCD = PC_SETS
case("fk_join_unused_dim", """
LOAD pid, c.pid
LOAD id, p.id
HJOIN l, r, pid, id
LOAD cid, c.cid
GATHER x, cid, l
OUT x""", datasets=PCD)
case("fk_join_dim_cols", """
LOAD pid, c.pid
LOAD id, p.id
LOAD nm, p.name
LOAD cid, c.cid
HJOIN l, r, pid, id
GATHER x, cid, l
GATHER y, nm, r
OUT x, y""", datasets=PCD)
case("fk_join_nljoin_sorted", """
LOAD pid, c.pid
LOAD id, p.id
LOAD nm, p.name
LOAD cid, c.cid
NLJOIN l, r, pid, id
GATHER x, cid, l
GATHER y, nm, r
SORT s, y ASC NF, x ASC NF
GATHER u, y, s
GATHER v, x, s
OUT u, v""", datasets=PCD)
case("fk_check_filter", """
LOAD q, c.q
LOAD cid, c.cid
GT m, q, 7
IDX i, m
GATHER x, cid, i
OUT x""", datasets=PCD)
case("fk_check_tautology", """
LOAD q, c.q
LOAD cid, c.cid
GE m, q, 1
LE m2, q, 10
AND mm, m, m2
IDX i, mm
GATHER x, cid, i
OUT x""", datasets=PCD)
case("sorted_constraint_sort", """
LOAD cid, c.cid
LOAD q, c.q
SORT p, cid ASC NF
GATHER x, cid, p
GATHER y, q, p
OUT x, y""", datasets=PCD)
case("key_group_identity", """
LOAD id, p.id
GROUP g, id
GCOUNT n, g
GFIRST f, g
GATHER k, id, f
OUT k, n""", datasets=PCD)
case("fk_nulleq_self", """
LOAD pid, c.pid
LOAD cid, c.cid
NLJOIN l, r, pid, pid, NULLEQ
GATHER x, cid, l
GATHER y, cid, r
OUT x, y""", datasets=PCD)
case("fk_sum_per_parent", """
LOAD pid, c.pid
LOAD id, p.id
LOAD q, c.q
LOAD nm, p.name
HJOIN l, r, pid, id
GATHER qq, q, l
GATHER nn, nm, r
GROUP g, nn
GFIRST f, g
GATHER k, nn, f
GSUM s, g, qq
SORT p, s DESC NL, k ASC NF
GATHER o1, k, p
GATHER o2, s, p
OUT o1, o2""", datasets=PCD)
case("fk_children_per_parent", """
LOAD pid, c.pid
LOAD id, p.id
HJOIN l, r, id, pid
GROUP g, l
GCOUNT n, g
GFIRST f, g
GATHER k, id, f
OUT k, n""", datasets=PCD)
case("fk_filter_after_join", """
LOAD pid, c.pid
LOAD id, p.id
LOAD w, p.w
LOAD q, c.q
HJOIN l, r, pid, id
GATHER qq, q, l
GATHER ww, w, r
GT m, ww, 15
GE m2, qq, 2
AND mm, m, m2
IDX i, mm
GATHER x, qq, i
GATHER y, ww, i
OUT x, y""", datasets=PCD)
case("fk_count_distinct_parents", """
LOAD pid, c.pid
GROUP g, pid
GCOUNT n, g
GFIRST f, g
GATHER k, pid, f
SORT p, n DESC NL, k ASC NF
GATHER a, k, p
GATHER b, n, p
OUT a, b""", datasets=PCD)


# ---------------------------------------------------------------- the starter example programs
def example_cases():
    ex = os.path.join(ROOT, "examples")
    data_path = os.path.join(ex, "data.json")
    progs = os.path.join(ex, "programs")
    if not (os.path.exists(data_path) and os.path.isdir(progs)):
        return []
    with open(data_path) as f:
        data = json.load(f)
    out = []
    for fn in sorted(os.listdir(progs)):
        if fn.endswith(".mini"):
            with open(os.path.join(progs, fn)) as f:
                out.append(dict(name="example_" + fn[:-5], prog=f.read(), datasets=[data], gen=5))
    return out


def all_cases():
    return list(CASES) + example_cases()
