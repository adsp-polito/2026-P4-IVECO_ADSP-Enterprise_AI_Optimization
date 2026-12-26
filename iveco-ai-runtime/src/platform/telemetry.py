"""Logs, traces and audit (IVECO: Application Insights on Log Analytics, Azure Monitor).

With TELEMETRY_BACKEND=appinsights (default when KEY_VAULT_NAME is set), OpenTelemetry sends
requests, dependencies (HTTP calls between Function Apps, Azure SDK calls such as Service Bus and
Table Storage) and logs to Application Insights, using the secret 'appinsights-connection'. Each
container reports under its own cloud role name (OTEL_SERVICE_NAME), so the Application Map shows
the platform components and the calls between them. Logs always go to stdout as JSON lines too.

event(name, **fields) writes one structured record (stdout + Application Insights).
"""
from __future__ import annotations

import json
import logging
import os
import sys
import time

log = logging.getLogger("iveco")
SERVICE = os.getenv("OTEL_SERVICE_NAME", "iveco")
STATUS = "console"          # reported by /health: console | appinsights | disabled (<error type>)


class JsonFormatter(logging.Formatter):
    def format(self, r: logging.LogRecord) -> str:
        d = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(r.created)), "level": r.levelname,
             "service": SERVICE, "msg": r.getMessage()}
        d.update(getattr(r, "fields", None) or {})
        if r.exc_info:
            d["exc"] = self.formatException(r.exc_info)[-2000:]
        return json.dumps(d, ensure_ascii=False, default=str)


def backend() -> str:
    return os.getenv("TELEMETRY_BACKEND") or ("appinsights" if os.getenv("KEY_VAULT_NAME") else "console")


def setup(service: str) -> None:
    global SERVICE, STATUS
    SERVICE = service
    os.environ.setdefault("OTEL_SERVICE_NAME", service)
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(logging.INFO)
    for noisy in ("azure", "httpx", "uamqp", "urllib3", "opentelemetry"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if backend() != "appinsights":
        STATUS = backend()
        return
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor
        from src.platform import secrets
        configure_azure_monitor(connection_string=secrets.get("appinsights-connection"), logger_name="iveco",
                                enable_live_metrics=False)
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        httpx_inst = HTTPXClientInstrumentor()
        if not httpx_inst.is_instrumented_by_opentelemetry:    # newer azure-monitor releases do it already
            httpx_inst.instrument()
        STATUS = "appinsights"
    except Exception as e:                 # telemetry must never stop a service, but must not fail silently:
        STATUS = f"disabled ({type(e).__name__})"   # /health shows it
        event("telemetry.disabled", logging.WARNING, error=f"{type(e).__name__}: {e}")


def event(name: str, level: int = logging.INFO, **fields) -> None:
    log.log(level, name, extra={"fields": {"event": name, **fields}})
