"""One-shot setup: create the Scylla keyspace and tables, and the Kafka topic.

Runs as the chat-migrate container before chat-svc starts (like auth-migrate runs
Alembic). Everything is "create if missing", so it is safe to run again.

    python -m chat_svc.setup
"""

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from chat_svc.scylla import ScyllaStore
from chat_svc.settings import Settings, get_settings
from cp_common import configure_logging

log = logging.getLogger("chat.setup")


async def _retry(what: str, fn: Callable[[], Awaitable[None]], timeout_s: float = 180) -> None:
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            return await fn()
        except Exception as exc:
            if time.monotonic() > deadline:
                raise
            log.info("waiting", extra={"extra_fields": {"for": what, "error": repr(exc)}})
            await asyncio.sleep(3)


async def create_topic(settings: Settings) -> None:
    from aiokafka.admin import AIOKafkaAdminClient, NewTopic
    from aiokafka.errors import TopicAlreadyExistsError

    admin = AIOKafkaAdminClient(bootstrap_servers=settings.kafka_bootstrap)
    await admin.start()
    try:
        topic = NewTopic(
            settings.events_topic, num_partitions=settings.events_partitions, replication_factor=1
        )
        try:
            await admin.create_topics([topic])
        except TopicAlreadyExistsError:
            pass
    finally:
        await admin.close()


async def setup(settings: Settings) -> None:
    async def scylla() -> None:
        store = await ScyllaStore.connect(
            settings.scylla_contact_points,
            settings.scylla_port,
            settings.scylla_keyspace,
            settings.scylla_replication,
        )
        await store.close()

    await _retry("scylla", scylla)
    log.info("scylla_schema_ready", extra={"extra_fields": {"keyspace": settings.scylla_keyspace}})
    await _retry("kafka", lambda: create_topic(settings))
    log.info("kafka_topic_ready", extra={"extra_fields": {"topic": settings.events_topic}})


def main() -> None:
    settings = get_settings()
    configure_logging("chat-setup", settings.log_level)
    asyncio.run(setup(settings))


if __name__ == "__main__":
    main()
