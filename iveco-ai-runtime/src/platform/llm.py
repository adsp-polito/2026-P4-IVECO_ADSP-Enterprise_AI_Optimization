"""LLM Engine Adapter client (IVECO: LLM Engine Adapter in the Foundry Agents LLM flow).

Every model call goes to LiteLLM's OpenAI-compatible endpoint with a LiteLLM virtual key per
component (secret 'llm-key-<component>'). Each key is restricted to the models that component may
use, so the gateway itself enforces the approved-model list and tracks spend per component.
The call cost and the deployment id come back in LiteLLM's response headers. 'metadata' reaches
the LLM analytics callback (Langfuse, IVECO: Nebuly): user, session, tags.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from src.platform import config, secrets

_client = httpx.Client(limits=httpx.Limits(max_connections=50))


@dataclass
class LLMResult:
    body: dict
    latency_ms: int
    cost_usd: float
    model_id: str


class LLMError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def chat(payload: dict, *, key_secret: str, timeout: float, metadata: dict | None = None) -> LLMResult:
    body = dict(payload)
    if metadata:
        body["metadata"] = metadata
    url = config.service_url("llm-adapter") + "/v1/chat/completions"
    t0 = time.perf_counter()
    try:
        r = _client.post(url, json=body, timeout=timeout,
                         headers={"Authorization": f"Bearer {secrets.get(key_secret)}"})
    except httpx.TimeoutException:
        raise LLMError(504, f"model did not answer within {timeout:.0f} s") from None
    except httpx.HTTPError as e:
        raise LLMError(502, f"LLM adapter unreachable: {type(e).__name__}") from None
    ms = int((time.perf_counter() - t0) * 1000)
    if r.status_code != 200:
        try:
            detail = r.json().get("error", {}).get("message", "")[:300]
        except ValueError:
            detail = r.text[:300]
        raise LLMError(r.status_code if r.status_code in (400, 401, 403, 404, 429) else 502, detail or f"HTTP {r.status_code}")
    try:
        cost = float(r.headers.get("x-litellm-response-cost") or 0.0)
    except ValueError:
        cost = 0.0
    return LLMResult(r.json(), ms, cost, r.headers.get("x-litellm-model-id", ""))
