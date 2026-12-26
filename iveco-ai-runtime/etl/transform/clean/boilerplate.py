"""Step 6 (Clean): remove the parts of a page that are not its content; keep the content.

Two signals, both general (no rule for one site or one page):
1. Docling's labels: a PDF page's header and footer (layout model, AI) and a web page's <header>,
   <footer> and <nav> (HTML structure) go to the 'furniture' layer, never to the content.
2. Boilerplate Removal by repetition: a text block found on at least config clean.min_share of one
   site's pages (and on at least clean.min_pages pages) belongs to the site's template (menus,
   breadcrumbs, cookie text, contact boxes), not to one page's content. Headings and tables are
   never removed this way: a heading gives context, and a spec value can repeat on many engine pages.
A new site needs no new rule: its template is learned from its own pages.
Pages read from their own JSON (parse/page_json.py) are not used here: their tags already left the
menus, footer and banners out (tags only, no repetition rule).

Input:  data/parse/<doc_id>/*.json (web pages)     Output: data/parse/_boilerplate.json
Run:    .venv/bin/python -m etl.transform.clean.boilerplate
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from functools import lru_cache
from urllib.parse import urlparse

from etl import config
from etl.transform.parse import page_json

C = config.load()["clean"]
BLOCK_LABELS = {"text", "paragraph", "list_item", "caption", "reference", "footnote"}


def block_key(text: str) -> str:
    return hashlib.sha1(" ".join(text.split()).casefold().encode()).hexdigest()[:16]


def site(doc_id: str) -> str:
    """The web site of a document ('' for uploads: they have no site template)."""
    return urlparse(config.bronze_row(doc_id).get("url", "")).netloc


def blocks(doc) -> set[str]:
    """Keys of the body text blocks of one DoclingDocument (headings and tables excluded); a sentence
    split by inline formatting is one block, as Silver writes it (lines.py rule 2)."""
    from etl.transform.clean.lines import units
    return {block_key(text) for item, text in units(doc)
            if getattr(item, "label", None) in BLOCK_LABELS and text.strip()}


def build() -> dict:
    """Per site: the blocks found on at least min_share of its pages (and min_pages pages)."""
    from docling_core.types.doc import DoclingDocument
    pages: dict[str, set[str]] = defaultdict(set)
    seen: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for folder in sorted(p for p in config.path("parse").iterdir() if (p / "_parse.json").exists()):
        host = site(folder.name)
        if not host:
            continue
        for f in folder.glob("*.html.json"):
            d = DoclingDocument.load_from_json(f)
            if d.origin and d.origin.filename == page_json.STREAM:     # read by its tags
                continue
            pages[host].add(folder.name)
            for key in blocks(d):
                seen[host][key].add(folder.name)
    out = {"settings": C, "sites": {}}
    for host, docs in pages.items():
        limit = max(C["min_pages"], C["min_share"] * len(docs))
        template = {k: len(d) for k, d in seen[host].items() if len(d) >= limit}
        out["sites"][host] = {"pages": len(docs), "template_blocks": template}
    path = config.path("parse") / "_boilerplate.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


@lru_cache(maxsize=1)
def _template() -> dict:
    path = config.path("parse") / "_boilerplate.json"
    return json.loads(path.read_text(encoding="utf-8"))["sites"] if path.exists() else {}


def is_boilerplate(doc_id: str, text: str) -> bool:
    """True when this text block is part of the document's site template."""
    host = site(doc_id)
    return bool(host) and block_key(text) in _template().get(host, {}).get("template_blocks", {})


if __name__ == "__main__":
    for host, s in build()["sites"].items():
        print(f"{host}: {s['pages']} pages, {len(s['template_blocks'])} template blocks removed from every page")
