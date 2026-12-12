"""Minimal MiniVM program line parser (opcode + operand strings), quote-aware."""

ALL_OPCODES = [
    "ADD", "SUB", "MUL", "DIV", "IDIV", "MOD", "NEG", "WRAP", "TRUNC",
    "EQ", "NE", "LT", "LE", "GT", "GE", "IS", "AND", "OR", "NOT", "ISNULL", "NVL", "IF",
    "NULLIF", "NULLIFE", "UPPER", "RTRIM", "TRIM", "LEFT", "SUBSTR", "LEN", "CAT",
    "YEAR", "MONTH", "DAY", "DOW", "DATEADD", "DATEDIFF",
    "LOAD", "FILL", "IOTA", "IDX", "GATHER", "SLICE", "OUT", "SORT", "TOPK",
    "NLJOIN", "HJOIN", "GROUP", "GALL", "GID", "GFIRST", "GCOUNT", "GCOUNTV",
    "GSUM", "GMIN", "GMAX",
]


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
    last = "".join(cur).strip()
    if last or out:
        out.append(last)
    return out


def parse_program(text):
    """Return list of (opcode_upper, [operand strings]) for each instruction line."""
    prog = []
    for raw in text.splitlines():
        line = strip_comment(raw).strip()
        if not line:
            continue
        parts = line.split(None, 1)
        op = parts[0].upper()
        ops = split_operands(parts[1]) if len(parts) > 1 else []
        prog.append((op, ops))
    return prog


def opcodes_used(text):
    return {op for op, _ in parse_program(text)}
