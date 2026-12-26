"""Step 3f: Normalize PDFs. PDF is already the canonical format, so we only CHECK it:
- password-protected -> cannot be read -> error (the pipeline puts it in quarantine)
- for every page: does it have a text layer, or is it only a picture (scan) that needs OCR?
The answer goes into pdf_info.json, so the Parse step knows which pages need OCR (slow) and which not (fast).
"""
import json
import shutil
from pathlib import Path

import pymupdf

from etl.config import setting

MIN_CHARS = setting("normalize", "pdf_min_chars")   # fewer real characters on a page = a scan


def normalize_pdf(src: Path, out_dir: Path) -> Path:
    with pymupdf.open(src) as pdf:
        if pdf.needs_pass:
            raise PermissionError("PDF is password-protected")
        pages = []
        for page in pdf:
            chars = len(page.get_text().strip())
            pages.append({"page": page.number + 1, "chars": chars, "needs_ocr": chars < MIN_CHARS})
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, out_dir / "document.pdf")
    info = {"pages": len(pages), "pages_needing_ocr": sum(p["needs_ocr"] for p in pages), "per_page": pages}
    (out_dir / "pdf_info.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    return out_dir / "document.pdf"
