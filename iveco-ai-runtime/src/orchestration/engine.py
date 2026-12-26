"""Process Orchestration (IVECO: Logic Apps 'Indexing' and 'Business Process').

Workflows are declarative files (config/workflows/<name>.yaml), like Logic Apps definitions: a
trigger (recurrence and/or manual start) and actions run in order. Action types:
  http        call a Function App with this app's function key (app, method, path, body)
  queue.send  send a message to a Service Bus queue
  table.get   read one Table Storage entity
  until       repeat an http / table.get action until a condition holds, or fail on a failure
              condition or a timeout
Values may reference the run and earlier outputs, e.g. "{{run.id}}", "{{trigger.kb}}",
"{{actions.extract.body.run_id}}": plain lookups, never code execution.
Run history (status, each action's status, duration and output) is kept in Table Storage
('workflowruns'), like the Logic Apps run history. Recurrence is checked every 10 minutes against
the last start stored in the same table, so the schedule survives restarts and stopped VMs; a new
workflow is first scheduled one interval after it is deployed.
  POST /v1/workflows/{name}/runs            manual start (function key; caller: UI Backend Auth)
  GET  /v1/workflows/{name}/runs/{run_id}   status and action results
  GET  /v1/workflows                        definitions and next scheduled start
"""
from __future__ import annotations

import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import yaml
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field

from src.platform import auth, config, http, queue, tables, telemetry
from src.platform.host import FunctionApp

app = FunctionApp("process-orchestration")
CALLER = Depends(auth.require_function_key("process-orchestration"))
WORKFLOWS = config.ROOT / "config" / "workflows"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
VAR_RE = re.compile(r"\{\{\s*([\w.\-]+)\s*\}\}")
_running: dict[str, str] = {}
_lock = threading.Lock()


class ActionFailed(Exception):
    pass


def _table():
    return tables.table(config.table_name("workflows"))


def definitions() -> dict[str, dict]:
    out = {}
    for p in sorted(WORKFLOWS.glob("*.yaml")):
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        out[d.get("name", p.stem)] = d
    return out


# ----------------------------------------------------------------------------- expressions
def lookup(obj, path: str):
    for part in path.split("."):
        if isinstance(obj, dict) and part in obj:
            obj = obj[part]
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            raise ActionFailed(f"unknown reference '{path}'")
    return obj


def render(value, ctx: dict):
    if isinstance(value, str):
        m = VAR_RE.fullmatch(value.strip())
        if m:
            return lookup(ctx, m.group(1))            # a lone reference keeps its type
        return VAR_RE.sub(lambda mm: str(lookup(ctx, mm.group(1))), value)
    if isinstance(value, dict):
        return {k: render(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [render(v, ctx) for v in value]
    return value


# ----------------------------------------------------------------------------- actions
def do(action: dict, ctx: dict) -> dict:
    t = action["type"]
    if t == "http":
        body = render(action["body"], ctx) if action.get("body") is not None else None
        r = http.call(action["app"], action.get("method", "GET"), render(action["path"], ctx),
                      caller="process-orchestration", json=body, timeout=float(action.get("timeout_s", 60)))
        try:
            out = r.json()
        except ValueError:
            out = {"text": r.text[:500]}
        if r.status_code >= 400:
            raise ActionFailed(f"HTTP {r.status_code}: {str(out)[:300]}")
        return {"status": r.status_code, "body": out}
    if t == "queue.send":
        body = render(action["body"], ctx)
        queue.open_queue(config.queue_name(action["queue"])).send(body)
        return {"body": body}
    if t == "table.get":
        e = tables.table(config.table_name(action["table"])).get(render(action["partition"], ctx),
                                                                 render(action["row"], ctx))
        return {"body": e or {}}
    if t == "until":
        deadline = time.monotonic() + float(action.get("timeout_s", 600))
        cond, fail = action["condition"], action.get("fail_if") or {}
        while True:
            out = do(action["get"], ctx)
            try:
                v = lookup(out["body"], cond["path"])
            except ActionFailed:
                v = None
            if v in cond["in"]:
                return out
            if fail and v in fail.get("in", []):
                raise ActionFailed(f"{cond['path']} = {v}")
            if time.monotonic() > deadline:
                raise ActionFailed(f"timeout: {cond['path']} = {v}")
            time.sleep(float(action.get("interval_s", 30)))
    raise ActionFailed(f"unknown action type '{t}'")


def execute(name: str, run_id: str, trigger: dict) -> dict:
    wf = definitions()[name]
    key = {"PartitionKey": name, "RowKey": run_id}
    ctx = {"run": {"id": run_id, "workflow": name}, "trigger": trigger, "actions": {}}
    steps, status, t0 = [], "Succeeded", time.perf_counter()
    _table().upsert({**key, "status": "Running", "started_at": tables.now_iso(), "trigger": trigger})
    for a in wf.get("actions", []):
        s0 = time.perf_counter()
        try:
            ctx["actions"][a["id"]] = do(a, ctx)
            steps.append({"id": a["id"], "status": "Succeeded", "seconds": round(time.perf_counter() - s0, 1)})
        except Exception as e:
            steps.append({"id": a["id"], "status": "Failed", "seconds": round(time.perf_counter() - s0, 1),
                          "error": f"{type(e).__name__}: {e}"[:500]})
            status = "Failed"
            break
        _table().upsert({**key, "actions": steps})
    outputs = {k: v.get("body") for k, v in ctx["actions"].items()}
    _table().upsert({**key, "status": status, "actions": steps, "outputs": outputs,
                     "seconds": round(time.perf_counter() - t0, 1), "ended_at": tables.now_iso()})
    telemetry.event("workflow.run", workflow=name, run_id=run_id, status=status, actions=len(steps))
    return {"status": status, "actions": steps}


def start(name: str, trigger: dict) -> str:
    with _lock:
        if name in _running:
            raise HTTPException(409, f"workflow '{name}' is already running (run {_running[name]})")
        run_id = uuid.uuid4().hex
        _running[name] = run_id
    _table().upsert({"PartitionKey": "schedule", "RowKey": name, "last_started_at": tables.now_iso()})

    def target():
        try:
            execute(name, run_id, trigger)
        finally:
            with _lock:
                _running.pop(name, None)
    threading.Thread(target=target, daemon=True, name=f"workflow:{name}").start()
    return run_id


# ----------------------------------------------------------------------------- triggers
class StartRequest(BaseModel):
    trigger: dict = Field(default_factory=dict)


@app.api.post("/v1/workflows/{name}/runs", status_code=202)
def manual_start(name: str, req: StartRequest, caller: str = CALLER) -> dict:
    if not NAME_RE.match(name) or name not in definitions():
        raise HTTPException(404, "unknown workflow")
    run_id = start(name, {**req.trigger, "source": "manual", "caller": caller})
    return {"workflow": name, "run_id": run_id, "status_url": f"/v1/workflows/{name}/runs/{run_id}"}


@app.api.get("/v1/workflows/{name}/runs/{run_id}")
def get_run(name: str, run_id: str, caller: str = CALLER) -> dict:
    e = _table().get(name, run_id) if NAME_RE.match(name) and re.match(r"^[0-9a-f]{32}$", run_id) else None
    if not e:
        raise HTTPException(404, "unknown run")
    return {k: v for k, v in e.items() if k not in ("PartitionKey", "RowKey")} | {"workflow": name, "run_id": run_id}


def _next_due(name: str, wf: dict) -> datetime | None:
    hours = ((wf.get("trigger") or {}).get("recurrence") or {}).get("every_hours")
    if not hours:
        return None
    st = _table().get("schedule", name)
    if not st:                                    # first deployment: schedule one interval later
        _table().upsert({"PartitionKey": "schedule", "RowKey": name, "last_started_at": tables.now_iso()})
        return datetime.now(timezone.utc) + timedelta(hours=hours)
    return datetime.fromisoformat(st["last_started_at"]) + timedelta(hours=hours)


@app.api.get("/v1/workflows")
def list_workflows(caller: str = CALLER) -> dict:
    out = []
    for name, wf in definitions().items():
        due = _next_due(name, wf)
        out.append({"name": name, "description": wf.get("description", ""), "actions": [a["id"] for a in wf.get("actions", [])],
                    "next_run": due.isoformat(timespec="seconds") if due else None, "running": name in _running})
    return {"workflows": out}


@app.timer_trigger(every_s=600)
def recurrence() -> None:
    now = datetime.now(timezone.utc)
    for name, wf in definitions().items():
        due = _next_due(name, wf)
        if due and due <= now and name not in _running:
            start(name, {"source": "recurrence"})
