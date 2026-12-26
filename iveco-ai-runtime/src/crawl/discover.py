"""URL discovery plugins (IVECO: Container Instance Crawling Orchestration).

A source in config/sources.yaml lists one or more discovery steps; each step names a plugin here.
New site type = one @plugin function. Sitemaps are read with a regex on <loc> (no XML entity
expansion, so XML bombs are harmless).
"""
from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from typing import Callable

from bs4 import BeautifulSoup

from src.crawl.fetcher import Fetcher

DISCOVERY: dict[str, Callable[[dict, Fetcher], list[str]]] = {}
JSS_RE = re.compile(r'<script[^>]*id="__JSS_STATE__"[^>]*>(.*?)</script>', re.S)
LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def plugin(name: str):
    def deco(fn):
        DISCOVERY[name] = fn
        return fn
    return deco


def _text(fetcher: Fetcher, url: str) -> str:
    res = fetcher.fetch(url)
    if not res.ok or not res.path:
        raise RuntimeError(f"discovery fetch failed for {url}: {res.error or res.status}")
    with open(res.path, "rb") as f:
        return f.read().decode("utf-8", errors="replace")


@plugin("list")
def list_urls(step: dict, fetcher: Fetcher) -> list[str]:
    return list(step["urls"])


@plugin("sitemap")
def sitemap(step: dict, fetcher: Fetcher) -> list[str]:
    inc = re.compile(step.get("include", ".*"))
    exc = re.compile(step["exclude"]) if step.get("exclude") else None
    urls = [u for u in LOC_RE.findall(_text(fetcher, step["url"])) if inc.search(u) and not (exc and exc.search(u))]
    return list(dict.fromkeys(urls))


def jss_state(html: str) -> dict | None:
    """Sitecore JSS page state (used by both iveco.com and fptindustrial.com)."""
    m = JSS_RE.search(html)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


def iter_components(node, name: str | None = None):
    """Yield every Sitecore component dict (optionally only those with componentName == name)."""
    if isinstance(node, dict):
        if "componentName" in node and (name is None or node.get("componentName") == name):
            yield node
        for v in node.values():
            yield from iter_components(v, name)
    elif isinstance(node, list):
        for v in node:
            yield from iter_components(v, name)


@plugin("sitecore_engine_series")
def sitecore_engine_series(step: dict, fetcher: Fetcher) -> list[str]:
    """FPT engine family pages, read from the EngineSeries component of each listing page."""
    out: list[str] = []
    for listing in step["urls"]:
        if step.get("include_listing", True):
            out.append(listing)
        state = jss_state(_text(fetcher, listing)) or {}
        for comp in iter_components(state, "EngineSeries"):
            for group in (comp.get("fields") or {}).get("familyGroups", []):
                for fam in group.get("families", []):
                    u = fam.get("detailUrl")
                    if u:
                        out.append(u)
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------- assets inside a page
SKIP_IMG = re.compile(r"(logo|icon-|favicon|flag|chat-ai|spinner|placeholder)", re.I)


def content_assets(html: str, base_url: str, opts: dict) -> list[dict]:
    """Images inside tables (meaning carried only by the pictogram), linked PDFs, and the pictures
    named in the page's own JSON that may hold information (option page_json_pictures = the CMS block
    of config/page_json.yaml; design pictures are not downloaded)."""
    soup = BeautifulSoup(html, "html.parser")
    root = soup.find("main") or soup.body or soup
    found: dict[str, dict] = {}
    if opts.get("table_images"):
        for ti, table in enumerate(root.find_all("table")):
            for img in table.find_all("img"):
                src = (img.get("src") or "").strip()
                if not src or src.startswith("data:") or src.lower().endswith(".svg") or SKIP_IMG.search(src):
                    continue
                url = urllib.parse.urljoin(base_url, src)
                found.setdefault(url, {"url": url, "role": "table_image", "table_index": ti,
                                       "alt": img.get("alt") or ""})
    if opts.get("pdf_links"):
        for a in root.find_all("a", href=True):
            href = a["href"].strip()
            if urllib.parse.urlsplit(href).path.lower().endswith(".pdf"):
                url = urllib.parse.urljoin(base_url, href)
                found.setdefault(url, {"url": url, "role": "linked_pdf", "anchor": a.get_text(" ", strip=True)[:120]})
    if opts.get("page_json_pictures"):
        from src.crawl import page_json
        for p in page_json.page_pictures(html, base_url, page_json.rules(opts["page_json_pictures"])):
            found.setdefault(p["url"], {**p, "role": "picture"})
    return list(found.values())


def doc_id_for(url: str, prefix: str) -> str:
    """Stable, readable document id from the URL path."""
    path = urllib.parse.urlsplit(url).path
    parts = [p for p in path.split("/") if p and p.lower() not in {"italy", "en", "engines", "-", "media"}]
    stem = re.sub(r"\.(pdf|html?)$", "", "-".join(parts[-3:]), flags=re.I)
    stem = re.sub(r"[^A-Za-z0-9\-]+", "-", stem).strip("-")[:80] or "root"
    return f"{prefix}_{stem}" if len(stem) > 2 else f"{prefix}_{hashlib.sha1(url.encode()).hexdigest()[:8]}"
