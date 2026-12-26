"""Step 5d (Pixel pages): a page that is only pixels (a photo, a scan, a video frame) is read again by
the vision model when OCR is not enough for it:
  weak OCR     Tesseract is not sure of the page's words (handwriting, a poor photo): the same score
               as the upload path (src/ingest/formats.ocr_image: mean confidence, share of sure
               words, OCR garbage), so both paths decide the same way;
  lost header  a table on the page has a doubtful header (records.doubtful), e.g. OCR lost the
               header row of a video frame.
The model gets the page picture and the OCR text (a hint) and returns the page's tables (title,
columns, rows) and its other text, copied as written; charts and diagrams are left to step 5c.
Check (grounding): 'grounded' = at least config pictures.min_ocr_share of its numbers were also
read by OCR on the page; 'kept' = every number of the doubtful tables is in its tables;
'table_numbers_kept' = the numbers of the page's OCR tables that are in its tables.
Silver: its tables replace the page's tables (method 'vision'; before the LLM tables, which are
rebuilt from the same OCR text) when grounded and
  lost header (OCR sure of the words): kept, no number lost;
  weak OCR: at least config pictures.pages.min_kept_share of the OCR tables' numbers kept (the
            others are OCR's misreadings, e.g. 8,7 read as 18,7: the reason the page is read again).
Weak OCR: its text is added after the page's OCR text (meta.grounded, meta.ocr_weak).
Pages: config pictures.pages.files (images and scans as page_N.png, video frames). A drawing's
preview is not one of them: its texts are exact (readers.py), its shapes go to step 5c.
Security rule: only data classes allowed for the LLM. Cache: one answer per page picture (sha256 +
prompt version), so a re-run costs nothing. Calls per run: config pictures.pages.max_calls.

Input:  <page>.png in the document's Normalize folder (its row's 'out') + data/parse/<doc_id>/<page>.png.json
Output: data/parse/<doc_id>/pages.jsonl (one line per page)
Run:    .venv/bin/python -m etl.transform.parse.pages [--doc ID ...] [--force]
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
from pathlib import Path

from etl import config, grounding
from etl.llm import ask_json
from etl.transform.parse.pictures import for_model
from etl.transform.tables import records as R

PICS = config.load()["pictures"]
P = PICS["pages"]

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["tables", "text"],
    "properties": {
        "tables": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["title", "columns", "rows"],
            "properties": {"title": {"type": "string"},
                           "columns": {"type": "array", "items": {"type": "string"}},
                           "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}}}},
        "text": {"type": "string", "description": "every other word on the page, as written, in reading order"},
    },
}

PROMPT = """You read one page that is only a picture (a photo, a scan or a video frame) from a document about
IVECO vehicles or FPT engines (Italian or English). OCR could not read it well. Return its content as JSON.
Rules:
- tables: every table on the page: its title, the full column names (with units) and one row per data row,
  values in the order of the columns.
- text: every other word on the page, handwriting too, in reading order.
- Charts and diagrams: leave them out (they are read separately).
- Copy words, numbers and units exactly as written (keep the language and the number format, e.g. 2,3 or 1.800).
- Never add anything that is not on the page.
Text that OCR found on the page (it may have errors): {ocr}"""

_CALLS = [0]                                       # model calls in this run (config pictures.pages.max_calls)
_ANSWERS: dict[str, dict] = {}                     # page picture key -> its checked row (asked once per run)


def jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def ocr_score(png: Path) -> float:
    """The upload path's OCR reliability score (0-100) of one page picture."""
    from PIL import Image
    from src.ingest.formats import ocr_image
    with Image.open(png) as img:
        return ocr_image(img)[1]


def picture_path(doc_id: str, name: str) -> Path | None:
    """The page picture's Normalize file, in its Normalize row's 'out' folder (a file inside a
    container, e.g. a picture in a ZIP, is under <container>/children/...); None if it is not there,
    also when Normalize has not run (no manifest: a fresh copy of the code, a test)."""
    if not (config.path("normalized") / "manifest.jsonl").is_file():
        return None
    for row in config.normalized_rows(doc_id):
        path = config.ROOT / row["out"] / name
        if row["doc_id"] == doc_id and path.is_file():
            return path
    return None


def page_text(doc) -> str:
    """Everything OCR read on the page, texts and table cells: the grounding source."""
    texts = [getattr(t, "text", "") for t in doc.texts]
    cells = [c.text for t in doc.tables for row in t.data.grid for c in row]
    return " ".join(x for x in texts + cells if x)


def check(answer: dict, ocr: str, doubt: list[list[list[str]]], cells: list[str] = ()) -> dict:
    """cells: the texts of the page's OCR table cells."""
    tables = json.dumps([[t["title"], t["columns"], t["rows"]] for t in answer["tables"]], ensure_ascii=False)
    seen, total = grounding.numbers_kept(tables + " " + answer["text"], ocr)
    kept, numbers = grounding.numbers_kept(" ".join(c for rows in doubt for r in rows for c in r), tables)
    t_kept, t_numbers = grounding.numbers_kept(" ".join(cells), tables)
    return {"numbers": total, "seen_by_ocr": seen, "grounded": total == 0 or seen / total >= PICS["min_ocr_share"],
            "doubt_numbers": numbers, "doubt_numbers_kept": kept, "kept": kept == numbers,
            "table_numbers": t_numbers, "table_numbers_kept": t_kept}


def replaces_tables(row: dict | None) -> list[dict]:
    """The vision tables that replace a page's tables (Silver): grounded, and a lost header with no
    number lost, or weak OCR with most of the OCR tables' numbers kept."""
    if not row or row.get("status") != "ok":
        return []
    c = row.get("check") or {}
    tables = [t for t in row["answer"]["tables"] if t["rows"]]
    if not (tables and c.get("grounded")):
        return []
    if row.get("lost_header") and c.get("kept"):
        return tables
    n = c.get("table_numbers", 0)
    if row.get("weak_ocr") and n and c.get("table_numbers_kept", 0) / n >= P["min_kept_share"]:
        return tables
    return []


def read(doc_id: str, force: bool = False) -> list[dict]:
    """Every pixel page of one document: skipped (with the reason) or read by the vision model."""
    from docling_core.types.doc import DoclingDocument
    from src.ingest.formats import OCR_MIN_CONF
    folder = config.path("parse") / doc_id
    out_path = folder / "pages.jsonl"
    before = jsonl(out_path)
    old = {} if force else {r["key"]: r for r in before if r.get("status") == "ok"}
    scores = {r["sha256"]: r["ocr_score"] for r in before if "sha256" in r}   # Tesseract once per picture
    allowed = config.may_use_llm(doc_id)
    rows = []
    for f in sorted(folder.glob("*.json")):
        name = f.name[:-5]
        if not any(fnmatch.fnmatch(name, p) for p in P["files"]):
            continue
        png = picture_path(doc_id, name)
        if png is None:
            rows.append({"file": name, "page": 1, "status": "skipped: no picture"})
            continue
        raw = png.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()[:16]
        score = scores[sha] if sha in scores else ocr_score(png)
        doc = DoclingDocument.load_from_json(f)
        doubt = [rows_ for _, rows_, _ in R.doubtful(doc)]
        row = {"file": name, "page": 1, "sha256": sha, "ocr_score": round(score, 1),
               "weak_ocr": score < OCR_MIN_CONF, "lost_header": bool(doubt)}
        if not (row["weak_ocr"] or doubt):
            rows.append({**row, "status": "skipped: OCR is enough"})
            continue
        if not allowed:
            rows.append({**row, "status": f"skipped: data class {config.data_class(doc_id)}"})
            continue
        row["key"] = hashlib.sha256(raw + f"pages{P['prompt_version']}".encode()).hexdigest()[:16]
        ocr = page_text(doc)
        cells = [c.text for t in doc.tables for c in t.data.table_cells]
        hit = old.get(row["key"]) or _ANSWERS.get(row["key"])
        if hit:                                      # saved answer: no call; the check runs again
            rows.append({**row, "status": "ok", "answer": hit["answer"], "check": check(hit["answer"], ocr, doubt, cells),
                         "model": hit["model"], "cost_usd": 0.0, "cached": True})
            continue
        if _CALLS[0] >= P["max_calls"]:              # the day's free calls are shared: the rest waits
            rows.append({**row, "status": "skipped: call limit"})
            continue
        _CALLS[0] += 1
        try:
            answer, usage = ask_json(PROMPT.format(ocr=ocr[:1500] or "-"), SCHEMA, name="pixel_page",
                                     doc_id=doc_id, step="pages", image=for_model(raw))
            out = {**row, "status": "ok", "answer": answer, "check": check(answer, ocr, doubt, cells), **usage}
            _ANSWERS[row["key"]] = out
            rows.append(out)
        except Exception as e:                       # one failed call must not stop the batch
            if getattr(e, "status", None) == 429:    # rate-limited after the retries: no more calls in this run
                _CALLS[0] = P["max_calls"]
            rows.append({**row, "status": "error", "error": f"{type(e).__name__}: {e}"[:300]})
    if rows or out_path.exists():
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        tmp.replace(out_path)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--doc", nargs="*", help="only these Bronze doc_ids (default: all with parse output)")
    ap.add_argument("--force", action="store_true", help="ask the model again (saved answers ignored)")
    a = ap.parse_args()
    ids = a.doc or sorted(p.name for p in config.path("parse").iterdir() if p.is_dir())
    for doc_id in ids:
        rows = read(doc_id, a.force)
        done = [r for r in rows if r["status"] == "ok"]
        if rows:
            print(f"{doc_id}: pages {len(rows)}, read {len(done)}, "
                  f"skipped {sum(r['status'].startswith('skipped') for r in rows)}, "
                  f"errors {sum(r['status'] == 'error' for r in rows)}")


if __name__ == "__main__":
    main()
