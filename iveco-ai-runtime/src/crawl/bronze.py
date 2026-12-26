"""Read access to the Bronze layer written by src.crawl.run_crawl.

Catalog rows store blob paths relative to the catalog folder (portable between the VM, a laptop
and Blob Storage); this module resolves them.
"""
from __future__ import annotations

import json
from pathlib import Path, PurePosixPath, PureWindowsPath


def resolve(base: Path, row: dict) -> Path:
    p = row.get("path", "")
    cand = [base / p] if p and not Path(p).is_absolute() else [Path(p)] if p else []
    name = PureWindowsPath(p).name if "\\" in p else PurePosixPath(p).name
    if row.get("sha256") and name:
        cand.append(base / "blobs" / row["sha256"][:2] / name)
    for c in cand:
        if c.exists():
            return c
    raise FileNotFoundError(f"blob for {row.get('doc_id') or row.get('url')} not found under {base}")


def load_catalog(catalog: Path) -> list[dict]:
    """Catalog rows with an absolute `abs_path` for the document and for each asset."""
    base = catalog.parent
    rows = []
    for line in catalog.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        r["abs_path"] = str(resolve(base, r))
        for a in r.get("assets", []):
            try:
                a["abs_path"] = str(resolve(base, a))
            except FileNotFoundError:
                a["abs_path"] = ""
        rows.append(r)
    return rows
