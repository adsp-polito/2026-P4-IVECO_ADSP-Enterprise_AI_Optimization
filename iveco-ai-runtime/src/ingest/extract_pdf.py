"""Multi-layer PDF extraction into the common Element Schema.

Layer 1 (all pages)      : PyMuPDF text blocks + font statistics -> titles / paragraphs, section_path.
Layer 2 (candidate pages): PyMuPDF table finder, only on numeric-dense pages (cheap gate).
Layer 3 (escalation)     : numeric-dense pages where Layer 2 finds no table are listed in
                           `escalation_pages`, for a page-vision approach (p4, planned).

Pure function per document -> stateless workers can run anywhere (VM, AKS job, Databricks job).
"""
from __future__ import annotations

import hashlib
import re
import statistics
from dataclasses import dataclass, field, asdict
from pathlib import Path

import pymupdf

NUM_RE = re.compile(r"\(?-?\$?\d[\d,]*\.?\d*\)?%?")
# generic numbered document structure (manuals, procedures, specifications; English + Italian)
STRUCT_RE = re.compile(r"^(chapter|section|part|annex|appendix|article|capitolo|sezione|parte|allegato|"
                       r"appendice|articolo)\s+[\dIVXLC]+\b", re.I)
TABLE_GATE_MIN_NUMBERS = 40     # page must contain at least this many numbers to try table detection
MAX_TABLES_PER_PAGE = 6


@dataclass
class Element:
    doc_id: str
    element_id: str
    collection: str
    type: str                       # title | text | table
    page: int                       # 1-based
    text: str
    section_path: list[str] = field(default_factory=list)
    table: dict | None = None       # {"columns": [...], "rows": [[...]]}
    meta: dict = field(default_factory=dict)
    extractor: str = "pymupdf"


@dataclass
class DocStats:
    doc_id: str
    pages: int = 0
    elements: int = 0
    titles: int = 0
    tables: int = 0
    table_candidate_pages: int = 0
    escalation_pages: list[int] = field(default_factory=list)
    chars: int = 0
    seconds_text: float = 0.0
    seconds_tables: float = 0.0


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean(s: str) -> str:
    return re.sub(r"[ \t]+", " ", s.replace(" ", " ")).strip()


def _block_text_and_font(block: dict) -> tuple[str, float, bool]:
    lines, sizes, bold = [], [], 0
    spans_total = 0
    for line in block.get("lines", []):
        parts = []
        for span in line.get("spans", []):
            t = span.get("text", "")
            if t.strip():
                parts.append(t)
                sizes.append(span.get("size", 0))
                spans_total += 1
                if "bold" in span.get("font", "").lower() or span.get("flags", 0) & 16:
                    bold += 1
        if parts:
            lines.append("".join(parts))
    text = _clean("\n".join(lines))
    size = statistics.median(sizes) if sizes else 0.0
    return text, size, spans_total > 0 and bold / spans_total > 0.6


def _is_title(text: str, size: float, bold: bool, body_size: float, mode: str = "font") -> bool:
    """mode 'font': larger OR bold short lines (reports, manuals); mode 'size': larger lines
    only, never bullets (brochures, where body text is often bold)."""
    if not text or len(text) > 160 or text.count("\n") > 2:
        return False
    if STRUCT_RE.match(text):
        return True
    if NUM_RE.fullmatch(text.replace(" ", "")):
        return False
    if mode == "size":
        return size >= body_size + 1.5 and not text.lstrip().startswith(("•", "-", "–", "*"))
    return size >= body_size + 1.5 or (bold and size >= body_size - 0.2 and len(text) < 100)


def running_lines(doc, margin: float = 0.08, share: float = 0.3) -> set[str]:
    """Running headers/footers: text lines in the top/bottom margin repeated on many pages
    (digits ignored, so page numbers do not matter)."""
    seen: dict[str, set[int]] = {}
    for pno, page in enumerate(doc):
        h = page.rect.height
        for b in page.get_text("dict")["blocks"]:
            for line in b.get("lines", []):
                if line["bbox"][3] <= h * margin or line["bbox"][1] >= h * (1 - margin):
                    key = _running_key("".join(s["text"] for s in line["spans"]))
                    if key and key != "#":
                        seen.setdefault(key, set()).add(pno)
    need = max(3, share * len(doc))
    return {k for k, pages in seen.items() if len(pages) >= need} | {"#"}


def _drop_running(block: dict, running: set[str], h: float, margin: float = 0.08) -> dict:
    lines = [ln for ln in block.get("lines", [])
             if not ((ln["bbox"][3] <= h * margin or ln["bbox"][1] >= h * (1 - margin))
                     and _running_key("".join(s["text"] for s in ln["spans"])) in running)]
    return {**block, "lines": lines}


def _running_key(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"\d+", "#", text)).strip().lower()


def _table_to_dict(tab) -> dict | None:
    rows = tab.extract()
    rows = [[_clean(c) if isinstance(c, str) else "" for c in r] for r in rows if any(c for c in r)]
    if len(rows) < 2 or max(len(r) for r in rows) < 2:
        return None
    header = rows[0]
    return {"columns": header, "rows": rows[1:]}


def _table_markdown(t: dict) -> str:
    cols = [c or " " for c in t["columns"]]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in t["rows"]:
        r = (r + [""] * len(cols))[: len(cols)]
        out.append("| " + " | ".join(c or " " for c in r) + " |")
    return "\n".join(out)


def page_regions(page) -> list:
    """Reading regions of a page. A landscape page with an empty vertical gutter in the middle is a
    two-page spread (brochures): read the left page, then the right one, instead of interleaving."""
    r = page.rect
    if r.width < 1.2 * r.height:
        return [r]
    mid = r.x0 + r.width / 2
    crossing = [b for b in page.get_text("blocks") if b[0] < mid - 4 and b[2] > mid + 4]
    if crossing:
        return [r]
    return [pymupdf.Rect(r.x0, r.y0, mid, r.y1), pymupdf.Rect(mid, r.y0, r.x1, r.y1)]


def extract_pdf(path: Path, doc_id: str, collection: str, meta: dict, tables: bool = True,
                split_spreads: bool = False, titles: str = "font", strip_running: bool = False,
                extractor: str = "pymupdf") -> tuple[list[Element], DocStats]:
    """Defaults = the Module-1 pipeline. Options: tables=False skips Layer 2 (the caller adds its
    own tables); split_spreads reads two-page spreads page by page; titles='size' ignores bold
    body text; strip_running drops running headers/footers."""
    import time

    stats = DocStats(doc_id=doc_id)
    elements: list[Element] = []
    section: list[str] = []
    doc = pymupdf.open(path)
    stats.pages = len(doc)
    running = running_lines(doc) if strip_running else set()

    # body font size = most common span size across a sample of pages
    sample = [doc[i] for i in range(0, len(doc), max(1, len(doc) // 20))]
    sizes = [round(s["size"], 1) for p in sample for b in p.get_text("dict")["blocks"]
             for l in b.get("lines", []) for s in l.get("spans", []) if s.get("text", "").strip()]
    body_size = statistics.mode(sizes) if sizes else 10.0

    # titles='size': heading level = rank of the font size among the 4 largest title sizes
    # (chapter > series > page title ...), so the section path follows the typography
    levels: list[float] = []
    if titles == "size":
        pages = doc if len(doc) <= 200 else sample
        tsizes = {round(s["size"]) for p in pages for b in p.get_text("dict")["blocks"]
                  for l in b.get("lines", []) for s in l.get("spans", [])
                  if s.get("text", "").strip() and s["size"] >= body_size + 1.5}
        levels = sorted(tsizes, reverse=True)[:4]

    def level_of(text: str, size: float) -> int:
        if titles != "size" or not levels:
            return 0 if (STRUCT_RE.match(text) or size >= body_size + 3) else 1
        return min(range(len(levels)), key=lambda i: abs(levels[i] - size))

    n = 0
    for pno, page in enumerate(doc, start=1):
        # ---------------- Layer 1: text + structure ----------------
        t0 = time.perf_counter()
        regions = page_regions(page) if split_spreads else [None]
        blocks = [b for clip in regions for b in page.get_text("dict", sort=True, clip=clip)["blocks"]
                  if b.get("type") == 0]
        buf: list[str] = []

        def flush():
            nonlocal n
            if buf:
                txt = _clean("\n".join(buf))
                if txt:
                    n += 1
                    elements.append(Element(doc_id, f"{doc_id}:{n}", collection, "text", pno, txt,
                                            list(section), meta=meta, extractor=extractor))
                buf.clear()

        h = page.rect.height
        for b in blocks:
            if running:
                b = _drop_running(b, running, h)
            text, size, bold = _block_text_and_font(b)
            if not text:
                continue
            if _is_title(text, size, bold, body_size, titles):
                flush()
                level = level_of(text, size)
                last = elements[-1] if elements else None
                if (titles == "size" and last is not None and last.type == "title" and last.page == pno
                        and len(last.section_path) == min(level, len(section)) + 1 and section
                        and last.section_path[-1] == section[-1]):
                    # one heading set in several blocks ("THE F1" / "SERIES"): extend it
                    section[-1] = _clean(f"{section[-1]} {text}")
                    last.text, last.section_path = section[-1], list(section)
                    continue
                section[:] = section[:level] + [text]
                n += 1
                stats.titles += 1
                elements.append(Element(doc_id, f"{doc_id}:{n}", collection, "title", pno, text,
                                        list(section), meta=meta, extractor=extractor))
            else:
                buf.append(text)
        flush()
        stats.seconds_text += time.perf_counter() - t0

        # ---------------- Layer 2: tables (gated) ----------------
        page_text = page.get_text("text")
        stats.chars += len(page_text)
        if tables and len(NUM_RE.findall(page_text)) >= TABLE_GATE_MIN_NUMBERS:
            stats.table_candidate_pages += 1
            t1 = time.perf_counter()
            found = 0
            try:
                for tab in page.find_tables().tables[:MAX_TABLES_PER_PAGE]:
                    t = _table_to_dict(tab)
                    if t:
                        found += 1
                        n += 1
                        elements.append(Element(doc_id, f"{doc_id}:{n}", collection, "table", pno,
                                                _table_markdown(t), list(section), table=t, meta=meta,
                                                extractor=extractor))
            except Exception:
                pass
            stats.seconds_tables += time.perf_counter() - t1
            stats.tables += found
            if found == 0:
                stats.escalation_pages.append(pno)   # Layer 3 candidate

    stats.elements = len(elements)
    return elements, stats


def element_to_dict(e: Element) -> dict:
    return asdict(e)
