"""Multi-format extraction with a plugin registry.

Every supported file type maps (by detected MIME type) to one extractor function that returns
Elements in the common schema. Adding a new format = one function + one @register line; nothing
else in the pipeline changes (extensibility). Every file passes the security gate first.

Escalation ladder (cheap -> expensive), applied per page/image:
  native parser  ->  OCR (Tesseract, local, $0)  ->  vision LLM via LiteLLM (only if OCR confidence is low,
                                                     e.g. handwriting, photos, poor scans)
"""
from __future__ import annotations

import csv
import email
import email.policy
import io
import os
import re
import statistics
import tempfile
from pathlib import Path
from typing import Callable

from src.ingest.extract_pdf import DocStats, Element, _clean, _table_markdown, extract_pdf
from src.ingest.security import check_file

Extractor = Callable[[Path, str, str, dict], tuple[list[Element], DocStats]]
REGISTRY: dict[str, Extractor] = {}

# measured on tests: clean print 94.5, good handwriting 87.7 (but misread) -> 90 separates them
OCR_MIN_CONF = float(os.getenv("OCR_MIN_CONFIDENCE", "90"))
OCR_LANGS = os.getenv("OCR_LANGS", "eng+ita")
VISION_ENABLED = os.getenv("VISION_ESCALATION", "1") == "1"


def register(*mimes: str):
    def deco(fn: Extractor) -> Extractor:
        for m in mimes:
            REGISTRY[m] = fn
        return fn
    return deco


class _Builder:
    """Small helper to append Elements with running ids and section tracking."""

    def __init__(self, doc_id: str, collection: str, meta: dict, extractor: str):
        self.doc_id, self.collection, self.meta, self.extractor = doc_id, collection, meta, extractor
        self.items: list[Element] = []
        self.section: list[str] = []
        self.stats = DocStats(doc_id=doc_id)

    def title(self, text: str, page: int, level: int = 0) -> None:
        text = _clean(text)
        if not text:
            return
        self.section[:] = (self.section[:level] + [text])[: level + 1]
        self._add("title", text, page)
        self.stats.titles += 1

    def text(self, text: str, page: int) -> None:
        text = _clean(text)
        if text:
            self._add("text", text, page)
            self.stats.chars += len(text)

    def table(self, rows: list[list], page: int) -> None:
        rows = [[_clean(str(c)) if c is not None else "" for c in r] for r in rows]
        rows = [r for r in rows if any(r)]
        if len(rows) < 2 or max(len(r) for r in rows) < 2:
            return
        t = {"columns": rows[0], "rows": rows[1:]}
        self._add("table", _table_markdown(t), page, table=t)
        self.stats.tables += 1

    def _add(self, typ: str, text: str, page: int, table: dict | None = None) -> None:
        self.items.append(Element(self.doc_id, f"{self.doc_id}:{len(self.items) + 1}", self.collection, typ,
                                  page, text, list(self.section), table=table, meta=self.meta,
                                  extractor=self.extractor))

    def done(self) -> tuple[list[Element], DocStats]:
        self.stats.elements = len(self.items)
        self.stats.pages = max([e.page for e in self.items], default=0)
        return self.items, self.stats


# ------------------------------------------------------------------ OCR + vision escalation
OCR_MIN_WORD_SHARE = float(os.getenv("OCR_MIN_WORD_SHARE", "0.85"))   # share of words with conf >= 80
_GARBAGE = re.compile(r"[©®™§¶|~^{}<>\\]")


def ocr_image(img) -> tuple[str, float]:
    """Returns OCR text and a reliability score (0-100).

    Mean confidence alone is over-optimistic on handwriting (measured: 87.7 mean on handwriting that
    Tesseract misread). Score = mean confidence, but forced to 0 when fewer than OCR_MIN_WORD_SHARE
    of the words are individually confident or the text contains OCR garbage symbols.
    """
    import pytesseract
    data = pytesseract.image_to_data(img, lang=OCR_LANGS, output_type=pytesseract.Output.DICT)
    words = [(w, float(c)) for w, c in zip(data["text"], data["conf"]) if w.strip() and float(c) >= 0]
    if not words:
        return "", 0.0
    text = pytesseract.image_to_string(img, lang=OCR_LANGS)
    mean = statistics.mean(c for _, c in words)
    share = sum(c >= 80 for _, c in words) / len(words)
    if share < OCR_MIN_WORD_SHARE or _GARBAGE.search(text):
        return text, min(mean, share * 100, OCR_MIN_CONF - 1)
    return text, mean


def _llm_key() -> str:
    """The indexing component's own LiteLLM virtual key (Key Vault 'llm-key-indexing', limited to the
    vision models); LITELLM_MASTER_KEY only for a laptop run without the platform."""
    from src.platform import secrets
    return secrets.get("llm-key-indexing", default=os.environ.get("LITELLM_MASTER_KEY", ""))


def vision_transcribe(png_bytes: bytes) -> str:
    """Escalation for handwriting / bad scans: vision model behind the LiteLLM gateway."""
    import base64
    import httpx
    url = os.getenv("LITELLM_URL", "http://127.0.0.1:4000") + "/v1/chat/completions"
    body = {
        "model": os.getenv("VISION_MODEL", "vision"),
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "Transcribe all text in this image exactly, including handwriting. "
                                     "Render tables as Markdown tables. Output only the transcription."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png_bytes).decode()}},
        ]}],
        "max_tokens": 2000, "temperature": 0,
    }
    r = httpx.post(url, json=body, timeout=120, headers={"Authorization": f"Bearer {_llm_key()}"})
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"]


def _image_to_elements(b: _Builder, img, page: int) -> None:
    text, conf = ocr_image(img)
    if conf >= OCR_MIN_CONF and len(text.strip()) > 20:
        b.extractor = "ocr"
        b.text(text, page)
        return
    b.stats.escalation_pages.append(page)
    if VISION_ENABLED:
        buf = io.BytesIO(); img.convert("RGB").save(buf, "PNG")
        b.extractor = "vision"
        b.text(vision_transcribe(buf.getvalue()), page)
    elif text.strip():
        b.extractor = "ocr-lowconf"
        b.text(text, page)


# ------------------------------------------------------------------ extractors
@register("application/pdf")
def pdf(path, doc_id, collection, meta):
    """Digital PDFs: text layer + gated tables. Pages without a text layer (scans) go to OCR/vision."""
    import pymupdf
    from PIL import Image
    elements, stats = extract_pdf(path, doc_id, collection, meta)
    with pymupdf.open(path) as d:
        pages_with_text = {e.page for e in elements}
        scanned = [i + 1 for i, p in enumerate(d) if (i + 1) not in pages_with_text and p.get_images()]
        if scanned:
            b = _Builder(doc_id, collection, meta, "ocr")
            b.items = elements
            for pno in scanned:
                pix = d[pno - 1].get_pixmap(dpi=200)
                _image_to_elements(b, Image.open(io.BytesIO(pix.tobytes("png"))), pno)
            stats.escalation_pages += b.stats.escalation_pages
            elements = b.items
    stats.elements = len(elements)
    return elements, stats


@register("image/png", "image/jpeg", "image/tiff", "image/webp")
def image(path, doc_id, collection, meta):
    from PIL import Image, ImageOps
    b = _Builder(doc_id, collection, meta, "ocr")
    img = ImageOps.exif_transpose(Image.open(path))
    _image_to_elements(b, img, 1)
    return b.done()


@register("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
def xlsx(path, doc_id, collection, meta):
    """Each sheet -> contiguous non-empty blocks -> one table each (merged cells are filled)."""
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=False)
    b = _Builder(doc_id, collection, meta, "openpyxl")
    for sheet_no, ws in enumerate(wb.worksheets, start=1):
        for rng in list(ws.merged_cells.ranges):            # fill merged cells with top-left value
            v = ws.cell(rng.min_row, rng.min_col).value
            ws.unmerge_cells(str(rng))
            for row in ws.iter_rows(min_row=rng.min_row, max_row=rng.max_row, min_col=rng.min_col, max_col=rng.max_col):
                for c in row:
                    c.value = v
        b.title(f"Sheet: {ws.title}", sheet_no)
        block: list[list] = []

        def emit():
            rows = _trim_cols(block)
            if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                b.table(rows, sheet_no)
            else:                                            # captions, totals, notes -> text
                for r in rows:
                    b.text(" ".join(str(v) for v in dict.fromkeys(r) if v not in (None, "")), sheet_no)

        for row in ws.iter_rows(values_only=True):
            if any(v not in (None, "") for v in row):
                block.append(list(row))
            elif block:
                emit(); block = []
        if block:
            emit()
    return b.done()


def _trim_cols(rows: list[list]) -> list[list]:
    keep = [j for j in range(max(len(r) for r in rows)) if any(j < len(r) and r[j] not in (None, "") for r in rows)]
    return [[r[j] if j < len(r) else "" for j in keep] for r in rows]


@register("text/csv", "application/csv")
def csv_file(path, doc_id, collection, meta):
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    rows = list(csv.reader(io.StringIO(text), dialect))
    b = _Builder(doc_id, collection, meta, "csv")
    for i in range(0, len(rows) - 1, 200):                   # large CSVs -> 200-row table elements
        b.table([rows[0]] + rows[1 + i: 1 + i + 200], 1 + i // 200)
    return b.done()


@register("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
def docx(path, doc_id, collection, meta):
    import docx as _docx
    d = _docx.Document(path)
    b = _Builder(doc_id, collection, meta, "python-docx")
    body = d.element.body
    for child in body.iterchildren():
        tag = child.tag.split("}")[-1]
        if tag == "p":
            p = _docx.text.paragraph.Paragraph(child, d)
            style = (p.style.name or "").lower() if p.style is not None else ""
            m = re.match(r"heading (\d)", style)
            if m or style == "title":
                b.title(p.text, 1, level=int(m.group(1)) - 1 if m else 0)
            else:
                b.text(p.text, 1)
        elif tag == "tbl":
            t = _docx.table.Table(child, d)
            b.table([[c.text for c in r.cells] for r in t.rows], 1)
    return b.done()


@register("application/vnd.openxmlformats-officedocument.presentationml.presentation")
def pptx(path, doc_id, collection, meta):
    from pptx import Presentation
    prs = Presentation(path)
    b = _Builder(doc_id, collection, meta, "python-pptx")
    for sno, slide in enumerate(prs.slides, start=1):
        title = slide.shapes.title.text if slide.shapes.title is not None and slide.shapes.title.has_text_frame else f"Slide {sno}"
        b.title(title, sno)
        for sh in slide.shapes:
            if sh == slide.shapes.title:
                continue
            if sh.has_text_frame and sh.text_frame.text.strip():
                b.text(sh.text_frame.text, sno)
            if getattr(sh, "has_table", False) and sh.has_table:
                b.table([[c.text for c in r.cells] for r in sh.table.rows], sno)
            if getattr(sh, "has_chart", False) and sh.has_chart:
                ch = sh.chart
                cats = list(ch.plots[0].categories) if ch.plots else []
                rows = [["series"] + [str(c) for c in cats]]
                for s in ch.series:
                    rows.append([s.name] + list(s.values))
                b.table(rows, sno)
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            b.text("Speaker notes: " + slide.notes_slide.notes_text_frame.text, sno)
    return b.done()


@register("text/html")
def html(path, doc_id, collection, meta):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(Path(path).read_bytes(), "html.parser")
    for s in soup(["script", "style", "noscript"]):
        s.decompose()
    b = _Builder(doc_id, collection, meta, "html")
    for el in soup.find_all(["h1", "h2", "h3", "h4", "p", "li", "table"]):
        if el.name == "table":
            b.table([[c.get_text(" ") for c in tr.find_all(["th", "td"])] for tr in el.find_all("tr")], 1)
        elif el.name.startswith("h"):
            b.title(el.get_text(" "), 1, level=int(el.name[1]) - 1)
        elif not el.find_parent("table"):
            b.text(el.get_text(" "), 1)
    return b.done()


@register("text/plain", "text/markdown")
def text(path, doc_id, collection, meta):
    if Path(path).suffix.lower() == ".eml":
        return eml(path, doc_id, collection, meta)
    if Path(path).suffix.lower() == ".csv":
        return csv_file(path, doc_id, collection, meta)
    b = _Builder(doc_id, collection, meta, "text")
    para: list[str] = []
    for line in Path(path).read_text(errors="replace").splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)", line)
        if m:
            b.text("\n".join(para), 1); para = []
            b.title(m.group(2), 1, level=len(m.group(1)) - 1)
        elif not line.strip():
            b.text("\n".join(para), 1); para = []
        else:
            para.append(line)
    b.text("\n".join(para), 1)
    return b.done()


@register("message/rfc822")
def eml(path, doc_id, collection, meta):
    """E-mail: headers + body; attachments are extracted recursively through the same registry."""
    msg = email.message_from_bytes(Path(path).read_bytes(), policy=email.policy.default)
    b = _Builder(doc_id, collection, meta, "email")
    b.title(f"Email: {msg['subject'] or '(no subject)'}", 1)
    b.text(f"From: {msg['from']}\nTo: {msg['to']}\nDate: {msg['date']}", 1)
    body = msg.get_body(preferencelist=("plain", "html"))
    if body is not None:
        b.text(body.get_content(), 1)
    for i, att in enumerate(msg.iter_attachments(), start=1):
        name = att.get_filename() or f"attachment{i}"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / Path(name).name
            p.write_bytes(att.get_payload(decode=True) or b"")
            try:
                sub, _ = extract_any(p, f"{doc_id}#att{i}", collection, {**meta, "attachment": name})
                b.items.extend(sub)
            except Exception as e:  # rejected or unsupported attachment is logged, not fatal
                b.text(f"[attachment {name} skipped: {e}]", 1)
    return b.done()


# ------------------------------------------------------------------ entry point
def extract_any(path: Path, doc_id: str, collection: str, meta: dict) -> tuple[list[Element], DocStats]:
    verdict = check_file(Path(path))                     # security gate first
    fn = REGISTRY.get(verdict.mime)
    if fn is None:
        raise ValueError(f"no extractor registered for {verdict.mime}")
    elements, stats = fn(Path(path), doc_id, collection, {**meta, "mime": verdict.mime})
    return elements, stats
