"""Crawler Worker (IVECO: Container App Crawler Worker): the only component that talks to websites.

Takes jobs from 'crawl-jobs' and answers on 'crawl-results':
  discover {run_id, source_id, step}       -> discovered {urls}
  fetch    {run_id, source_id, url, prev}  -> fetched {status: new | unchanged | failed, row, log}
Isolation (docker-compose.yml, scripts/vm/harden_network.sh): its own network with internet access
only (no route to the platform services, the VM's private network or the instance metadata
endpoint, so no managed identity and no Key Vault); read-only filesystem except the Bronze blob
folder; only two queue-scoped Service Bus keys (Listen on crawl-jobs, Send on crawl-results).
The fetcher keeps its guards (https, host allowlist, public IPs only, robots.txt, type and size
limits). Politeness across replicas: each replica waits min_interval_s x CRAWL_WORKER_REPLICAS
between two requests to the same host, so all replicas together keep the configured rate.
"""
from __future__ import annotations

import os

from src.crawl import run_crawl as rc
from src.crawl.fetcher import Fetched
from src.platform import config, queue
from src.platform.host import FunctionApp, Permanent

app = FunctionApp("crawler-worker")
SOURCES = os.getenv("CRAWL_SOURCES", str(config.ROOT / "config" / "sources.yaml"))
OUT = config.DATA / "bronze" / "web"
REPLICAS = max(1, int(os.getenv("CRAWL_WORKER_REPLICAS", "1")))
MAX_URLS = 2000                                   # keeps a result message far below 256 KB
_fetchers: dict[str, object] = {}
_assets: dict[tuple[str, str], dict[str, Fetched]] = {}
_results = None


def _reply(body: dict) -> None:
    global _results
    if _results is None:
        _results = queue.open_queue(config.queue_name("crawl_results"))
    _results.send(body)


@app.queue_trigger("crawl_jobs")
def handle(body: dict) -> None:
    cfg = rc.load_config(SOURCES)
    src = next((s for s in cfg["sources"] if s["id"] == body.get("source_id")), None)
    if src is None or body.get("kind") not in ("discover", "fetch"):
        raise Permanent("unknown source or job kind")
    f = _fetchers.get(src["id"])
    if f is None:                                 # one fetcher per source: robots.txt and host timing kept
        f = _fetchers[src["id"]] = rc.make_fetcher(cfg.get("defaults", {}), src, OUT, REPLICAS)
    run_id = body.get("run_id")
    if body["kind"] == "discover":
        try:
            urls, err = rc.discover_step(src, int(body["step"]), f), ""
        except Exception as e:
            urls, err = [], f"{type(e).__name__}: {e}"[:300]
        if len(urls) > MAX_URLS:
            urls, err = urls[:MAX_URLS], f"truncated to {MAX_URLS} URLs"
        _reply(queue.make("discovered", run_id=run_id, source_id=src["id"], step=body["step"], urls=urls, error=err))
        return
    log: list[dict] = []

    def logged(res: Fetched) -> Fetched:
        log.append({**res.to_dict(), "path": rc.rel(res.path, OUT) if res.path else "", "source": src["id"]})
        return res

    if len(_assets) > 20:                         # asset cache per run and source, bounded
        _assets.clear()
    cache = _assets.setdefault((str(run_id), src["id"]), {})
    try:
        status, row = rc.fetch_document(f, src, body["url"], body.get("prev"), cache, logged, OUT)
        err = ""
    except Exception as e:                        # always answer, so the orchestration never waits in vain
        status, row, err = "failed", None, f"{type(e).__name__}: {e}"[:300]
    _reply(queue.make("fetched", run_id=run_id, source_id=src["id"], url=body["url"], status=status, row=row,
                      log=log, error=err))
