"""Step 5c (Pictures): charts, diagrams and drawings -> a vision model reads them (problem B: charts).

Which pictures: Docling's picture classifier (AI, step 5b) gives every picture a confidence per class.
The model reads a picture when the classifier's total confidence on the data classes in config
(charts, tables as images, diagrams, drawings) is high enough: a chart it cannot name (line chart
0.39, box plot 0.30, scatter plot 0.15) is still a chart (0.92). Photos, logos and icons cost a call
and carry no data, so they are skipped.
Security rule: only documents whose data class may go to the LLM (config llm.data_classes).
The answer follows a JSON Schema: kind, title, a table of the values (columns + rows), other text.
Check (grounding): the numbers the model copied (not the ones it read from an axis, marked '~') must
be visible in the picture: OCR must find them inside the picture's box. 'grounded' = at least
config pictures.min_ocr_share of them (or no copied number); the flag goes to Silver with the answer.
Cache: one answer per picture (sha256 of the image + prompt version), so a re-run costs nothing.
Web pages (built by page_json.py from the page's JSON): design pictures were never downloaded, so
every picture here may hold information, and the vision model checks every one (config
pictures.web), told only the page language and the kind of place (a part's picture, inside a text,
inside a table cell): no page text and no tag name, so the answer is about the picture alone, and
one answer serves every place of the same picture. 'information' false = a plain photo, a logo or
decoration: Silver leaves it out. Tesseract words in the picture and the classifier check the
model: when they disagree with it, the row is flagged 'review' (a signal for the evaluation, not a
filter).

Input:  data/parse/<doc_id>/<file>.json        Output: data/parse/<doc_id>/pictures.jsonl
Run:    .venv/bin/python -m etl.transform.parse.pictures [--doc ID ...] [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess

from etl import config, grounding
from etl.llm import ask_json
from etl.transform.parse import page_json

P = config.load()["pictures"]
W = P["web"]
ESTIMATE = re.compile(r"~\s*\d[\d.,]*")
WORD = re.compile(r"[^\W\d_]{3,}")                  # a word: 3 letters or more
LANGUAGES = {"it": "Italian", "en": "English"}

SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["kind", "title", "columns", "rows", "text"],
    "properties": {
        "kind": {"type": "string", "description": "bar chart | line chart | pie chart | table | diagram | drawing | other"},
        "title": {"type": "string", "description": "title written in the picture, else ''"},
        "columns": {"type": "array", "items": {"type": "string"}, "description": "column names of the data, with units"},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "text": {"type": "string", "description": "other words in the picture, then one sentence on what it shows"},
    },
}

PROMPT = """You read one picture from a technical document about IVECO vehicles or FPT engines (Italian or English).
Return the data it shows as JSON.
Rules:
- Copy words, numbers and units exactly as written (keep the language and the number format, e.g. 2,3 or 1,800).
- Chart: one row per bar, point or slice (category or series, value, unit); name the columns from the axes and the legend.
- A value that is not written but read from an axis: put '~' before it (e.g. ~120).
- Table: its header and its rows. Diagram or drawing: one row per label, with its value or what it is connected to.
- Never add anything that is not in the picture.
Caption or title near the picture: {caption}
Text that OCR found inside the picture: {ocr}"""

WEB_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["information", "kind", "title", "columns", "rows", "text", "label"],
    "properties": {
        "information": {"type": "boolean", "description": "true when the picture itself carries information (rules in the prompt)"},
        "kind": {"type": "string", "description": "photo | logo | decoration | text | table | chart | diagram | drawing | pictogram | map | screenshot | other"},
        "title": {"type": "string", "description": "title written in the picture, else ''"},
        "columns": {"type": "array", "items": {"type": "string"}, "description": "column names of the data, with units"},
        "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
        "text": {"type": "string", "description": "the words written in the picture in reading order, then one sentence on what it shows"},
        "label": {"type": "string", "description": "at most 8 words in the page language: what the picture shows"},
    },
}

WEB_PROMPT = """You check one picture from a public web page about IVECO vehicles or FPT engines. Page language: {lang}.
Step 1, 'information': does the picture itself carry information?
- true: written words or numbers that say something (a slogan, a feature, a value, a label), a table, a chart,
  a diagram, a technical drawing or scheme, a map, an infographic, an illustration that shows how a feature or
  a system works (e.g. sensor ranges around a vehicle, a manoeuvre seen from above), a screenshot or a screen
  that shows a feature, or a pictogram that shows a quantity, a layout or a feature (e.g. a number of
  batteries, an axle layout).
- false: a plain photo or render (a vehicle, an engine, a part, a person, a place), also when a brand name, a
  model name, a badge or a number plate is visible on the object itself; a logo or brand mark; decoration
  (shapes, colours, a background).
Step 2, only when 'information' is true:
- copy words, numbers and units exactly as written (keep the language and the number format, e.g. 2,3 or 1.800);
- a table: its header and rows; a chart: one row per bar, point or slice; a diagram or drawing: one row per label;
- a value that is not written but read from an axis: '~' before it (e.g. ~120);
- 'label': at most 8 words in {lang} that say what the picture shows (e.g. for a pictogram of three
  batteries: '3 battery packs', written in {lang});
- never add anything that is not in the picture.
When 'information' is false: only 'kind'; every other field empty.
Where the picture is: {place}
Text that OCR found inside the picture (it may be wrong, or miss words): {ocr}"""


def label(pic) -> tuple[str, float]:
    """Best class of Docling's picture classifier, and its total confidence that the picture holds
    data (sum over the data classes of config); ('', 0) when the picture was not classified.
    A class without a confidence was read from the file, not guessed (a PowerPoint chart): 1.0."""
    c = pic.meta.classification if pic.meta is not None else None
    if c is None or not c.predictions:
        return "", 0.0
    conf = [(p.class_name, 1.0 if p.confidence is None else p.confidence) for p in c.predictions]
    best = max(conf, key=lambda x: x[1])
    return best[0], min(1.0, sum(v for k, v in conf if k in P["classes"]))


def chart_data(pic):
    """The chart's own data when the file holds it (Docling reads PowerPoint charts): exact values,
    no model call. None for a chart that is only pixels."""
    tc = pic.meta.tabular_chart if pic.meta is not None else None
    return tc.chart_data if tc is not None and tc.chart_data is not None and tc.chart_data.grid else None


def png(pic, doc) -> bytes | None:
    img = pic.get_image(doc)
    if img is None:
        return None
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def inner_text(pic, doc) -> str:
    """Text that OCR or the PDF text layer found inside the picture's box, on the same page."""
    if not pic.prov or pic.prov[0].page_no not in doc.pages:
        return ""
    pv = pic.prov[0]
    h = doc.pages[pv.page_no].size.height
    box = pv.bbox.to_top_left_origin(h)
    out = []
    for t in doc.texts:
        if not t.prov or t.prov[0].page_no != pv.page_no or not t.text:
            continue
        b = t.prov[0].bbox.to_top_left_origin(h)
        if b.l >= box.l - 2 and b.r <= box.r + 2 and b.t >= box.t - 2 and b.b <= box.b + 2:
            out.append(t.text)
    return " ".join(out)


def heading_before(pic, doc) -> str:
    """The last title or section header before the picture: context for the model."""
    last = ""
    for item, _ in doc.iterate_items():
        if item is pic:
            break
        if item.label in ("title", "section_header") and getattr(item, "text", ""):
            last = item.text
    return last


def check(answer: dict, ocr: str) -> dict:
    """Grounding: the numbers the model copied into the data (not the '~' estimates) must be seen by
    OCR in the picture. A weak check: OCR misses small labels, so the result is a flag, not a filter."""
    text = json.dumps([answer["columns"], answer["rows"]], ensure_ascii=False)
    copied = ESTIMATE.sub(" ", text)
    seen, total = grounding.numbers_kept(copied, ocr)
    return {"copied_numbers": total, "seen_by_ocr": seen, "estimated": len(ESTIMATE.findall(text)),
            "grounded": total == 0 or seen / total >= P["min_ocr_share"]}


_OCR: dict[str, str] = {}                          # picture sha256 -> its words (one picture, many pages)
_ANSWERS: dict[str, dict] = {}                     # web picture key -> its checked row (one picture, many places)
_CALLS = [0]                                       # web picture model calls in this run (config pictures.web.max_calls)


def ocr_words(png_bytes: bytes) -> str:
    """The words Tesseract reads in a picture (config parse.ocr_langs), the confident ones only: for the
    model's prompt, the grounding check and the review flag. A small picture is enlarged first."""
    key = hashlib.sha256(png_bytes).hexdigest()
    if key not in _OCR:
        _OCR[key] = tesseract_words(png_bytes)
    return _OCR[key]


def tesseract_words(png_bytes: bytes) -> str:
    from PIL import Image
    img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
    if min(img.size) < W["ocr_min_side"]:
        f = W["ocr_min_side"] / min(img.size)
        img = img.resize((round(img.width * f), round(img.height * f)), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    langs = "+".join(config.setting("parse", "ocr_langs"))
    r = subprocess.run(["tesseract", "stdin", "stdout", "-l", langs, "--psm", "11", "tsv"],
                       input=buf.getvalue(), capture_output=True, timeout=120, check=False)
    words = []
    for line in r.stdout.decode("utf-8", "replace").splitlines()[1:]:
        cols = line.split("\t")
        if len(cols) == 12 and cols[11].strip() and float(cols[10]) >= W["ocr_min_conf"]:
            words.append(cols[11].strip())
    return " ".join(words)


def for_model(png_bytes: bytes) -> bytes:
    """The picture as it is sent to the model: at most config pictures.web.max_side pixels long."""
    from PIL import Image
    img = Image.open(io.BytesIO(png_bytes))
    if max(img.size) <= W["max_side"]:
        return png_bytes
    img.thumbnail((W["max_side"], W["max_side"]), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def inside(item, doc) -> list[str]:
    """Refs of an item and of everything inside it, in order."""
    out, todo = [], [item]
    while todo:
        it = todo.pop(0)
        out.append(it.self_ref)
        todo = [c.resolve(doc) for c in getattr(it, "children", None) or []] + todo
    return out


def cell_of(pic, doc) -> str:
    """Where a picture inside a table cell is: the cell's column and row headers and its own text;
    '' for a picture that is not inside a table cell."""
    for t in doc.tables:
        for c in t.data.table_cells:
            ref = getattr(c, "ref", None)
            if ref is None or pic.self_ref not in inside(ref.resolve(doc), doc):
                continue
            grid, r, k = t.data.grid, c.start_row_offset_idx, c.start_col_offset_idx
            heads = [i for i in range(r) if any(x.column_header for x in grid[i])] or ([0] if r else [])
            col = " / ".join(dict.fromkeys(grid[i][k].text.strip() for i in heads if grid[i][k].text.strip()))
            row = grid[r][0].text.strip() if k else ""
            return (f"inside a table cell; column header: '{col}'; row header: '{row}'; "
                    f"text in the cell: '{c.text.strip()}'")
    return ""


def web_check(answer: dict, ocr: str, cls: str, conf: float, place: str) -> dict:
    """Grounding (the numbers the model copied are seen by OCR) and the review flag: the model and the
    other signals disagree. 'No information' while OCR reads words or the classifier sees data; or
    information in a picture where OCR reads nothing and the classifier sees a photo (not in a table)."""
    words = len(WORD.findall(ocr))
    data = conf >= P["min_confidence"]
    if answer.get("information"):
        g = check(answer, ocr)
        review = words == 0 and not data and cls == "photograph" and place != "table"
    else:
        g = {"copied_numbers": 0, "seen_by_ocr": 0, "estimated": 0, "grounded": True}
        review = words >= W["review_ocr_words"] or data
    return {**g, "ocr_words": words, "review": review}


def web_path(doc_id: str, info: dict) -> Path | None:
    """The picture's Normalize file (assets/<sha256>.<ext>); None if it is not there."""
    for row in config.normalized_rows(doc_id):
        path = config.ROOT / row["out"] / info.get("file", "")
        if info.get("file") and path.is_file():
            return path
    return None


def web_file(path: Path) -> bytes:
    """The full picture as PNG on white."""
    from PIL import Image
    with Image.open(path) as im:
        buf = io.BytesIO()
        page_json.flat(im).save(buf, "PNG")
    return buf.getvalue()


def web_key(sha256: str, lang: str, place: str) -> str:
    """A saved answer's key: the file's own sha256 (assets are named by it) and every setting that
    changes what the model sees. No picture is opened, so a saved answer costs nothing."""
    s = f"web {W['prompt_version']}|{W['max_side']}|{W['ocr_min_side']}|{W['ocr_min_conf']}|{sha256}|{lang}|{place}"
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def web_picture(pic, doc, file: str, doc_id: str, old: dict, allowed: bool) -> dict:
    """One picture of a web page. The vision model checks every one (design pictures were never
    downloaded): does it carry information, and if so, what. Saved answers are reused."""
    info = (getattr(pic.meta, page_json.META, None) if pic.meta is not None else None) or {}
    cls, conf = label(pic)
    cell = cell_of(pic, doc)
    place = "table" if cell else info.get("place", "")
    row = {"file": file, "ref": pic.self_ref, "page": 1, "class": cls, "confidence": round(conf, 3),
           "place": place, "tag": info.get("tag", ""), "url": info.get("url", "")}
    if not info:
        return {**row, "status": "skipped: not matched"}
    path = web_path(doc_id, info)
    if path is None:
        return {**row, "status": "skipped: no file"}
    if not allowed:
        return {**row, "status": f"skipped: data class {config.data_class(doc_id)}"}
    where = {"tag": "a picture of a part of the page", "text": "inside a text of the page",
             "table": "inside a table cell"}.get(place, "on the page")
    lang = LANGUAGES.get(config.bronze_row(doc_id).get("language", ""), "the page's language")
    row["key"] = web_key(info.get("sha256") or hashlib.sha256(path.read_bytes()).hexdigest(), lang, place)
    hit = old.get(row["key"]) or _ANSWERS.get(row["key"])
    try:
        if hit:                                      # saved answer: no call, no picture opened; the checks run again
            ocr = hit["ocr"] if "ocr" in hit else ocr_words(web_file(path))
            return {**row, "ocr": ocr, "status": "ok", "answer": hit["answer"],
                    "check": web_check(hit["answer"], ocr, cls, conf, place),
                    "model": hit["model"], "cost_usd": 0.0, "cached": True}
        if _CALLS[0] >= W["max_calls"]:              # the day's free calls are shared: the rest waits
            return {**row, "status": "skipped: call limit"}
        raw = web_file(path)
    except (OSError, ValueError) as e:               # not a usable picture (Parse leaves such files out)
        return {**row, "status": "skipped: bad file", "error": f"{type(e).__name__}: {e}"[:300]}
    _CALLS[0] += 1
    row["ocr"] = ocr = ocr_words(raw)
    prompt = WEB_PROMPT.format(lang=lang, place=where, ocr=ocr[:1500] or "-")
    try:
        answer, usage = ask_json(prompt, WEB_SCHEMA, name="web_picture", doc_id=doc_id, step="pictures",
                                 image=for_model(raw))
        _ANSWERS[row["key"]] = out = {**row, "status": "ok", "answer": answer,
                                      "check": web_check(answer, ocr, cls, conf, place), **usage}
        return out
    except Exception as e:                           # one failed call must not stop the batch
        if getattr(e, "status", None) == 429:        # still rate-limited after the retries: the day's quota is
            _CALLS[0] = W["max_calls"]               # used up, so no more calls in this run (the rest waits)
        return {**row, "status": "error", "error": f"{type(e).__name__}: {e}"[:300]}


def read(doc_id: str, force: bool = False) -> list[dict]:
    """Every picture of one document: skipped (with the reason) or read by the vision model."""
    from docling_core.types.doc import DoclingDocument
    folder = config.path("parse") / doc_id
    out_path = folder / "pictures.jsonl"
    old = {}
    if out_path.exists() and not force:
        for line in out_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("status") == "ok":
                old[r["key"]] = r
    allowed = config.may_use_llm(doc_id)
    rows = []
    for f in sorted(folder.glob("*.*.json")):
        doc = DoclingDocument.load_from_json(f)
        web = bool(doc.origin and doc.origin.filename == page_json.STREAM)
        for pic in doc.pictures:
            if web:                                    # a picture of a web page: the model checks every one
                rows.append(web_picture(pic, doc, f.name[:-5], doc_id, old, allowed))
                continue
            cls, conf = label(pic)
            row = {"file": f.name[:-5], "ref": pic.self_ref, "page": pic.prov[0].page_no if pic.prov else 0,
                   "class": cls, "confidence": round(conf, 3)}
            native = chart_data(pic) is not None
            data = png(pic, doc) if conf >= P["min_confidence"] and not native else None
            if native:                                 # Silver takes the values from the file
                row["status"] = "skipped: data in the file"
            elif conf < P["min_confidence"]:
                row["status"] = "skipped: not a data picture"
            elif data is None:
                row["status"] = "skipped: no image"
            elif not allowed:
                row["status"] = f"skipped: data class {config.data_class(doc_id)}"
            else:
                row["key"] = hashlib.sha256(data + str(P["prompt_version"]).encode()).hexdigest()[:16]
                ocr = inner_text(pic, doc)
                if row["key"] in old:                  # saved answer: no call; the check runs again
                    hit = old[row["key"]]
                    rows.append({**row, "status": "ok", "answer": hit["answer"], "check": check(hit["answer"], ocr),
                                 "model": hit["model"], "cost_usd": 0.0, "cached": True})
                    continue
                near = pic.caption_text(doc) or heading_before(pic, doc) or "-"
                prompt = PROMPT.format(caption=near, ocr=ocr[:1500] or "-")
                try:
                    answer, usage = ask_json(prompt, SCHEMA, name="picture", doc_id=doc_id, step="pictures",
                                             image=data)
                    row.update(status="ok", answer=answer, check=check(answer, ocr), **usage)
                except Exception as e:                  # one failed call must not stop the batch
                    row.update(status="error", error=f"{type(e).__name__}: {e}"[:300])
            rows.append(row)
    if rows:
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        tmp.replace(out_path)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="Read data pictures (charts, diagrams) with the vision model.")
    ap.add_argument("--doc", nargs="*", help="only these doc_ids")
    ap.add_argument("--force", action="store_true", help="ask the model again (ignore saved answers)")
    a = ap.parse_args()
    total = {}
    for folder in sorted(p for p in config.path("parse").iterdir() if (p / "_parse.json").exists()):
        if a.doc and folder.name not in a.doc:
            continue
        for r in read(folder.name, a.force):
            total[r["status"]] = total.get(r["status"], 0) + 1
            if r["status"] in ("ok", "error"):
                info = r.get("check") or r.get("error")
                print(f"{folder.name[:40]:40} p{r['page']:<3} {r['class']:18} {r['status']:6} {info}", flush=True)
    print("pictures:", dict(sorted(total.items())))


if __name__ == "__main__":
    main()
