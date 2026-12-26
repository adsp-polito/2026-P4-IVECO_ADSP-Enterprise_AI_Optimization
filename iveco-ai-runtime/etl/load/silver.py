"""Step 8 (Silver): every document in one versioned format = the contract between ETL and Indexing.

Each Bronze document becomes Elements in the platform's common schema (src/ingest/extract_pdf.Element,
the same as the ingestion lab's approaches, so Indexing reads every approach the same way):
title | text | table | record, with page, section path, the table (columns + rows) and meta.
The contract is written down in config/schemas/silver_element.json (JSON Schema, meta.schema =
'silver/1'); every element is checked against it before it is saved.
meta.method says how an element was made:
  docling    text and titles (layout model for pages, markup for born-digital files)
  structure  a table read with its header flags (markup, TableFormer for pages, or the data of a
             chart stored in the file, e.g. PowerPoint)
  llm        a table read from pixels, rebuilt by the LLM (grounding check passed)
  rules      a table rebuilt by the fallback rules
  vision     a picture read by the vision model (meta.grounded = OCR check); on web pages a plain
             photo, a logo or decoration is left out, and the label of a picture inside a table
             cell is shown with the cell's text (meta.vision_cells of the table; the structure comes
             from the cell's own text, as the header judge sees it). A pixel page (photo, scan,
             video frame) read again (pages.py): its tables replace a table that lost its header, or
             OCR's tables when OCR was weak (checked); with weak OCR its text is added beside OCR's
             (meta.ocr_weak). A page whose LLM tables have broken rows, read again from its picture
             (llm_tables.reread): its tables replace the LLM's when they pass the same check
  asr        speech to text (Whisper)
  reader / embedded-json   structured data, CAD and SVG text / data hidden in a web page
Clean (step 6) is applied here: furniture (page header and footer; web header, footer and nav) and
the site template are left out; text inside table cells is written once, in the table. Files inside a container (zip members, e-mail attachments) are
parts of the same document (meta.part).
Line rules (clean/lines.py, 26 Dec): the same line again is written once; a sentence split by inline
formatting is one line; on paged documents furniture is checked by the file itself (content the
layout model put in the footer is kept, a running header or page number it missed is left out) and
OCR noise is left out; a heading of more than clean.lines.max_heading_words words is a paragraph; a
line with no letter and no digit is left out.
Drawn marks (tables/drawn_marks.py, 26 Dec): a dot or a tick drawn in a cell of a PDF table (no text,
so every reader left the cell empty) is written as config tables.drawn_marks.symbol; its row comes
from the words level with it, its column from the header above it (meta.drawn_marks of the table).
Notes: text a person still reads outside the page body, in Docling's notes layer (e.g. PowerPoint
speaker notes and comments), is kept as text after its slide: meta.layer 'notes' or 'comment'
(24 Dec: 'Coppia divisa per 10' under a chart was lost; it says how to read the chart).
Drawings (DXF, SVG): their texts are read from the file, exactly; the preview picture is for the
vision model only, its OCR text is left out (as a PDF with a text layer is not OCR'd). A drawing with
no texts of its own (text drawn as lines) keeps the preview's OCR.
Section path: a heading closes the open headings of its level or deeper (levels may skip).
Tables with a doubtful header use the LLM header judge's answer when it passed its check
(header_judge.py: orientation + header lines; meta.header_rule 'judge').
Characters: broken, control and invisible characters are taken out of every element, for every format
(clean/chars.py). A document with no element is an error the run counts, with the reason (files not
read, or no text found), never a silent empty document.
"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path

from etl import config
from etl.transform.clean import lines as LN
from etl.transform.clean.boilerplate import is_boilerplate
from etl.transform.clean.chars import deep, visible
from etl.transform.parse import page_json, readers
from etl.transform.parse import pages as pixel_pages
from etl.transform.parse.docling_parse import inputs
from etl.transform.parse.pictures import chart_data, inside, label as label_of
from etl.transform.tables import drawn_marks as DM
from etl.transform.tables import records as R
from src.ingest.extract_pdf import Element

SCHEMA = "silver/1"
TEXT_LABELS = {"text", "paragraph", "list_item", "caption", "footnote", "reference", "code", "formula",
               "checkbox_selected", "checkbox_unselected"}
HEAD_LABELS = {"title", "section_header"}
PICTURE_LABELS = {"picture", "chart"}
log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def validator():
    import jsonschema
    schema = json.loads((config.ROOT / "config" / "schemas" / "silver_element.json").read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


def markdown(columns: list[str], rows: list[list[str]]) -> str:
    def line(cells):
        return "| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |"
    return "\n".join([line(columns), line(["---"] * len(columns))] + [line(r) for r in rows])


def open_heading(heads: list[tuple[int, str]], level: int, text: str) -> None:
    """A new heading closes every open heading of its level or deeper, then opens. The section path
    is the open headings, never a list position, so skipped levels (h1 > h3, then h2) stay right."""
    while heads and heads[-1][0] >= level:
        heads.pop()
    heads.append((level, text))


class Builder:
    """Collects the Elements of one document in reading order, with the section path."""

    def __init__(self, doc: dict):
        self.doc, self.items, self.heads, self.part = doc, [], [], {}   # heads: open headings (level, text)
        self.base = {"schema": SCHEMA, "url": doc.get("url", ""), "kb": doc.get("kb", ""),
                     "language": doc.get("language", ""), "source": doc.get("source", ""),
                     "doc_title": doc.get("title", ""), "data_class": config.data_class(doc["doc_id"])}

    @property
    def section(self) -> list[str]:
        """The section path: the open headings, outermost first."""
        return [text for _, text in self.heads]

    def last(self):
        """The element just before, if it is in the same file (lines.py rule 1)."""
        last = self.items[-1] if self.items else None
        return last if last is not None and last.meta.get("file") == self.part.get("file") else None

    def add(self, typ: str, text: str, page: int, method: str, table: dict | None = None, **meta) -> None:
        text = visible(str(text))
        text = text.strip() if typ == "table" else " ".join(text.split())
        page = max(int(page or 1), 1)
        if not text or (typ in ("title", "text") and LN.blank(text)) \
                or LN.same_line(self.last(), typ, text, page, meta.get("layer", "")):
            return                                           # nothing to read (rule 6), or the same line again (rule 1)
        doc_id = self.doc["doc_id"]
        self.items.append(Element(doc_id, f"{doc_id}:{len(self.items) + 1}", self.doc.get("kb", ""), typ,
                                  page, text, list(self.section), table=deep(table),
                                  meta=deep({**self.base, **self.part, "method": method, **meta}),
                                  extractor=f"etl:{method}"))

    def heading(self, text: str, level: int, page: int) -> None:
        text = " ".join(visible(text).split())
        if not text or LN.blank(text):                       # nothing to read: opens no section (rule 6)
            return
        if LN.sentence(text):                                # a paragraph marked as a title (rule 5)
            self.add("text", text, page, "docling")
        elif not LN.same_line(self.last(), "title", text, max(int(page or 1), 1)):   # the same title again
            open_heading(self.heads, level, text)            # opens nothing (rule 1)
            self.add("title", text, page, "docling")

    def table(self, t: dict, page: int, method: str, title: str = "", kind: str = "table_row", **meta) -> None:
        cols, rows = [visible(str(c)) for c in t["columns"]], [[visible(str(v)) for v in r] for r in t["rows"]]
        title = visible(title)
        if not rows:
            return
        for key in ("header_rule", "header_doubt", "header_judge", "drawn_marks"):  # how the header was found /
            # why not sure / the judge / cells whose value is a mark drawn on the page (drawn_marks.py)
            if t.get(key):
                meta[key] = t[key]
        self.add("table", (title + "\n" if title else "") + markdown(cols, rows), page, method,
                 table={"columns": cols, "rows": rows}, **meta)
        for rec in R.records({"columns": cols, "rows": rows}):
            head = " | ".join(x for x in (title, rec["section"]) if x)
            self.add("record", (head + " | " if head else "") + rec["text"], page, method,
                     record_kind=kind, fields=rec["fields"], **meta)


def llm_tables(answer: dict, page: int) -> list[dict]:
    """The LLM's tables of one page; parts it left side by side with the same rows are glued."""
    tables = [{"page": page, "columns": t["columns"], "rows": t["rows"], "title": t["title"], "method": "llm",
               "refs": []} for t in answer["tables"] if t["rows"]]
    return R.stitch(tables)


def inside_tables(d) -> set[str]:
    """Refs of the items inside tables: a cell with rich content (a list, a picture, several
    paragraphs) keeps its items under the table, and its text is already in the cell. They are not
    written again as text (no duplicates in Silver)."""
    refs, todo = set(), [c for t in d.tables for c in t.children]
    while todo:
        ref = todo.pop()
        if ref.cref not in refs:
            refs.add(ref.cref)
            todo += getattr(ref.resolve(d), "children", None) or []
    return refs


DROP_KINDS = {"logo", "decoration"}       # never information: every logo and design picture is left out


def informative(r: dict) -> bool:
    """A web picture's answer that goes into Silver: read (status ok), the model says it carries
    information, and its kind is not a logo or decoration. 25 Dec: 2 logos with words in them came
    back as 'information' (kind 'logo'); a logo is never data, whatever the words."""
    a = r.get("answer") or {}
    return r.get("status") == "ok" and bool(a.get("information")) and a.get("kind") not in DROP_KINDS


def cell_labels(d, name: str, pictures: dict) -> dict[tuple[str, int, int], str]:
    """Web pages: a picture inside a table cell that the vision model read -> its label, shown with the
    cell's text in the table and its records ('111 kWh (tre batterie)'). The cell's own text is not
    changed: the table's structure and the header judge's key come from it (records.grid_part).
    Returns: (table ref, row, column) of the cell -> '(label)'."""
    done: dict[tuple[str, int, int], str] = {}
    for t in d.tables:
        for c in t.data.table_cells:
            ref = getattr(c, "ref", None)
            if ref is None:
                continue
            labels = []
            for pref in inside(ref.resolve(d), d):
                r = pictures.get((name, pref)) or {}
                a = r.get("answer") or {}
                if informative(r):
                    labels.append(a.get("label") or a.get("title") or a.get("text"))
            labels = [x for x in labels if x]
            if labels:
                done[(t.self_ref, c.start_row_offset_idx, c.start_col_offset_idx)] = " ".join(f"({x})" for x in labels)
    return done


def layer(item, d) -> str:
    """'' for the page body; for Docling's notes layer: 'comment' (a reviewer's comment, in a comment
    group) or 'notes' (speaker notes)."""
    from docling_core.types.doc import ContentLayer, GroupLabel
    if getattr(item, "content_layer", None) != ContentLayer.NOTES:
        return ""
    parent = item.parent.resolve(d) if getattr(item, "parent", None) else None
    while getattr(parent, "label", None) == GroupLabel.INLINE:       # a piece of a sentence: its sentence's place
        parent = parent.parent.resolve(d) if getattr(parent, "parent", None) else None
    return "comment" if getattr(parent, "label", None) == GroupLabel.COMMENT_SECTION else "notes"


def from_docling(b: Builder, doc_id: str, path: Path, llm_pages: dict, pictures: dict,
                 judged: dict | None = None, use_ocr: bool = True, page_row: dict | None = None) -> None:
    """One DoclingDocument (one file) -> elements, in reading order. use_ocr False: the file's text is
    known exactly from elsewhere (the preview of a drawing with its own texts), so only its pictures
    read by the vision model are taken, no OCR text (as a PDF with a text layer is not OCR'd).
    page_row: the vision model's reading of a pixel page (pages.py), when OCR was not enough."""
    from docling_core.types.doc import ContentLayer, DoclingDocument
    from etl.transform.tables.llm_tables import chosen
    d = DoclingDocument.load_from_json(path)
    name = path.name[:-5]
    in_table = inside_tables(d)
    audio = bool(d.origin and d.origin.mimetype.startswith("audio/"))
    web = bool(d.origin and d.origin.filename == page_json.STREAM)
    labelled = cell_labels(d, name, pictures) if web else {}
    rules = R.tables(d, judged, labelled)
    marks = DM.find(d, pixel_pages.picture_path(doc_id, name)) if DM.applies(d) else {}   # dots, ticks drawn in cells
    for p, page_marks in marks.items():
        DM.fill([t for t in rules if t["page"] == p], page_marks)
    first_ref = {t["refs"][0]: t for t in rules}            # a table split in parts: emitted at its first part
    done_pages: set[int] = set()
    vision = pixel_pages.replaces_tables(page_row)          # a lost header, read again from the pixels
    # the body and the notes layer (speaker notes, comments) in reading order; furniture is left out (Clean),
    # except page content the layout model put in it (lines.py rule 3); a sentence split by inline
    # formatting comes once, joined (rule 2)
    furniture = LN.Furniture(d)
    lines = []
    for item, text in LN.units(d, {ContentLayer.BODY, ContentLayer.NOTES, ContentLayer.FURNITURE}):
        if item.self_ref in in_table:                        # part of a table cell: in the table already
            continue
        if getattr(item, "content_layer", None) == ContentLayer.FURNITURE:
            if item.self_ref in furniture.content:
                lines.append((item, text, "content"))
        elif LN.label(item) in LN.TEXT and getattr(item, "content_layer", None) == ContentLayer.BODY \
                and furniture.missed(item, text):           # a running header or page number it missed
            continue
        else:
            lines.append((item, text, ""))
    noise = LN.noise([(item.self_ref, item.prov[0].page_no if getattr(item, "prov", None) else 1, text)
                      if LN.label(item) in LN.TEXT else (item.self_ref, None, "")
                      for item, text, _ in lines]) if LN.paged(d) else set()    # OCR noise (rule 4)
    for item, text, kind in lines:
        if item.self_ref in noise:
            continue
        label = getattr(item.label, "value", str(item.label))
        if not use_ocr and label not in PICTURE_LABELS:     # OCR text of a text known exactly: left out
            continue
        page = item.prov[0].page_no if getattr(item, "prov", None) else 1
        notes = layer(item, d)
        if kind == "content":                                # page content labelled as furniture: a body line
            b.add("text", text, page, "docling")
        elif notes:                                          # notes layer: its text only
            if label in TEXT_LABELS and not is_boilerplate(doc_id, text):
                b.add("text", text, page, "docling", layer=notes)
        elif label in HEAD_LABELS:
            b.heading(text, 0 if label == "title" else max(getattr(item, "level", 1), 1), page)
        elif label in TEXT_LABELS:
            if not is_boilerplate(doc_id, text):
                b.add("text", text, page, "asr" if audio else "docling")
        elif label == "table":
            llm = llm_pages.get((name, page))
            use = chosen(llm) if llm else None              # the page picture's reading, or the LLM's answer
            if vision:                                       # read from the pixels, checked against OCR: before the
                if page not in done_pages:                   # LLM tables (rebuilt from the same OCR text)
                    done_pages.add(page)
                    for t in vision:
                        b.table({"columns": t["columns"], "rows": t["rows"]}, page, "vision", title=t["title"],
                                model=page_row.get("model", ""), grounded=True,
                                **({"ocr_weak": True} if page_row.get("weak_ocr") else {}))
            elif use:
                if page not in done_pages:                   # all LLM tables of the page at its first table
                    done_pages.add(page)
                    answer, method, model = use
                    tables = llm_tables(answer, page)
                    DM.fill(tables, marks.get(page, []))     # a reader copies text only: the drawn marks
                    for t in tables:
                        b.table(t, page, method, title=t.get("title", ""), model=model,
                                **({"grounded": True} if method == "vision" else {}))
            elif item.self_ref in first_ref:
                t = first_ref[item.self_ref]
                n = sum(1 for ref, _, _ in labelled if ref in t["refs"])
                b.table(t, page, t["method"], **({"vision_cells": n} if n else {}))
        elif label in PICTURE_LABELS and web:            # a web picture: only its information, if any
            r = pictures.get((name, item.self_ref)) or {}
            a = r.get("answer") or {}
            if informative(r):
                meta = {"model": r.get("model", ""), "grounded": bool(r["check"]["grounded"]),
                        "picture_class": r.get("class", ""), "picture_place": r.get("place", ""),
                        "picture_kind": a.get("kind", "")}        # 'screenshot': example values, not specs
                b.add("text", " | ".join(x for x in (a["kind"], a["title"], a["text"]) if x), page, "vision", **meta)
                if a["columns"] and a["rows"]:
                    b.table({"columns": a["columns"], "rows": a["rows"]}, page, "vision", title=a["title"],
                            kind="chart_point", **meta)
        elif label in PICTURE_LABELS:
            caption = item.caption_text(d) if use_ocr and hasattr(item, "caption_text") else ""
            if caption:
                b.add("text", caption, page, "docling")
            r = pictures.get((name, item.self_ref))
            native = chart_data(item)
            if native is not None:                           # the chart's own data, read from the file
                t = R.table_of(R.grid_part(native, page, item.self_ref), set())
                b.table(t, page, t["method"], title=item.meta.tabular_chart.title or caption, kind="chart_point",
                        picture_class=label_of(item)[0])
            elif not (r and r.get("status") == "ok"):        # not read by the model: keep the OCR text inside,
                inside = [c.resolve(d) for c in item.children]   # but not the running header it also covers
                ocr = " ".join(x.text for x in inside if getattr(x, "text", "") and not furniture.missed(x, x.text))
                if use_ocr and ocr.strip():
                    b.add("text", ocr, page, "docling", ocr_in_picture=True)
            else:
                a, meta = r["answer"], {"model": r.get("model", ""), "grounded": bool(r["check"]["grounded"]),
                                        "picture_class": r.get("class", "")}
                b.add("text", " | ".join(x for x in (a["kind"], a["title"], a["text"]) if x), page, "vision", **meta)
                if a["columns"] and a["rows"]:
                    b.table({"columns": a["columns"], "rows": a["rows"]}, page, "vision", title=a["title"],
                            kind="chart_point", **meta)
    if use_ocr and page_row and page_row.get("status") == "ok" and page_row.get("weak_ocr"):
        a = page_row["answer"]                               # weak OCR: the vision model's reading, beside OCR's
        meta = {"model": page_row.get("model", ""), "grounded": bool((page_row.get("check") or {}).get("grounded")),
                "ocr_weak": True}
        b.add("text", a["text"], 1, "vision", **meta)
        if not d.tables and not vision:                      # tables OCR did not find at all
            for t in a["tables"]:
                if t["rows"]:
                    b.table({"columns": t["columns"], "rows": t["rows"]}, 1, "vision", title=t["title"], **meta)


def own_items(doc_id: str, files: list[Path]) -> list[dict]:
    """Own readers: structured data, CAD / SVG text, data hidden in web pages, <div> tables."""
    settings = config.source(doc_id)
    return [it for f in files for it in readers.read(f, settings)]


def from_readers(b: Builder, items: list[dict]) -> None:
    for it in items:
        method = "embedded-json" if it["kind"] == "spec_card" else "reader"
        text = (it["section"] + " | " if it["section"] else "") + it["text"]
        b.add("record" if it["fields"] else "text", text, 1, method, record_kind=it["kind"],
              fields=it["fields"] or None)


def not_read(parsed: Path, part: str) -> list[dict]:
    """The files of one parsed document that Docling did not read: part, file, status, reason.
    'skipped' (a format Docling does not take: DXF, SVG) and 'failure' (e.g. JSON data) are read by
    the own readers; 'error' = the reading failed (an exception)."""
    p = parsed / "_parse.json"
    rows = json.loads(p.read_text(encoding="utf-8"))["files"] if p.exists() else []
    return [{"part": part, "file": r["file"], "status": r["status"],
             "reason": (r.get("error") or "; ".join(r.get("errors") or []))[:150]}
            for r in rows if r["status"] not in ("success", "partial_success")]


def elements(doc: dict) -> list[Element]:
    """All Elements of one Bronze document and the files inside it, checked against the Silver schema."""
    b = Builder(doc)
    missed: list[dict] = []
    parts = [r["title"] for r in config.normalized_rows(doc["doc_id"])]
    for row in config.normalized_rows(doc["doc_id"]):
        b.part = {"file": row["title"]} | ({"part": row["doc_id"]} if row["doc_id"] != doc["doc_id"] else {})
        b.heads = []                                         # each part starts with no open heading
        src, parsed = config.ROOT / row["out"], config.path("parse") / row["doc_id"]
        llm_pages = {(r["file"], r["page"]): r for r in jsonl(parsed / "tables_llm.jsonl") if r.get("check")}
        pictures = {(r["file"], r["ref"]): r for r in jsonl(parsed / "pictures.jsonl")}
        judged = {r["key"]: r["answer"] for r in jsonl(parsed / "tables_judge.jsonl")   # header judge, check passed
                  if (r.get("check") or {}).get("ok")}
        pixel = {r["file"]: r for r in jsonl(parsed / "pages.jsonl") if r.get("status") == "ok"}  # pages.py
        files = inputs(src)
        own = own_items(doc["doc_id"], files)
        exact = any(it["kind"] == "drawing_text" for it in own)   # a drawing with its own texts: no OCR of its preview
        for f in files:
            if (parsed / f"{f.name}.json").exists():
                from_docling(b, doc["doc_id"], parsed / f"{f.name}.json", llm_pages, pictures, judged,
                             use_ocr=not exact, page_row=pixel.get(f.name))
        from_readers(b, own)
        missed += not_read(parsed, row["title"])
    if not b.items:                                  # nothing read: an error the run counts, never a silent empty document
        why = "; ".join(f"{m['part']} > {m['file']}: {m['status']} ({m['reason']})" for m in missed)
        raise ValueError("nothing read: " + (why or "no text in " + ", ".join(parts))[:400])
    for m in missed:                                 # the document has content, one of its files failed
        if m["status"] == "error":
            log.warning("%s: %s > %s not read (%s)", doc["doc_id"], m["part"], m["file"], m["reason"])
    for el in b.items:
        err = next(validator().iter_errors(asdict(el)), None)
        if err is not None:
            raise ValueError(f"{el.element_id}: not a valid Silver element ({err.message[:200]})")
    return b.items
