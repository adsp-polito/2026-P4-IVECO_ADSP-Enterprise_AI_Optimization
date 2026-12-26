"""Run extraction approaches over the Bronze catalog (ingestion lab, IVECO process 3).

    python -m src.ingest.run_approaches                          # every local approach, every document
    python -m src.ingest.run_approaches --approaches x1-structured p2-tables --kb engines
    python -m src.ingest.run_approaches --list

Output (data/silver/<approach>/):
  <kb>/<doc_id>.jsonl   Elements (common schema), one per line
  _runs.jsonl           one row per document: seconds, element counts, characters, LLM calls, cost, error
  _manifest.json        doc_id -> sha256@version; unchanged documents are skipped (incremental)
Every file passes the ingestion security gate (type from magic bytes, size, page limits) first,
then is parsed in an isolated worker process with a time limit (src.ingest.sandbox).
"""
from __future__ import annotations

import argparse
import collections
import json
import time
from dataclasses import asdict
from pathlib import Path

import yaml

from src.crawl.bronze import load_catalog
from src.ingest.approaches import APPROACHES, Approach
from src.ingest.sandbox import PARSE_TIMEOUT_S, ParseTimeout, Sandbox
from src.ingest.security import RejectedFile, check_file


def run_one(ap: Approach, doc: dict, out_dir: Path, sandbox: Sandbox) -> dict:
    target = out_dir / doc["kb"] / f"{doc['doc_id']}.jsonl"
    row = {"doc_id": doc["doc_id"], "kb": doc["kb"], "approach": ap.name, "version": ap.version,
           "content_type": doc["content_type"], "size_bytes": doc.get("size", 0), "error": ""}
    t0 = time.perf_counter()
    seconds = None
    try:
        check_file(Path(doc["abs_path"]))
        els, seconds = sandbox.call(ap.run, Path(doc["abs_path"]), doc)
    except RejectedFile as e:
        els, row["error"] = [], f"rejected: {e}"
    except ParseTimeout as e:
        els, row["error"] = [], f"timeout: {e}"
    except Exception as e:                      # one bad document must not stop the batch
        els, row["error"] = [], f"{type(e).__name__}: {e}"
    # extraction latency = time inside the parser (worker start-up and transfer excluded)
    row["seconds"] = round(seconds if seconds is not None else time.perf_counter() - t0, 4)
    by_type = collections.Counter(e.type for e in els)
    kinds = collections.Counter(e.meta.get("record_kind", "") for e in els if e.type == "record")
    row.update({"elements": len(els), "titles": by_type["title"], "texts": by_type["text"],
                "tables": by_type["table"], "records": by_type["record"], "record_kinds": dict(kinds),
                "chars": sum(len(e.text) for e in els),
                "llm_calls": sum(int(e.meta.get("llm_calls", 0)) for e in els),
                "cost_usd": round(sum(float(e.meta.get("cost_usd", 0.0)) for e in els), 6)})
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        for e in els:
            f.write(json.dumps(asdict(e), ensure_ascii=False) + "\n")
    tmp.replace(target)
    return row


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", default="data/bronze/web/catalog.jsonl")
    ap.add_argument("--out", default="data/silver")
    ap.add_argument("--profiles", default="config/kb_profiles.yaml")
    ap.add_argument("--approaches", nargs="*", help="default: every web/pdf approach that needs no external service")
    ap.add_argument("--kb", nargs="*", help="only these knowledge bases")
    ap.add_argument("--force", action="store_true", help="ignore the manifest, re-run everything")
    ap.add_argument("--timeout", type=float, default=PARSE_TIMEOUT_S, help="seconds per document and approach")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()

    if a.list:
        for x in APPROACHES.values():
            print(f"{x.name:16} {x.family:4} v{x.version}  {x.summary}" + (f"  [needs {', '.join(x.needs)}]" if x.needs else ""))
        return
    names = a.approaches or default_approaches()
    unknown = [n for n in names if n not in APPROACHES]
    if unknown:
        raise SystemExit(f"unknown approaches: {unknown}; see --list")
    profiles = yaml.safe_load(Path(a.profiles).read_text(encoding="utf-8")) if Path(a.profiles).exists() else {}
    docs = [d for d in load_catalog(Path(a.catalog)) if not a.kb or d["kb"] in a.kb]
    for d in docs:
        d["symbols"] = (profiles.get(d["kb"]) or {}).get("symbols") or {}

    print(f"{'approach':16} {'docs':>4} {'new':>4} {'elements':>8} {'tables':>6} {'records':>7} {'chars':>9} "
          f"{'sec total':>9} {'sec/doc':>7} {'errors':>6}")
    with Sandbox(a.timeout) as sandbox:
        for name in names:
            run_approach(APPROACHES[name], docs, Path(a.out), a.force, sandbox)


def default_approaches(family_upload: bool = False) -> list[str]:
    """Approaches that need no external service; the upload family only for uploaded files."""
    return [n for n, x in APPROACHES.items() if not x.needs and (x.family == "upload") == family_upload]


def run_approach(x: Approach, docs: list[dict], out: Path, force: bool, sandbox: Sandbox) -> dict:
    out_dir = out / x.name
    out_dir.mkdir(parents=True, exist_ok=True)
    man_path, runs_path = out_dir / "_manifest.json", out_dir / "_runs.jsonl"
    manifest = json.loads(man_path.read_text()) if man_path.exists() and not force else {}
    old_runs = {}
    if runs_path.exists() and not force:
        for line in runs_path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            old_runs[r["doc_id"]] = r
    rows, new = [], 0
    for d in docs:
        if "*/*" not in x.accepts and d["content_type"] not in x.accepts:
            continue
        key = f"{d['sha256']}@{x.version}"
        target = out_dir / d["kb"] / f"{d['doc_id']}.jsonl"
        if manifest.get(d["doc_id"]) == key and target.exists() and d["doc_id"] in old_runs:
            rows.append(old_runs[d["doc_id"]])
            continue
        r = run_one(x, d, out_dir, sandbox)
        rows.append(r)
        new += 1
        if not r["error"]:
            manifest[d["doc_id"]] = key
    with open(runs_path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    man_path.write_text(json.dumps(manifest, indent=0))
    sec = sum(r["seconds"] for r in rows)
    print(f"{x.name:16} {len(rows):4} {new:4} {sum(r['elements'] for r in rows):8} {sum(r['tables'] for r in rows):6} "
          f"{sum(r['records'] for r in rows):7} {sum(r['chars'] for r in rows):9} {sec:9.1f} "
          f"{sec / max(len(rows), 1):7.2f} {sum(1 for r in rows if r['error']):6}")
    return {"approach": x.name, "version": x.version, "docs": len(rows), "new": new,
            "elements": sum(r["elements"] for r in rows), "tables": sum(r["tables"] for r in rows),
            "records": sum(r["records"] for r in rows), "chars": sum(r["chars"] for r in rows),
            "seconds": round(sec, 2), "errors": sum(1 for r in rows if r["error"])}


if __name__ == "__main__":
    main()
