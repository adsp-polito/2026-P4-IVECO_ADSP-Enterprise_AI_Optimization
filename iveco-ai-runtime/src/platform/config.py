"""Platform wiring from config/platform.yaml: endpoints, queues, tables, projects, roles.

Non-secret settings only. Every value can be overridden by the environment, so production changes
configuration, not code: SERVICE_URL_<NAME> (e.g. SERVICE_URL_CORE_API), PLATFORM_CONFIG, DATA_DIR.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.getenv("DATA_DIR", str(ROOT / "data")))


@lru_cache(maxsize=1)
def load() -> dict:
    path = Path(os.getenv("PLATFORM_CONFIG", str(ROOT / "config" / "platform.yaml")))
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def service_url(name: str) -> str:
    env = os.getenv("SERVICE_URL_" + name.upper().replace("-", "_"))
    return (env or load()["services"][name]).rstrip("/")


def queue_name(key: str) -> str:
    return load()["queues"][key]


def table_name(key: str) -> str:
    return load()["tables"][key]


def project(name: str) -> dict:
    p = load()["projects"].get(name)
    if p is None:
        raise KeyError(f"unknown project '{name}'")
    return p


def callers(app: str) -> list[str]:
    return list(load().get("callers", {}).get(app, []))


def permissions(roles: list[str]) -> dict:
    """Union of the permissions of the given app roles (unknown roles grant nothing)."""
    table = load().get("roles", {})
    kbs: set[str] = set()
    out = {"kbs": [], "upload": False, "admin": False}
    for r in roles:
        p = table.get(r)
        if not p:
            continue
        kbs |= set(p.get("kbs", []))
        out["upload"] |= bool(p.get("upload"))
        out["admin"] |= bool(p.get("admin"))
    if "*" in kbs:
        kbs = {kb for proj in load()["projects"].values() for kb in proj.get("kbs", [])}
    out["kbs"] = sorted(kbs)
    return out
