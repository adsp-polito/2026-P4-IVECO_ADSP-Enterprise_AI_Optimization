"""Indexing API (IVECO Core API layer, Function App 'Indexing API'): documents into the platform.

Callers (function keys): UI Backend Auth (user uploads), Process Orchestration (Indexing workflow).
  POST /v1/documents          multipart upload (file, kb, uploaded_by): security gate (type from
                              magic bytes, size, zip bomb, pages) -> Bronze (content-addressed) ->
                              Blob Storage -> extraction job. 202 + doc_id + run_id
  GET  /v1/documents/{doc_id} catalog row of an uploaded document
  POST /v1/runs               extraction run over a catalog ('web' crawl or 'uploads') -> run_id
  GET  /v1/runs/{run_id}      status and per-approach summary (Table Storage 'pipelineruns')
  POST /v1/translate          Azure Translator (e.g. Italian pages -> English), max 50,000 chars
Queue trigger 'ingest-jobs' (from here and from the Crawling Orchestration): runs the extraction
approaches of the ingestion lab, incremental (unchanged documents are skipped), every file parsed
in a sandboxed worker process with a time limit. Chunking, embedding and the index are added by
the indexing step (Roadmap) on the same trigger.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path

from fastapi import Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from src.crawl.bronze import load_catalog
from src.ingest.approaches import APPROACHES
from src.ingest.run_approaches import default_approaches, run_approach
from src.ingest.sandbox import PARSE_TIMEOUT_S, Sandbox
from src.ingest.security import RejectedFile, check_file
from src.platform import auth, blobstore, config, queue, tables, translator
from src.platform.host import FunctionApp, Permanent

app = FunctionApp("indexing-api")
CALLER = Depends(auth.require_function_key("indexing-api"))
BRONZE = config.DATA / "bronze"
CATALOGS = {"web": (BRONZE / "web" / "catalog.jsonl", config.DATA / "silver", False),
            "uploads": (BRONZE / "uploads" / "catalog.jsonl", config.DATA / "silver-uploads", True)}
MAX_UPLOAD = int(float(os.getenv("INGEST_MAX_FILE_MB", "200")) * 1e6)
EXT_RE = re.compile(r"^\.[a-z0-9]{1,5}$")
_catalog_lock = threading.Lock()
_sender = None


def _runs():
    return tables.table(config.table_name("runs"))


def _enqueue(body: dict) -> None:
    global _sender
    if _sender is None:
        _sender = queue.open_queue(config.queue_name("ingest_jobs"))
    _sender.send(body, message_id=body["run_id"])


def new_run(catalog: str, requested_by: str, **params) -> str:
    run_id = uuid.uuid4().hex
    _runs().upsert({"PartitionKey": "extract", "RowKey": run_id, "status": "Queued", "catalog": catalog,
                    "requested_by": requested_by, "params": params, "created_at": tables.now_iso()})
    _enqueue(queue.make("extract", run_id=run_id, catalog=catalog, **params))
    return run_id


# ----------------------------------------------------------------------------- uploads
@app.api.post("/v1/documents", status_code=202)
def upload(file: UploadFile = File(...), kb: str = Form(...), uploaded_by: str = Form("unknown"),
           caller: str = CALLER) -> dict:
    kbs = {k for p in config.load()["projects"].values() for k in p.get("kbs", [])}
    if kb not in kbs:
        raise HTTPException(422, "unknown knowledge base")
    ext = Path(file.filename or "").suffix.lower()
    if not EXT_RE.match(ext):
        raise HTTPException(415, "file needs a known extension")
    tmp = Path(os.getenv("UPLOAD_TMP", "/tmp")) / f"up-{uuid.uuid4().hex}{ext}"
    h, size = hashlib.sha256(), 0
    try:
        with open(tmp, "wb") as f:                  # streamed, never fully in memory
            while chunk := file.file.read(1 << 20):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise HTTPException(413, "file too large")
                h.update(chunk)
                f.write(chunk)
        try:
            verdict = check_file(tmp)               # same gate as the crawler's documents
        except RejectedFile as e:
            raise HTTPException(415, f"rejected: {e}") from None
        sha = h.hexdigest()
        rel = f"blobs/{sha[:2]}/{sha}{ext}"
        dest = BRONZE / "uploads" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            shutil.move(str(tmp), dest)          # /tmp is a tmpfs: no atomic rename across filesystems
    finally:
        tmp.unlink(missing_ok=True)
    doc_id = f"UP_{sha[:12]}"
    row = {"doc_id": doc_id, "url": "", "source": "upload", "kb": kb, "language": "",
           "content_type": verdict.mime, "sha256": sha, "path": rel, "size": size, "title": _safe_title(file.filename),
           "uploaded_by": uploaded_by[:200], "uploaded_at": tables.now_iso(), "assets": []}
    _append_catalog(row)
    blobstore.upload(dest, f"bronze/uploads/{rel}")
    run_id = new_run("uploads", f"{caller}:{uploaded_by[:100]}", doc_ids=[doc_id])
    return {"doc_id": doc_id, "run_id": run_id, "content_type": verdict.mime, "size": size}


def _safe_title(name: str | None) -> str:
    return re.sub(r"[^\w .\-()]+", "_", Path(name or "upload").name)[:120]


def _append_catalog(row: dict) -> None:
    path = CATALOGS["uploads"][0]
    path.parent.mkdir(parents=True, exist_ok=True)
    with _catalog_lock:
        rows = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    rows[r["doc_id"]] = r
        rows[row["doc_id"]] = {**rows.get(row["doc_id"], {}), **row}
        tmp = path.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows.values()), encoding="utf-8")
        tmp.replace(path)


@app.api.get("/v1/documents/{doc_id}")
def get_document(doc_id: str, caller: str = CALLER) -> dict:
    path = CATALOGS["uploads"][0]
    if re.match(r"^UP_[0-9a-f]{12}$", doc_id) and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["doc_id"] == doc_id:
                return {k: r[k] for k in ("doc_id", "kb", "title", "content_type", "size", "uploaded_at")}
    raise HTTPException(404, "unknown document")


# ----------------------------------------------------------------------------- runs
class RunRequest(BaseModel):
    catalog: str = Field(default="web", pattern="^(web|uploads)$")
    approaches: list[str] | None = None
    kb: list[str] | None = None
    force: bool = False


@app.api.post("/v1/runs", status_code=202)
def start_run(req: RunRequest, caller: str = CALLER) -> dict:
    unknown = [a for a in req.approaches or [] if a not in APPROACHES]
    if unknown:
        raise HTTPException(422, f"unknown approaches: {unknown}")
    run_id = new_run(req.catalog, caller, approaches=req.approaches, kb=req.kb, force=req.force)
    return {"run_id": run_id, "status_url": f"/v1/runs/{run_id}"}


@app.api.get("/v1/runs/{run_id}")
def get_run(run_id: str, caller: str = CALLER) -> dict:
    e = _runs().get("extract", run_id) if re.match(r"^[0-9a-f]{32}$", run_id) else None
    if not e:
        raise HTTPException(404, "unknown run")
    return {k: v for k, v in e.items() if k not in ("PartitionKey", "RowKey")} | {"run_id": run_id}


class TranslateRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=1000)
    to: str = Field(default="en", pattern="^[a-z]{2}(-[A-Za-z]{2,4})?$")
    source: str | None = Field(default=None, pattern="^[a-z]{2}(-[A-Za-z]{2,4})?$")


@app.api.post("/v1/translate")
def translate(req: TranslateRequest, caller: str = CALLER) -> dict:
    try:
        return {"translations": translator.translate(req.texts, req.to, req.source)}
    except ValueError as e:
        raise HTTPException(413, str(e)) from None


# ----------------------------------------------------------------------------- queue trigger
@app.queue_trigger("ingest_jobs")
def extract(body: dict) -> None:
    run_id, name = str(body.get("run_id", "")), body.get("catalog", "web")
    if not re.match(r"^[0-9a-f]{32}$", run_id) or name not in CATALOGS:
        raise Permanent("bad extract job")
    catalog, out, upload_family = CATALOGS[name]
    key = {"PartitionKey": "extract", "RowKey": run_id}
    if not _runs().get("extract", run_id):          # job sent by another component (crawl)
        _runs().upsert({**key, "catalog": name, "requested_by": body.get("requested_by", "queue"),
                        "created_at": tables.now_iso()})
    _runs().upsert({**key, "status": "Running", "started_at": tables.now_iso()})
    docs = load_catalog(catalog) if catalog.exists() else []
    if body.get("kb"):
        docs = [d for d in docs if d["kb"] in body["kb"]]
    if body.get("doc_ids"):
        docs = [d for d in docs if d["doc_id"] in set(body["doc_ids"])]
    profiles = _kb_profiles()
    for d in docs:
        d["symbols"] = (profiles.get(d["kb"]) or {}).get("symbols") or {}
    names = body.get("approaches") or default_approaches(family_upload=upload_family)
    summaries = []
    try:
        with Sandbox(PARSE_TIMEOUT_S) as sb:
            for n in names:
                summaries.append(run_approach(APPROACHES[n], docs, out, bool(body.get("force")), sb))
    except Exception as e:
        _runs().upsert({**key, "status": "Failed", "error": f"{type(e).__name__}: {e}"[:1000], "ended_at": tables.now_iso()})
        raise
    _runs().upsert({**key, "status": "Completed", "documents": len(docs), "approaches": summaries,
                    "errors": sum(s["errors"] for s in summaries), "ended_at": tables.now_iso()})


def _kb_profiles() -> dict:
    import yaml
    path = config.ROOT / "config" / "kb_profiles.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
