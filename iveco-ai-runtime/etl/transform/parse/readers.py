"""Step 5d (Parse, own readers): data that Docling does not read.

A reader is a plugin for one file type (or for data hidden inside a page); a new one is one function
with @reader, nothing else changes. Every reader returns items {kind, text, fields, section}:
  .json  structured data (XML and YAML become JSON in Normalize) -> one record per object: every
         'key: value' of the object and its sub-objects; a list at any depth opens one record per item
  .dxf   CAD drawing -> every text the drawing shows, in every layout (model and paper): texts, block
         attributes ('tag: value'), the inside of blocks, tables and leaders (nested too), and
         dimensions: their own text, where '<>' or no text = the measured value as CAD programs write
         it (24 Dec: every dimension size was lost: a dimension is not a text entity)
  .svg   vector drawing -> the <text> elements
  .html  Embedded Structured Data: JSON inside the page (<script type="application/json"> or
         ld+json) -> one record per list of label / value pairs. The FPT engine model cards (IVECO's
         problem B, F1A) are such a list; nothing in this code is about FPT.
         Tables drawn with <div>s (CSS grids, e.g. the IVECO range grids) -> one record per row. Which
         elements are table, row, cell and button: the web standard (ARIA roles) by default, or a
         site's own CSS selectors in config/etl.yaml (sources.<id>.div_tables): a new site = config,
         not code. Buttons are left out of the cells (never data).
A reader gets the file and the settings of the document's source (config.source).
"""
from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Callable

READERS: dict[str, Callable[[Path, dict], list[dict]]] = {}
TAG = re.compile(r"<[^>]+>")
SCRIPT_JSON = re.compile(r'<script[^>]+type="application/(?:ld\+)?json"[^>]*>(.*?)</script>', re.S | re.I)
LABEL_KEYS = ("label", "name", "title", "key")
VALUE_KEYS = ("value", "text", "content")
MIN_PAIRS = 2                     # a label / value list with at least 2 pairs is a record


def reader(suffix: str):
    def deco(fn):
        READERS[suffix] = fn
        return fn
    return deco


def read(path: Path, settings: dict | None = None) -> list[dict]:
    """Items of one file ([] when no reader knows its type)."""
    fn = READERS.get(path.suffix.lower())
    return fn(path, settings or {}) if fn else []


def clean(x) -> str:
    """Tags -> space (else '85' and '116' stick together), entities decoded, spaces tidied."""
    return " ".join(html.unescape(TAG.sub(" ", str(x))).split()).rstrip(" :")


def scalar(v) -> bool:
    return v is None or isinstance(v, (str, int, float, bool))


def filled(v) -> bool:
    """A value worth a record: not None (JSON null, not the word 'None'), not empty."""
    return v is not None and str(v).strip() != ""


# ---------------------------------------------------------------- structured data
def _split(d: dict, prefix: str = "") -> tuple[dict, list[tuple[str, list]]]:
    """An object -> its values at any depth, flat ('power.hp': '340'), and the lists at any depth
    ('model.engine': [...]). A list inside a sub-object is opened too, never dropped (24 Dec: the XML
    export lost its 7 engines, a list inside 'model'; the JSON export kept them, its list is on top)."""
    fields: dict = {}
    lists: list[tuple[str, list]] = []
    for k, v in d.items():
        if isinstance(v, dict):
            f, sub = _split(v, f"{prefix}{k}.")
            fields.update(f)
            lists += sub
        elif isinstance(v, list):
            lists.append((f"{prefix}{k}", v))
        elif scalar(v) and filled(v):
            fields[f"{prefix}{k}"] = clean(v)
    return fields, lists


def _objects(node, path: str, out: list[dict]) -> None:
    if isinstance(node, dict):
        fields, lists = _split(node)
        if fields:
            out.append({"kind": "data_object", "section": path, "fields": fields,
                        "text": " | ".join(f"{k}: {v}" for k, v in fields.items())})
        for k, v in lists:
            _objects(v, f"{path}.{k}" if path else k, out)
    elif isinstance(node, list):
        for i, v in enumerate(node):
            if scalar(v) and filled(v):
                out.append({"kind": "data_value", "section": path, "fields": {}, "text": f"{path}: {clean(v)}"})
            else:
                _objects(v, f"{path}[{i}]", out)


@reader(".json")
def structured(path: Path, settings: dict) -> list[dict]:
    out: list[dict] = []
    _objects(json.loads(path.read_text(encoding="utf-8")), "", out)
    return out


# ---------------------------------------------------------------- drawings
CAD_DEPTH = 16                    # blocks inside blocks: read this deep at most
CAD_PARTS = ("ACAD_TABLE", "MULTILEADER", "MLEADER")   # entities with texts inside them (not blocks)
DIM_KINDS = {0: "linear", 1: "aligned", 2: "angular", 3: "diameter", 4: "radius", 5: "angular", 6: "ordinate"}


def _dimension(e) -> tuple[str, str]:
    """A DIMENSION -> (its kind, the text it shows), asked from ezdxf's own dimension renderer
    (computed, nothing drawn), so written as CAD programs write it: the measured value with the
    style's scale factor, rounding, decimals, zeros, decimal mark, 'R' / 'Ø' / '°', prefix / suffix,
    the dimension's own text around '<>'; one space = hidden. Not the text drawn in the dimension's
    block: that one may be stale. Nothing is added: the text is what the drawing shows."""
    from ezdxf.tools.text import plain_mtext
    kind = DIM_KINDS.get(e.dimtype, "other")
    own = e.dxf.get("text", "")
    if own == " ":
        return kind, ""
    style = e.override()                          # a copy: the file is not changed
    if not style.get("dimrnd", None):
        style["dimrnd"] = None                    # DIMRND 0 = no rounding in CAD; ezdxf would give whole numbers
    post = style.get("dimpost", "") or ""
    if "<>" not in post:
        style["dimpost"] = "<>" + post            # a suffix alone ('mm'): valid in CAD, ezdxf wants '<>'
    try:
        text = e.doc.dimension_renderer.dispatch(style, None).measurement.text
    except Exception:                             # a broken dimension (points missing): its own text only
        text = own.replace("<>", "")
    return kind, " ".join(plain_mtext(text).split())


def _cad_texts(entities, doc, blocks: dict, inside: tuple = ()):
    """(section, text) of every text in some entities: texts, dimensions, block attributes, the
    inside of blocks (read in the block itself, once per block: a dimension there shows the size it
    was drawn with, whatever the block's scale) and of tables and leaders. A block inside itself
    (a broken file) is not read again."""
    for e in entities:
        kind = e.dxftype()
        if kind == "DIMENSION":
            dim, text = _dimension(e)
            yield f"dimension ({dim})", text
        elif kind in ("TEXT", "ATTRIB", "MTEXT"):
            yield "", e.plain_text()
        elif kind == "INSERT":
            for a in e.attribs:
                text = a.plain_text()
                yield "", f"{a.dxf.tag}: {text}" if a.dxf.get("tag") and text.strip() else text
            name = e.dxf.get("name", "")
            if name in inside or len(inside) >= CAD_DEPTH:
                continue
            if name not in blocks:
                block = doc.blocks.get(name)
                blocks[name] = [] if block is None else list(_cad_texts(block, doc, blocks, inside + (name,)))
            yield from blocks[name]
        elif kind in CAD_PARTS:
            try:
                yield from _cad_texts(e.virtual_entities(), doc, blocks, inside)
            except Exception:                     # a part ezdxf cannot take apart: the rest goes on
                continue


@reader(".dxf")
def cad(path: Path, settings: dict) -> list[dict]:
    from ezdxf import recover
    doc, _ = recover.readfile(path)               # tolerant reader: a damaged file is repaired if it can be
    blocks: dict[str, list] = {}
    found = [(s, " ".join(t.split())) for layout in doc.layouts for s, t in _cad_texts(layout, doc, blocks)]
    return [{"kind": "drawing_text", "section": s, "fields": {}, "text": t}
            for s, t in dict.fromkeys(x for x in found if x[1])]


@reader(".svg")
def vector(path: Path, settings: dict) -> list[dict]:
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    texts = [" ".join("".join(e.itertext()).split()) for e in root.iter() if e.tag.split("}")[-1] == "text"]
    return [{"kind": "drawing_text", "section": "", "fields": {}, "text": t} for t in dict.fromkeys(texts) if t]


# ---------------------------------------------------------------- data hidden in web pages
def _label_value_lists(node, out: list[list[dict]]) -> None:
    if isinstance(node, dict):
        for v in node.values():
            _label_value_lists(v, out)
    elif isinstance(node, list):
        pairs = [x for x in node if isinstance(x, dict)
                 and any(k in x for k in LABEL_KEYS) and any(k in x for k in VALUE_KEYS)]
        if len(pairs) >= MIN_PAIRS and len(pairs) == len(node):
            out.append(pairs)
        for v in node:
            _label_value_lists(v, out)


@reader(".html")
def html_data(path: Path, settings: dict) -> list[dict]:
    page = path.read_text(encoding="utf-8", errors="replace")
    return embedded_json(page) + div_tables(page, settings.get("div_tables") or {})


def embedded_json(page: str) -> list[dict]:
    found: list[list[dict]] = []
    for block in SCRIPT_JSON.findall(page):
        try:
            _label_value_lists(json.loads(block), found)
        except json.JSONDecodeError:
            continue
    out, seen = [], set()
    for pairs in found:
        kept = []                                   # a list, not a dict: a label may come twice ('Model')
        for x in pairs:
            label = next(x[k] for k in LABEL_KEYS if k in x)
            value = next(x[k] for k in VALUE_KEYS if k in x)
            if scalar(label) and scalar(value) and clean(label) and clean(value):
                kept.append((clean(label), clean(value)))
        text = " | ".join(f"{k}: {v}" for k, v in kept)
        if len(kept) >= MIN_PAIRS and text not in seen:
            seen.add(text)
            out.append({"kind": "spec_card", "section": "", "fields": dict(kept), "text": text})
    return out


def cell_text(cell) -> str:
    """Text of a cell; a picture-only cell gives its alt text (or [img]): the meaning may be in the picture."""
    text = cell.get_text(" ", strip=True)
    if not text and cell.find("img") is not None:
        text = cell.find("img").get("alt") or "[img]"
    return " ".join(text.split())


def div_tables(page: str, sel: dict) -> list[dict]:
    """Tables drawn with <div>s: first row = column names, first column = the row's name.
    Buttons (config div_tables.buttons) are never data: they are taken out of the table first, and a
    column left empty in every row is dropped (26 Dec: a 'Vai' button in the last column of 64 rows)."""
    if not sel.get("table"):
        return []
    from bs4 import BeautifulSoup
    from etl.transform.tables.records import records
    soup = BeautifulSoup(page, "lxml")
    out = []
    for table in soup.select(sel["table"]):
        for button in table.select(sel["buttons"]) if sel.get("buttons") else []:
            if not button.decomposed:                       # a button inside a button group: gone already
                button.decompose()
        skip = set(table.select(sel["skip"])) if sel.get("skip") else set()
        rows = [[cell_text(c) for c in row.select(sel["cell"]) if c not in skip]
                for row in table.select(sel["row"]) if row not in skip]
        rows = [r for r in rows if any(r)]
        if len(rows) < 2:
            continue
        width = max(len(r) for r in rows)
        rows = [r + [""] * (width - len(r)) for r in rows]
        filled = [j for j in range(width) if any(r[j] for r in rows)]
        rows = [[r[j] for j in filled] for r in rows]
        heading = table.find_previous(["h1", "h2", "h3"])
        title = " ".join(heading.get_text(" ", strip=True).split()) if heading else ""
        for rec in records({"columns": rows[0], "rows": rows[1:]}):
            out.append({"kind": "table_row", "section": title, "fields": rec["fields"], "text": rec["text"]})
    return out
