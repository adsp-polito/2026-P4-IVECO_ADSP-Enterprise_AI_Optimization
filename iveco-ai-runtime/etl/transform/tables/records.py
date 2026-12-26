"""Step 7 (Tables): every table of every document -> one record per row, each value with its headers.
IVECO's problem A: a table cell means nothing without its headers, so every row keeps them.

One path for every format: the tables come from Docling (step 5b) for HTML, Word, PowerPoint, Excel,
CSV, PDF, scans and images. What finds the structure, model or markup first:
  merged cells (Colspan / Rowspan)  Docling's grid: a merged cell is copied into every place it covers
                                    (irregular HTML tables are made regular first, in Normalize)
  key-value tables                  keys flagged as row headers (<th> in each row), one value per row:
                                    the whole table is one record ('Batterie: 3 x 201 kWh | ...')
  header rows                       header.py: header flags of the cells (the markup <th>, Word / Excel
                                    headers for born-digital files, TableFormer (AI) for PDF pages and
                                    images) + the data type of each cell against the rows below it;
                                    a doubtful header keeps the flags' answer and is flagged header_doubt
  doubtful header                   the LLM header judge (header_judge.py, checked) says the orientation
                                    (one item per row or per column) and how many lines are names; the
                                    table is rebuilt from its own cells (judge_table, header_rule 'judge')
  page title read as a header row   Docling's layout model (AI) labels the page header; rows made only of
                                    its words and the page number are dropped (if it found none on a page:
                                    the words it labelled on 3+ pages)
  the index read as a table         the layout model's label 'document_index' (AI): dropped
  pictures inside cells (web)       their labels (vision model) are shown with the cell, but the
                                    structure comes from the cells' own text, as the judge sees it
Rules, used only where the signals above are missing (method 'rules' in Silver):
  no header flag, no type evidence -> the top rows without numbers are the header
  'Fuel Engine' twice (colspan) -> 'Fuel', 'Engine'
  a column numbering row ('1 | 2 | 3') and page numbers in a running header row are no names;
  other number-only names stay ('4175', a wheelbase)
  a name seen twice or none in a record -> 'rpm (2)', 'column 3': no value of a row is ever lost
  a table split in two parts side by side on one page, same number of rows -> glued
  a row with one text across the table ('Front Axles Specifications') -> section of the rows below
Tables read from pixels (PDF pages, scans, images) are first rebuilt by the LLM (llm_tables.py, JSON
Schema + grounding check); these rules are its fallback, and the path for born-digital tables.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter

from etl.transform.tables import header

DIGIT = re.compile(r"\d")
DATA_LABELS = {"table"}              # 'document_index' (layout model) is not data
RUNNING_HEADER_PAGES = 3             # a page_header word seen on 3+ pages = the document's running header
RULE_ORDER = ["rules", "judge", "types", "marks+types", "marks"]   # header_rule, weakest signal first


def clean(s: str) -> str:
    return " ".join(str(s).split())


def has_numbers(row: list[str]) -> bool:
    cells = [c for c in row if c]
    return bool(cells) and sum(bool(DIGIT.search(c)) for c in cells) >= len(cells) / 2


def page_header_words(doc) -> dict[int, set[str]]:
    """Words of the text Docling's layout model labelled 'page_header' (furniture), per page."""
    from docling_core.types.doc import ContentLayer
    out: dict[int, set[str]] = {}
    for item, _ in doc.iterate_items(included_content_layers={ContentLayer.BODY, ContentLayer.FURNITURE}):
        if getattr(item, "label", None) == "page_header" and item.prov:
            out.setdefault(item.prov[0].page_no, set()).update(item.text.split())
    return out


def title_words(headers: dict[int, set[str]], page: int) -> set[str]:
    """This page's page-header words; a page where the model found none gets the running header."""
    if page in headers:
        return headers[page]
    seen = Counter(w for ws in headers.values() for w in ws)
    return {w for w, n in seen.items() if n >= RUNNING_HEADER_PAGES}


def from_pixels(doc) -> bool:
    """A PDF page, a scan or an image: the table was found by the layout model, not declared in markup."""
    mime = doc.origin.mimetype if doc.origin else ""
    return mime == "application/pdf" or mime.startswith("image/")


def header_flag(row) -> bool:
    """A header row: at least half of its filled cells are flagged as column headers."""
    filled = [c for c in row if c.text.strip()]
    return bool(filled) and sum(c.column_header for c in filled) >= len(filled) / 2


def leading_keys(row) -> int:
    """How many cells at the start of a row are row headers (the row's key, e.g. <th> in the row)."""
    n = 0
    while n < len(row) and row[n].row_header and not row[n].column_header:
        n += 1
    return n


def grid_part(data, page: int, ref: str, labels: dict | None = None) -> dict:
    """Docling table data (a table, or the data of a chart read from the file) -> page, source ref,
    cell texts, header flags (column-header rows) and the number of key cells of each row.
    labels (web pages): (table ref, row, column) of a cell -> the labels of the pictures inside it, read
    by the vision model. They are shown with the cell ('shown': '111 kWh (tre batterie)'), but the
    structure is found from the cell's own text ('cells'), as the header judge sees it: a label never
    changes a header or the judge's key (25 Dec: labels in 2 header cells hid the judge's answer)."""
    part = {"page": page, "ref": ref, "cells": [[clean(c.text) for c in row] for row in data.grid],
            "head": [header_flag(row) for row in data.grid], "keys": [leading_keys(row) for row in data.grid]}
    if labels:
        part["shown"] = [[clean(" ".join(x for x in (c.text, labels.get((ref, c.start_row_offset_idx,
                                                                          c.start_col_offset_idx), "")) if x))
                          for c in row] for row in data.grid]
    return part


def key_values(part: dict) -> list[tuple[str, str]]:
    """A key-value table: no header row, and every row = key cells flagged as row headers + ONE value
    (copies of a merged cell count once), e.g. 'Batterie | 3 x 201 kWh'. -> (key, value) pairs;
    [] for any other table (a row without a key or with several values = a normal table)."""
    if any(part["head"]):
        return []
    pairs = []
    for cells, n in zip(part["cells"], part.get("keys") or [0] * len(part["cells"])):
        values = list(dict.fromkeys(c for c in cells[n:] if c))
        if not values:
            continue                               # empty row, or a label row (keys only)
        if n == 0 or len(values) > 1:
            return []
        pairs.append((" ".join(dict.fromkeys(c for c in cells[:n] if c)), values[0]))
    return pairs if len(pairs) >= 2 else []


def parts(doc, labels: dict | None = None) -> list[dict]:
    """Every data table of a DoclingDocument: page, source ref, cell texts and header flags."""
    return [grid_part(t.data, t.prov[0].page_no if t.prov else 0, t.self_ref, labels) for t in doc.tables
            if t.label.value in DATA_LABELS and t.data.grid]


def is_title_row(row: list[str], words: set[str]) -> bool:
    filled = [c for c in row if c]
    return bool(filled) and bool(words) and all(c.isdigit() or set(c.split()) <= words for c in filled)


def split_repeats(head: list[str]) -> list[str]:
    """'Fuel Engine', 'Fuel Engine' -> 'Fuel', 'Engine' (one colspan header cell over 2 columns)."""
    out, i = [], 0
    while i < len(head):
        words, n = head[i].split(), 1
        while i + n < len(head) and head[i + n] == head[i]:
            n += 1
        out += words if n > 1 and n == len(words) else [head[i]] * n
        i += n
    return out


def numbering(row: list[str]) -> bool:
    """A row of column numbers ('1 | 2 | 3'): its number-only cells count up by one from 0 or 1."""
    nums = [int(c) for c in row if c.isdigit()]
    return len(nums) >= 2 and nums[0] in (0, 1) and nums == list(range(nums[0], nums[0] + len(nums)))


def page_furniture(row: list[str], words: set[str]) -> bool:
    """A header row with a cell made only of page-header words ('FPT | Driveline | Datasheet | 50'):
    the running header of the page caught in the table; its numbers are page numbers."""
    return bool(words) and any(c and not c.isdigit() and set(c.split()) <= words for c in row)


def columns(header_rows: list[list[str]], words: set[str]) -> list[str]:
    """Stack the header rows: 'Power' over 'kW' -> 'Power kW'; page-title words removed, and the
    numbers of a column numbering row ('1 | 2 | 3') or of the page's running header ('50', '51').
    Other number-only names stay: '4175' over '5,5 t' is a version (wheelbase 4175 mm), not noise
    (24 Dec: dropping it left 'ALL-ROAD | Step (mm) G.V.W | 5,5 t' three times in one table)."""
    rows = [[("" if c.isdigit() and (numbering(r) or page_furniture(r, words)) else c) for c in r]
            for r in header_rows]
    names = []
    for col in zip(*rows) if rows else []:
        kept = [" ".join(w for w in p.split() if w not in words) for p in col if p]
        names.append(" ".join(dict.fromkeys(p for p in kept if p)))
    return split_repeats(names)


def unique_columns(names: list[str]) -> list[str]:
    """A name of its own for every column, so a record loses no value: an empty name -> 'column 3'
    (its place), a name seen before -> 'rpm (2)' (as pandas: 'Unnamed: 2', 'rpm.1'). Real names first."""
    real = {n for n in names if n}
    out: list[str] = []
    for i, name in enumerate(names):
        base = name or f"column {i + 1}"
        new, n = base, 1
        while new in out or (new != name and new in real):
            n += 1
            new = f"{base} ({n})"
        out.append(new)
    return out


def body(part: dict, words: set[str]) -> tuple[list[list[str]], list[bool], list[list[str]], list[int]]:
    """The rows of a table part that are header or data: empty rows and rows made only of the page
    title's words are left out. -> (rows: own text, marks, shown: the same rows with their picture
    labels, own: the places in 'shown' of the rows in 'rows'). Only rows with text of their own decide
    the header; a row of pictures only (labels, no text) is shown, but never decides it."""
    shown_all = part.get("shown") or part["cells"]
    keep = [i for i, (r, s) in enumerate(zip(part["cells"], shown_all))
            if (any(r) or any(s)) and not is_title_row(r, words)]
    shown = [shown_all[i] for i in keep]
    own = [k for k, i in enumerate(keep) if any(part["cells"][i])]
    return ([part["cells"][keep[k]] for k in own], [part["head"][keep[k]] for k in own], shown, own)


def judge_key(rows: list[list[str]]) -> str:
    """A table's key for the LLM header judge: the sha256 of its rows."""
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()[:16]


def without_copies(rows: list[list[str]], like: list[list[str]] | None = None) -> list[list[str]]:
    """The grid without merged-cell copies: a column equal to the one on its left in every row is a
    copy of a merged cell (Docling copies a merged cell into every place it covers). like: the rows
    that decide which columns are copies (the own text), when 'rows' are the rows as shown."""
    def regular(grid):
        width = max((len(r) for r in grid), default=0)
        return [list(r) + [""] * (width - len(r)) for r in grid]
    grid, test = regular(rows), regular(like if like is not None else rows)
    width = max((len(r) for r in grid), default=0)
    keep = [j for j in range(width) if j == 0 or any(r[j] != r[j - 1] for r in test)]
    return [[r[j] for j in keep] for r in grid]


def turned(rows: list[list[str]]) -> list[list[str]]:
    """Columns become rows: a table with one item per column -> one item per row."""
    return [list(c) for c in zip(*rows)] if rows else []


def judge_table(part: dict, rows: list[list[str]], flags: list[bool], answer: dict, words: set[str],
                shown: list[list[str]] | None = None, own: list[int] | None = None) -> dict:
    """A doubtful table rebuilt with the LLM header judge's answer (checked in header_judge.py):
    'rows' = one item per row, its top header_lines rows are names; 'columns' = one item per column,
    its left header_lines columns are names (the grid, merged-cell copies out, is turned first).
    Only the table's own cells are used: the judge says where the names are, it writes no text.
    shown / own (body): the rows with their picture labels; the judge's answer is about 'rows'."""
    shown = rows if shown is None else shown
    own = list(range(len(rows))) if own is None else own
    n = answer["header_lines"]
    if answer["orientation"] == "columns":
        lines = turned(without_copies(shown, like=rows))
        head, data = columns(lines[:n], words), lines[n:]
    else:
        cut = shown_cut(own, n)
        head, data = columns(shown[:cut], words), shown[cut:]
        lines = shown
    if not head:
        head = [f"column {i + 1}" for i in range(len(lines[0]) if lines else 0)]
    why = f"{answer['orientation']}, {n} header line{'' if n == 1 else 's'}: {answer.get('reason', '')}"
    return {"page": part["page"], "refs": [part["ref"]], "columns": head, "rows": data,
            "method": "structure" if any(flags) else "rules", "header_rule": "judge", "header_judge": why[:300]}


def shown_cut(own: list[int], n: int) -> int:
    """n header rows among the rows with text of their own -> where the header ends in the rows as
    shown (a row of pictures only inside the header joins it; one after it is data)."""
    return own[min(n, len(own)) - 1] + 1 if n and own else 0


def table_of(part: dict, words: set[str], judged: dict | None = None) -> dict:
    """One table part -> columns, data rows, sections. Method 'structure' (the header comes from the
    header flags) or 'rules'; header_rule = how the header rows were found (header.py: 'marks',
    'marks+types', 'types', or 'rules'); a doubtful header keeps the flags' answer + header_doubt (why),
    unless the LLM header judge answered for it (judged: judge_key -> answer that passed its check).
    The structure comes from the cells' own text; the rows are shown with their picture labels."""
    pairs = key_values(part)
    if pairs:                                      # key-value table: the whole table is one record
        if part.get("shown"):                      # with the picture labels, if they keep the same pairs
            labelled = key_values({**part, "cells": part["shown"]})
            pairs = labelled if len(labelled) == len(pairs) else pairs
        return {"page": part["page"], "refs": [part["ref"]], "columns": [k for k, _ in pairs],
                "rows": [[v for _, v in pairs]], "method": "structure"}
    rows, flags, shown, own = body(part, words)
    n, rule = header.header_rows(rows, flags)
    if n is None and rule and judged and judge_key(rows) in judged:
        return judge_table(part, rows, flags, judged[judge_key(rows)], words, shown, own)
    doubt = ""
    if n is None:                                  # doubtful (or under 2 rows): the leading flags decide
        doubt, n, rule = rule, 0, "marks"
        while n < len(rows) and flags[n]:
            n += 1
        if n == 0:                                 # no header flag: rule, top rows without numbers
            rule = "rules"
            while n < len(rows) - 1 and not has_numbers(rows[n]):
                n += 1
    cut = shown_cut(own, n)
    head, data = columns(shown[:cut], words), shown[cut:]
    if not head:
        head = [f"column {i + 1}" for i in range(len(shown[0]) if shown else 0)]
    out = {"page": part["page"], "refs": [part["ref"]], "columns": head, "rows": data,
           "method": "structure" if rule.startswith("marks") else "rules", "header_rule": rule}
    return {**out, "header_doubt": doubt} if doubt else out


def stitch(tables: list[dict]) -> list[dict]:
    """A table split into parts side by side on one page (same number of data rows) -> one table."""
    out: list[dict] = []
    for t in tables:
        last = out[-1] if out else None
        if last and last["page"] and last["page"] == t["page"] and len(last["rows"]) == len(t["rows"]):
            last.update(columns=last["columns"] + t["columns"], refs=last["refs"] + t["refs"],
                        rows=[a + b for a, b in zip(last["rows"], t["rows"])],
                        method="rules" if "rules" in (last["method"], t["method"]) else last["method"])
            last["stitched"] = True
            if "header_rule" in last or "header_rule" in t:   # the weaker rule of the two parts
                last["header_rule"] = min(last.get("header_rule", "rules"), t.get("header_rule", "rules"),
                                          key=RULE_ORDER.index)
            for key in ("header_doubt", "header_judge"):
                if t.get(key) and not last.get(key):
                    last[key] = t[key]
        else:
            out.append(dict(t))
    return out


def records(table: dict) -> list[dict]:
    """One record per data row: 'header: value' pairs; a one-text row is the section of the rows below.
    No value is lost: 'fields' has a name of its own for every column (unique_columns: 'rpm' twice ->
    'rpm', 'rpm (2)'; 24 Dec: 27 tables lost values this way); the text says a value without a header
    as it is, and a merged cell copied into the next column under the same header once."""
    cols = table["columns"]
    names = unique_columns(cols)
    out, section = [], ""
    for row in table["rows"]:
        filled = list(dict.fromkeys(c for c in row if c))
        if len(filled) == 1 and len(row) > 2 and row.count(filled[0]) > 1:
            section = filled[0]
            continue
        pairs = list(dict.fromkeys(f"{n}: {v}" if h else v for j, (h, n, v) in enumerate(zip(cols, names, row))
                                   if v and not (j and cols[j - 1] == h and row[j - 1] == v)))
        if pairs:
            out.append({"section": section, "fields": dict(zip(names, row)), "text": " | ".join(pairs)})
    return out


def with_words(doc, labels: dict | None = None) -> list[tuple[dict, set[str]]]:
    """Every data table part of one DoclingDocument, with the page-title words of its page."""
    headers = page_header_words(doc) if from_pixels(doc) else {}
    return [(p, title_words(headers, p["page"]) if headers else set()) for p in parts(doc, labels)]


def tables(doc, judged: dict | None = None, labels: dict | None = None) -> list[dict]:
    """All data tables of one DoclingDocument, rebuilt with the signals above (no model call here;
    judged = the LLM header judge's checked answers for doubtful headers, from header_judge.py;
    labels = the picture labels of table cells, web pages: shown, never used for the structure)."""
    return stitch([table_of(p, words, judged) for p, words in with_words(doc, labels)])


def doubtful(doc) -> list[tuple[dict, list[list[str]], str]]:
    """The tables of one DoclingDocument whose header rows are doubtful: (part, rows, why), the same
    rows that table_of sees (key-value tables are never doubtful)."""
    out = []
    for p, words in with_words(doc):
        if key_values(p):
            continue
        rows, flags, _, _ = body(p, words)
        n, why = header.header_rows(rows, flags)
        if n is None and why:
            out.append((p, rows, why))
    return out
