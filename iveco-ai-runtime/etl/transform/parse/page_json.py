"""Step 5b (Parse): a page that carries its content as JSON -> that content as simple HTML.

Sites built on a headless CMS (IVECO and FPT: Sitecore JSS) send the whole page as JSON inside the
HTML, and JavaScript draws it in the browser: the HTML may even come without the text. The JSON
already labels every part with a tag, so the content is taken by its tags. The rules
(config/page_json.yaml) and the walk over the page are shared with the crawler (src/crawl/page_json.py):
  areas, skip_parts, skip_fields   what is read: the main content (no menus, buttons, forms, banners)
  titles, texts, one_value         tags whose text is a heading / content / a piece of one value
  design_pictures, mobile_copies   pictures that are only design (never downloaded)
The order comes from the page itself, never from the config: in each part its title comes first,
then its texts in the page's JSON order (plain texts together as one paragraph), then its pictures,
then the parts inside it, one heading level deeper. The page's own title is the first heading (h1).
Pictures: each one the crawler downloaded (Normalize put it in assets/, listed in assets.json) goes
to its place as an inline image (data: URI, so Docling never opens a file or the network), as a
small copy (config pictures.web.parse_side): enough for Docling's picture classifier and the place;
the pictures step reads the full file. A picture that was not downloaded (design, or a failed
download) is left out, and so is a file that is not a usable picture (broken, cut short, not an
image, more pixels than config pictures.web.max_pixels): it is logged, the page goes on.
While the page is built, a picture is only a mark; the marks become images when the page is
finished (a table made regular copies a merged cell, and its picture, into every slot it covers),
so the list of the pictures put in the page has exactly the pictures Docling reads, in the same
order. docling_parse.py attaches the list to Docling's pictures: the pictures step then knows what
each one is (file, tag, place, alt) and where it is (headings).
Characters: broken, control and invisible characters of the JSON are taken out of the built page
(clean/chars.py): one half of an emoji in one field must not stop the whole page.
Nothing here is about one site.
"""
from __future__ import annotations

import base64
import html
import json
import logging
import re
import urllib.parse
from io import BytesIO
from pathlib import Path

from etl import config
from etl.transform.clean.chars import visible
from src.crawl import page_json as pj

S = pj.rules("sitecore_jss")
SIDE = config.load()["pictures"]["web"]["parse_side"]   # pixels: the copy of a picture that Docling reads
MAX_PIXELS = config.load()["pictures"]["web"]["max_pixels"]   # a bigger picture is left out (decompression bomb)
log = logging.getLogger(__name__)
STREAM = "page_json.html"           # Docling's file name for a built page (clean, pictures, silver: by tags)
META = "iveco__web_picture"         # Docling picture meta field: what this page knows about the picture
TAG = re.compile(r"<[^>]+>")
HIDDEN = re.compile(r"<!--.*?-->|<(script|style|noscript|template)\b[^>]*>.*?</\1\s*>", re.S | re.I)
MARK = re.compile(r'<img\b[^>]*\bdata-pic="(\d+)"[^>]*>')   # a picture's place while the page is built
LETTER = re.compile(r"[^\W\d_]")    # a heading needs a letter ('1', '2' are slide numbers)
text = pj.text


def plain(value: str) -> str:
    """A field's plain text. Comments, scripts and styles are never text: they go with their content,
    as in rich text (safe_html); 26 Dec: a CMS title carried a <style> block, and its CSS
    ('@media only screen ...') was read as words of 4 titles. Then the tags go."""
    return " ".join(html.unescape(TAG.sub(" ", HIDDEN.sub(" ", value))).split())


def flat(im):
    """A picture as RGB on white (a transparent pictogram keeps its look)."""
    from PIL import Image
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        out = Image.new("RGB", im.size, "white")
        out.paste(im, mask=im.split()[-1])
        return out
    return im.convert("RGB")


def paragraph(words: list[str]) -> str:
    lines = (" ".join(line.split()) for line in " ".join(words).splitlines())
    # a CMS plain text may hold HTML entities ('&egrave;'): decoded first, so they are not escaped twice
    return "<p>" + "<br>".join(html.escape(html.unescape(line)) for line in lines if line) + "</p>"


class Pictures:
    """The page's downloaded pictures (Normalize: assets.json): a mark for each one while the page is
    built, then (inline) every mark in the finished page -> an inline image and an entry of the list
    of the pictures put in the page, in page order."""

    def __init__(self, folder: Path | None):
        listing = {}
        if folder is not None and (folder / "assets.json").exists():
            listing = json.loads((folder / "assets.json").read_text(encoding="utf-8"))
        self.folder, self.base = folder, listing.get("page_url", "")
        self.files = {p["url"]: p for p in listing.get("pictures", []) if p.get("status") == "ok"}
        self.marks: list[dict] = []
        self.put: list[dict] = []
        self.bad: list[dict] = []                    # files that are not usable pictures: left out

    def mark(self, src: str, tag: str, place: str, alt: str, near: str) -> str | None:
        """The mark of a downloaded picture (its number); None for any other picture."""
        p = self.files.get(urllib.parse.urljoin(self.base, src.strip())) if src.strip() and self.base else None
        if p is None:
            return None
        self.marks.append({"url": p["url"], "sha256": p["sha256"], "file": p["file"], "tag": tag,
                           "place": place, "alt": alt, "near": near})
        return str(len(self.marks) - 1)

    def inline(self, page: str) -> str:
        """The finished page: every mark, in page order -> a small copy as a data: URI, and the list.
        A file that is not a usable picture is left out of the page and listed in self.bad."""
        from PIL import Image
        copies: dict[str, tuple[str, list[int], list[int]] | None] = {}

        def picture(m: re.Match) -> str:
            info = self.marks[int(m.group(1))]
            if info["file"] not in copies:
                try:
                    copies[info["file"]] = self.small(info["file"])
                except (OSError, ValueError, Image.DecompressionBombError) as e:   # broken, cut, not an image
                    copies[info["file"]] = None
                    self.bad.append({"url": info["url"], "error": f"{type(e).__name__}: {e}"[:200]})
                    log.warning("picture left out: %s (%s)", info["url"], self.bad[-1]["error"])
            if copies[info["file"]] is None:
                return ""
            uri, size, full = copies[info["file"]]
            self.put.append({**info, "size": size, "full_size": full})
            return f'<img src="{uri}"/>'
        return MARK.sub(picture, page)

    def small(self, file: str) -> tuple[str, list[int], list[int]]:
        """A small copy of a picture file: (data: URI, its size, the file's size)."""
        from PIL import Image
        with Image.open(self.folder / file) as im:
            if im.width * im.height > MAX_PIXELS:
                raise ValueError(f"{im.width} x {im.height} pixels: more than pictures.web.max_pixels")
            full = list(im.size)
            small = flat(im)
        small.thumbnail((SIDE, SIDE))
        buf = BytesIO()
        small.save(buf, "JPEG", quality=90)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), list(small.size), full


def safe_html(value: str, pics: Pictures, tag: str, near: str) -> str:
    """CMS rich text -> HTML without comments (hidden text), scripts and styles; its pictures inline
    when they were downloaded, else left out."""
    from bs4 import BeautifulSoup, Comment
    soup = BeautifulSoup(value, "html.parser")
    for c in soup.find_all(string=lambda s: isinstance(s, Comment)):
        c.extract()
    for t in soup(["script", "style", "noscript", "template", "iframe"]):
        t.decompose()
    for im in soup.find_all("img"):
        n = pics.mark(im.get("src") or "", tag, "table" if im.find_parent(["td", "th"]) else "text",
                      (im.get("alt") or "").strip(), near)
        if n is None:
            im.decompose()
        else:
            im.attrs = {"data-pic": n}
    return str(soup)


def page_html(page: str, folder: Path | None = None) -> tuple[str, list[dict]] | None:
    """A page with its content as JSON -> (its tagged content as simple HTML, the pictures put in
    it); None for other pages. folder: the page's Normalize folder (its assets.json, assets/)."""
    from etl.transform.normalize.text import regular_tables
    route = pj.route(page, S)
    areas = pj.obj(route.get("placeholders"))
    if not any(areas.get(a) for a in S["areas"]):
        return None
    pics = Pictures(folder)
    title = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    title = (plain(title.group(1)) if title else "") or str(route.get("displayName") or route.get("name") or "page")
    # the page title first: Docling treats text before a page's first heading as its header (furniture)
    out, heads = [f"<h1>{html.escape(title)}</h1>"], {1: title}
    for level, own in pj.walk(page, S):
        h = min(level, 6)
        titles = [t for t in (plain(text(v)) for k, v in own.items() if k in S["titles"]) if LETTER.search(t)]
        out += [f"<h{h}>{html.escape(t)}</h{h}>" for t in titles]
        if titles:
            heads = {k: v for k, v in heads.items() if k < h} | {h: titles[-1]}
        near = " > ".join(heads[k] for k in sorted(heads))
        words: list[str] = []
        value_done = False
        for k, v in own.items():                     # the page's own order
            if k in S["one_value"]:                  # the pieces of one value, at its first piece
                if value_done:
                    continue
                value_done = True
                t = " ".join(x for x in (text(own.get(n)) for n in S["one_value"]) if x)
            elif k in S["texts"]:
                t = text(v)
            else:
                continue
            if t and TAG.search(t):                  # rich text: its own block
                if words:
                    out.append(paragraph(words))
                    words = []
                out.append(f"<div>{safe_html(t, pics, k, near)}</div>")
            elif t:
                words.append(t)
        if words:
            out.append(paragraph(words))
        for tag, v in pj.picture_tags(own, S):        # the part's own pictures, after its texts
            n = pics.mark(v["src"], tag, "tag", (v.get("alt") or "").strip(), near)
            if n is not None:
                out.append(f'<p><img data-pic="{n}"></p>')
    body = visible("\n".join(out))                # broken / invisible characters out before any parser
    page_out = regular_tables(f'<!DOCTYPE html>\n<html><head><meta charset="utf-8"></head><body><main>\n{body}\n'
                              f'</main></body></html>')
    return pics.inline(page_out), pics.put
