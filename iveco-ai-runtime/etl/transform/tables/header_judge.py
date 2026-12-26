"""Step 7c (Tables, model): the LLM header judge, for tables whose header rows are doubtful.

header.py flags a table when its signals disagree or are missing: a marked header row that looks like
data, or no mark and no type evidence (14 tables on 24 Dec, e.g. turned tables with one version per
column, or a header row of battery sizes with no mark). The judge gets the table's cells (merged-cell
copies out) and answers two things (JSON Schema):
  orientation    'rows': one item per row, the names on top; 'columns': one item per column, the names
                 on the left
  header_lines   how many top rows / left columns hold only names, labels, units or group titles
It writes no text: records.py (judge_table) rebuilds the table from its own cells with this answer, so a
value can be bound to another name, but never invented or changed.
Check before it is used: a known orientation, header_lines a whole number from 1 to config max_lines
(0 = no names at all: every value would lose the name the marks gave it; 25 Dec: 5 of 14 answers said 0
while most of their reasons named the label columns), and at least one line of values left. Passed -> Silver uses it (meta.header_rule 'judge', meta.header_judge
= the answer and its reason); failed, or no answer -> the marks' answer stays, flagged header_doubt.
Not judged: a page whose tables Silver takes from the LLM tables (llm_tables.py, check passed).
Security rule: only documents whose data class may go to the LLM. Cache: one answer per table (sha256 of
its rows + prompt version), so a re-run costs nothing, and the same table in another document of the
run (a page copy, the frames of one video) is not asked again. Calls per run: config
tables.judge.max_calls (the free tier is shared); a rate limit that lasts after the retries stops the
calls of this run.

Input:  data/parse/<doc_id>/<file>.json      Output: data/parse/<doc_id>/tables_judge.jsonl (one line per table)
Run:    .venv/bin/python -m etl.transform.tables.header_judge [--doc ID ...] [--force]
"""
from __future__ import annotations

import argparse
import json

from etl import config
from etl.llm import ask_json
from etl.transform.tables import records as R

J = config.load()["tables"]["judge"]
_CALLS = [0]                     # judge calls in this run (config tables.judge.max_calls)
_ANSWERS: dict[str, dict] = {}   # answers got in this run, by table: the same table elsewhere is not asked again

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["orientation", "header_lines", "reason"],
    "properties": {"orientation": {"type": "string", "enum": ["rows", "columns"]},
                   "header_lines": {"type": "integer"},
                   "reason": {"type": "string"}},
}

PROMPT = """You read the layout of one table from a technical document (IVECO vehicles, FPT engines; Italian or English).
Its cells are below as JSON, one list per row; '' is an empty cell.
Decide:
- orientation: "rows" if each row describes one item (a model, a version, an option) and the names of the values
  are in the top rows; "columns" if each column describes one item and the names of the values are in the left columns.
- header_lines: how many top rows (orientation "rows") or left columns (orientation "columns") hold only names, labels,
  units or group titles, before the first line of values: 0 to {max_lines}. Codes or sizes that head the items
  (a model code, a wheelbase, a battery size) are names.
Do not rewrite any cell. Give the reason in one short sentence.
Table ({n_rows} rows x {n_cols} columns{cut}):
{rows}"""


def view(rows: list[list[str]]) -> list[list[str]]:
    """What the judge sees: the cells without merged-cell copies, the first max_rows rows, long cells cut."""
    return [[c[:J["max_cell"]] for c in r] for r in R.without_copies(rows)[:J["max_rows"]]]


def check(answer: dict, rows: list[list[str]]) -> dict:
    """The answer can be used: a known orientation, 1 <= header_lines <= max_lines, a line of values left."""
    grid = R.without_copies(rows)
    columns = answer.get("orientation") == "columns"
    lines = (len(grid[0]) if grid else 0) if columns else len(grid)
    n, problems = answer.get("header_lines"), []
    if answer.get("orientation") not in ("rows", "columns"):
        problems.append("unknown orientation")
    if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= J["max_lines"]:
        problems.append(f"header_lines {n!r} not 0..{J['max_lines']}")
    elif n == 0:                                     # no names: the values would lose the marks' names
        problems.append("header_lines 0: no names for the values")
    elif n >= lines:
        problems.append(f"no line of values left ({n} of {lines})")
    return {"ok": not problems, "lines": lines, "problems": problems}


def prompt(rows: list[list[str]]) -> str:
    v = view(rows)
    return PROMPT.format(max_lines=J["max_lines"], n_rows=len(rows), n_cols=len(v[0]) if v else 0,
                         cut=f", the first {len(v)} shown" if len(v) < len(rows) else "",
                         rows="\n".join(json.dumps(r, ensure_ascii=False) for r in v))


def saved(path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()] if path.exists() else []


def judge(doc_id: str, force: bool = False) -> list[dict]:
    """Every table with a doubtful header, in every file of one document -> the judge's answer + check."""
    from docling_core.types.doc import DoclingDocument
    folder = config.path("parse") / doc_id
    out_path = folder / "tables_judge.jsonl"
    old = {} if force else {r["cache"]: r for r in saved(out_path) if r.get("answer")}
    llm_pages = {(r["file"], r["page"]) for r in saved(folder / "tables_llm.jsonl") if (r.get("check") or {}).get("ok")}
    out = []
    for f in sorted(folder.glob("*.*.json")):
        doc = DoclingDocument.load_from_json(f)
        for part, rows, why in R.doubtful(doc):
            key = R.judge_key(rows)
            row = {"file": f.name[:-5], "ref": part["ref"], "page": part["page"], "doubt": why, "key": key,
                   "cache": f"{key}:{J['prompt_version']}"}
            hit = old.get(row["cache"]) or _ANSWERS.get(row["cache"])
            if (row["file"], row["page"]) in llm_pages:    # Silver takes this page's tables from the LLM tables
                row["status"] = "skipped: LLM tables on this page"
            elif not config.may_use_llm(doc_id):
                row["status"] = f"skipped: data class {config.data_class(doc_id)}"
            elif hit:                                       # saved, or got for the same table: no call; checked again
                row.update(status="ok", answer=hit["answer"], check=check(hit["answer"], rows),
                           model=hit.get("model", ""), cost_usd=0.0, cached=True)
                _ANSWERS.setdefault(row["cache"], hit)
            elif _CALLS[0] >= J["max_calls"]:               # the day's free calls are shared: the rest waits
                row["status"] = "skipped: call limit"
            else:
                _CALLS[0] += 1
                try:
                    answer, usage = ask_json(prompt(rows), SCHEMA, name="table_header", doc_id=doc_id, step="tables")
                    row.update(status="ok", answer=answer, check=check(answer, rows), **usage)
                    _ANSWERS[row["cache"]] = row
                except Exception as e:                      # one failed call: this table keeps the marks' answer
                    if getattr(e, "status", None) == 429:   # still rate-limited after the retries: no more calls
                        _CALLS[0] = J["max_calls"]
                    row.update(status="error", error=f"{type(e).__name__}: {e}"[:300])
            out.append(row)
    if out or out_path.exists():                            # no doubtful table any more: the old file is emptied
        tmp = out_path.with_suffix(".tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out), encoding="utf-8")
        tmp.replace(out_path)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description="The LLM header judge for tables with a doubtful header.")
    ap.add_argument("--doc", nargs="*", help="only these doc_ids")
    ap.add_argument("--force", action="store_true", help="ask the model again (ignore saved answers)")
    a = ap.parse_args()
    used = kept = 0
    for folder in sorted(p for p in config.path("parse").iterdir() if (p / "_parse.json").exists()):
        if a.doc and folder.name not in a.doc:
            continue
        for r in judge(folder.name, a.force):
            ok = bool((r.get("check") or {}).get("ok"))
            used, kept = used + ok, kept + (not ok)
            print(f"{folder.name[:40]:40} {r['ref']:14} {r['status'][:26]:26} "
                  + (json.dumps({**r["answer"], **r["check"]}, ensure_ascii=False) if r.get("answer")
                     else r.get("error", r["doubt"])), flush=True)
    print(f"doubtful tables: {used} use the judge's answer, {kept} keep the marks' answer")


if __name__ == "__main__":
    main()
