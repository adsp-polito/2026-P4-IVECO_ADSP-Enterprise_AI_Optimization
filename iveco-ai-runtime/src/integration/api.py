"""Core API Integration (IVECO Integration layer, Function App 'Core API Integration').

Entry point for 3rd-party applications. Each application has its own API key ('x-api-key'; only
the SHA-256 is stored, table 'apikeys'), a rate limit (Redis, shared by replicas) and a list of
projects. Requests go on to Core API with this app's function key; the application name is the
audited user.
  POST /integration/v1/chat/completions       OpenAI-compatible; 'project' must be one of the key's
                                              projects (default: the first)
  POST /integration/v1/agents/{agent_id}/runs
  GET  /integration/v1/models                 approved models of the key's projects
Keys: python -m src.integration.keys create <app> --project tech-qa [--rate 30] | list | revoke <app>
"""
from __future__ import annotations

import re
from typing import Any

from fastapi import Body, Depends, HTTPException, Response

from src.platform import auth, http
from src.platform.host import FunctionApp

app = FunctionApp("integration-api")
ME = "integration-api"
AGENT_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def _project(client: auth.ClientApp, wanted: str | None) -> str:
    if not client.projects:
        raise HTTPException(403, "this key has no project")
    project = wanted or client.projects[0]
    if project not in client.projects:
        raise HTTPException(403, "project not allowed for this key")
    return project


def _relay(r, response: Response) -> Any:
    for h in ("x-iveco-model", "x-iveco-latency-ms", "x-iveco-cost-usd"):
        if h in r.headers:
            response.headers[h] = r.headers[h]
    if r.status_code >= 500:
        raise HTTPException(502, "upstream service not available")
    if r.status_code >= 400:
        raise HTTPException(r.status_code, (r.json() if "json" in r.headers.get("content-type", "") else {}).get("detail", "rejected"))
    return r.json()


@app.api.post("/integration/v1/chat/completions")
def chat(response: Response, body: dict[str, Any] = Body(...), client: auth.ClientApp = Depends(auth.require_api_key)):
    body["project"] = _project(client, body.get("project"))
    body["user"] = f"app:{client.name}"
    r = http.call("core-api", "POST", "/v1/chat/completions", caller=ME, json=body, timeout=45)
    return _relay(r, response)


@app.api.post("/integration/v1/agents/{agent_id}/runs")
def agent(agent_id: str, response: Response, body: dict[str, Any] = Body(...),
          client: auth.ClientApp = Depends(auth.require_api_key)):
    if not AGENT_RE.match(agent_id):
        raise HTTPException(404, "unknown agent")
    body["user"] = f"app:{client.name}"
    body.pop("kbs", None)
    r = http.call("core-api", "POST", f"/v1/agents/{agent_id}/runs", caller=ME, json=body, timeout=45)
    return _relay(r, response)


@app.api.get("/integration/v1/models")
def models(response: Response, client: auth.ClientApp = Depends(auth.require_api_key)) -> dict:
    out = {}
    for p in client.projects:
        out[p] = _relay(http.call("core-api", "GET", f"/v1/projects/{p}", caller=ME, timeout=10), response)["models"]
    return {"projects": out}
