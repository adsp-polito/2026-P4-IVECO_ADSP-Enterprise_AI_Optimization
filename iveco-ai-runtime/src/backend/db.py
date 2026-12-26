"""UI Backend DB (IVECO: UI Backend DB, Azure SQL): conversations, messages and uploads of the web UI.

Postgres database 'uibackend' with its own login 'uibackend' (owner of this database only, created
by `make bootstrap`, src/platform/bootstrap.py; password in Key Vault 'uibackend-db-password'). The idempotent
schema below is applied at start-up. Every query is scoped to the signed-in user (user_sub), so a
user can never read another user's data, whatever the request says.
UI_DB_BACKEND=memory keeps everything in process (offline tests).
"""
from __future__ import annotations

import os
import threading
import uuid
from datetime import datetime, timezone

from src.platform import secrets

SCHEMA = [
    """CREATE TABLE IF NOT EXISTS conversations (
         id uuid PRIMARY KEY, user_sub text NOT NULL, title text NOT NULL, agent text NOT NULL,
         created_at timestamptz NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS conversations_user ON conversations (user_sub, created_at DESC)",
    """CREATE TABLE IF NOT EXISTS messages (
         id bigserial PRIMARY KEY, conversation_id uuid NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
         role text NOT NULL, content text NOT NULL, model text, latency_ms integer, cost_usd double precision,
         created_at timestamptz NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS messages_conversation ON messages (conversation_id, id)",
    """CREATE TABLE IF NOT EXISTS uploads (
         doc_id text NOT NULL, user_sub text NOT NULL, filename text NOT NULL, kb text NOT NULL,
         run_id text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (doc_id, user_sub))""",
]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class PgStore:
    def __init__(self):
        with self._conn() as c:
            for stmt in SCHEMA:
                c.execute(stmt)

    def _conn(self):
        import psycopg
        from psycopg.rows import dict_row
        # keyword arguments, not a DSN string: any character in the password is passed as is;
        # the secret is read through the cache, so a rotated password is picked up within its TTL
        return psycopg.connect(host=os.getenv("UI_DB_HOST", "postgres"), port=5432, dbname="uibackend",
                               user="uibackend", password=secrets.get("uibackend-db-password"),
                               connect_timeout=5, autocommit=True, row_factory=dict_row)

    def _all(self, sql: str, args: tuple) -> list[dict]:
        with self._conn() as c:
            return [{k: (v.isoformat() if hasattr(v, "isoformat") else str(v) if isinstance(v, uuid.UUID) else v)
                     for k, v in r.items()} for r in c.execute(sql, args).fetchall()]

    def create_conversation(self, user: str, title: str, agent: str) -> dict:
        cid = str(uuid.uuid4())
        self._all("INSERT INTO conversations (id, user_sub, title, agent) VALUES (%s, %s, %s, %s) RETURNING id",
                  (cid, user, title, agent))
        return self.get_conversation(user, cid)

    def list_conversations(self, user: str) -> list[dict]:
        return self._all("SELECT id, title, agent, created_at FROM conversations WHERE user_sub = %s "
                         "ORDER BY created_at DESC LIMIT 100", (user,))

    def get_conversation(self, user: str, cid: str) -> dict | None:
        rows = self._all("SELECT id, title, agent, created_at FROM conversations WHERE id = %s AND user_sub = %s",
                         (cid, user))
        return rows[0] if rows else None

    def add_message(self, cid: str, role: str, content: str, model=None, latency_ms=None, cost_usd=None) -> None:
        self._all("INSERT INTO messages (conversation_id, role, content, model, latency_ms, cost_usd) "
                  "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id", (cid, role, content, model, latency_ms, cost_usd))

    def messages(self, cid: str, limit: int = 200) -> list[dict]:
        return self._all("SELECT role, content, model, latency_ms, cost_usd, created_at FROM "
                         "(SELECT * FROM messages WHERE conversation_id = %s ORDER BY id DESC LIMIT %s) m ORDER BY id",
                         (cid, limit))

    def add_upload(self, user: str, doc_id: str, filename: str, kb: str, run_id: str) -> None:
        self._all("INSERT INTO uploads (doc_id, user_sub, filename, kb, run_id) VALUES (%s, %s, %s, %s, %s) "
                  "ON CONFLICT (doc_id, user_sub) DO UPDATE SET run_id = EXCLUDED.run_id RETURNING doc_id",
                  (doc_id, user, filename, kb, run_id))

    def list_uploads(self, user: str) -> list[dict]:
        return self._all("SELECT doc_id, filename, kb, run_id, created_at FROM uploads WHERE user_sub = %s "
                         "ORDER BY created_at DESC LIMIT 50", (user,))


class MemoryStore:
    def __init__(self):
        self.conv: dict[str, dict] = {}
        self.msgs: dict[str, list[dict]] = {}
        self.ups: list[dict] = []
        self.lock = threading.Lock()

    def create_conversation(self, user, title, agent):
        cid = str(uuid.uuid4())
        with self.lock:
            self.conv[cid] = {"id": cid, "user_sub": user, "title": title, "agent": agent, "created_at": _now()}
        return self.get_conversation(user, cid)

    def list_conversations(self, user):
        return [{k: v for k, v in c.items() if k != "user_sub"} for c in reversed(list(self.conv.values()))
                if c["user_sub"] == user]

    def get_conversation(self, user, cid):
        c = self.conv.get(cid)
        return {k: v for k, v in c.items() if k != "user_sub"} if c and c["user_sub"] == user else None

    def add_message(self, cid, role, content, model=None, latency_ms=None, cost_usd=None):
        with self.lock:
            self.msgs.setdefault(cid, []).append({"role": role, "content": content, "model": model,
                                                  "latency_ms": latency_ms, "cost_usd": cost_usd, "created_at": _now()})

    def messages(self, cid, limit=200):
        return self.msgs.get(cid, [])[-limit:]

    def add_upload(self, user, doc_id, filename, kb, run_id):
        with self.lock:
            self.ups.append({"user_sub": user, "doc_id": doc_id, "filename": filename, "kb": kb, "run_id": run_id,
                             "created_at": _now()})

    def list_uploads(self, user):
        return [{k: v for k, v in u.items() if k != "user_sub"} for u in reversed(self.ups) if u["user_sub"] == user]


_store = None


def store():
    global _store
    if _store is None:
        _store = MemoryStore() if os.getenv("UI_DB_BACKEND") == "memory" else PgStore()
    return _store
