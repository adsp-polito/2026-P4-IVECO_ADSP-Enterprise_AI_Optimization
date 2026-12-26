"""Operator CLI (tools container; `make runs`, `make extract`, `make workflow name=...`).

    python -m src.platform.cli runs                      latest crawl and extraction runs
    python -m src.platform.cli extract [--catalog web] [--approaches A ...] [--force]
    python -m src.platform.cli workflow <name>           start a Process Orchestration workflow
    python -m src.platform.cli workflow-run <name> <id>  status of a workflow run
"""
from __future__ import annotations

import argparse
import json

from src.platform import config, http, tables


def _show(r) -> None:
    try:
        print(json.dumps(r.json(), indent=1, ensure_ascii=False)[:4000])
    except ValueError:
        print(r.status_code, r.text[:500])


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("runs")
    e = sub.add_parser("extract")
    e.add_argument("--catalog", default="web", choices=["web", "uploads"])
    e.add_argument("--approaches", nargs="*")
    e.add_argument("--force", action="store_true")
    w = sub.add_parser("workflow")
    w.add_argument("name")
    wr = sub.add_parser("workflow-run")
    wr.add_argument("name")
    wr.add_argument("run_id")
    a = ap.parse_args()
    if a.cmd == "runs":
        t = tables.table(config.table_name("runs"))
        for part in ("crawl", "extract"):
            rows = sorted(t.query(part, top=500), key=lambda r: r.get("started_at") or r.get("created_at") or "", reverse=True)
            print(f"== {part} (latest 5 of {len(rows)})")
            for r in rows[:5]:
                extra = r.get("totals") or {k: r.get(k) for k in ("documents", "errors") if k in r}
                print(f"  {r['RowKey']}  {r.get('status'):10} {r.get('started_at') or r.get('created_at')}  "
                      f"{json.dumps(extra, ensure_ascii=False)[:300]}  {r.get('note', '')[:200]}")
    elif a.cmd == "extract":
        _show(http.call("indexing-api", "POST", "/v1/runs", caller="tools",
                        json={"catalog": a.catalog, "approaches": a.approaches, "force": a.force}))
    elif a.cmd == "workflow":
        _show(http.call("process-orchestration", "POST", f"/v1/workflows/{a.name}/runs", caller="tools",
                        json={"trigger": {"source": "cli"}}))
    else:
        _show(http.call("process-orchestration", "GET", f"/v1/workflows/{a.name}/runs/{a.run_id}", caller="tools"))


if __name__ == "__main__":
    main()
