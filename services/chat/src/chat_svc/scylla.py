"""ChatStore on ScyllaDB.

Tables (the partition key is in double brackets: rows sharing it live together on
one node and are read in one go):

    conversations       ((id))                         kind, members, last_seq
    messages            ((conversation_id, bucket)), seq DESC
    message_dedup       ((conversation_id, sender_id, client_msg_id))   seq   (expires)
    user_conversations  ((user_id)), conversation_id
    receipts            ((conversation_id)), user_id   delivered_seq, read_seq

Messages are split into buckets of 1000 (seq 1-999 -> bucket 0, 1000-1999 -> 1 ...)
so no partition grows without limit, however long a conversation runs. Paging
backwards walks buckets from newest to oldest.

Handing out seq numbers uses a lightweight transaction (compare-and-set):
    UPDATE conversations SET last_seq = 42 WHERE id = ? IF last_seq = 41
If two senders race, one wins 42 and the other retries and gets 43. Slower than a
plain write (a few ms of Paxos), but it never hands out the same number twice.
"""

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from cassandra import ConsistencyLevel
from cassandra.cluster import EXEC_PROFILE_DEFAULT, Cluster, ExecutionProfile, ResponseFuture
from cassandra.policies import DCAwareRoundRobinPolicy, TokenAwarePolicy
from cassandra.query import dict_factory

from chat_svc.store import Conversation, DuplicateInFlight, Message, Receipt

log = logging.getLogger("chat.scylla")

BUCKET_SIZE = 1000
DEDUP_CLAIM_TTL_S = 30  # a claim whose request died frees itself after this
DEDUP_TTL_S = 7 * 24 * 3600  # how long a retried send is recognised as a duplicate
MAX_CAS_RETRIES = 50


def bucket_of(seq: int) -> int:
    return seq // BUCKET_SIZE


def schema(keyspace: str, replication: int) -> list[str]:
    return [
        # Tablets (Scylla 6's new data distribution) don't support lightweight
        # transactions yet, and the seq counter needs them.
        f"""CREATE KEYSPACE IF NOT EXISTS {keyspace}
            WITH replication = {{'class': 'NetworkTopologyStrategy',
                                 'replication_factor': {replication}}}
            AND tablets = {{'enabled': false}}""",
        f"""CREATE TABLE IF NOT EXISTS {keyspace}.conversations (
            id uuid PRIMARY KEY,
            kind text,
            members set<uuid>,
            created_at timestamp,
            last_seq bigint)""",
        f"""CREATE TABLE IF NOT EXISTS {keyspace}.messages (
            conversation_id uuid,
            bucket int,
            seq bigint,
            sender_id uuid,
            client_msg_id text,
            body text,
            created_at timestamp,
            PRIMARY KEY ((conversation_id, bucket), seq))
            WITH CLUSTERING ORDER BY (seq DESC)""",
        f"""CREATE TABLE IF NOT EXISTS {keyspace}.message_dedup (
            conversation_id uuid,
            sender_id uuid,
            client_msg_id text,
            seq bigint,
            PRIMARY KEY ((conversation_id, sender_id, client_msg_id)))""",
        f"""CREATE TABLE IF NOT EXISTS {keyspace}.user_conversations (
            user_id uuid,
            conversation_id uuid,
            PRIMARY KEY (user_id, conversation_id))""",
        f"""CREATE TABLE IF NOT EXISTS {keyspace}.receipts (
            conversation_id uuid,
            user_id uuid,
            delivered_seq bigint,
            read_seq bigint,
            PRIMARY KEY (conversation_id, user_id))""",
    ]


QUERIES = {
    "conv_insert": "INSERT INTO conversations (id, kind, members, created_at, last_seq) "
    "VALUES (?, ?, ?, ?, 0) IF NOT EXISTS",
    "conv_get": "SELECT id, kind, members, created_at, last_seq FROM conversations WHERE id = ?",
    "conv_cas": "UPDATE conversations SET last_seq = ? WHERE id = ? IF last_seq = ?",
    "user_conv_insert": "INSERT INTO user_conversations (user_id, conversation_id) VALUES (?, ?)",
    "user_conv_list": "SELECT conversation_id FROM user_conversations WHERE user_id = ?",
    "receipt_init": "INSERT INTO receipts (conversation_id, user_id, delivered_seq, read_seq) "
    "VALUES (?, ?, 0, 0) IF NOT EXISTS",
    "receipt_delivered": "UPDATE receipts SET delivered_seq = ? "
    "WHERE conversation_id = ? AND user_id = ? IF delivered_seq < ?",
    "receipt_read": "UPDATE receipts SET read_seq = ? "
    "WHERE conversation_id = ? AND user_id = ? IF read_seq < ?",
    "receipt_get": "SELECT conversation_id, user_id, delivered_seq, read_seq FROM receipts "
    "WHERE conversation_id = ? AND user_id = ?",
    "receipt_list": "SELECT conversation_id, user_id, delivered_seq, read_seq FROM receipts "
    "WHERE conversation_id = ?",
    "dedup_claim": "INSERT INTO message_dedup (conversation_id, sender_id, client_msg_id, seq) "
    f"VALUES (?, ?, ?, 0) IF NOT EXISTS USING TTL {DEDUP_CLAIM_TTL_S}",
    "dedup_set": f"UPDATE message_dedup USING TTL {DEDUP_TTL_S} SET seq = ? "
    "WHERE conversation_id = ? AND sender_id = ? AND client_msg_id = ?",
    "msg_insert": "INSERT INTO messages "
    "(conversation_id, bucket, seq, sender_id, client_msg_id, body, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)",
    "msg_get": "SELECT * FROM messages WHERE conversation_id = ? AND bucket = ? AND seq = ?",
    "msg_before": "SELECT * FROM messages WHERE conversation_id = ? AND bucket = ? "
    "AND seq < ? LIMIT ?",
    "msg_after": "SELECT * FROM messages WHERE conversation_id = ? AND bucket = ? "
    "AND seq > ? AND seq <= ? ORDER BY seq ASC LIMIT ?",
}


def _aio(rf: ResponseFuture) -> "asyncio.Future[list[dict[str, Any]]]":
    """Turn the driver's callback-style future into an awaitable."""
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[list[dict[str, Any]]] = loop.create_future()

    def ok(rows: list[dict[str, Any]]) -> None:
        loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(list(rows or [])))

    def err(exc: BaseException) -> None:
        loop.call_soon_threadsafe(lambda: fut.done() or fut.set_exception(exc))

    rf.add_callbacks(ok, err)
    return fut


def _utc(dt: datetime) -> datetime:
    # Scylla keeps timestamps as UTC milliseconds and returns them without a timezone.
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _message(row: dict[str, Any]) -> Message:
    return Message(
        conversation_id=row["conversation_id"],
        seq=row["seq"],
        sender_id=row["sender_id"],
        client_msg_id=row["client_msg_id"],
        body=row["body"],
        created_at=_utc(row["created_at"]),
    )


def _receipt(row: dict[str, Any]) -> Receipt:
    return Receipt(
        row["conversation_id"], row["user_id"], row["delivered_seq"] or 0, row["read_seq"] or 0
    )


class ScyllaStore:
    def __init__(self, cluster: Cluster, session: Any, prepared: dict[str, Any]) -> None:
        self.cluster = cluster
        self.session = session
        self.q = prepared

    @classmethod
    async def connect(
        cls, hosts: list[str], port: int, keyspace: str, replication: int = 1
    ) -> "ScyllaStore":
        def _connect() -> "ScyllaStore":
            profile = ExecutionProfile(
                consistency_level=ConsistencyLevel.LOCAL_QUORUM,
                serial_consistency_level=ConsistencyLevel.LOCAL_SERIAL,
                row_factory=dict_factory,
                # Send each query straight to a node that owns its partition.
                load_balancing_policy=TokenAwarePolicy(DCAwareRoundRobinPolicy()),
                request_timeout=10,
            )
            cluster = Cluster(
                hosts,
                port=port,
                protocol_version=4,  # what Scylla speaks; skips a downgrade round-trip
                execution_profiles={EXEC_PROFILE_DEFAULT: profile},
            )
            session = cluster.connect()
            for stmt in schema(keyspace, replication):
                session.execute(stmt)
            session.set_keyspace(keyspace)
            prepared = {name: session.prepare(cql) for name, cql in QUERIES.items()}
            return cls(cluster, session, prepared)

        return await asyncio.to_thread(_connect)

    async def _run(self, name: str, *params: Any) -> list[dict[str, Any]]:
        return await _aio(self.session.execute_async(self.q[name], params))

    # ---------- conversations ----------

    async def create_conversation(self, conv: Conversation) -> Conversation:
        await self._run("conv_insert", conv.id, conv.kind, set(conv.members), conv.created_at)
        stored = await self.get_conversation(conv.id)
        assert stored is not None
        # Repeat-safe, so a create that died half-way is finished by the next call.
        await asyncio.gather(
            *(self._run("user_conv_insert", m, conv.id) for m in stored.members),
            *(self._run("receipt_init", conv.id, m) for m in stored.members),
        )
        return stored

    async def get_conversation(self, conversation_id: uuid.UUID) -> Conversation | None:
        rows = await self._run("conv_get", conversation_id)
        if not rows:
            return None
        r = rows[0]
        return Conversation(
            id=r["id"],
            kind=r["kind"],
            members=frozenset(r["members"] or ()),
            created_at=_utc(r["created_at"]),
            last_seq=r["last_seq"] or 0,
        )

    async def conversation_ids_for(self, user_id: uuid.UUID) -> list[uuid.UUID]:
        return [r["conversation_id"] for r in await self._run("user_conv_list", user_id)]

    # ---------- messages ----------

    async def _next_seq(self, conversation_id: uuid.UUID) -> int:
        conv = await self.get_conversation(conversation_id)
        if conv is None:
            raise KeyError(conversation_id)
        current = conv.last_seq
        for _ in range(MAX_CAS_RETRIES):
            rows = await self._run("conv_cas", current + 1, conversation_id, current)
            if rows[0]["[applied]"]:
                return current + 1
            current = rows[0]["last_seq"] or 0  # someone else won; try the next one
        raise RuntimeError("seq allocation kept losing races")

    async def append_message(
        self,
        conversation_id: uuid.UUID,
        sender_id: uuid.UUID,
        client_msg_id: str,
        body: str,
        now: datetime,
    ) -> tuple[Message, bool]:
        # 1. Claim the client_msg_id, so a retried request can't store the message twice.
        claim = await self._run("dedup_claim", conversation_id, sender_id, client_msg_id)
        if not claim[0]["[applied]"]:
            seq = claim[0]["seq"] or 0
            if seq == 0:
                raise DuplicateInFlight(client_msg_id)
            stored = await self.get_message(conversation_id, seq)
            if stored is None:
                raise DuplicateInFlight(client_msg_id)
            return stored, False
        # 2. Take the next number, 3. write the message, 4. remember which number it got.
        seq = await self._next_seq(conversation_id)
        msg = Message(conversation_id, seq, sender_id, client_msg_id, body, now)
        await self._run(
            "msg_insert",
            conversation_id,
            bucket_of(seq),
            seq,
            sender_id,
            client_msg_id,
            body,
            now,
        )
        await self._run("dedup_set", seq, conversation_id, sender_id, client_msg_id)
        return msg, True

    async def get_message(self, conversation_id: uuid.UUID, seq: int) -> Message | None:
        rows = await self._run("msg_get", conversation_id, bucket_of(seq), seq)
        return _message(rows[0]) if rows else None

    async def messages_before(
        self, conversation_id: uuid.UUID, before_seq: int, limit: int
    ) -> list[Message]:
        out: list[Message] = []
        bucket = bucket_of(max(before_seq - 1, 0))
        while bucket >= 0 and len(out) < limit:
            rows = await self._run(
                "msg_before", conversation_id, bucket, before_seq, limit - len(out)
            )
            out.extend(_message(r) for r in rows)
            bucket -= 1
        return out

    async def messages_after(
        self, conversation_id: uuid.UUID, after_seq: int, until_seq: int, limit: int
    ) -> list[Message]:
        out: list[Message] = []
        bucket = bucket_of(after_seq + 1)
        while bucket <= bucket_of(until_seq) and len(out) < limit:
            rows = await self._run(
                "msg_after", conversation_id, bucket, after_seq, until_seq, limit - len(out)
            )
            out.extend(_message(r) for r in rows)
            bucket += 1
        return out

    # ---------- receipts ----------

    async def receipts(self, conversation_id: uuid.UUID) -> list[Receipt]:
        return [_receipt(r) for r in await self._run("receipt_list", conversation_id)]

    async def advance_receipt(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID, delivered_seq: int, read_seq: int
    ) -> Receipt:
        # Conditional updates only ever move a watermark forward, so a late "delivered 40"
        # can't undo an earlier "read 45".
        if delivered_seq > 0:
            await self._run(
                "receipt_delivered", delivered_seq, conversation_id, user_id, delivered_seq
            )
        if read_seq > 0:
            await self._run("receipt_read", read_seq, conversation_id, user_id, read_seq)
        rows = await self._run("receipt_get", conversation_id, user_id)
        return _receipt(rows[0]) if rows else Receipt(conversation_id, user_id)

    async def ping(self) -> None:
        await _aio(self.session.execute_async("SELECT now() FROM system.local"))

    async def close(self) -> None:
        await asyncio.to_thread(self.cluster.shutdown)
