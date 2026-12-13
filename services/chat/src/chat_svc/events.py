"""Chat events, published to Kafka after each write.

chat-svc never talks to WebSockets itself. It stores the message, then publishes one
event. chat-fanout reads the event and pushes it to whoever is online. Splitting it
this way means a slow or offline recipient can never slow down sending, and later
consumers (push notifications, search indexing, Phase 2+) just subscribe to the
same topic.

Every event names who should get it:

    {"type": "message.created", "conversation_id": "...", "to": ["asha", "ben"],
     "message": {"seq": 42, "sender_id": "asha", "body": "hi", ...}}

The Kafka key is the conversation id, so all events of one conversation land in
one partition and are consumed in the order they were written.
"""

import json
import logging
from typing import Any, Protocol

log = logging.getLogger("chat.events")


class EventBus(Protocol):
    async def publish(self, key: str, event: dict[str, Any]) -> None: ...

    async def close(self) -> None: ...


class MemoryBus:
    """Collects events in a list, for tests."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def publish(self, key: str, event: dict[str, Any]) -> None:
        self.events.append(event)

    async def close(self) -> None:
        return None

    def of_type(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["type"] == kind]


class KafkaBus:
    def __init__(self, producer: Any, topic: str) -> None:
        self.producer = producer
        self.topic = topic

    @classmethod
    async def start(cls, bootstrap: str, topic: str) -> "KafkaBus":
        from aiokafka import AIOKafkaProducer

        # acks="all": the event is on every in-sync replica before we call it sent.
        # enable_idempotence: a retried send can't be written twice.
        producer = AIOKafkaProducer(
            bootstrap_servers=bootstrap,
            acks="all",
            enable_idempotence=True,
            linger_ms=5,
        )
        await producer.start()
        return cls(producer, topic)

    async def publish(self, key: str, event: dict[str, Any]) -> None:
        value = json.dumps(event, default=str).encode()
        await self.producer.send_and_wait(self.topic, value, key=key.encode())

    async def close(self) -> None:
        await self.producer.stop()


async def publish_safely(bus: EventBus, key: str, event: dict[str, Any]) -> bool:
    """Publish, but never fail the request over it: the data is already stored, and
    clients that miss the live event pick it up when they next sync. Phase 2 swaps
    this for a transactional outbox, so a Kafka outage can't drop events at all."""
    try:
        await bus.publish(key, event)
        return True
    except Exception:
        log.exception("event_publish_failed", extra={"extra_fields": {"type": event["type"]}})
        return False
