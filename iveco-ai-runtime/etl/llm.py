"""LLM calls of the ETL, through the platform's LLM Engine Adapter client (src/platform/llm.py).

- The indexing component's own LiteLLM virtual key (Key Vault, config llm.key_secret): the gateway
  itself allows only its models, counts its cost and logs every call (Langfuse).
- The answer must follow a JSON Schema (structured output), so it is data, not free text.
- Security rule: the caller checks etl.config.may_use_llm(doc_id) first (public data only on free tiers).
- Pacing: at least config llm.min_interval_s between two requests (the gateway's rate for the model).
- Rate limit (429) or a busy model: wait and try again (config llm.retries).
- Same request = same answer from LiteLLM's cache (7 days), so a re-run costs nothing.
"""
from __future__ import annotations

import base64
import json
import os
import re
import time

from etl import config
from src.platform import llm

S = config.load()["llm"]
FENCE = re.compile(r"^```(?:json)?\s*|\s*```$")


def _host_setup() -> None:
    """ETL on the VM host (not in a container): LiteLLM's local port and the Key Vault name.
    The vault name is not a secret; it is read the same way as scripts/lib/kv.sh does."""
    os.environ.setdefault("SERVICE_URL_LLM_ADAPTER", S["adapter_url"])
    if not os.getenv("KEY_VAULT_NAME") and os.getenv("SECRETS_BACKEND", "keyvault") == "keyvault":
        env = config.ROOT / ".azure-resources.env"
        for line in env.read_text(encoding="utf-8").splitlines() if env.exists() else []:
            if line.startswith("KEY_VAULT_NAME="):
                os.environ["KEY_VAULT_NAME"] = line.split("=", 1)[1].strip()


def image_part(png: bytes) -> dict:
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()}}


def ask_json(prompt: str, schema: dict, *, name: str, doc_id: str, step: str,
             image: bytes | None = None) -> tuple[dict, dict]:
    """One model call -> (answer as a dict that follows the schema, usage: model, cost, ms)."""
    if not config.may_use_llm(doc_id):
        raise PermissionError(f"{doc_id}: data class '{config.data_class(doc_id)}' may not go to the LLM")
    _host_setup()
    content = [{"type": "text", "text": prompt}] + ([image_part(image)] if image else [])
    payload = {"model": S["model"], "temperature": 0, "max_tokens": S["max_tokens"],
               "messages": [{"role": "user", "content": content}],
               "response_format": {"type": "json_schema",
                                   "json_schema": {"name": name, "schema": schema, "strict": True}}}
    if image:
        payload["disable_fallbacks"] = True      # the fallback model reads text only: no answer is better
    r = _call(payload, doc_id, step)
    choice = r.body["choices"][0]
    if not choice["message"].get("content") and not image and S.get("text_fallback_model"):
        # e.g. Gemini's recitation filter (finish_reason content_filter) on long public datasheets
        r = _call({**payload, "model": S["text_fallback_model"]}, doc_id, step)
        choice = r.body["choices"][0]
    if not choice["message"].get("content"):
        raise ValueError(f"empty answer (finish_reason {choice.get('finish_reason')})")
    text = FENCE.sub("", choice["message"]["content"].strip())
    model = r.body.get("model") or payload["model"]
    return json.loads(text), {"model": model, "cost_usd": r.cost_usd, "ms": r.latency_ms}


_LAST = [0.0]                                      # when the last request started (pacing)


def _call(payload: dict, doc_id: str, step: str):
    """One request, at least config llm.min_interval_s after the last one (the gateway allows a free
    model a few requests a minute; faster calls only buy a cool-down); on a rate limit or a busy
    model: wait and try again."""
    for attempt in range(S["retries"] + 1):
        wait = S.get("min_interval_s", 0) - (time.monotonic() - _LAST[0])
        if wait > 0:
            time.sleep(wait)
        _LAST[0] = time.monotonic()
        try:
            return llm.chat(payload, key_secret=S["key_secret"], timeout=S["timeout_s"],
                            metadata={"tags": ["etl", step], "trace_metadata": {"doc_id": doc_id}})
        except llm.LLMError as e:
            if e.status in (429, 502, 504) and attempt < S["retries"]:
                time.sleep(S["retry_wait_s"] * (attempt + 1))
                continue
            raise
