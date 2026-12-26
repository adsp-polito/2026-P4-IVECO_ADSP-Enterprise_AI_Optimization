"""Step 7 (Tables): which top rows of a table are its header (IVECO problem A).

Three signals, strongest first ('combined rule'):
  1. header marks   the page's own marks: <th>, Word / Excel header rows (written by people),
                    TableFormer for PDF pages and images (AI). Every marked row in the top rows
                    counts, also one below an unmarked row ('Height / Load volume' over 'H1 | H2').
  2. data types     each cell against the LOOK rows below it, in every column (the same idea as
                    Python's csv.Sniffer.has_header): text over numbers, another kind of number, or
                    the same kind in another unit ('111 kWh' over a column all in mm) votes 'header';
                    the same kind votes 'data'. The row after the header joins it
                    when MIN_VOTES+ columns vote 'header' and more vote 'header' than 'data'
                    ('Potenza | Potenza' marked, 'CV | kW' below it not marked -> both are header).
  3. doubt          a row inside the marked rows looks like data, or no mark and no type evidence:
                    the answer of the marks alone is kept and the table is flagged (header_doubt),
                    for the LLM header judge.
Safety: a cell with digits that is not one clean number or code ('140-188', '35S - 38S',
'H1 (1.545 mm)') has no vote; text over text has no vote; at least one data row always stays.
Measured 24 Dec on 100 born-digital tables with header marks: 94 right, 0 wrong, 6 doubtful
(marks alone: 74 right; data types alone: 62 right); with units: 96 right, 0 wrong, 4 doubtful.
"""
from __future__ import annotations

import re
from collections import Counter

LOOK = 5            # rows below a cell that it is compared with
MIN_VOTES = 2       # columns that must vote 'header' before a row joins the header
MAIN_SHARE = 0.6    # a column's main type: 60%+ of its typed cells (at least 2)
TOP = 8             # header rows are looked for in the top rows only
EMPTY = {"", "-", "–", "—", "⚊", "n.d.", "nd", "n/a", "na", "x", "✓", "✔", "●", "○", "•", "/", "*"}
NUMBER = re.compile(r"^[<>~≈±+\-–]?\s?\d[\d.,']*(?:\s?%|\s?°C?|\s[^\W\d_][\w³²/°.]{0,6})?$")
UNIT = re.compile(r"^[<>~≈±+\-–]?\s?\d[\d.,']*\s?(.*)$")
CODE = re.compile(r"^[^\W\d_]{0,4}\d[\d.,]*[^\W\d_]{0,4}$")
DIGIT = re.compile(r"\d")


def kind(cell: str) -> str | None:
    """'integer' (3450, 3.000, 1.545 mm), 'decimal' (12.09, 8,7, 7.3 m³), 'code' (35S, 3520L, H1),
    'text' (no digit), or None: empty, a placeholder (⚊, n.d.), or digits in another shape."""
    c = " ".join(str(cell).split())
    if c.lower() in EMPTY:
        return None
    if NUMBER.match(c):
        core = re.match(r"[<>~≈±+\-–]?\s?([\d.,']*\d)", c).group(1)
        return "decimal" if re.search(r"[.,]\d{1,2}$", core) else "integer"
    if CODE.match(c):
        return "code"
    return None if DIGIT.search(c) else "text"


def column_kind(cells: list[str]) -> str | None:
    """The main type of some cells of one column, or None (fewer than 2 typed cells, or no main type)."""
    kinds = [k for k in map(kind, cells) if k]
    if len(kinds) < 2:
        return None
    k, n = Counter(kinds).most_common(1)[0]
    return k if n / len(kinds) >= MAIN_SHARE else None


def unit(cell: str) -> str:
    """The unit of a number cell, lower case ('111 kWh' -> 'kwh', '4.100 mm' -> 'mm', '30%' -> '%');
    '' for a number without a unit and for any other cell."""
    c = " ".join(str(cell).split())
    return UNIT.match(c).group(1).strip().rstrip(".").lower() if NUMBER.match(c) else ""


def column_unit(cells: list[str]) -> str:
    """The one unit of a column: its number cells with a unit (at least 2) all have the same one; else ''.
    Strict on purpose: rows in different units (a spec table: mm, kg, ...) give no unit evidence."""
    units = [u for u in map(unit, cells) if u]
    return units[0] if len(units) >= 2 and len(set(units)) == 1 else ""


def votes(rows: list[list[str]], i: int) -> tuple[int, int]:
    """Row i, every column: its cell's type (and unit) against the main type (and unit) of the LOOK
    rows below. -> (columns that vote 'header', columns that vote 'data')."""
    head = data = 0
    for j, cell in enumerate(rows[i]):
        k = kind(cell)
        col = [r[j] for r in rows[i + 1:i + 1 + LOOK] if j < len(r)]
        below = column_kind(col)
        if k is None or below is None or k == below == "text":
            continue                                   # no type, no main type below, or text over text
        u, below_u = unit(cell), column_unit(col)
        if k != below or (u and below_u and u != below_u):
            head += 1                                  # another type, or another unit ('111 kWh' over '4.100 mm')
        else:
            data += 1
    return head, data


def says_header(rows: list[list[str]], i: int) -> bool:
    head, data = votes(rows, i)
    return head >= MIN_VOTES and head > data


def header_rows(rows: list[list[str]], flags: list[bool]) -> tuple[int | None, str]:
    """rows: the table's non-empty rows; flags: the header mark of each row.
    -> (number of header rows, rule: 'marks' | 'marks+types' | 'types'),
       or (None, why it is doubtful): the caller keeps its answer from the marks alone,
       or (None, '') under 2 rows: nothing to compare, the marks decide, no doubt."""
    if len(rows) < 2:
        return None, ""
    top = min(len(rows) - 1, TOP)
    marked = [i for i in range(top) if flags[i]]
    if marked:
        n = marked[-1] + 1
        if any(data > head for head, data in (votes(rows, i) for i in range(n))):
            return None, "a header row looks like data"
        start = n
        while n < top and says_header(rows, n):
            n += 1
        return n, "marks+types" if n > start else "marks"
    n = 0
    while n < top and says_header(rows, n):
        n += 1
    return (n, "types") if n else (None, "no header mark, no type evidence")
