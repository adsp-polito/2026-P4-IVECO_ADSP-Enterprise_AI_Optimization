"""UI Backend Auth (IVECO Backend, Function App 'UI Backend Auth'): API of the web Front End.

Every route needs an Entra-style bearer token (src.platform.auth). The user's app roles decide which
knowledge bases they may use and whether they may upload (config/platform.yaml); users see only
their own conversations and uploads (UI Backend DB).
  GET  /api/me
  GET  /api/conversations                     POST /api/conversations
  GET  /api/conversations/{id}/messages       POST /api/conversations/{id}/messages  (-> Core API agent)
  GET  /api/documents                         POST /api/documents  (upload permission -> Indexing API)
  GET  /api/admin/workflows                   POST /api/admin/workflows/{name}/runs  (admin role)
"""
from __future__ import annotations

import re

from fastapi import Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from src.backend import db
from src.platform import auth, http
from src.platform.host import FunctionApp

app = FunctionApp("ui-backend-auth")
ME = "ui-backend-auth"
UUID_RE = re.compile(r"^[0-9a-f-]{36}$")
AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
HISTORY = 12                                   # previous messages sent to the agent


def _forward(r) -> dict:
    """Pass a downstream error on without leaking internals."""
    if r.status_code >= 500:
        raise HTTPException(502, "a platform service is not available, please retry")
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", "request rejected")
        except ValueError:
            detail = "request rejected"
        raise HTTPException(r.status_code, detail)
    return r.json()


@app.api.get("/api/me")
def me(p: auth.Principal = Depends(auth.require_user)) -> dict:
    return {"name": p.name, "username": p.username, "roles": p.roles, "kbs": p.kbs, "upload": p.upload, "admin": p.admin}


class NewConversation(BaseModel):
    title: str = Field(default="New conversation", max_length=120)
    agent: str = Field(default="tech-qa", max_length=64)


@app.api.get("/api/conversations")
def conversations(p: auth.Principal = Depends(auth.require_user)) -> dict:
    return {"conversations": db.store().list_conversations(p.sub)}


@app.api.post("/api/conversations", status_code=201)
def new_conversation(body: NewConversation, p: auth.Principal = Depends(auth.require_user)) -> dict:
    if not AGENT_RE.match(body.agent):
        raise HTTPException(422, "invalid agent")
    return db.store().create_conversation(p.sub, body.title.strip() or "New conversation", body.agent)


def _owned(p: auth.Principal, cid: str) -> dict:
    c = db.store().get_conversation(p.sub, cid) if UUID_RE.match(cid) else None
    if not c:
        raise HTTPException(404, "conversation not found")
    return c


@app.api.get("/api/conversations/{cid}/messages")
def messages(cid: str, p: auth.Principal = Depends(auth.require_user)) -> dict:
    _owned(p, cid)
    return {"messages": db.store().messages(cid)}


class Ask(BaseModel):
    content: str = Field(min_length=1, max_length=8000)


@app.api.post("/api/conversations/{cid}/messages")
def ask(cid: str, body: Ask, p: auth.Principal = Depends(auth.require_user)) -> dict:
    c = _owned(p, cid)
    history = [{"role": m["role"], "content": m["content"]} for m in db.store().messages(cid)[-HISTORY:]]
    db.store().add_message(cid, "user", body.content)
    r = http.call("core-api", "POST", f"/v1/agents/{c['agent']}/runs", caller=ME, timeout=45,
                  json={"input": body.content, "history": history, "user": p.sub, "session_id": cid, "kbs": p.kbs})
    out = _forward(r)
    db.store().add_message(cid, "assistant", out["answer"], out.get("model"), out.get("latency_ms"), out.get("cost_usd"))
    return {"role": "assistant", "content": out["answer"], "model": out.get("model"), "latency_ms": out.get("latency_ms"),
            "cost_usd": out.get("cost_usd"), "warnings": out.get("warnings", [])}


@app.api.post("/api/documents", status_code=202)
def upload(file: UploadFile = File(...), kb: str = Form(...), p: auth.Principal = Depends(auth.require_user)) -> dict:
    if not p.upload or kb not in p.kbs:
        raise HTTPException(403, "your role may not upload to this knowledge base")
    r = http.call("indexing-api", "POST", "/v1/documents", caller=ME, timeout=120,
                  files={"file": (file.filename or "upload", file.file, file.content_type or "application/octet-stream")},
                  data={"kb": kb, "uploaded_by": p.sub})
    out = _forward(r)
    db.store().add_upload(p.sub, out["doc_id"], (file.filename or "upload")[:200], kb, out["run_id"])
    return out


@app.api.get("/api/documents")
def documents(p: auth.Principal = Depends(auth.require_user)) -> dict:
    rows = db.store().list_uploads(p.sub)[:20]
    for row in rows:
        r = http.call("indexing-api", "GET", f"/v1/runs/{row['run_id']}", caller=ME, timeout=10)
        row["status"] = r.json().get("status", "?") if r.status_code == 200 else "unknown"
    return {"documents": rows}


def _admin(p: auth.Principal) -> None:
    if not p.admin:
        raise HTTPException(403, "admin role required")


@app.api.get("/api/admin/workflows")
def workflows(p: auth.Principal = Depends(auth.require_user)) -> dict:
    _admin(p)
    return _forward(http.call("process-orchestration", "GET", "/v1/workflows", caller=ME, timeout=15))


@app.api.post("/api/admin/workflows/{name}/runs", status_code=202)
def start_workflow(name: str, p: auth.Principal = Depends(auth.require_user)) -> dict:
    _admin(p)
    if not AGENT_RE.match(name):
        raise HTTPException(404, "unknown workflow")
    return _forward(http.call("process-orchestration", "POST", f"/v1/workflows/{name}/runs", caller=ME, timeout=15,
                              json={"trigger": {"user": p.username}}))
