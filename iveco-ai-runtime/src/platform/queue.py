"""Message queues (IVECO: Azure Service Bus). One queue per trigger, JSON bodies.

    QUEUE_BACKEND=servicebus  Azure Service Bus (default when KEY_VAULT_NAME is set). Connection
                              string from the secret 'servicebus-connection', or, per queue, from a
                              queue-scoped SAS policy named in SERVICEBUS_QUEUE_SECRETS, e.g.
                              "crawl-jobs=sb-crawl-jobs-listen,crawl-results=sb-crawl-results-send"
                              (the Crawler Worker gets only these two: Listen on one, Send on one).
    QUEUE_BACKEND=memory      in-process queues (offline tests).

Delivery is at-least-once. A failed handler abandons the message (retry); Service Bus moves it to
the dead-letter queue after the queue's max delivery count (5). Every body carries a schema
version 'v' and a 'kind', so producers and consumers can evolve separately.
"""
from __future__ import annotations

import json
import os
import queue as _q
import threading
import uuid
from dataclasses import dataclass

from src.platform import secrets

SCHEMA_VERSION = 1
MAX_DELIVERY = 5


@dataclass
class Message:
    body: dict
    id: str
    delivery_count: int = 1
    raw: object = None


def make(kind: str, **fields) -> dict:
    return {"v": SCHEMA_VERSION, "kind": kind, **fields}


def backend() -> str:
    return os.getenv("QUEUE_BACKEND") or ("servicebus" if os.getenv("KEY_VAULT_NAME") else "memory")


def _secret_for(queue: str) -> str:
    for item in os.getenv("SERVICEBUS_QUEUE_SECRETS", "").split(","):
        name, _, secret = item.strip().partition("=")
        if name == queue and secret:
            return secret
    return "servicebus-connection"


class ServiceBusQueue:
    def __init__(self, name: str, lock_renewal_s: float = 7200):
        from azure.servicebus import AutoLockRenewer, ServiceBusClient
        self.name = name
        self._client = ServiceBusClient.from_connection_string(secrets.get(_secret_for(name)))
        self._renewer = AutoLockRenewer(max_lock_renewal_duration=lock_renewal_s)
        self._sender = self._receiver = None
        self._send_lock = threading.Lock()

    def send(self, body: dict, message_id: str | None = None) -> None:
        from azure.servicebus import ServiceBusMessage
        msg = ServiceBusMessage(json.dumps(body, ensure_ascii=False), content_type="application/json",
                                message_id=message_id or uuid.uuid4().hex)
        with self._send_lock:
            if self._sender is None:
                self._sender = self._client.get_queue_sender(self.name)
            self._sender.send_messages(msg)

    def receive(self, max_wait_s: float = 5, max_messages: int = 1) -> list[Message]:
        if self._receiver is None:
            self._receiver = self._client.get_queue_receiver(self.name, auto_lock_renewer=self._renewer)
        out = []
        for m in self._receiver.receive_messages(max_message_count=max_messages, max_wait_time=max_wait_s):
            try:
                body = json.loads(b"".join(m.body))
            except (ValueError, TypeError):
                body = {"kind": "invalid"}
            out.append(Message(body, m.message_id, m.delivery_count or 1, m))
        return out

    def complete(self, m: Message) -> None:
        self._receiver.complete_message(m.raw)

    def abandon(self, m: Message) -> None:
        self._receiver.abandon_message(m.raw)

    def dead_letter(self, m: Message, reason: str, detail: str = "") -> None:
        self._receiver.dead_letter_message(m.raw, reason=reason[:1000], error_description=detail[:1000])

    def close(self) -> None:
        for x in (self._sender, self._receiver, self._renewer, self._client):
            try:
                if x is not None:
                    x.close()
            except Exception:
                pass


class MemoryQueue:
    _queues: dict[str, _q.Queue] = {}
    _guard = threading.Lock()

    def __init__(self, name: str, **_):
        self.name = name
        with MemoryQueue._guard:
            self.q = MemoryQueue._queues.setdefault(name, _q.Queue())
            self.dlq = MemoryQueue._queues.setdefault(name + "/$deadletter", _q.Queue())

    def send(self, body: dict, message_id: str | None = None) -> None:
        self.q.put(Message(json.loads(json.dumps(body)), message_id or uuid.uuid4().hex))

    def receive(self, max_wait_s: float = 5, max_messages: int = 1) -> list[Message]:
        try:
            return [self.q.get(timeout=max_wait_s)]
        except _q.Empty:
            return []

    def complete(self, m: Message) -> None:
        pass

    def abandon(self, m: Message) -> None:
        m.delivery_count += 1
        (self.dlq if m.delivery_count > MAX_DELIVERY else self.q).put(m)

    def dead_letter(self, m: Message, reason: str, detail: str = "") -> None:
        m.body["_dead_letter_reason"] = reason
        self.dlq.put(m)

    def close(self) -> None:
        pass

    @classmethod
    def reset(cls) -> None:
        with cls._guard:
            cls._queues.clear()


def open_queue(name: str, **kw):
    return ServiceBusQueue(name, **kw) if backend() == "servicebus" else MemoryQueue(name, **kw)
