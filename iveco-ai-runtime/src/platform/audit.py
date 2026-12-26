"""Audit trail: one record per model call (caller app, user, project, model, tokens, cost, latency,
status). Written to the log stream at once and to Table Storage 'auditlog' (partition = day,
newest first) by a background thread, so a request never waits for the audit write.
"""
from __future__ import annotations

import logging
import queue as _q
import threading
import time
import uuid

from src.platform import config, tables, telemetry

_buf: _q.Queue = _q.Queue(maxsize=5000)
_thread: threading.Thread | None = None
_lock = threading.Lock()


def record(rec: dict) -> None:
    rec = {"ts": tables.now_iso(), **rec}
    telemetry.event("audit", **rec)
    _start()
    try:
        _buf.put_nowait(rec)
    except _q.Full:
        telemetry.event("audit.dropped", logging.WARNING)


def _start() -> None:
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_writer, daemon=True, name="audit-writer")
            _thread.start()


def _writer() -> None:
    while True:
        rec = _buf.get()
        try:
            row_key = f"{10**10 - int(time.time()):010d}-{uuid.uuid4().hex[:8]}"
            tables.table(config.table_name("audit")).upsert({"PartitionKey": rec["ts"][:10], "RowKey": row_key, **rec})
        except Exception as e:
            telemetry.event("audit.write_failed", logging.WARNING, error=f"{type(e).__name__}: {e}"[:200])
        finally:
            _buf.task_done()


def flush() -> None:
    """Wait until every queued record is written (tests, shutdown)."""
    _buf.join()
