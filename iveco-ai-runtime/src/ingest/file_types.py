"""The file types the platform accepts, from ONE list: config/file_types.yaml.

Used by the security gate (src/ingest/security.py) and by the ETL's Detect step (etl/transform/detect.py),
so the gate lets in exactly the families the ETL can convert. A new format = one line of config.
"""
from __future__ import annotations

import zipfile
from functools import lru_cache
from pathlib import Path

import magic
import yaml

CONFIG = Path(__file__).resolve().parents[2] / "config" / "file_types.yaml"
OOXML_PARTS = {      # libmagic may call an Office file just 'zip': the part inside tells which one
    "word/document.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xl/workbook.xml": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "ppt/presentation.xml": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}


@lru_cache(maxsize=1)
def load() -> dict:
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))


def detect_mime(path: Path) -> str:
    """MIME type from the bytes (magic), never from the name."""
    mime = magic.from_file(str(path), mime=True)
    if mime in ("application/zip", "application/octet-stream") and zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
        for part, office in OOXML_PARTS.items():
            if part in names:
                return office
    return mime


def family(mime: str, ext: str) -> str:
    """Family of a file ('unknown' = not accepted): exact MIME types, then prefixes, then text/plain
    by its extension."""
    fams = load()["families"]
    for name, spec in fams.items():
        if mime in spec.get("mime", ()):
            return name
    for name, spec in fams.items():
        if any(mime.startswith(p) for p in spec.get("prefix", ())):
            return name
    if mime == "text/plain":
        for name, exts in load()["text_plain"].items():
            if ext in exts or "*" in exts:
                return name
    return "unknown"


def extension_ok(mime: str, fam: str, ext: str) -> bool:
    """Does the file name agree with the type found in the bytes?"""
    if mime == "text/plain":
        exts = load()["text_plain"].get(fam, ())
    else:
        exts = load()["families"].get(fam, {}).get("ext", ())
    return ext in exts or "*" in exts
