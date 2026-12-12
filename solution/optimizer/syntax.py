"""Strict MiniVM lexer/parser: program text -> list of Instr (AST).

Anything outside the documented syntax raises ParseError; the CLI then falls back to
printing the original program verbatim. Literal operands keep their source text so
re-emission can never change a value's spelling (e.g. NUM scale `1.0` vs `1.00`).
"""
import datetime
import re
from decimal import Decimal

KEYWORDS = {"NULL", "TRUE", "FALSE", "ASC", "DESC", "NF", "NL", "NULLEQ"}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_COLREF = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)$")
_NUMBER = re.compile(r"^-?(\d+(\.\d*)?|\.\d+)$")
_DATE = re.compile(r"^#(\d{4})-(\d{2})-(\d{2})#$")
_UINT = re.compile(r"^\d+$")

MAX_INSTRUCTIONS = 20000


class ParseError(Exception):
    pass


class Lit:
    """A literal operand. kind in INT NUM STR DATE BOOL NULL; text is the exact source spelling."""
    __slots__ = ("kind", "value", "text")

    def __init__(self, kind, value, text):
        self.kind, self.value, self.text = kind, value, text

    def __repr__(self):
        return "Lit(%s,%s)" % (self.kind, self.text)


class IntOp:
    """An integer-literal operand (n, len, start): arbitrary non-negative size."""
    __slots__ = ("value", "text")

    def __init__(self, value, text):
        self.value, self.text = value, text


class ColRef:
    __slots__ = ("table", "column", "text")

    def __init__(self, table, column, text):
        self.table, self.column, self.text = table, column, text


class RegRef:
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name


class SortKeyRef:
    __slots__ = ("name", "desc", "nulls_first")

    def __init__(self, name, desc, nulls_first):
        self.name, self.desc, self.nulls_first = name, desc, nulls_first


class Instr:
    __slots__ = ("op", "dests", "args", "nulleq", "line")

    def __init__(self, op, dests, args, nulleq=False, line=0):
        self.op, self.dests, self.args, self.nulleq, self.line = op, dests, args, nulleq, line


# Operand patterns:  D dest column reg   g dest group reg   X reg-or-literal (element-wise)
#                    R column reg   G group reg   L literal   N int>=0   P int>=1   T table.column
#                    K+ sort keys   R+ one or more column regs   F? optional NULLEQ
ELEMENTWISE = {
    "ADD": "DXX", "SUB": "DXX", "MUL": "DXX", "DIV": "DXX", "IDIV": "DXX", "MOD": "DXX",
    "NEG": "DX", "WRAP": "DX", "TRUNC": "DX",
    "EQ": "DXX", "NE": "DXX", "LT": "DXX", "LE": "DXX", "GT": "DXX", "GE": "DXX", "IS": "DXX",
    "AND": "DXX", "OR": "DXX", "NOT": "DX", "ISNULL": "DX", "NVL": "DXX", "IF": "DXXX",
    "NULLIF": "DXX", "NULLIFE": "DX",
    "UPPER": "DX", "RTRIM": "DX", "TRIM": "DX", "LEFT": "DXN", "SUBSTR": "DXPN", "LEN": "DX", "CAT": "DXX",
    "YEAR": "DX", "MONTH": "DX", "DAY": "DX", "DOW": "DX", "DATEADD": "DXX", "DATEDIFF": "DXX",
}
OTHER = {
    "LOAD": "DT", "FILL": "DLR", "IOTA": "DR", "IDX": "DR", "GATHER": "DRR", "SLICE": "DRN",
    "OUT": "R+", "SORT": "DK+", "TOPK": "DNK+", "NLJOIN": "DDRRF?", "HJOIN": "DDRRF?",
    "GROUP": "gR+", "GALL": "gR", "GID": "DG", "GFIRST": "DG", "GCOUNT": "DG",
    "GCOUNTV": "DGR", "GSUM": "DGR", "GMIN": "DGR", "GMAX": "DGR",
}
SIGNATURES = dict(ELEMENTWISE, **OTHER)


def _tokens(sig):
    out, i = [], 0
    while i < len(sig):
        if i + 1 < len(sig) and sig[i + 1] in "+?":
            out.append(sig[i:i + 2])
            i += 2
        else:
            out.append(sig[i])
            i += 1
    return out


def strip_comment(line):
    inq = False
    for i, ch in enumerate(line):
        if ch == "'":
            inq = not inq
        elif ch == ";" and not inq:
            return line[:i]
    return line


def split_operands(text):
    out, cur, inq = [], [], False
    for ch in text:
        if ch == "'":
            inq = not inq
            cur.append(ch)
        elif ch == "," and not inq:
            out.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
    if inq:
        raise ParseError("unterminated string literal")
    out.append("".join(cur).strip())
    return out


def _is_reg(tok):
    return bool(_IDENT.match(tok)) and tok.upper() not in KEYWORDS


def parse_literal(tok):
    u = tok.upper()
    if u == "NULL":
        return Lit("NULL", None, tok)
    if u in ("TRUE", "FALSE"):
        return Lit("BOOL", u == "TRUE", tok)
    if len(tok) >= 2 and tok[0] == "'" and tok[-1] == "'":
        body = tok[1:-1]
        if body.replace("''", "").count("'"):
            raise ParseError("bad string literal %r" % tok)
        return Lit("STR", body.replace("''", "'"), tok)
    m = _DATE.match(tok)
    if m:
        try:
            d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            raise ParseError("bad date literal %r" % tok)
        return Lit("DATE", d, tok)
    if _NUMBER.match(tok):
        if "." in tok:
            return Lit("NUM", Decimal(tok), tok)
        v = int(tok)
        if not -(2 ** 127) <= v < 2 ** 127:
            raise ParseError("INT literal out of range")
        return Lit("INT", v, tok)
    raise ParseError("bad literal %r" % tok)


def _operand(kind, tok):
    if kind in ("D", "g", "R", "G"):
        if not _is_reg(tok):
            raise ParseError("expected a register, got %r" % tok)
        return RegRef(tok)
    if kind == "X":
        return RegRef(tok) if _is_reg(tok) else parse_literal(tok)
    if kind == "L":
        return parse_literal(tok)
    if kind in ("N", "P"):
        if not _UINT.match(tok):
            raise ParseError("expected integer literal, got %r" % tok)
        v = int(tok)
        if kind == "P" and v < 1:
            raise ParseError("expected positive integer literal")
        return IntOp(v, tok)
    if kind == "T":
        m = _COLREF.match(tok)
        if not m:
            raise ParseError("expected table.column, got %r" % tok)
        return ColRef(m.group(1), m.group(2), tok)
    if kind == "K":
        parts = tok.split()
        if len(parts) != 3 or not _is_reg(parts[0]) or parts[1].upper() not in ("ASC", "DESC") \
                or parts[2].upper() not in ("NF", "NL"):
            raise ParseError("bad sort key %r" % tok)
        return SortKeyRef(parts[0], parts[1].upper() == "DESC", parts[2].upper() == "NF")
    raise ParseError("internal: kind %s" % kind)


def parse_instruction(op, toks, lineno):
    sig = SIGNATURES.get(op)
    if sig is None:
        raise ParseError("line %d: unknown opcode %s" % (lineno, op))
    pats = _tokens(sig)
    nulleq = False
    if pats[-1] == "F?":
        pats = pats[:-1]
        if len(toks) == len(pats) + 1 and toks[-1].upper() == "NULLEQ":
            nulleq = True
            toks = toks[:-1]
    if pats[-1].endswith("+"):
        fixed, rep = pats[:-1], pats[-1][0]
        if len(toks) < len(fixed) + 1:
            raise ParseError("line %d: %s: too few operands" % (lineno, op))
        kinds = fixed + [rep] * (len(toks) - len(fixed))
    else:
        if len(toks) != len(pats):
            raise ParseError("line %d: %s: expected %d operands" % (lineno, op, len(pats)))
        kinds = pats
    if any(t == "" for t in toks):
        raise ParseError("line %d: empty operand" % lineno)
    ops = [_operand(k, t) for k, t in zip(kinds, toks)]
    if op in ELEMENTWISE and not any(isinstance(o, RegRef) for k, o in zip(kinds, ops) if k == "X"):
        raise ParseError("line %d: %s needs a register operand" % (lineno, op))
    nd = sum(1 for k in kinds if k in ("D", "g"))
    dests = [o.name for o in ops[:nd]]
    return Instr(op, dests, ops[nd:], nulleq, lineno)


def parse(text):
    prog = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = strip_comment(raw).strip()
        if not line:
            continue
        parts = line.split(None, 1)
        op = parts[0].upper()
        toks = split_operands(parts[1]) if len(parts) > 1 else []
        prog.append(parse_instruction(op, toks, lineno))
    if not prog or prog[-1].op != "OUT" or sum(1 for i in prog if i.op == "OUT") != 1:
        raise ParseError("the program must end with its only OUT")
    if len(prog) > MAX_INSTRUCTIONS:
        raise ParseError("too many instructions")
    return prog
