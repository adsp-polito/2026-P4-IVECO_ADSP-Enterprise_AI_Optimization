"""Step 7b (Tables, model): tables read from pixels (PDF pages, scans, images) are rebuilt by the LLM.

TableFormer finds the cells; on dense datasheets it leaves problems that rules would have to guess
layout by layout: a table split into parts, 2-row headers, the page title read as a header row, a
header and its value in one cell, a part with broken rows. The LLM gets all table parts of one page
(cell texts only) and returns the real tables as JSON (JSON Schema: title, columns, rows).
Check (grounding) before anything is used:
  1 every value it returns is written in the page's cells (it may split a cell, never invent one);
  2 every number of the page's cells is in its answer (nothing lost; page-title rows excepted);
  3 every word of a column name is written in the page's cells.
Passed -> its tables are used (method 'llm'); failed -> the signals and rules of records.py.
Broken rows (26 Dec): the cell texts alone cannot always show which value belongs to which row: on
the brochure's page 11 the layout model split a row in two and the answer kept the holes (it
passed the check: no value was invented or lost). Structure check: in a table of at least
config tables.reread.min_rows rows, a key column is filled in at least key_share of its rows; a
row with an empty key cell is broken. A page with broken rows is read again by the vision model
from its picture (the page cut to its tables), with the cells as the text to copy (reread). Its
tables are used instead (method 'vision') when they pass the same grounding check and have fewer
broken rows; else the answer above stays.
Security rule: only documents whose data class may go to the LLM. Cache: one answer per page
(sha256 of the input + prompt version), so a re-run costs nothing; the same for the page picture's
reading (config tables.reread.max_calls per run).

Input:  data/parse/<doc_id>/<file>.json      Output: data/parse/<doc_id>/tables_llm.jsonl (one line per page)
Run:    .venv/bin/python -m etl.transform.tables.llm_tables [--doc ID ...] [--force]
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json

from etl import config, grounding
from etl.llm import ask_json
from etl.transform.tables import records as R

T = config.load()["tables"]
RR = T["reread"]
_CALLS = [0]                                       # page picture readings asked in this run (reread.max_calls)

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["tables"],
    "properties": {"tables": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["title", "columns", "rows"],
        "properties": {"title": {"type": "string"},
                       "columns": {"type": "array", "items": {"type": "string"}},
                       "rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}}}}},
}

PROMPT = """You rebuild the tables of one page of a technical document (IVECO vehicles, FPT engines; Italian or English).
A layout model found the table parts below (JSON: rows of cell texts; a merged cell is repeated in every place it covers).
Problems it may leave: one table split into parts side by side (same rows, same order); header rows split in two
('Power' over 'kW'); the page title and the page number read as a header row; a header and its value in one cell
('Turbocharging eVGT'); a part whose rows are broken.
Return the real tables: full column names (every header word above the column, with its unit) and one row per data row,
values in the order of the columns. Parts side by side that describe the same rows (the right part continues the rows
of the left part) are ONE table: all their columns, rows aligned in order, '' where a part has no value for a row.
A row that only names a group of rows: put it in 'title' of a new table.
Rules: copy every value exactly as written (no translation, no new or computed numbers); keep every value of the parts.
Page header words (not table content): {title}
Table parts:
{parts}"""

PAGE_PROMPT = """You read the tables on one page of a technical document (IVECO vehicles, FPT engines; Italian or English).
The picture shows the page's tables. A layout model read their cells (JSON below: rows of cell texts), but some of its
rows are broken: one row split in two, or values of one row put in the row above or below.
Return the real tables as the picture shows them: full column names (every header word above the column, with its unit)
and one row per data row, values in the order of the columns, '' where the picture shows no value.
Parts side by side that describe the same rows (the right part continues the rows of the left part) are ONE table.
A row that only names a group of rows: put it in 'title' of a new table.
Rules: copy every value exactly as the cells below write it (the same words, numbers, hyphens and spaces; no
translation, no new or computed values); keep every value of the cells. A mark drawn in a cell (a dot, a tick,
an icon) is not written text: leave that cell ''.
Page header words (not table content): {title}
Cells read by the layout model:
{parts}"""


def broken_rows(answer: dict) -> list[list[int]]:
    """Per table of the answer: the rows with a hole (module docstring: structure check)."""
    out = []
    for t in answer["tables"]:
        n = len(t["columns"])
        rows = [list(r) + [""] * (n - len(r)) for r in t["rows"]]
        if len(rows) < RR["min_rows"]:
            out.append([])
            continue
        keys = [j for j in range(n) if sum(bool(r[j].strip()) for r in rows) >= RR["key_share"] * len(rows)]
        out.append([i for i, r in enumerate(rows) if any(not r[j].strip() for j in keys)])
    return out


def chosen(row: dict) -> tuple[dict, str, str] | None:
    """The tables Silver uses for one page: (answer, method, model). The page picture's reading when it
    was used (method 'vision'), else the LLM's answer when it passed the check (method 'llm'), else None
    (the rules of records.py)."""
    again = row.get("reread") or {}
    if again.get("status") == "ok" and again.get("used"):
        return again["answer"], "vision", again.get("model", "")
    if (row.get("check") or {}).get("ok"):
        return row["answer"], "llm", row.get("model", "")
    return None


def page_picture(doc_id: str, doc, file: str, page: int, refs: set[str]) -> bytes | None:
    """The page as a picture, cut to the box of its tables (+ config tables.reread.margin): a PDF page
    drawn with pdfium at config scale, a picture file (scan, photo) as it is. None if there is no file."""
    from PIL import Image
    from etl.transform.parse.pages import picture_path
    src = picture_path(doc_id, file)
    size = doc.pages[page].size if page in doc.pages else None
    if src is None or size is None:
        return None
    if src.suffix.lower() == ".pdf":
        import pypdfium2 as pdfium
        pdf = pdfium.PdfDocument(str(src))
        try:
            img = pdf[page - 1].render(scale=RR["scale"]).to_pil()
        finally:
            pdf.close()
    else:
        img = Image.open(src)
        img.load()
    boxes = [t.prov[0].bbox.to_top_left_origin(size.height) for t in doc.tables
             if t.self_ref in refs and t.prov and t.prov[0].page_no == page]
    if boxes:
        m = RR["margin"]
        left = max(min(b.l for b in boxes) / size.width - m, 0)
        right = min(max(b.r for b in boxes) / size.width + m, 1)
        top = max(min(b.t for b in boxes) / size.height - m, 0)
        bottom = min(max(b.b for b in boxes) / size.height + m, 1)
        img = img.crop((int(left * img.width), int(top * img.height), int(right * img.width), int(bottom * img.height)))
    img = img.convert("RGB")
    img.thumbnail((RR["max_side"], RR["max_side"]), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def reread(doc_id: str, doc, file: str, page: int, page_parts: list[dict], title: set[str], data: str,
           row: dict, old: dict) -> dict:
    """A page whose LLM tables have broken rows, read again by the vision model from its picture."""
    out = {"key": hashlib.sha256(f"{row['key']}|reread{RR['prompt_version']}".encode()).hexdigest()[:16]}
    hit = old.get(out["key"])
    if hit:                                            # saved answer: no call; the checks run again
        answer = hit["answer"]
        out.update(model=hit.get("model", ""), cost_usd=0.0, cached=True)
    elif _CALLS[0] >= RR["max_calls"]:                 # the day's free calls are shared: the rest waits
        return {**out, "status": "skipped: call limit"}
    else:
        png = page_picture(doc_id, doc, file, page, {p["ref"] for p in page_parts})
        if png is None:
            return {**out, "status": "skipped: no page picture"}
        _CALLS[0] += 1
        try:
            answer, usage = ask_json(PAGE_PROMPT.format(title=" ".join(sorted(title)) or "-", parts=data), SCHEMA,
                                     name="tables_page", doc_id=doc_id, step="tables", image=png)
        except Exception as e:                         # one failed call: the LLM's answer stays
            if getattr(e, "status", None) == 429:      # rate-limited after the retries: no more calls in this run
                _CALLS[0] = RR["max_calls"]
            return {**out, "status": "error", "error": f"{type(e).__name__}: {e}"[:300]}
        out.update(usage)
    c, broken = check(answer, page_parts, title), sum(map(len, broken_rows(answer)))
    return {**out, "status": "ok", "answer": answer, "check": c, "broken": broken,
            "used": bool(c["ok"]) and broken < row["broken"]}


def check(answer: dict, page_parts: list[dict], title: set[str]) -> dict:
    """The three grounding checks of the module docstring."""
    rows = [r for p in page_parts for r in p["cells"] if any(r) and not R.is_title_row(r, title)]
    cells = [c for r in rows for c in r if c]
    values = [v for t in answer["tables"] for r in t["rows"] for v in r if v.strip()]
    invented = [v for v in values if not grounding.found_in(v, cells)]
    kept, total = grounding.numbers_kept(" ".join(dict.fromkeys(cells)), json.dumps(answer, ensure_ascii=False))
    bad_names = [c for t in answer["tables"] for c in t["columns"]
                 if not all(grounding.found_in(w, cells) for w in c.split())]
    ok = bool(values) and not invented and kept == total and not bad_names
    return {"ok": ok, "values": len(values), "invented": invented[:5], "numbers": total, "numbers_kept": kept,
            "bad_column_names": bad_names[:5]}


def rebuild(doc_id: str, force: bool = False) -> list[dict]:
    """Every page with tables read from pixels, in every file of one document -> LLM answer + check."""
    from docling_core.types.doc import DoclingDocument
    folder = config.path("parse") / doc_id
    out_path = folder / "tables_llm.jsonl"
    old, old_again = {}, {}
    if out_path.exists() and not force:
        for line in out_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r.get("answer"):
                old[r["key"]] = r
            if (r.get("reread") or {}).get("answer"):
                old_again[r["reread"]["key"]] = r["reread"]
    rows = []
    for f in sorted(folder.glob("*.*.json")):
        doc = DoclingDocument.load_from_json(f)
        if not R.from_pixels(doc):
            continue
        headers = R.page_header_words(doc)
        by_page: dict[int, list[dict]] = {}
        for p in R.parts(doc):
            by_page.setdefault(p["page"], []).append(p)
        for page, page_parts in sorted(by_page.items()):
            title = R.title_words(headers, page)
            data = json.dumps([p["cells"] for p in page_parts], ensure_ascii=False)
            row = {"file": f.name[:-5], "page": page, "parts": len(page_parts),
                   "key": hashlib.sha256(f"{data}|{sorted(title)}|{T['prompt_version']}".encode()).hexdigest()[:16]}
            if not config.may_use_llm(doc_id):
                row["status"] = f"skipped: data class {config.data_class(doc_id)}"
            elif row["key"] in old:                         # saved answer: no call; the check runs again
                hit = old[row["key"]]
                row.update(status="ok", answer=hit["answer"], check=check(hit["answer"], page_parts, title),
                           model=hit.get("model", ""), cost_usd=0.0, cached=True)
            else:
                try:
                    answer, usage = ask_json(PROMPT.format(title=" ".join(sorted(title)) or "-", parts=data),
                                             SCHEMA, name="tables", doc_id=doc_id, step="tables")
                    row.update(status="ok", answer=answer, check=check(answer, page_parts, title), **usage)
                except Exception as e:                      # one failed call: this page uses the rules
                    row.update(status="error", error=f"{type(e).__name__}: {e}"[:300])
            if row.get("status") == "ok" and row["check"]["ok"]:
                row["broken"] = sum(map(len, broken_rows(row["answer"])))
                if row["broken"]:                           # holes in its rows: the page picture is read
                    row["reread"] = reread(doc_id, doc, f.name[:-5], page, page_parts, title, data, row, old_again)
            rows.append(row)
    if rows:
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        tmp.replace(out_path)
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description="Rebuild tables read from pixels with the LLM (grounding check).")
    ap.add_argument("--doc", nargs="*", help="only these doc_ids")
    ap.add_argument("--force", action="store_true", help="ask the model again (ignore saved answers)")
    a = ap.parse_args()
    passed = failed = 0
    for folder in sorted(p for p in config.path("parse").iterdir() if (p / "_parse.json").exists()):
        if a.doc and folder.name not in a.doc:
            continue
        for r in rebuild(folder.name, a.force):
            c = r.get("check", {})
            passed += bool(c.get("ok"))
            failed += not c.get("ok")
            again = r.get("reread") or {}
            print(f"{folder.name[:40]:40} p{r['page']:<3} parts {r['parts']} {r['status']:6} "
                  + (json.dumps(c, ensure_ascii=False) if c else r.get("error", ""))
                  + (f" | broken rows {r['broken']} -> picture read again: {again['status']}, broken {again.get('broken')}, "
                     f"check {(again.get('check') or {}).get('ok')}, used {again.get('used')}" if again else ""), flush=True)
    print(f"pages: {passed} passed the check (LLM tables used), {failed} use the rules")


if __name__ == "__main__":
    main()
