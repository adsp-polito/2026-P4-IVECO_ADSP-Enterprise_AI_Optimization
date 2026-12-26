"""Marks drawn in table cells (26 Dec): a dot or a tick that says 'yes'.

Datasheets often give a yes/no fact as a drawn mark, not as text: a dot in an 'availability' column,
a tick for 'standard'. In a PDF such a mark is a small filled shape with no text on it, so the text
layer, TableFormer and the LLM (which copies text) all leave its cell empty; the column may then be
lost, or its header glued to the next column's header. 26 Dec, FPT On-Road brochure: 20 dots on 4
pages in the column 'Off-the-shelf configuration availability' (benchmark question C3-07 asks which
engines have one); on 2 of the pages the column was lost or glued.
The rule reads the PDF itself, with no model, and guesses nothing (limits: config tables.drawn_marks):
  mark    a filled shape, both sides between min_side and max_side points and about square
          (max_aspect), inside the box of a table and touching no word;
  row     the words level with the mark on the page; the table row with the most of its values among
          them, one clear best, with at least min_match of the row's values;
  column  the space between the nearest words left and right of the marks of one column, in their
          rows; its header is the text above the marks in that space (rotated lines read line after
          line, flat text word by word);
  cell    gets the symbol under that header: the column with that name (or a name ending with it
          whose cells in those rows are empty); a name ending with it over other values is the header
          glued to its neighbour's: it is split back; no such column -> the column is added.
A mark with no clear row or no header, or a cell that already has text, is not written (logged).
Pixel pages (scans, photos) have no shapes to read: not covered.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

from etl import config

DM = config.load()["tables"]["drawn_marks"]
log = logging.getLogger(__name__)


def norm(text) -> str:
    return " ".join(str(text).lower().split())


@dataclass
class Mark:
    page: int
    x: float          # centre of the mark, points from the page's top left
    y: float
    band: str         # the words level with the mark, normalized, with a space before and after
    header: str       # the header text above the marks of its column ('' if none)


def applies(d) -> bool:
    """Drawn shapes can be read from a PDF only (a scan or a photo is pixels)."""
    return bool(d.origin and d.origin.mimetype == "application/pdf")


def _shapes(page, words, boxes) -> list[tuple]:
    """(x, y, x0, y0, x1, y1, box) of each mark on one page."""
    out = []
    for shape in page.get_drawings():
        r = shape["rect"]
        short, long = min(r.width, r.height), max(r.width, r.height)
        if shape.get("fill") is None or short < DM["min_side"] or long > DM["max_side"] \
                or long > DM["max_aspect"] * short:
            continue
        if any(w[0] <= r.x1 + 0.5 and r.x0 - 0.5 <= w[2] and w[1] <= r.y1 + 0.5 and r.y0 - 0.5 <= w[3] for w in words):
            continue                                          # touches a word: part of the text
        x, y = (r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2
        box = next((b for b in boxes if b.l - 2 <= x <= b.r + 2 and b.t - 2 <= y <= b.b + 2), None)
        if box is not None:                                   # a dot outside tables is a chart or a bullet
            out.append((x, y, r.x0, r.y0, r.x1, r.y1, box))
    return out


def _header(words, lines, left: float, right: float, top: float, box) -> str:
    """The header above the marks of one column: inside its space, above the marks, reaching into the
    table's box (26 Dec: a rotated header starts up to 3 points above the box TableFormer drew).
    Rotated lines (a narrow column's header) are read line after line across; else the words, row by row
    (a flat line can hold the headers of several columns: only its words in the space count)."""
    def inside(b) -> bool:
        return left <= (b[0] + b[2]) / 2 <= right and b[3] <= top - 1 and b[3] >= box.t - 2
    rotated = [ln for ln in lines if abs(ln["dir"][1]) > abs(ln["dir"][0]) and inside(ln["bbox"])]
    if rotated:
        rotated.sort(key=lambda ln: ln["bbox"][0], reverse=rotated[0]["dir"][1] > 0)
        return " ".join(" ".join("".join(s["text"] for s in ln["spans"]).split()) for ln in rotated).strip()
    flat = sorted((w for w in words if inside(w[:4])), key=lambda w: (round(w[1]), w[0]))
    return " ".join(w[4] for w in flat)


def find(d, pdf) -> dict[int, list[Mark]]:
    """The marks of a PDF file (path) inside the boxes of the DoclingDocument d's tables, by page."""
    if pdf is None:
        return {}
    import pymupdf
    out: dict[int, list[Mark]] = {}
    with pymupdf.open(str(pdf)) as f:
        for page_no in sorted(d.pages):
            size = d.pages[page_no].size
            boxes = [t.prov[0].bbox.to_top_left_origin(size.height)
                     for t in d.tables if t.prov and t.prov[0].page_no == page_no] if size else []
            if not boxes or page_no > len(f):
                continue
            page = f[page_no - 1]
            words = page.get_text("words")                    # (x0, y0, x1, y1, word, ...)
            shapes = _shapes(page, words, boxes)
            if not shapes:
                continue
            lines = [ln for block in page.get_text("dict")["blocks"] for ln in block.get("lines", [])]
            columns: list[list[tuple]] = []                   # marks of one column: about the same x
            for s in sorted(shapes, key=lambda s: s[0]):
                if columns and abs(columns[-1][-1][0] - s[0]) <= DM["max_side"]:
                    columns[-1].append(s)
                else:
                    columns.append([s])
            for col in columns:
                bands, lefts, rights = [], [], []
                for x, y, x0, y0, x1, y1, box in col:
                    level = [w for w in words if w[1] - 1 <= y <= w[3] + 1]
                    bands.append(" " + norm(" ".join(w[4] for w in level)) + " ")
                    lefts.append(max((w[2] for w in level if w[2] <= x0 + 0.5), default=box.l))
                    rights.append(min((w[0] for w in level if w[0] >= x1 - 0.5), default=box.r))
                header = _header(words, lines, max(lefts), min(rights), min(s[3] for s in col), col[0][6])
                out.setdefault(page_no, []).extend(
                    Mark(page_no, s[0], s[1], band, header) for s, band in zip(col, bands))
    return out


def column(t: dict, header: str, rows: list[int]) -> int:
    """The index of the column named header in table t (changed in place when needed): the column
    with that name, or a name ending with it whose cells in rows are empty; a name ending with it over
    other values is split back (the header was glued to its neighbour's); else a new last column."""
    h = [w.lower() for w in header.split()]
    for j, name in enumerate(t["columns"]):
        if norm(name) == norm(header):
            return j
    for j, name in enumerate(t["columns"]):
        words = str(name).split()
        if len(words) > len(h) and [w.lower() for w in words[-len(h):]] == h:
            if all(not str(t["rows"][r][j]).strip() for r in rows):
                return j                                      # the marks' own column, with a longer name
            t["columns"][j] = " ".join(words[:-len(h)])
            t["columns"].insert(j + 1, header)
            for row in t["rows"]:
                row.insert(j + 1, "")
            return j + 1
    t["columns"].append(header)
    for row in t["rows"]:
        row.append("")
    return len(t["columns"]) - 1


def fill(tables: list[dict], marks: list[Mark]) -> int:
    """Writes the marks of one page into the page's tables (changed in place: a table that got marks
    has t['drawn_marks'] = their number). Returns how many marks were written."""
    todo: dict[tuple[int, str], set[int]] = {}               # (table, header) -> rows
    for m in marks:
        scored = sorted(((sum(1 for v in vals if f" {v} " in m.band), len(vals), ti, ri)
                         for ti, t in enumerate(tables) for ri, row in enumerate(t["rows"])
                         for vals in [[norm(v) for v in row if norm(v)]]), key=lambda s: -s[0])
        if not scored or not m.header:
            log.info("drawn mark, page %s: %s", m.page, "no table" if not scored else "no header above it")
            continue
        hit, size, ti, ri = scored[0]
        second = scored[1][0] if len(scored) > 1 else 0
        if hit < max(2, DM["min_match"] * size) or hit == second:
            log.info("drawn mark, page %s: no clear row (best %s of %s values, next %s)", m.page, hit, size, second)
            continue
        todo.setdefault((ti, m.header), set()).add(ri)
    placed = 0
    for (ti, header), rows in todo.items():
        t = tables[ti]
        width = len(t["columns"])                             # never the cached answer; a short row (an LLM
        t["columns"] = list(t["columns"])                     # may leave its last cells out) gets empty cells
        t["rows"] = [list(r) + [""] * (width - len(r)) for r in t["rows"]]
        j = column(t, header, sorted(rows))
        for ri in sorted(rows):
            cell = str(t["rows"][ri][j])
            if not cell.strip():
                t["rows"][ri][j] = DM["symbol"]
                t["drawn_marks"] = t.get("drawn_marks", 0) + 1
                placed += 1
            elif cell != DM["symbol"]:
                log.info("drawn mark, page %s: the cell under %r already has text %r", t.get("page"), header, cell)
    return placed
