"""Ingestion lab (IVECO process 3): extraction approaches applied to the same Bronze documents.

Each approach turns one Bronze document into Elements (common schema: title | text | table |
record). Approaches are registered by name: a new approach is one function with @approach,
nothing else changes. src.ingest.run_approaches runs them all on the same content and records
time, size and cost, so quality / latency / cost can be compared.

Registered: the upload path (u0-formats) and the ETL (e1-etl, etl/): every file type, every source.
"""
from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from src.ingest.extract_pdf import Element

HTML = ("text/html",)
PDF = ("application/pdf",)


@dataclass(frozen=True)
class Approach:
    name: str
    family: str                       # web | pdf | upload | etl
    accepts: tuple[str, ...]          # MIME types ("*/*": every type)
    run: Callable[[Path, dict], list[Element]]
    summary: str
    version: str = "1"                # bump when the output changes (invalidates the cache)
    needs: tuple[str, ...] = ()       # external capabilities: "browser", "vision-llm"


APPROACHES: dict[str, Approach] = {}


def approach(name: str, family: str, accepts: tuple[str, ...], summary: str, version: str = "1",
             needs: tuple[str, ...] = ()):
    def deco(fn: Callable[[Path, dict], list[Element]]):
        APPROACHES[name] = Approach(name, family, accepts, fn, summary, version, needs)
        return fn
    return deco


def doc_meta(doc: dict) -> dict:
    return {"url": doc.get("url", ""), "kb": doc.get("kb", ""), "language": doc.get("language", ""),
            "source": doc.get("source", ""), "doc_title": html.unescape(doc.get("title", ""))}


def renumber(doc_id: str, els: list[Element]) -> list[Element]:
    for k, e in enumerate(els, start=1):
        e.element_id = f"{doc_id}:{k}"
    return els


# ---------------------------------------------------------------------------- uploads
# MIME types of the upload path (src.ingest.formats registers one extractor per type). Listed here
# so that importing the registry does not load every format library at start-up.
UPLOAD_TYPES = ("application/pdf", "image/png", "image/jpeg", "image/tiff", "image/webp",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "text/csv", "application/csv",
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                "text/html", "text/plain", "text/markdown", "message/rfc822")


@approach("u0-formats", "upload", UPLOAD_TYPES,
          "upload path: one extractor per file type (PDF incl. scans with OCR -> vision escalation, images, "
          "XLSX/CSV, DOCX, PPTX, HTML, TXT/MD, EML)")
def u0_formats(path: Path, doc: dict) -> list[Element]:
    from src.ingest import formats
    els, _ = formats.extract_any(path, doc["doc_id"], doc.get("kb", ""), doc_meta(doc))
    return renumber(doc["doc_id"], els)


# ---------------------------------------------------------------------------- ETL (etl/, Task 3)
def _etl_version() -> str:
    """Hash of the ETL code (etl/**/*.py), its config and the Silver schema: any change writes Silver
    again, nobody has to remember a version bump (the stage caches stay: Docling, LLM and vision
    answers are not redone)."""
    import hashlib
    root = Path(__file__).resolve().parents[2]
    files = sorted((root / "etl").rglob("*.py")) + [root / "config" / "etl.yaml",
                                                     root / "config" / "schemas" / "silver_element.json"]
    h = hashlib.sha256()
    for f in files:
        if f.exists():
            h.update(f.relative_to(root).as_posix().encode() + b"\0" + f.read_bytes())
    return "1+" + h.hexdigest()[:8]


@approach("e1-etl", "etl", ("*/*",),
          "ETL: Detect -> Normalize -> Docling (layout model, TableFormer, OCR ita+eng, Whisper) -> Clean -> "
          "Tables (LLM + grounding check, rules fallback) -> Pictures (vision model) -> Silver schema silver/1",
          version=_etl_version(), needs=("docling",))
def e1_etl(path: Path, doc: dict) -> list[Element]:
    from etl.pipeline import document_elements
    return document_elements(path, doc)
