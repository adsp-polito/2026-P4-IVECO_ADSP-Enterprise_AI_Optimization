"""Crawl the configured public sources into the Bronze layer.

The same steps run in two layouts:
  platform (IVECO)  Crawling Orchestration + Crawler Worker containers with Service Bus between
                    them (src/crawl/orchestration.py, src/crawl/worker.py; `make crawl`)
  single process    this module, for a laptop run or an offline test:
    python -m src.crawl.run_crawl                       # all sources, incremental
    python -m src.crawl.run_crawl --only fpt_onroad_engines --max-pages 5
    python -m src.crawl.run_crawl --refresh             # conditional re-fetch (ETag / Last-Modified)

Output (data/bronze/web/):
  blobs/<sha[:2]>/<sha>.<ext>   raw bytes, content-addressed
  catalog.jsonl                 one row per document (page or PDF) with its assets
  crawl_log.jsonl               every request (append-only audit trail)
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import re
import time
from pathlib import Path
from typing import Callable

import yaml

from src.crawl.discover import DISCOVERY, content_assets, doc_id_for
from src.crawl.fetcher import Fetched, Fetcher

TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)


def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_config(path: str | Path) -> dict:
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def rel(path: str, base: Path) -> str:
    """Blob path relative to the catalog folder, POSIX style (portable VM <-> laptop <-> Blob)."""
    try:
        return Path(path).resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path


def make_fetcher(d: dict, src: dict, out: Path, interval_scale: float = 1.0) -> Fetcher:
    """interval_scale = number of worker replicas: together they keep the configured rate per host."""
    return Fetcher(out / "blobs", d["user_agent"], src["allow_hosts"], d.get("min_interval_s", 2.0) * interval_scale,
                   d.get("timeout_s", 40), d.get("max_bytes", 25 << 20), d.get("allowed_types"),
                   d.get("respect_robots", True))


def discover_step(src: dict, index: int, f: Fetcher) -> list[str]:
    step = src["discover"][index]
    return DISCOVERY[step["plugin"]](step, f)


def plan(urls: list[str], max_pages: int = 0) -> list[str]:
    urls = list(dict.fromkeys(urls))
    return urls[:max_pages] if max_pages else urls


def fetch_document(f: Fetcher, src: dict, url: str, prev: dict | None, assets_seen: dict[str, Fetched],
                   logged: Callable[[Fetched], Fetched], out: Path) -> tuple[str, dict | None]:
    """One document: conditional GET, then its catalog row with its assets.
    Returns (status, row) with status 'unchanged', 'new' (new or changed) or 'failed'."""
    etag, modified = (prev.get("etag", ""), prev.get("last_modified", "")) if prev else ("", "")
    res = logged(f.fetch(url, etag, modified))
    if res.status == 304 and prev:
        return "unchanged", None
    if not res.ok:
        return "failed", None
    row = {
        "doc_id": doc_id_for(res.final_url or url, src["doc_prefix"]), "url": url,
        "final_url": res.final_url, "source": src["id"], "kb": src["kb"],
        "language": src.get("language", ""), "content_type": res.content_type,
        "sha256": res.sha256, "path": rel(res.path, out), "size": res.size, "fetched_at": res.fetched_at,
        "etag": res.etag, "last_modified": res.last_modified, "title": "", "assets": [],
    }
    if res.content_type == "text/html":
        html = Path(res.path).read_text(encoding="utf-8", errors="replace")
        m = TITLE_RE.search(html)
        row["title"] = re.sub(r"\s+", " ", htmllib.unescape(m.group(1))).strip() if m else ""
        for a in content_assets(html, res.final_url or url, src.get("assets", {})):
            ar = assets_seen.get(a["url"])
            if ar is None:              # one request per asset URL and source per run
                ar = assets_seen[a["url"]] = logged(f.fetch(a["url"]))
            if ar.ok and ar.path:
                row["assets"].append({**a, "sha256": ar.sha256, "path": rel(ar.path, out),
                                      "content_type": ar.content_type, "size": ar.size})
    row["title"] = (src.get("titles") or {}).get(url) or row["title"]
    return "new", row


def write_catalog(catalog: dict[str, dict], path: Path) -> None:
    """Unique doc_ids (two URLs could map to the same readable id), then an atomic rewrite."""
    seen: dict[str, int] = {}
    for r in catalog.values():
        n = seen.get(r["doc_id"], 0)
        seen[r["doc_id"]] = n + 1
        if n:
            r["doc_id"] = f"{r['doc_id']}-{n + 1}"
    tmp = path.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        for r in catalog.values():
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    tmp.replace(path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config/sources.yaml")
    ap.add_argument("--out", default="data/bronze/web")
    ap.add_argument("--only", nargs="*", help="source ids")
    ap.add_argument("--max-pages", type=int, default=0)
    ap.add_argument("--refresh", action="store_true", help="re-check already crawled URLs")
    args = ap.parse_args()

    cfg = load_config(args.config)
    d = cfg.get("defaults", {})
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    catalog_path, log_path = out / "catalog.jsonl", out / "crawl_log.jsonl"
    catalog = {r["url"]: r for r in load_jsonl(catalog_path)}
    t_start = time.perf_counter()
    totals = {"docs": 0, "new_or_changed": 0, "unchanged": 0, "assets": 0, "errors": 0, "bytes": 0}

    with open(log_path, "a", encoding="utf-8") as log:
        for src in cfg["sources"]:
            if args.only and src["id"] not in args.only:
                continue

            def logged(res: Fetched, source_id: str = src["id"]) -> Fetched:
                entry = {**res.to_dict(), "path": rel(res.path, out) if res.path else "", "source": source_id}
                log.write(json.dumps(entry) + "\n")
                if res.error:
                    totals["errors"] += 1
                    print(f"  ! {res.url}: {res.error}")
                totals["bytes"] += res.size
                return res

            f = make_fetcher(d, src, out)
            urls: list[str] = []
            for i in range(len(src["discover"])):
                urls += discover_step(src, i, f)
            urls = plan(urls, args.max_pages)
            print(f"== {src['id']} ({src['kb']}): {len(urls)} documents")
            assets_seen: dict[str, Fetched] = {}
            for url in urls:
                prev = catalog.get(url)
                if prev and not args.refresh:
                    totals["unchanged"] += 1
                    continue
                status, row = fetch_document(f, src, url, prev, assets_seen, logged, out)
                if status == "unchanged":
                    totals["unchanged"] += 1
                elif status == "new":
                    catalog[url] = row
                    totals["docs"] += 1
                    totals["new_or_changed"] += 1
                    totals["assets"] += len(row["assets"])
                    print(f"  + {row['doc_id']}  {row['content_type']}  {row['size'] // 1024} KB  assets={len(row['assets'])}")
            f.close()

    write_catalog(catalog, catalog_path)
    totals["seconds"] = round(time.perf_counter() - t_start, 1)
    totals["catalog_docs"] = len(catalog)
    print("crawl summary:", json.dumps(totals))


if __name__ == "__main__":
    main()
