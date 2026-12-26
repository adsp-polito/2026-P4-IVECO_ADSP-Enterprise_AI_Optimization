"""Pages that carry their content as JSON (a headless CMS such as Sitecore JSS): the rules and the
walk over such a page, shared by the crawler (which pictures to download) and the ETL (what to read).

The rules are in config/page_json.yaml, one block per CMS. A page = areas (jss-main ...) of parts
(components); a part = its own tags + the parts inside it (lists of items, linked items, its own
areas). Parts with no information (skip_parts) and button or link tags (skip_fields) are left out,
with everything inside them. Pictures: design tags are left out; every other picture of a part that
is read may hold information, so the crawler downloads it and the ETL checks it one by one.
Nothing here is about one site.
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
from functools import lru_cache
from pathlib import Path
from typing import Iterator

import yaml

RULES_FILE = Path(os.getenv("PAGE_JSON_CONFIG",
                            str(Path(__file__).resolve().parents[2] / "config" / "page_json.yaml")))
NOT_A_FILE = re.compile(r"^(data:|about:|javascript:|blob:)|\.svg(\?|#|$)", re.I)   # inline data, vector icons


@lru_cache(maxsize=4)
def rules(cms: str = "sitecore_jss") -> dict:
    """One CMS block of config/page_json.yaml."""
    return yaml.safe_load(RULES_FILE.read_text(encoding="utf-8"))[cms]


def state(page: str, R: dict) -> dict | None:
    """The page JSON inside <script id="...">, or None."""
    m = re.search(rf'<script[^>]*\bid="{re.escape(R["script_id"])}"[^>]*>(.*?)</script>', page, re.S)
    try:
        return json.loads(m.group(1)) if m else None
    except json.JSONDecodeError:
        return None


def obj(v) -> dict:
    """v when it is a JSON object, else {}: a page JSON of an unexpected shape is read as empty."""
    return v if isinstance(v, dict) else {}


def route(page: str, R: dict) -> dict:
    """The page itself in its JSON (areas, name ...); {} for a page without page JSON."""
    return obj(obj(obj(state(page, R)).get("sitecore")).get("route"))


def text(v) -> str:
    """A tag's text: {"value": "..."} (a CMS field) or a plain string; '' for links, pictures, flags."""
    if isinstance(v, dict):
        v = v.get("value")
    return v.strip() if isinstance(v, str) else ""


def is_picture(v) -> bool:
    """A CMS picture field: {"value": {"src": ...}} with a src."""
    return isinstance(v, dict) and isinstance(v.get("value"), dict) and bool((v["value"].get("src") or "").strip())


def own_tags(node: dict, R: dict) -> dict:
    """The tags of one part, in the page's order, without button and link tags."""
    own = {**(node["fields"] if isinstance(node.get("fields"), dict) else {}),
           **{k: v for k, v in node.items() if k not in ("fields", "placeholders")}}
    return {k: v for k, v in own.items() if k not in R["skip_fields"]}


def walk(page: str, R: dict) -> Iterator[tuple[int, dict]]:
    """Every part that is read, in page order (a part, then the parts inside it): (level, its tags).
    Level 2 = a part of a page area; the parts inside a part are one level deeper. A stack, not
    recursion: a page of any depth cannot stop the run; parts deeper than R['max_depth'] are not read."""
    areas = obj(route(page, R).get("placeholders"))
    stack = [(2, c) for a in reversed(R["areas"]) for c in reversed(areas.get(a) or []) if isinstance(c, dict)]
    while stack:
        level, node = stack.pop()
        if node.get("componentName") in R["skip_parts"] or level > R["max_depth"]:
            continue
        own = own_tags(node, R)
        yield level, own
        inner: list = []                             # lists of items, linked items, groups of tags
        for v in own.values():
            inner += v if isinstance(v, list) else [v] if isinstance(v, dict) and "value" not in v else []
        for area in obj(node.get("placeholders")).values():         # parts in the part's own areas
            inner += area if isinstance(area, list) else []
        stack += [(level + 1, c) for c in reversed(inner) if isinstance(c, dict)]


def picture_tags(own: dict, R: dict) -> list[tuple[str, dict]]:
    """The picture tags of one part that may hold information, in the page's order: (tag, value).
    Design tags are left out; a phone copy too, when its desktop picture is in the same part."""
    out = []
    for k, v in own.items():
        if not is_picture(v) or k in R["design_pictures"]:
            continue
        desktop = R["mobile_copies"].get(k)
        if desktop and is_picture(own.get(desktop)):
            continue
        out.append((k, v["value"]))
    return out


def text_pictures(value: str) -> list[dict]:
    """The <img> of a rich text, in order: src, alt, and whether it is inside a table cell."""
    if "<img" not in value.lower():
        return []
    from bs4 import BeautifulSoup
    return [{"src": (im.get("src") or "").strip(), "alt": (im.get("alt") or "").strip(),
             "in_table": im.find_parent(["td", "th"]) is not None}
            for im in BeautifulSoup(value, "html.parser").find_all("img")]


def is_file(src: str) -> bool:
    """A picture file worth downloading (not inline data, not a vector icon)."""
    return bool(src) and not NOT_A_FILE.search(src)


def page_pictures(page: str, base_url: str, R: dict) -> list[dict]:
    """Every picture of a page that may hold information (for the crawler), once per URL:
    url, tag, place ('tag': a picture tag of a part | 'text': inside a text | 'table': inside a
    table cell), alt."""
    found: dict[str, dict] = {}
    for _, own in walk(page, R):
        for tag, v in picture_tags(own, R):
            if is_file(v["src"].strip()):
                url = urllib.parse.urljoin(base_url, v["src"].strip())
                found.setdefault(url, {"url": url, "tag": tag, "place": "tag", "alt": (v.get("alt") or "").strip()})
        for k, v in own.items():
            if k in R["texts"]:
                for p in text_pictures(text(v)):
                    if is_file(p["src"]):
                        url = urllib.parse.urljoin(base_url, p["src"])
                        found.setdefault(url, {"url": url, "tag": k, "place": "table" if p["in_table"] else "text",
                                               "alt": p["alt"]})
    return list(found.values())
