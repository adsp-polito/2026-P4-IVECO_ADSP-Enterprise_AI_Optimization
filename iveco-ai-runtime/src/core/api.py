"""Core API (IVECO Core API layer, Function App 'Core API'): LLM Gateway endpoint + Agentic Harness.

Callers (function keys): Core API Integration, UI Backend Auth, Core Durable, Process Orchestration.
  POST /v1/chat/completions        OpenAI-compatible, plus 'project' and 'user'. The model must be
                                   approved for the project; max_tokens, input size and timeout are
                                   capped per project (config/platform.yaml). Forwarded to the LLM
                                   Engine Adapter with the Core API's own virtual key.
  POST /v1/agents/{agent_id}/runs  run an agent profile (config/agents/<id>.yaml) in the harness
  GET  /v1/projects/{project}      approved models and knowledge bases
  GET  /v1/agents                  agent profiles
Every model call is audited (src.platform.audit). Responses carry x-iveco-model,
x-iveco-latency-ms and x-iveco-cost-usd, so callers can compare models without parsing bodies.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from src.core import harness
from src.platform import audit, auth, config, llm
from src.platform.host import FunctionApp

app = FunctionApp("core-api")
CALLER = Depends(auth.require_function_key("core-api"))
LLM_KEY = "llm-key-core-api"
ROLES = {"system", "user", "assistant", "tool", "developer"}
PASS_THROUGH = ("temperature", "top_p", "response_format", "tools", "tool_choice", "reasoning_effort", "cache")


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    project: str
    messages: list[dict[str, Any]] = Field(min_length=1, max_length=200)
    model: str | None = None
    user: str = Field(default="anonymous", max_length=200)
    session_id: str | None = Field(default=None, max_length=200)
    max_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    top_p: float | None = Field(default=None, gt=0, le=1)
    response_format: dict | None = None
    tools: list[dict] | None = None
    tool_choice: Any = None
    reasoning_effort: str | None = None
    cache: dict | None = None               # e.g. {"no-cache": true} for measurements


class AgentRun(BaseModel):
    input: str = Field(min_length=1, max_length=20000)
    history: list[dict] = Field(default_factory=list, max_length=50)
    user: str = Field(default="anonymous", max_length=200)
    session_id: str | None = Field(default=None, max_length=200)
    kbs: list[str] | None = None            # caller's allowed KBs (RBAC); retrieval is limited to them


def _project(name: str) -> dict:
    try:
        return config.project(name)
    except KeyError:
        raise HTTPException(404, f"unknown project '{name}'") from None


def gateway_call(req: ChatRequest, caller: str) -> tuple[dict, dict]:
    """Governance checks, model call, audit. Returns (OpenAI response body, audit record)."""
    p = _project(req.project)
    model = req.model or p["default_model"]
    if model not in p["models"]:
        raise HTTPException(403, f"model '{model}' is not approved for project '{req.project}'")
    chars = 0
    for m in req.messages:
        if m.get("role") not in ROLES:
            raise HTTPException(422, "invalid message role")
        c = m.get("content")
        chars += len(c) if isinstance(c, str) else len(json.dumps(c)) if c is not None else 0
    if chars > int(p.get("max_input_chars", 200000)):
        raise HTTPException(413, "input too large for this project")
    payload = {"model": model, "messages": req.messages,
               "max_tokens": min(req.max_tokens or p["max_tokens"], p["max_tokens"])}
    for k in PASS_THROUGH:
        v = getattr(req, k)
        if v is not None:
            payload[k] = v
    rec = {"caller": caller, "user": req.user, "project": req.project, "model": model}
    meta = {"trace_user_id": req.user, "session_id": req.session_id or "", "tags": [req.project, caller],
            "generation_name": f"{req.project}:{caller}"}
    try:
        res = llm.chat(payload, key_secret=LLM_KEY, timeout=float(p["timeout_s"]), metadata=meta)
    except llm.LLMError as e:
        audit.record({**rec, "status": e.status, "error": e.detail[:300]})
        raise HTTPException(e.status if e.status in (400, 429, 504) else 502, e.detail) from None
    usage = res.body.get("usage") or {}
    rec.update({"status": 200, "latency_ms": res.latency_ms, "cost_usd": res.cost_usd,
                "prompt_tokens": usage.get("prompt_tokens", 0), "completion_tokens": usage.get("completion_tokens", 0),
                "served_model": res.body.get("model", ""), "model_id": res.model_id})
    audit.record(rec)
    return res.body, rec


@app.api.post("/v1/chat/completions")
def chat_completions(req: ChatRequest, response: Response, caller: str = CALLER) -> dict:
    body, rec = gateway_call(req, caller)
    response.headers.update({"x-iveco-model": str(rec.get("served_model") or rec["model"]),
                             "x-iveco-latency-ms": str(rec["latency_ms"]), "x-iveco-cost-usd": str(rec["cost_usd"])})
    return body


@app.api.post("/v1/agents/{agent_id}/runs")
def run_agent(agent_id: str, body: AgentRun, caller: str = CALLER) -> dict:
    profile = harness.load_profile(agent_id)
    run = body.model_dump()
    # effective knowledge bases = the caller's (user roles) AND the agent's project: never wider than either
    project_kbs = set(_project(profile["project"]).get("kbs", []))
    run["kbs"] = sorted(project_kbs if body.kbs is None else set(body.kbs) & project_kbs)
    return harness.run(profile, run, lambda call: gateway_call(ChatRequest(**call), caller))


@app.api.get("/v1/projects/{project}")
def get_project(project: str, caller: str = CALLER) -> dict:
    p = _project(project)
    return {"project": project, "description": p.get("description", ""), "models": p["models"],
            "default_model": p["default_model"], "kbs": p.get("kbs", []), "timeout_s": p["timeout_s"]}


@app.api.get("/v1/agents")
def list_agents(caller: str = CALLER) -> dict:
    return {"agents": harness.list_profiles()}
