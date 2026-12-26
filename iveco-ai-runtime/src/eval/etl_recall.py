"""ETL check (Task 3.9): how many benchmark facts reach Silver = fact recall.
General: any document, source, file type or extraction approach; a new benchmark question is
checked with no code change. It uses the independent ground truth and its matcher (numbers compared
as numbers, Italian and English formats), so the check never trusts the extractor it measures.
It reads Silver, the contract Indexing reads (data/silver*/<approach>/<kb>/<doc_id>.jsonl).

  .venv/bin/python -m src.eval.etl_recall                    # report + compare with the saved baseline
  .venv/bin/python -m src.eval.etl_recall --save             # keep today's result as the new baseline
  .venv/bin/python -m src.eval.etl_recall --approach u0-formats   # the same check for another approach

records = fact found in a record (one table row or data object: header and value kept together);
          for a PDF, only in the records of the cited page, so a number elsewhere does not count
any     = fact found anywhere in the document's Silver elements (records, tables, text)
Exit code 1 if a fact of the baseline is lost (regression).
Limit: presence is not meaning (a value can sit under the wrong header); answers are scored later.
"""
import argparse
import json
import sys
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from src.eval.ground_truth import fact_in_answer, load
from src.platform.config import DATA

GT = Path("eval/ground_truth/tech_qa.jsonl")
BASELINE = Path("eval/etl_baseline.json")
SILVER = ("silver", "silver-uploads")        # web and uploads, as the Indexing API writes them
APPROACH = "e1-etl"


@lru_cache(maxsize=None)
def elements(doc: str) -> tuple:
    """The Silver elements of one document ((): not extracted)."""
    for folder in SILVER:
        for f in (DATA / folder / APPROACH).glob(f"*/{doc}.jsonl"):
            return tuple(json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip())
    return ()


@lru_cache(maxsize=None)
def output_text(doc: str, kind: str, page=None) -> str:
    """Records of one document (with a page: only that page's), or all its element texts."""
    els = elements(doc)
    if kind == "records":
        els = [e for e in els if e["type"] == "record" and (page is None or e["page"] == page)]
    return "\n".join(e["text"] for e in els)


def check(items: list) -> dict:
    """fact key ('C3-07#0') -> category, evidence kind, found in records, found anywhere."""
    found = {}
    for it in items:
        cited = [(e["doc_id"], e.get("page")) for e in it.get("evidence", []) if e.get("doc_id")]
        kind = it["evidence"][0].get("kind", "?") if it.get("evidence") else "?"
        for i, fact in enumerate(it.get("facts", [])):
            in_records = any(fact_in_answer(fact, output_text(d, "records", p)) for d, p in cited)
            in_any = in_records or any(fact_in_answer(fact, output_text(d, "text")) for d, _ in cited)
            found[f"{it['id']}#{i}"] = {"cat": it["category"], "kind": kind,
                                        "records": in_records, "any": in_any}
    return found


def table(found: dict, by: str) -> None:
    """Fact recall per category or per evidence kind."""
    rows = defaultdict(lambda: [0, 0, 0])
    for f in found.values():
        rows[f[by]][0] += 1
        rows[f[by]][1] += f["records"]
        rows[f[by]][2] += f["any"]
    print(f"\n{by:10} {'facts':>5} {'records':>8} {'any':>6}")
    total = [0, 0, 0]
    for key in sorted(rows):
        n, rec, anywhere = rows[key]
        total = [a + b for a, b in zip(total, rows[key])]
        print(f"{key:10} {n:5} {rec / n:8.0%} {anywhere / n:6.0%}")
    print(f"{'total':10} {total[0]:5} {total[1] / total[0]:8.0%} {total[2] / total[0]:6.0%}")


def main() -> None:
    ap = argparse.ArgumentParser(description="ETL fact recall against the benchmark")
    ap.add_argument("--save", action="store_true", help="keep today's result as the new baseline")
    ap.add_argument("--approach", default=APPROACH, help="extraction approach whose Silver is checked")
    args = ap.parse_args()
    globals()["APPROACH"] = args.approach

    found = check(load(GT))
    table(found, "cat")
    table(found, "kind")
    now = {k: sorted(key for key, f in found.items() if f[k]) for k in ("records", "any")}

    if args.save:
        BASELINE.write_text(json.dumps(now, indent=1), encoding="utf-8")
        print(f"\nbaseline saved: {BASELINE}")
        return
    if not BASELINE.exists():
        print("\nno baseline yet: run once with --save")
        return
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    lost = [f"{k}:{key}" for k in now for key in sorted(set(base[k]) - set(now[k]))]
    new = [f"{k}:{key}" for k in now for key in sorted(set(now[k]) - set(base[k]))]
    print(f"\nvs baseline: {len(lost)} lost | {len(new)} new")
    for x in lost:
        print("  LOST", x)
    sys.exit(1 if lost else 0)


if __name__ == "__main__":
    main()