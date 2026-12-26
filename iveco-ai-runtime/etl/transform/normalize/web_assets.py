"""Step 3 (Normalize), web pages: the pictures the crawler downloaded with a page -> next to the page.

The crawler keeps a page's pictures as Bronze blobs (catalog row 'assets': role 'picture' = named in
the page JSON, 'table_image' = inside an HTML table). Each one goes through the platform's security
gate (src/ingest/security.py) like every other file, then is copied to
data/normalized/<doc_id>/assets/<sha256>.<ext>; assets.json lists them (URL -> file, tag, place, alt).
A picture the gate rejects (or a missing blob) is listed with the reason and left out, never the page.
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from src.ingest.security import check_file

ROLES = {"picture", "table_image"}
LISTING = "assets.json"


def pictures(doc: dict) -> list[dict]:
    """The page's pictures in its catalog row."""
    return [a for a in doc.get("assets") or [] if a.get("role") in ROLES]


def key(doc: dict) -> str:
    """Changes when a picture of the page is added, removed or changed (part of the Normalize stamp);
    '' for a page without pictures (its stamp stays as it was)."""
    names = sorted(f"{a['url']}={a.get('sha256', '')}" for a in pictures(doc))
    return hashlib.sha256("\n".join(names).encode()).hexdigest()[:16] if names else ""


def copy(doc: dict, out_dir: Path) -> list[dict]:
    """The page's pictures -> out_dir/assets/ (after the security gate) and out_dir/assets.json."""
    folder, listing = out_dir / "assets", out_dir / LISTING
    if folder.exists():                              # pictures of an earlier version of the page
        shutil.rmtree(folder)
    listing.unlink(missing_ok=True)
    rows = []
    for a in pictures(doc):
        row = {k: a.get(k, "") for k in ("url", "role", "tag", "place", "alt", "sha256", "content_type")}
        src = Path(a.get("abs_path") or "")
        try:
            if not src.is_file():
                raise FileNotFoundError("blob not in Bronze")
            check_file(src)                          # the security gate, as for every file
            folder.mkdir(parents=True, exist_ok=True)
            dst = folder / f"{a['sha256']}{src.suffix.lower()}"
            if not dst.exists():
                shutil.copyfile(src, dst)
            row.update(file=f"assets/{dst.name}", status="ok")
        except Exception as e:                       # the page is still read, without this picture
            row.update(status="rejected", error=f"{type(e).__name__}: {e}"[:200])
        rows.append(row)
    if rows:
        listing.write_text(json.dumps({"page_url": doc.get("final_url") or doc.get("url", ""), "pictures": rows},
                                      ensure_ascii=False, indent=1), encoding="utf-8")
    return rows
