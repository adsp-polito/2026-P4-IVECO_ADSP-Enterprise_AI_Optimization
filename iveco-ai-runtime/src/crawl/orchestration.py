"""Crawling Orchestration (IVECO: Container Instance Crawling Orchestration).

Triggered by a 'crawl-requests' message (the Indexing workflow of Process Orchestration, or
`make crawl`). It never touches web content: it fans jobs out to the Crawler Worker through Service
Bus and fans the results back in.
  1 discover  one job per discovery step of each source
  2 fetch     one job per new URL (with refresh: every URL, conditional GET with the stored ETag)
  3 finalize  merge into catalog.jsonl, append crawl_log.jsonl, mirror new blobs and the catalog to
              Blob Storage, record the run in Table Storage ('pipelineruns', partition 'crawl') and
              send the new and changed documents to extraction ('ingest-jobs')
A run that stops receiving results (CRAWL_IDLE_TIMEOUT_S) is finalized with what arrived: status
'Partial'; the next run fetches what is missing.

    python -m src.crawl.orchestration --request [--only SRC ...] [--refresh] [--max-pages N]
"""
from __future__ import annotations

import argparse
import json
import os
import time
import uuid

from src.crawl import run_crawl as rc
from src.platform import blobstore, config, queue, tables, telemetry
from src.platform.host import FunctionApp

app = FunctionApp("crawler-orchestration")
SOURCES = os.getenv("CRAWL_SOURCES", str(config.ROOT / "config" / "sources.yaml"))
OUT = config.DATA / "bronze" / "web"
IDLE_S = float(os.getenv("CRAWL_IDLE_TIMEOUT_S", "900"))
PREV_FIELDS = ("etag", "last_modified", "sha256")


class Idle(Exception):
    pass


def _collect(results, run_id: str, kind: str, expected: int):
    got, last = 0, time.monotonic()
    while got < expected:
        if time.monotonic() - last > IDLE_S:
            raise Idle(f"{kind}: {got}/{expected} results")
        for m in results.receive(max_wait_s=10, max_messages=20):
            results.complete(m)
            b = m.body
            if b.get("run_id") != run_id or b.get("kind") != kind:
                continue                          # stale result of an earlier run
            got, last = got + 1, time.monotonic()
            yield b


@app.queue_trigger("crawl_requests")
def on_request(body: dict) -> None:
    run(body)


def run(body: dict) -> dict:
    run_id = body.get("run_id") or uuid.uuid4().hex
    cfg = rc.load_config(SOURCES)
    sources = [s for s in cfg["sources"] if not body.get("only") or s["id"] in body["only"]]
    runs = tables.table(config.table_name("runs"))
    key = {"PartitionKey": "crawl", "RowKey": run_id}
    runs.upsert({**key, "status": "Running", "started_at": tables.now_iso(), "sources": [s["id"] for s in sources],
                 "requested_by": body.get("requested_by", ""), "refresh": bool(body.get("refresh"))})
    jobs = queue.open_queue(config.queue_name("crawl_jobs"))
    results = queue.open_queue(config.queue_name("crawl_results"))
    OUT.mkdir(parents=True, exist_ok=True)
    catalog_path, log_path = OUT / "catalog.jsonl", OUT / "crawl_log.jsonl"
    catalog = {r["url"]: r for r in rc.load_jsonl(catalog_path)}
    totals = {"docs": 0, "new_or_changed": 0, "unchanged": 0, "failed": 0, "assets": 0, "errors": 0, "bytes": 0}
    t0, status, note, changed = time.perf_counter(), "Completed", "", []
    try:
        n = 0                                                                   # 1 discover
        for s in sources:
            for i in range(len(s["discover"])):
                jobs.send(queue.make("discover", run_id=run_id, source_id=s["id"], step=i))
                n += 1
        found, notes = {}, []
        for b in _collect(results, run_id, "discovered", n):
            found[(b["source_id"], b["step"])] = b.get("urls") or []
            if b.get("error"):
                notes.append(f"{b['source_id']}[{b['step']}]: {b['error']}")
        n = 0                                                                   # 2 fetch
        for s in sources:
            urls: list[str] = []
            for i in range(len(s["discover"])):
                urls += found.get((s["id"], i), [])
            for u in rc.plan(urls, int(body.get("max_pages") or 0)):
                prev = catalog.get(u)
                if prev and not body.get("refresh"):
                    totals["unchanged"] += 1
                    continue
                jobs.send(queue.make("fetch", run_id=run_id, source_id=s["id"], url=u,
                                     prev={k: prev.get(k, "") for k in PREV_FIELDS} if prev else None))
                n += 1
        with open(log_path, "a", encoding="utf-8") as log:
            try:
                for b in _collect(results, run_id, "fetched", n):
                    for entry in b.get("log") or []:
                        log.write(json.dumps(entry) + "\n")
                        totals["errors"] += bool(entry.get("error"))
                        totals["bytes"] += int(entry.get("size") or 0)
                    if b["status"] == "new" and b.get("row"):
                        catalog[b["url"]] = b["row"]
                        changed.append(b["url"])
                        totals["docs"] += 1
                        totals["new_or_changed"] += 1
                        totals["assets"] += len(b["row"].get("assets", []))
                    else:
                        totals["unchanged" if b["status"] == "unchanged" else "failed"] += 1
            except Idle as e:
                status, note = "Partial", str(e)
        note = "; ".join(x for x in [note, *notes] if x)[:2000]
    except Idle as e:
        status, note = "Partial", str(e)
    rc.write_catalog(catalog, catalog_path)                                     # 3 finalize
    mirrored = _mirror([catalog[u] for u in changed], catalog_path, log_path)
    extract_run = ""
    if changed and body.get("extract", True):
        extract_run = uuid.uuid4().hex
        queue.open_queue(config.queue_name("ingest_jobs")).send(
            queue.make("extract", run_id=extract_run, catalog="web", doc_ids=[catalog[u]["doc_id"] for u in changed],
                       requested_by=f"crawl:{run_id}"), message_id=extract_run)
    summary = {**totals, "catalog_docs": len(catalog), "blobs_mirrored": mirrored,
               "seconds": round(time.perf_counter() - t0, 1)}
    runs.upsert({**key, "status": status, "note": note, "totals": summary, "extract_run_id": extract_run,
                 "ended_at": tables.now_iso()})
    telemetry.event("crawl.run", run_id=run_id, status=status, **summary)
    for q in (jobs, results):
        q.close()
    return {"run_id": run_id, "status": status, **summary, "extract_run_id": extract_run}


def _mirror(rows: list[dict], catalog_path, log_path) -> int:
    """New blobs once (content-addressed), then the catalog and the log (replaced)."""
    n = 0
    for r in rows:
        for p in [r["path"], *[a["path"] for a in r.get("assets", [])]]:
            n += blobstore.upload(OUT / p, f"bronze/web/{p}")
    for p in (catalog_path, log_path):
        blobstore.upload(p, f"bronze/web/{p.name}", overwrite=True)
    return n


def main() -> None:
    ap = argparse.ArgumentParser(description="send a crawl request to the Crawling Orchestration")
    ap.add_argument("--request", action="store_true", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--no-extract", action="store_true")
    a = ap.parse_args()
    run_id = uuid.uuid4().hex
    queue.open_queue(config.queue_name("crawl_requests")).send(
        queue.make("crawl", run_id=run_id, only=a.only, refresh=a.refresh, max_pages=a.max_pages,
                   extract=not a.no_extract, requested_by="cli"), message_id=run_id)
    print(json.dumps({"run_id": run_id, "status": "requested"}))


if __name__ == "__main__":
    main()
