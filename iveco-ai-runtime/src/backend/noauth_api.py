"""UI Backend No Auth (IVECO Backend, Function App 'UI Backend No Auth'): public, read-only
endpoints of the Front End. No user data, no secrets.
  GET /api/public/config   what the Front End needs before sign-in (app name, sign-in endpoint, client id)
  GET /api/public/status   status page: each platform component is 'up' or 'down' (from its /health)
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor

import httpx
import yaml

from src.platform import config
from src.platform.host import FunctionApp

app = FunctionApp("ui-backend-noauth")
COMPONENTS = {"Core API": ("core-api", "/health"), "Core Durable": ("core-durable", "/health"),
              "Indexing API": ("indexing-api", "/health"), "Process Orchestration": ("process-orchestration", "/health"),
              "Identity (Entra ID stand-in)": ("identity", "/health"),
              "LLM Engine Adapter": ("llm-adapter", "/health/liveliness")}


@app.api.get("/api/public/config")
def public_config() -> dict:
    ident = yaml.safe_load((config.ROOT / "config" / "identity.yaml").read_text(encoding="utf-8"))
    return {"app": "IVECO AI Platform (mock-up, public data only)", "client_id": ident["client_id"],
            "token_endpoint": os.getenv("PUBLIC_TOKEN_ENDPOINT", "/identity/oauth2/token"),
            "agents": ["tech-qa"]}


@app.api.get("/api/public/status")
def status() -> dict:
    def ping(item):
        label, (svc, path) = item
        try:
            ok = httpx.get(config.service_url(svc) + path, timeout=3).status_code == 200
        except httpx.HTTPError:
            ok = False
        return label, "up" if ok else "down"
    with ThreadPoolExecutor(max_workers=len(COMPONENTS)) as ex:
        return {"components": dict(ex.map(ping, COMPONENTS.items()))}
