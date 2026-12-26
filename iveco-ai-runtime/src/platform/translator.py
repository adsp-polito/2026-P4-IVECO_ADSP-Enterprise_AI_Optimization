"""Azure Translator (IVECO: Translator, Dedicated Services). F0 tier: 2 M characters per month.

Key: secret 'translator-key'. TRANSLATOR_REGION (default 'global', as provisioned). Limits per call
as documented by the service: at most 1,000 texts and 50,000 characters.
"""
from __future__ import annotations

import os

import httpx

from src.platform import secrets

ENDPOINT = os.getenv("TRANSLATOR_ENDPOINT", "https://api.cognitive.microsofttranslator.com")


def translate(texts: list[str], to: str = "en", source: str | None = None) -> list[dict]:
    if not texts or len(texts) > 1000 or sum(len(t) for t in texts) > 50000:
        raise ValueError("1 to 1,000 texts and at most 50,000 characters per call")
    params = {"api-version": "3.0", "to": to}
    if source:
        params["from"] = source
    r = httpx.post(ENDPOINT + "/translate", params=params, json=[{"Text": t} for t in texts], timeout=30,
                   headers={"Ocp-Apim-Subscription-Key": secrets.get("translator-key"),
                            "Ocp-Apim-Subscription-Region": os.getenv("TRANSLATOR_REGION", "global")})
    r.raise_for_status()
    return [{"text": x["translations"][0]["text"],
             "detected": (x.get("detectedLanguage") or {}).get("language", source or "")} for x in r.json()]
