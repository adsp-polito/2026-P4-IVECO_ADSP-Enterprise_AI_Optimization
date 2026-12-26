"""Security gate for any file entering the system (dataset ingestion, user upload, ETL, files inside a
container).

Checks, in order, before any parser touches the bytes:
  1. size limit
  2. file type detected from MAGIC BYTES (not the extension) must be in the allowlist
     (config/file_types.yaml, the same list as the ETL's Detect step: src/ingest/file_types.py)
  3. extension must agree with the detected type (blocks renamed executables)
  4. zip-bomb guard for every zip container (Office, OpenDocument, zip): unpacked size and ratio limits
     from the zip's own headers, before anything is unpacked; a broken zip is rejected
  5. PDF: encrypted or too many pages
Parsing itself then runs in an isolated worker process with a time limit (src.ingest.sandbox).
All limits are config (env) so production can tune them without code changes.
"""
from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass
from pathlib import Path

from src.ingest.file_types import detect_mime, extension_ok, family

MAX_FILE_MB = float(os.getenv("INGEST_MAX_FILE_MB", "200"))
MAX_UNZIPPED_MB = float(os.getenv("INGEST_MAX_UNZIPPED_MB", "500"))
MAX_ZIP_RATIO = float(os.getenv("INGEST_MAX_ZIP_RATIO", "100"))
MAX_PDF_PAGES = int(os.getenv("INGEST_MAX_PDF_PAGES", "3000"))
ZIP_MAGIC = b"PK\x03\x04"


class RejectedFile(Exception):
    pass


@dataclass
class Verdict:
    mime: str
    ext: str
    size_mb: float
    family: str = ""


def check_zip(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile as e:
        raise RejectedFile(f"broken zip container: {e}") from None
    total = sum(i.file_size for i in infos) / 1e6
    packed = max(sum(i.compress_size for i in infos) / 1e6, 1e-6)
    if total > MAX_UNZIPPED_MB or total / packed > MAX_ZIP_RATIO:
        raise RejectedFile(f"zip-bomb guard: {total:.0f} MB unpacked, ratio {total / packed:.0f}")


def check_file(path: Path) -> Verdict:
    size_mb = path.stat().st_size / 1e6
    if size_mb > MAX_FILE_MB:
        raise RejectedFile(f"too large: {size_mb:.1f} MB > {MAX_FILE_MB} MB")
    mime = detect_mime(path)
    ext = path.suffix.lower()
    fam = family(mime, ext)
    if fam == "unknown":
        raise RejectedFile(f"type not allowed: {mime}")
    if not extension_ok(mime, fam, ext):
        raise RejectedFile(f"extension {ext} does not match detected type {mime}")
    with open(path, "rb") as f:
        if f.read(4) == ZIP_MAGIC:
            check_zip(path)
    if mime == "application/pdf":
        import pymupdf
        with pymupdf.open(path) as d:
            if d.is_encrypted:
                raise RejectedFile("encrypted PDF")
            if len(d) > MAX_PDF_PAGES:
                raise RejectedFile(f"too many pages: {len(d)}")
    return Verdict(mime=mime, ext=ext, size_mb=size_mb, family=fam)
