"""One-time platform setup after scripts/azure/provision.sh. Idempotent: existing secrets are kept.
Run with `make bootstrap` (tools container: Key Vault through the VM's managed identity).

  1 function keys     fnkey-<app>--<caller> for every caller in config/platform.yaml
  2 UI Backend DB     Postgres login and database 'uibackend', owner of its own database only;
                      the other databases are closed to every login except their owner
  3 LLM virtual keys  one LiteLLM key per component, limited to the models it may use
  4 identity          signing key; a random password for each user that has none (printed once)
"""
from __future__ import annotations

import os
import secrets as pysecrets

import httpx

from src.identity import admin
from src.identity.app import settings as identity_settings
from src.platform import config, secrets


def ensure(name: str, make) -> bool:
    if secrets.get(name, default=""):
        return False
    secrets.put(name, make())
    return True


def function_keys() -> None:
    n = sum(ensure(f"fnkey-{app}--{caller}", lambda: pysecrets.token_urlsafe(32))
            for app, callers in config.load()["callers"].items() for caller in callers)
    print(f"1 function keys: {n} new")


def ui_db() -> None:
    import psycopg
    from psycopg import sql
    ensure("uibackend-db-password", lambda: pysecrets.token_urlsafe(24))
    pw = secrets.get("uibackend-db-password")
    # keyword arguments, not a DSN string: any character in the password is passed as is
    with psycopg.connect(host="postgres", dbname="postgres", user=os.getenv("POSTGRES_USER", "iveco"),
                         password=secrets.get("postgres-password"), connect_timeout=5, autocommit=True) as c:
        exists = c.execute("SELECT 1 FROM pg_roles WHERE rolname = 'uibackend'").fetchone()
        verb = "ALTER" if exists else "CREATE"
        c.execute(sql.SQL(verb + " ROLE uibackend LOGIN PASSWORD {}").format(sql.Literal(pw)))
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'uibackend'").fetchone():
            c.execute("CREATE DATABASE uibackend OWNER uibackend")
        for db in ("uibackend", "iveco", "litellm"):
            c.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))
    print("2 UI Backend DB: database 'uibackend' ready (own login; other databases closed to it)")


def llm_keys() -> None:
    models = sorted({m for p in config.load()["projects"].values() for m in p["models"]})
    want = {"llm-key-core-api": models, "llm-key-indexing": ["vision", "backup-mid"]}
    url = config.service_url("llm-adapter") + "/key/generate"
    for name, allowed in want.items():
        if secrets.get(name, default=""):
            continue
        r = httpx.post(url, timeout=30, headers={"Authorization": f"Bearer {secrets.get('litellm-master-key')}"},
                       json={"models": allowed, "key_alias": f"{name.removeprefix('llm-key-')}-{pysecrets.token_hex(3)}",
                             "metadata": {"component": name.removeprefix("llm-key-")}})
        r.raise_for_status()
        secrets.put(name, r.json()["key"])
        print(f"3 LLM virtual key {name}: models {allowed}")
    print("3 LLM virtual keys: ready")


def identity() -> None:
    admin.init_key()
    for user in identity_settings()["users"]:
        if not secrets.get(f"identity-pw-{user.replace('.', '-')}", default=""):
            admin.set_password(user)
    print("4 identity: ready (users without a password got one above; reset: make identity-user name=...)")


if __name__ == "__main__":
    function_keys()
    ui_db()
    llm_keys()
    identity()
