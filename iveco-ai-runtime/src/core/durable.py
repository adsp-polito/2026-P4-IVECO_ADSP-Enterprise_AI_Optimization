"""Core Durable (IVECO Core API layer, Durable Functions): long-running orchestrations.

  POST /v1/orchestrations/{name}                   start: 202 + instance id
  GET  /v1/orchestrations/{instance_id}            status, progress, output summary
  POST /v1/orchestrations/{instance_id}/terminate
The start goes through Service Bus ('durable-jobs'); the queue trigger runs the orchestration.
State lives in Table Storage ('durableinstances'), the input and the item results in
data/durable/<id>.* . Items already in the results file are skipped, so a redelivered message
(container restart) resumes the run instead of repeating paid model calls.

Orchestrations (@orchestration):
  batch-chat    the same prompts on one or more approved models through Core API: per-model
                latency (p50/p95), cost and errors (Model lab, migration checks)
  model-health  one tiny uncached call per approved model of a project -> table 'modelhealth'
                (a retired or failing model shows up here; used by the Business Process workflow)
"""
from __future__ import annotations

import json
import re
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from src.platform import auth, config, http, queue, tables
from src.platform.host import FunctionApp, Permanent

app = FunctionApp("core-durable")
CALLER = Depends(auth.require_function_key("core-durable"))
OUT = config.DATA / "durable"
ID_RE = re.compile(r"^[0-9a-f]{32}$")
FINAL = ("Completed", "Failed", "Terminated")
ORCHESTRATIONS: dict[str, Callable[["Context", dict], dict]] = {}
_sender = None


def orchestration(name: str):
    def deco(fn):
        ORCHESTRATIONS[name] = fn
        return fn
    return deco


def _table():
    return tables.table(config.table_name("durable"))


class Start(BaseModel):
    input: dict = Field(default_factory=dict)


@app.api.post("/v1/orchestrations/{name}", status_code=202)
def start(name: str, body: Start, caller: str = CALLER) -> dict:
    global _sender
    if name not in ORCHESTRATIONS:
        raise HTTPException(404, "unknown orchestration")
    raw = json.dumps(body.input, ensure_ascii=False)
    if len(raw) > 5_000_000:
        raise HTTPException(413, "input too large")
    iid = uuid.uuid4().hex
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{iid}.input.json").write_text(raw, encoding="utf-8")
    _table().upsert({"PartitionKey": "instance", "RowKey": iid, "name": name, "status": "Pending",
                     "caller": caller, "created_at": tables.now_iso()})
    if _sender is None:
        _sender = queue.open_queue(config.queue_name("durable_jobs"))
    _sender.send(queue.make("orchestration", instance_id=iid, name=name), message_id=iid)
    return {"instance_id": iid, "status_url": f"/v1/orchestrations/{iid}"}


def _instance(iid: str) -> dict:
    e = _table().get("instance", iid) if ID_RE.match(iid) else None
    if not e:
        raise HTTPException(404, "unknown instance")
    return e


@app.api.get("/v1/orchestrations/{instance_id}")
def status(instance_id: str, caller: str = CALLER) -> dict:
    e = _instance(instance_id)
    return {k: v for k, v in e.items() if k not in ("PartitionKey", "RowKey")} | {"instance_id": instance_id}


@app.api.post("/v1/orchestrations/{instance_id}/terminate")
def terminate(instance_id: str, caller: str = CALLER) -> dict:
    e = _instance(instance_id)
    if e["status"] not in FINAL:
        _table().upsert({"PartitionKey": "instance", "RowKey": instance_id, "terminate": True})
    return {"instance_id": instance_id, "status": e["status"], "terminate_requested": e["status"] not in FINAL}


class Context:
    def __init__(self, iid: str):
        self.iid = iid
        self.results = OUT / f"{iid}.results.jsonl"
        self._lock = threading.Lock()
        self._last_check = 0.0
        self._terminated = False
        self.done: dict[str, dict] = {}
        if self.results.exists():
            for line in self.results.read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                self.done[r["key"]] = r

    def save(self, item: dict) -> None:
        with self._lock:
            with open(self.results, "a", encoding="utf-8") as f:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
            self.done[item["key"]] = item

    def progress(self, done: int, total: int) -> None:
        _table().upsert({"PartitionKey": "instance", "RowKey": self.iid, "done": done, "total": total})

    def terminated(self) -> bool:
        if not self._terminated and time.monotonic() - self._last_check > 5:
            self._last_check = time.monotonic()
            self._terminated = bool((_table().get("instance", self.iid) or {}).get("terminate"))
        return self._terminated


@app.queue_trigger("durable_jobs")
def run(body: dict) -> None:
    iid, name = str(body.get("instance_id", "")), body.get("name")
    e = _table().get("instance", iid) if ID_RE.match(iid) else None
    if not e or name not in ORCHESTRATIONS:
        raise Permanent("unknown instance or orchestration")
    if e["status"] in FINAL:
        return
    _table().upsert({"PartitionKey": "instance", "RowKey": iid, "status": "Running", "started_at": tables.now_iso()})
    ctx = Context(iid)
    try:
        inp = json.loads((OUT / f"{iid}.input.json").read_text(encoding="utf-8"))
        out = ORCHESTRATIONS[name](ctx, inp)
        st = "Terminated" if ctx.terminated() else "Completed"
        _table().upsert({"PartitionKey": "instance", "RowKey": iid, "status": st, "output": out,
                         "ended_at": tables.now_iso()})
    except Exception as ex:             # a failed orchestration is a result, not a delivery failure
        _table().upsert({"PartitionKey": "instance", "RowKey": iid, "status": "Failed",
                         "error": f"{type(ex).__name__}: {ex}"[:1000], "ended_at": tables.now_iso()})


# ------------------------------------------------------------------------- orchestrations
def _core_chat(project: str, model: str, messages: list, user: str, max_tokens=None, no_cache=False, timeout=60):
    body = {"project": project, "model": model, "messages": messages, "user": user}
    if max_tokens:
        body["max_tokens"] = int(max_tokens)
    if no_cache:
        body["cache"] = {"no-cache": True}
    t0 = time.perf_counter()
    r = http.call("core-api", "POST", "/v1/chat/completions", caller="core-durable", json=body, timeout=timeout)
    return r, int((time.perf_counter() - t0) * 1000)


@orchestration("batch-chat")
def batch_chat(ctx: Context, inp: dict) -> dict:
    project = inp["project"]
    p = config.project(project)
    models = inp.get("models") or [p["default_model"]]
    items = inp["items"]                               # [{"id": ..., "messages": [...]}]
    if len(items) * len(models) > 2000:
        raise ValueError("at most 2,000 calls per instance")
    conc = max(1, min(int(inp.get("concurrency", 2)), 8))
    todo = [(m, it) for m in models for it in items if f"{m}|{it['id']}" not in ctx.done]
    total = len(models) * len(items)

    def one(pair):
        if ctx.terminated():
            return
        m, it = pair
        try:
            r, ms = _core_chat(project, m, it["messages"], f"durable:{ctx.iid}", inp.get("max_tokens"),
                               bool(inp.get("no_cache")))
            ok = r.status_code == 200
            answer = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content", "") if ok else ""
            rec = {"key": f"{m}|{it['id']}", "model": m, "item": it["id"], "status": r.status_code, "ms": ms,
                   "served_model": r.headers.get("x-iveco-model", ""),
                   "cost_usd": float(r.headers.get("x-iveco-cost-usd") or 0), "answer": answer,
                   "error": "" if ok else r.text[:300]}
        except Exception as e:
            rec = {"key": f"{m}|{it['id']}", "model": m, "item": it["id"], "status": 0, "ms": 0,
                   "cost_usd": 0.0, "answer": "", "error": f"{type(e).__name__}: {e}"[:300]}
        ctx.save(rec)
        ctx.progress(len(ctx.done), total)

    with ThreadPoolExecutor(max_workers=conc) as ex:
        list(ex.map(one, todo))
    summary = {}
    for m in models:
        rows = [r for r in ctx.done.values() if r["model"] == m]
        ms = sorted(r["ms"] for r in rows if r["status"] == 200)
        summary[m] = {"calls": len(rows), "ok": len(ms), "errors": len(rows) - len(ms),
                      "p50_ms": int(statistics.median(ms)) if ms else None,
                      "p95_ms": ms[min(len(ms) - 1, int(0.95 * len(ms)))] if ms else None,
                      "cost_usd": round(sum(r["cost_usd"] for r in rows), 6)}
    return {"project": project, "models": summary, "results": str(ctx.results.relative_to(config.DATA))}


@orchestration("model-health")
def model_health(ctx: Context, inp: dict) -> dict:
    project = inp.get("project", "tech-qa")
    t = tables.table(config.table_name("modelhealth"))
    rows = []
    for m in config.project(project)["models"]:
        try:
            r, ms = _core_chat(project, m, [{"role": "user", "content": "Reply with: OK"}], "model-health",
                               max_tokens=5, no_cache=True, timeout=40)
            ok, st, err, served = r.status_code == 200, r.status_code, "" if r.status_code == 200 else r.text[:300], \
                r.headers.get("x-iveco-model", "")
        except Exception as e:
            ok, st, err, served, ms = False, 0, f"{type(e).__name__}: {e}"[:300], "", 0
        row = {"PartitionKey": project, "RowKey": m, "ok": ok, "status": st, "latency_ms": ms,
               "served_model": served, "error": err, "checked_at": tables.now_iso()}
        t.upsert(row)
        rows.append(row)
        ctx.save({"key": m, **row})
    return {"project": project, "models": len(rows), "ok": sum(r["ok"] for r in rows),
            "failing": [r["RowKey"] for r in rows if not r["ok"]]}
