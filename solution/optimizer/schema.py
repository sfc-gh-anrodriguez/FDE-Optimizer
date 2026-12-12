"""Schema loader with a strict split between hard constraints and stats.

`Constraints` hold for EVERY dataset with this schema and may justify rewrites.
`Stats` describe only the sample the schema was taken from: they may steer cost
estimates and plan choice, never legality. Nothing in analysis.py reads Stats.
"""
import datetime
import json
from decimal import Decimal


def _lower_list(xs):
    return [x.lower() for x in xs or []]


class Column:
    __slots__ = ("name", "type")

    def __init__(self, name, typ):
        self.name, self.type = name, typ


class TableConstraints:
    def __init__(self, d, cols):
        self.key = _lower_list(d.get("key"))
        self.not_null = set(_lower_list(d.get("not_null"))) | set(self.key)
        self.refs = {k.lower(): tuple(v.lower().split(".", 1)) for k, v in (d.get("refs") or {}).items()}
        self.sorted = _lower_list(d.get("sorted"))
        self.check = {}
        for c, (lo, hi) in (d.get("check") or {}).items():
            typ = cols[c.lower()].type if c.lower() in cols else None
            self.check[c.lower()] = (_conv(lo, typ), _conv(hi, typ))

    def is_unique(self, colset):
        """True if the column set contains the whole key (so rows are distinct on it)."""
        return bool(self.key) and set(self.key) <= set(c.lower() for c in colset)


class ColumnStats:
    __slots__ = ("nulls", "distinct", "min", "max", "avg_bytes", "common", "histogram")

    def __init__(self, d, typ):
        self.nulls = d.get("nulls", 0)
        self.distinct = d.get("distinct", 0)
        self.min = _conv(d.get("min"), typ)
        self.max = _conv(d.get("max"), typ)
        self.avg_bytes = float(d.get("avg_bytes", 0) or 0)
        self.common = [(_conv(v, typ), n) for v, n in d.get("common", [])]
        self.histogram = [_conv(v, typ) for v in d.get("histogram", [])]


class TableStats:
    def __init__(self, d, cols):
        self.rows = (d or {}).get("rows", 0)
        self.columns = {}
        for c, cs in ((d or {}).get("columns") or {}).items():
            typ = cols[c.lower()].type if c.lower() in cols else None
            self.columns[c.lower()] = ColumnStats(cs, typ)


class Table:
    def __init__(self, name, d):
        self.name = name
        self.columns = {}
        for c in d.get("columns", []):
            self.columns[c["name"].lower()] = Column(c["name"], c["type"])
        self.constraints = TableConstraints(d, self.columns)
        self.stats = TableStats(d.get("stats"), self.columns)


class Schema:
    def __init__(self, d):
        self.tables = {t.lower(): Table(t, td) for t, td in d.items()}

    def column(self, table, col):
        t = self.tables.get(table.lower())
        if t is None:
            return None, None
        return t, t.columns.get(col.lower())

    # ---- hard facts (legal to use for rewrites)
    def not_null(self, table, col):
        t = self.tables.get(table.lower())
        return bool(t) and col.lower() in t.constraints.not_null

    def check_bounds(self, table, col):
        t = self.tables.get(table.lower())
        return t.constraints.check.get(col.lower()) if t else None

    # ---- estimates only
    def col_stats(self, table, col):
        t = self.tables.get(table.lower())
        return t.stats.columns.get(col.lower()) if t else None

    def rows(self, table):
        t = self.tables.get(table.lower())
        return t.stats.rows if t else 0


def _conv(v, typ):
    if v is None:
        return None
    if typ == "NUM" or (typ == "INT" and isinstance(v, str) and "." in v):
        return Decimal(str(v))
    if typ == "INT":
        return int(v)
    if typ == "DATE":
        try:
            return datetime.date.fromisoformat(v)
        except (TypeError, ValueError):
            return None
    return v


def load(path):
    with open(path, encoding="utf-8") as f:
        return Schema(json.load(f))
