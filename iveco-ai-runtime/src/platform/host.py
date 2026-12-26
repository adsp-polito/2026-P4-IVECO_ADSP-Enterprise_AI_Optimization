"""Function host: runs one IVECO Function App (HTTP routes + queue and timer triggers) per container.

IVECO runs Core API, Core Durable, Indexing API, UI Backend and Core API Integration as Azure
Functions. Here each one is a FunctionApp served by uvicorn. Handlers map 1:1 to Azure Functions
triggers (HTTP -> func.AsgiFunctionApp, queue -> service_bus_queue_trigger, timer -> timer_trigger),
so moving to Azure Functions is a thin wrapper, not a rewrite.

    python -m src.platform.host src.core.api:app [--port 8000]
TRIGGERS=off disables the queue and timer triggers (HTTP only).
"""
from __future__ import annotations

import argparse
import contextlib
import importlib
import logging
import os
import threading
import time
from typing import Callable

from fastapi import FastAPI, Request

from src.platform import config, queue, telemetry


class Permanent(Exception):
    """Raised by a queue handler for a message that can never succeed: dead-lettered at once."""


class FunctionApp:
    def __init__(self, name: str):
        self.name = name
        self.api = FastAPI(title=f"IVECO {name}", docs_url=None, redoc_url=None, openapi_url=None,
                           lifespan=self._lifespan)
        self.queue_triggers: list[tuple[str, Callable[[dict], None]]] = []
        self.timers: list[tuple[float, Callable[[], None], bool]] = []
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.api.add_api_route("/health", lambda: {"status": "ok", "app": name, "telemetry": telemetry.STATUS},
                               methods=["GET"])
        self.api.middleware("http")(self._log_requests)

    # ------------------------------------------------------------------ triggers
    def queue_trigger(self, queue_key: str):
        def deco(fn):
            self.queue_triggers.append((queue_key, fn))
            return fn
        return deco

    def timer_trigger(self, every_s: float, run_on_start: bool = False):
        def deco(fn):
            self.timers.append((every_s, fn, run_on_start))
            return fn
        return deco

    # ------------------------------------------------------------------ lifecycle
    @contextlib.asynccontextmanager
    async def _lifespan(self, _api):
        self.start_background()
        yield
        self.stop_background()

    def start_background(self) -> None:
        if os.getenv("TRIGGERS", "on") == "off" or self._threads:
            return
        self._stop.clear()
        for key, fn in self.queue_triggers:
            self._spawn(self._consume, key, fn)
        for every, fn, first in self.timers:
            self._spawn(self._timer, every, fn, first)

    def stop_background(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=15)
        self._threads.clear()

    def _spawn(self, target, *args) -> None:
        t = threading.Thread(target=target, args=args, daemon=True, name=f"{self.name}:{target.__name__}")
        t.start()
        self._threads.append(t)

    def _consume(self, queue_key: str, fn: Callable[[dict], None]) -> None:
        name = config.queue_name(queue_key)
        q = None
        while not self._stop.is_set():
            try:
                if q is None:
                    q = queue.open_queue(name)
                msgs = q.receive(max_wait_s=5)
            except Exception as e:
                telemetry.event("queue.receive_failed", logging.WARNING, queue=name, error=f"{type(e).__name__}: {e}")
                if q is not None:
                    q.close()
                    q = None
                self._stop.wait(10)
                continue
            for m in msgs:
                self.process(q, name, m, fn)
        if q is not None:
            q.close()

    @staticmethod
    def process(q, name: str, m: queue.Message, fn: Callable[[dict], None]) -> None:
        t0 = time.perf_counter()
        kind = m.body.get("kind", "")
        try:
            fn(m.body)
            q.complete(m)
            telemetry.event("queue.done", queue=name, kind=kind, ms=int((time.perf_counter() - t0) * 1000))
        except Permanent as e:
            q.dead_letter(m, "permanent", str(e))
            telemetry.event("queue.dead_lettered", logging.WARNING, queue=name, kind=kind, error=str(e)[:300])
        except Exception as e:
            telemetry.log.exception("queue handler failed", extra={"fields": {
                "event": "queue.failed", "queue": name, "kind": kind, "delivery": m.delivery_count,
                "error": f"{type(e).__name__}: {e}"[:300]}})
            with contextlib.suppress(Exception):
                q.abandon(m)

    def _timer(self, every_s: float, fn: Callable[[], None], run_on_start: bool) -> None:
        if not run_on_start and self._stop.wait(every_s):
            return
        while not self._stop.is_set():
            try:
                fn()
            except Exception:
                telemetry.log.exception("timer failed", extra={"fields": {"event": "timer.failed", "fn": fn.__name__}})
            if self._stop.wait(every_s):
                return

    # ------------------------------------------------------------------ request log
    async def _log_requests(self, request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        if request.url.path != "/health":       # path only: query strings may carry ids or tokens
            telemetry.event("http", method=request.method, path=request.url.path, status=response.status_code,
                            ms=int((time.perf_counter() - t0) * 1000))
        return response


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="module:attribute, e.g. src.core.api:app")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    module, _, attr = a.target.partition(":")
    telemetry.setup(os.getenv("OTEL_SERVICE_NAME") or module.rsplit(".", 1)[-1])   # before the app is built
    app = getattr(importlib.import_module(module), attr or "app")
    import uvicorn
    uvicorn.run(app.api, host=a.host, port=a.port, access_log=False, log_config=None, proxy_headers=True,
                forwarded_allow_ips=os.getenv("FORWARDED_ALLOW_IPS", "127.0.0.1"), timeout_graceful_shutdown=20)


if __name__ == "__main__":
    main()
