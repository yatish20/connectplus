"""chat-fanout: Kafka -> the WebSocket gateways.

Reads every chat event and pushes it to the recipients' open sockets:

    chat.events (Kafka)  ->  this worker  ->  Redis channel ws:gw:<id>  ->  ws-gateway  ->  browser

Run it with `python -m chat_svc.fanout`. Several copies can run side by side: they
share the consumer group "chat-fanout", so Kafka splits the partitions between them.
"""

import asyncio
import json
import logging
from typing import Any

from redis.asyncio import Redis

import cp_realtime
from chat_svc.settings import Settings, get_settings
from cp_common import configure_logging

log = logging.getLogger("chat.fanout")
GROUP_ID = "chat-fanout"


async def handle(redis: Redis, event: dict[str, Any]) -> int:
    """Push one event. `to` says who gets it and is not sent on to clients."""
    to = event.get("to") or []
    payload = {k: v for k, v in event.items() if k != "to"}
    return await cp_realtime.push(redis, to, payload)


async def run(settings: Settings) -> None:
    from aiokafka import AIOKafkaConsumer

    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    consumer = AIOKafkaConsumer(
        settings.events_topic,
        bootstrap_servers=settings.kafka_bootstrap,
        group_id=GROUP_ID,
        # A fan-out worker starting fresh only cares about new events: anything older
        # is already in the database and clients fetch it when they sync.
        auto_offset_reset="latest",
        enable_auto_commit=True,
        # How long the broker may hold a fetch open waiting for data. The default
        # (500ms) adds up to half a second to every chat message; chat wants it small.
        fetch_max_wait_ms=20,
    )
    await consumer.start()
    log.info("fanout_started", extra={"extra_fields": {"topic": settings.events_topic}})
    try:
        async for record in consumer:
            try:
                event = json.loads(record.value)
                gateways = await handle(redis, event)
                log.info(
                    "event_pushed",
                    extra={"extra_fields": {"type": event.get("type"), "gateways": gateways}},
                )
            except Exception:
                # One bad event must not stop the stream. Live delivery is best effort;
                # the data itself is safe in Scylla.
                log.exception("event_push_failed")
    finally:
        await consumer.stop()
        await redis.aclose()


def main() -> None:
    settings = get_settings()
    configure_logging("chat-fanout", settings.log_level)
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
