"""Isolated, time-limited parsing: untrusted bytes are never parsed in the main process.

A parser bug or a hostile file (deeply nested PDF objects, pathological HTML) can hang or exhaust
a process. Every parse therefore runs in a long-lived worker process. If it exceeds the time
limit, the worker is killed and replaced, the document is recorded as failed, and the batch goes
on. The limit is config (INGEST_PARSE_TIMEOUT_S), like the other ingestion limits in
src.ingest.security.

    with Sandbox(timeout_s=300) as sb:
        result, seconds = sb.call(fn, *args)       # fn must be importable (module level)
"""
from __future__ import annotations

import multiprocessing as mp
import os
import time
from typing import Any, Callable

PARSE_TIMEOUT_S = float(os.getenv("INGEST_PARSE_TIMEOUT_S", "300"))


class ParseTimeout(Exception):
    pass


def _timed(fn: Callable, args: tuple, kwargs: dict) -> tuple[Any, float]:
    t0 = time.perf_counter()
    out = fn(*args, **kwargs)
    return out, time.perf_counter() - t0


class Sandbox:
    def __init__(self, timeout_s: float = PARSE_TIMEOUT_S, max_tasks: int = 200):
        self.timeout_s = timeout_s
        self.max_tasks = max_tasks              # recycle the worker: bounded memory growth
        self._pool = None

    def call(self, fn: Callable, *args, **kwargs) -> tuple[Any, float]:
        """(result, seconds spent inside fn). Exceptions raised by fn are re-raised here."""
        if self._pool is None:
            self._pool = mp.get_context().Pool(1, maxtasksperchild=self.max_tasks)
        res = self._pool.apply_async(_timed, (fn, args, kwargs))
        try:
            return res.get(self.timeout_s)
        except mp.TimeoutError:
            self._kill()
            raise ParseTimeout(f"parse exceeded {self.timeout_s:.0f} s") from None

    def _kill(self) -> None:
        if self._pool is not None:
            self._pool.terminate()
            self._pool.join()
            self._pool = None

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool.join()
            self._pool = None

    def __enter__(self) -> "Sandbox":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc_type is None:
            self.close()
        else:
            self._kill()
