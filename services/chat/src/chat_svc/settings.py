from functools import lru_cache

from cp_common import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "chat-svc"

    # ScyllaDB: comma-separated contact points. RF 1 is for one local node; production
    # runs 3 nodes per datacenter with NetworkTopologyStrategy and RF 3.
    scylla_hosts: str = "localhost"
    scylla_port: int = 9042
    scylla_keyspace: str = "chat"
    scylla_replication: int = 1

    # Kafka (Redpanda locally). Every chat event goes to one topic, keyed by
    # conversation id, so the events of one conversation stay in order.
    kafka_bootstrap: str = "localhost:19092"
    events_topic: str = "chat.events"
    events_partitions: int = 6

    max_body_chars: int = 4000
    send_limit_per_min: int = 120  # per client IP
    create_limit_per_min: int = 30

    @property
    def scylla_contact_points(self) -> list[str]:
        return [h.strip() for h in self.scylla_hosts.split(",") if h.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
