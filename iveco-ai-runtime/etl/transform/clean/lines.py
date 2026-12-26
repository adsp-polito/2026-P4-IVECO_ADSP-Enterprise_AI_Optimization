"""Step 6 (Clean), line by line: general rules applied when Silver is written (etl/load/silver.py).

26 Dec: the final Silver of Step 3 still had reading errors of these kinds (Step 4 - Indexing.md, QA33).
Every rule here is general: no page, no site and no value is named; the limits are in config/etl.yaml
(clean.lines) and were set on the data, not on one page.
1 Same line again: a title or a text equal to the line just before it (same page) is written once.
  The CMS repeats a part's title in nested blocks ('Consegne medio raggio' 5 times in a row).
2 Inline pieces: inline formatting (bold, a link, CO<sub>2</sub>) splits one sentence into pieces
  (Docling's 'inline' group). The pieces are joined as the page shows them: each piece keeps its own
  spaces ('CO' + '2' -> 'CO2', 'consumption' + '.' -> 'consumption.').
3 Furniture checked by the file itself (paged documents: PDF, scans, images): Docling's layout model
  labels the running header and the page number as furniture on most pages, not on all, and it can
  label page content at the bottom of a page (a legend) as a footer. A running header or footer
  repeats on many pages: furniture text that does not repeat is page content (written as a body
  line), and a short body line where the running furniture sits is left out (class Furniture).
4 OCR noise (paged documents): several very short lines in a row on one page ('"', '7', 'FE', 'VA')
  are the OCR of a picture's texture, not text. A real legend of codes is shorter ('eVGT', 'WG', 'eWG').
5 A sentence is not a title: a heading of more than clean.lines.max_heading_words words is a
  paragraph marked as a title (CMS 'Title' tags); it is written as text and opens no section.
6 No letter, no digit: a title or text with neither ('|', '•', '—', the OCR of a ruled line) carries
  nothing to read; it is not written.
"""
from __future__ import annotations

import math
import re

from etl import config

L = config.load()["clean"]["lines"]
PAGE_NUMBER = re.compile(r"^(?:pag(?:e|ina)?\.?|p\.?)?\s*\d{1,4}(?:\s*(?:/|of|di|de)\s*\d{1,4})?$", re.I)
TEXT = {"text", "paragraph", "list_item", "caption", "footnote", "reference", "code", "formula",
        "checkbox_selected", "checkbox_unselected", "title", "section_header"}   # labels with a line of text


def norm(text: str) -> str:
    return " ".join(str(text).split())


def label(item) -> str:
    return getattr(getattr(item, "label", None), "value", str(getattr(item, "label", "")))


# 1 Same line again -----------------------------------------------------------------------------------

def same_line(last, typ: str, text: str, page: int, layer: str = "") -> bool:
    """True when this title or text repeats the element just before it (same type, text, page, layer)."""
    return (last is not None and typ in ("title", "text") and last.type == typ and last.text == text
            and last.page == page and last.meta.get("layer", "") == layer)


# 2 Inline pieces -------------------------------------------------------------------------------------

def inline_group(item, d):
    """The inline group an item is a piece of, or None."""
    from docling_core.types.doc import GroupLabel
    parent = item.parent.resolve(d) if getattr(item, "parent", None) else None
    return parent if getattr(parent, "label", None) == GroupLabel.INLINE else None


def inline_text(group, d) -> str:
    """The pieces of one inline group, joined as the page shows them (each keeps its own spaces)."""
    out = []
    for ref in group.children:
        child = ref.resolve(d)
        out.append(inline_text(child, d) if getattr(child, "children", None) and not getattr(child, "text", None)
                   else getattr(child, "text", "") or "")
    return "".join(out)


def units(d, layers=None):
    """The items of a DoclingDocument in reading order, as (item, its text): the pieces of an inline
    group come once, at the first piece, with the joined text (rule 2)."""
    done: set[str] = set()
    items = d.iterate_items(included_content_layers=layers) if layers else d.iterate_items()
    for item, _ in items:
        group = inline_group(item, d)
        if group is None:
            yield item, getattr(item, "text", "") or ""
        elif group.self_ref not in done:
            done.add(group.self_ref)
            yield item, inline_text(group, d)


# 3 Furniture the layout model missed, 4 OCR noise (paged documents) ---------------------------------

def paged(d) -> bool:
    """A document with real pages (PDF, scan, image): its items have a place on a page."""
    mime = d.origin.mimetype if d.origin else ""
    return mime == "application/pdf" or mime.startswith("image/")


def place(item, d) -> tuple[int, float, float] | None:
    """(page, top, bottom) of an item, top and bottom as shares of the page height (0 = top)."""
    prov = getattr(item, "prov", None)
    if not prov or prov[0].page_no not in d.pages or d.pages[prov[0].page_no].size is None:
        return None
    h = d.pages[prov[0].page_no].size.height
    if not h:
        return None
    box = prov[0].bbox.to_top_left_origin(h)
    return prov[0].page_no, box.t / h, box.b / h


class Furniture:
    """Rule 3 for one paged file: Docling's furniture labels checked by the file itself.
    A running header or footer is on many pages (at least clean.lines.running_share of them, 3 at
    least) or is a page number. In a file of clean.lines.furniture_min_pages pages or more:
      content  furniture with more than furniture_max_words words that is not running is page content
               the layout model put in the furniture (26 Dec, brochure: the legend 'WG Fixed geometry
               turbocharger with wastegate valve', 'Application LCVs and Minibuses up to 8 t GVW Weight
               57 kg'): it is written as a body line;
      bands    where the running furniture sits (upper and lower half of the pages, each from at least
               furniture_min_items items); a body line of at most furniture_max_words words inside a
               band is running furniture the model missed ('FPT', 'On-Road', '24'), also when OCR read
               it inside a full-page picture ('63', 'On-Road', 'FPT').
    A shorter file shows no repetition: Docling's labels are kept as they are."""

    def __init__(self, d):
        from docling_core.types.doc import ContentLayer
        self.d, self.content, self.bands = d, set(), []
        pages = len(d.pages)
        if not paged(d) or pages < L["furniture_min_pages"]:
            return
        items = []
        for item, _ in d.iterate_items(included_content_layers={ContentLayer.FURNITURE}):
            text, p = norm(getattr(item, "text", "")), place(item, d)
            if text and p:
                items.append((item.self_ref, text, p))
        on_pages: dict[str, set[int]] = {}
        for _, text, p in items:
            on_pages.setdefault(text, set()).add(p[0])
        need = max(3, math.ceil(L["running_share"] * pages))
        running = [(ref, text, p) for ref, text, p in items if len(on_pages[text]) >= need or PAGE_NUMBER.match(text)]
        kept = {ref for ref, _, _ in running}
        self.content = {ref for ref, text, _ in items
                        if ref not in kept and len(text.split()) > L["furniture_max_words"]}
        for half in (lambda p: (p[1] + p[2]) / 2 < 0.5, lambda p: (p[1] + p[2]) / 2 >= 0.5):
            group = [p for _, _, p in running if half(p)]
            if len(group) >= L["furniture_min_items"]:
                self.bands.append((min(p[1] for p in group) - L["band_margin"],
                                   max(p[2] for p in group) + L["band_margin"]))

    def missed(self, item, text: str) -> bool:
        """A short body line inside a band of the file's running furniture."""
        if not self.bands or len(norm(text).split()) > L["furniture_max_words"]:
            return False
        p = place(item, self.d)
        return bool(p) and any(top <= p[1] and p[2] <= bottom for top, bottom in self.bands)


def noise(lines: list[tuple[str, int | None, str]]) -> set[str]:
    """OCR noise (rule 4): lines is the document's body lines in reading order as (ref, page, text),
    None as the page of anything that is not a line of text (it ends a run). A run of at least
    clean.lines.noise_run lines in a row on one page, each of at most clean.lines.noise_max_chars
    characters -> their refs."""
    out: set[str] = set()
    run: list[str] = []
    last_page = None
    for ref, page, text in lines + [("", None, "")]:
        short = page is not None and 0 < len(norm(text)) <= L["noise_max_chars"]
        if not short or page != last_page:
            if len(run) >= L["noise_run"]:
                out.update(run)
            run = []
        if short:
            run.append(ref)
        last_page = page
    return out


# 5 A sentence is not a title -------------------------------------------------------------------------

def sentence(text: str) -> bool:
    """A heading too long to be a title: a paragraph (rule 5)."""
    return len(norm(text).split()) > L["max_heading_words"]


# 6 No letter, no digit -------------------------------------------------------------------------------

LETTER_OR_DIGIT = re.compile(r"[^\W_]")       # a letter or a digit, in any script


def blank(text: str) -> bool:
    """A line with no letter and no digit: nothing to read (rule 6; 26 Dec: '|' three times in the OCR
    of a handwritten note)."""
    return not LETTER_OR_DIGIT.search(str(text))
