"""Calls between Function Apps with the caller's own function key (IVECO: Function to Function).

    r = http.call("core-api", "POST", "/v1/chat/completions", caller="core-durable", json={...})
Offline tests route an app name to an in-process client (fastapi.testclient.TestClient).
"""
from __future__ import annotations

import httpx

from src.platform import auth, config

_client = httpx.Client(limits=httpx.Limits(max_connections=50))
_override: dict[str, httpx.Client] = {}


def route_to(app: str, client: httpx.Client | None) -> None:
    if client is None:
        _override.pop(app, None)
    else:
        _override[app] = client


def call(app: str, method: str, path: str, *, caller: str, timeout: float = 30, **kw) -> httpx.Response:
    headers = {**kw.pop("headers", {}), "x-functions-key": auth.function_key(app, caller), "x-caller": caller}
    if app in _override:
        return _override[app].request(method, path, headers=headers, **kw)
    return _client.request(method, config.service_url(app) + path, headers=headers, timeout=timeout, **kw)
