"""Run records and small state (IVECO: Azure Table Storage, Dedicated Services).

    TABLE_BACKEND=azure   Azure Table Storage (default when KEY_VAULT_NAME is set); connection string
                          from the secret 'azure-storage-connection-string'; tables are created on
                          first use.
    TABLE_BACKEND=memory  in-process (offline tests).

Entities are flat: PartitionKey, RowKey and scalar values. Dict and list values are stored as JSON
text under '<name>_json' and decoded on read. Keep entities small (< 64 KB per property); large
outputs go to files or Blob Storage and the entity keeps the path.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def backend() -> str:
    return os.getenv("TABLE_BACKEND") or ("azure" if os.getenv("KEY_VAULT_NAME") else "memory")


def _flatten(e: dict) -> dict:
    out = {}
    for k, v in e.items():
        if isinstance(v, (dict, list, tuple)):
            out[k + "_json"] = json.dumps(v, ensure_ascii=False, default=str)[:30000]
        elif isinstance(v, int) and not isinstance(v, bool) and not -2**31 <= v < 2**31:
            out[k] = float(v)              # Int32 is the default Edm type for Python ints
        elif v is not None:
            out[k] = v
    return out


def _unflatten(e) -> dict:
    out = {}
    for k, v in dict(e).items():
        if k.endswith("_json") and isinstance(v, str):
            try:
                out[k[:-5]] = json.loads(v)
                continue
            except ValueError:
                pass
        out[k] = v
    return out


class AzureTable:
    def __init__(self, name: str):
        from azure.data.tables import TableServiceClient
        from src.platform import secrets
        svc = TableServiceClient.from_connection_string(secrets.get("azure-storage-connection-string"))
        self.client = svc.create_table_if_not_exists(name)

    def upsert(self, entity: dict, merge: bool = True) -> None:
        from azure.data.tables import UpdateMode
        self.client.upsert_entity(_flatten(entity), mode=UpdateMode.MERGE if merge else UpdateMode.REPLACE)

    def get(self, pk: str, rk: str) -> dict | None:
        from azure.core.exceptions import ResourceNotFoundError
        try:
            return _unflatten(self.client.get_entity(pk, rk))
        except ResourceNotFoundError:
            return None

    def query(self, pk: str | None = None, top: int = 100) -> list[dict]:
        if pk is None:
            it = self.client.list_entities(results_per_page=top)
        else:
            it = self.client.query_entities("PartitionKey eq @pk", parameters={"pk": pk}, results_per_page=top)
        out = []
        for e in it:
            out.append(_unflatten(e))
            if len(out) >= top:
                break
        return out

    def delete(self, pk: str, rk: str) -> None:
        self.client.delete_entity(pk, rk)


class MemoryTable:
    _data: dict[str, dict[tuple[str, str], dict]] = {}
    _guard = threading.Lock()

    def __init__(self, name: str):
        with MemoryTable._guard:
            self.rows = MemoryTable._data.setdefault(name, {})

    def upsert(self, entity: dict, merge: bool = True) -> None:
        key = (entity["PartitionKey"], entity["RowKey"])
        flat = _flatten(entity)
        with MemoryTable._guard:
            self.rows[key] = {**self.rows.get(key, {}), **flat} if merge else flat

    def get(self, pk: str, rk: str) -> dict | None:
        e = self.rows.get((pk, rk))
        return _unflatten(e) if e is not None else None

    def query(self, pk: str | None = None, top: int = 100) -> list[dict]:
        return [_unflatten(e) for (p, _), e in list(self.rows.items()) if pk is None or p == pk][:top]

    def delete(self, pk: str, rk: str) -> None:
        self.rows.pop((pk, rk), None)

    @classmethod
    def reset(cls) -> None:
        with cls._guard:
            cls._data.clear()


_open: dict[str, object] = {}


def table(name: str):
    """Shared client per table name (Table clients are thread-safe)."""
    if name not in _open:
        _open[name] = AzureTable(name) if backend() == "azure" else MemoryTable(name)
    return _open[name]
