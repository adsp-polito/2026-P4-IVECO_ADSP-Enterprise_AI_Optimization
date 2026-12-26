"""The ETL (Task 3) as one run, and per document for the platform's extraction registry.

    .venv/bin/python -m etl.pipeline            # every stage, every document (incremental), then Silver
    .venv/bin/python -m etl.pipeline --force    # Silver written again for every document (stage caches kept)
    make etl                                    # the same, from the repo root

Stages: Detect + Normalize -> Parse (Docling) -> Clean (site template) -> Pictures (vision model) ->
Pixel pages (vision model, when OCR is weak or a table lost its header) ->
Tables (LLM + grounding check, rules as fallback; the LLM header judge for doubtful headers) -> Silver.
Every stage is incremental or cached:
a file is converted, parsed or sent to a model again only when its bytes or the settings change.
Silver is written by the platform's extraction runner (src/ingest/run_approaches.py) as the
approach 'e1-etl', with the same security gate, sandbox, manifest (sha256@version) and layout as
every other approach: data/silver/e1-etl/<kb>/<doc_id>.jsonl (web), data/silver-uploads/... (uploads).
"""
from __future__ import annotations

import argparse
from pathlib import Path

from etl import config


def document_elements(path: Path, doc: dict) -> list:
    """One Bronze document through every stage -> Silver Elements (registry approach 'e1-etl')."""
    from etl.load import silver
    from etl.transform.normalize import dispatch
    from etl.transform.parse import docling_parse, pages, pictures
    from etl.transform.tables import header_judge, llm_tables
    rows = config.normalized_rows(doc["doc_id"])
    if not rows:                                   # a new document (e.g. an upload): normalize it now
        new, _ = dispatch.normalize_doc({**doc, "abs_path": str(path)}, {}, force=True)
        dispatch.upsert(new, doc["doc_id"])
        rows = [r for r in new if r["status"] == "ok"]
        if not rows:                               # refused or not readable (quarantined): an error, never empty
            raise ValueError("not normalized: " + "; ".join(f"{r['title']}: {r.get('error', r['status'])}"
                                                           for r in new)[:400])
    for row in rows:
        docling_parse.parse(row)
        pictures.read(row["doc_id"])
        pages.read(row["doc_id"])
        llm_tables.rebuild(row["doc_id"])
        header_judge.judge(row["doc_id"])
    return silver.elements(doc)


def silver_run(force: bool) -> None:
    """Silver for every Bronze source, through the platform's extraction runner."""
    from src.crawl.bronze import load_catalog
    from src.ingest.approaches import APPROACHES
    from src.ingest.run_approaches import run_approach
    from src.ingest.sandbox import Sandbox
    s = config.load()["silver"]
    print(f"{'approach':16} {'docs':>4} {'new':>4} {'elements':>8} {'tables':>6} {'records':>7} {'chars':>9} "
          f"{'sec total':>9} {'sec/doc':>7} {'errors':>6}")
    with Sandbox(s["timeout_s"]) as sandbox:
        for source in config.load()["bronze_sources"]:
            docs = load_catalog(config.path("bronze") / source / "catalog.jsonl")
            run_approach(APPROACHES[s["approach"]], docs, config.DATA / s["outputs"][source], force, sandbox)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the whole ETL (incremental), then write Silver.")
    ap.add_argument("--force", action="store_true", help="write Silver again for every document")
    a = ap.parse_args()
    from etl.transform.clean import boilerplate
    from etl.transform.normalize import dispatch
    from etl.transform.parse import docling_parse, pages, pictures
    from etl.transform.tables import header_judge, llm_tables
    print("== Normalize")
    dispatch.run()
    docs = list(config.normalized_docs())
    print(f"== Parse ({len(docs)} files; unchanged ones are skipped)")
    for row in docs:
        docling_parse.parse(row)
    print("== Clean: site templates")
    for host, site in boilerplate.build()["sites"].items():
        print(f"   {host}: {site['pages']} pages, {len(site['template_blocks'])} template blocks")
    print("== Pictures and pixel pages (vision), tables (LLM) and the header judge (LLM); saved answers are reused")
    for row in docs:
        pictures.read(row["doc_id"])
        pages.read(row["doc_id"])
        llm_tables.rebuild(row["doc_id"])
        header_judge.judge(row["doc_id"])
    print("== Silver")
    silver_run(a.force)


if __name__ == "__main__":
    main()
