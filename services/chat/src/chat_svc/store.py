"""What chat-svc stores, and the storage contract.

The interesting idea here is the per-conversation sequence number. Every message in a
conversation gets the next whole number: 1, 2, 3 ... with no gaps. That one number
then answers most chat questions with plain arithmetic:

    sync after reconnect   "give me everything after seq 41"
    unread badge           last_seq - my read_seq          (57 - 52 = 5 unread)
    delivery ticks         message 52 is "read" once the other person's read_seq >= 52

A receipt is just two such numbers per person per conversation ("delivered up to",
"read up to"), so marking 50 messages read is one write, not 50.

`MemoryStore` keeps everything in dicts for unit tests. `ScyllaStore` (scylla.py) is
the real one; both must pass the same contract tests.
"""

import asyncio
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal, Protocol

ConversationKind = Literal["direct"]  # "group" arrives with group-svc


@dataclass(frozen=True)
class Conversation:
    id: uuid.UUID
    kind: ConversationKind
    members: frozenset[uuid.UUID]
    created_at: datetime
    last_seq: int = 0


@dataclass(frozen=True)
class Message:
    conversation_id: uuid.UUID
    seq: int
    sender_id: uuid.UUID
    client_msg_id: str
    body: str
    created_at: datetime


@dataclass(frozen=True)
class Receipt:
    conversation_id: uuid.UUID
    user_id: uuid.UUID
    delivered_seq: int = 0
    read_seq: int = 0


class DuplicateInFlight(Exception):
    """The same client_msg_id is being stored by another request right now."""


class ChatStore(Protocol):
    async def create_conversation(self, conv: Conversation) -> Conversation:
        """Store `conv` unless it exists; return what is stored. Safe to repeat."""

    async def get_conversation(self, conversation_id: uuid.UUID) -> Conversation | None: ...

    async def conversation_ids_for(self, user_id: uuid.UUID) -> list[uuid.UUID]: ...

    async def append_message(
        self,
        conversation_id: uuid.UUID,
        sender_id: uuid.UUID,
        client_msg_id: str,
        body: str,
        now: datetime,
    ) -> tuple[Message, bool]:
        """Store a message with the next seq. Returns (message, created). Sending the
        same client_msg_id again returns the stored message with created=False, so a
        retried request never makes a duplicate."""

    async def get_message(self, conversation_id: uuid.UUID, seq: int) -> Message | None: ...

    async def messages_before(
        self, conversation_id: uuid.UUID, before_seq: int, limit: int
    ) -> list[Message]:
        """Messages with seq < before_seq, newest first (scrolling up)."""

    async def messages_after(
        self, conversation_id: uuid.UUID, after_seq: int, until_seq: int, limit: int
    ) -> list[Message]:
        """Messages with after_seq < seq <= until_seq, oldest first (catching up)."""

    async def receipts(self, conversation_id: uuid.UUID) -> list[Receipt]: ...

    async def advance_receipt(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID, delivered_seq: int, read_seq: int
    ) -> Receipt:
        """Move this member's watermarks forward (never back); return the new state."""

    async def ping(self) -> None: ...

    async def close(self) -> None: ...


@dataclass
class MemoryStore:
    """In-process store for tests. Same behaviour as ScyllaStore, no database."""

    conversations: dict[uuid.UUID, Conversation] = field(default_factory=dict)
    messages: dict[uuid.UUID, dict[int, Message]] = field(default_factory=dict)
    dedup: dict[tuple[uuid.UUID, uuid.UUID, str], int] = field(default_factory=dict)
    receipt_rows: dict[tuple[uuid.UUID, uuid.UUID], Receipt] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def create_conversation(self, conv: Conversation) -> Conversation:
        async with self.lock:
            stored = self.conversations.setdefault(conv.id, conv)
            self.messages.setdefault(conv.id, {})
            for member in stored.members:
                self.receipt_rows.setdefault((conv.id, member), Receipt(conv.id, member))
            return stored

    async def get_conversation(self, conversation_id: uuid.UUID) -> Conversation | None:
        return self.conversations.get(conversation_id)

    async def conversation_ids_for(self, user_id: uuid.UUID) -> list[uuid.UUID]:
        return [c.id for c in self.conversations.values() if user_id in c.members]

    async def append_message(
        self,
        conversation_id: uuid.UUID,
        sender_id: uuid.UUID,
        client_msg_id: str,
        body: str,
        now: datetime,
    ) -> tuple[Message, bool]:
        async with self.lock:
            key = (conversation_id, sender_id, client_msg_id)
            if key in self.dedup:
                return self.messages[conversation_id][self.dedup[key]], False
            conv = self.conversations[conversation_id]
            seq = conv.last_seq + 1
            self.conversations[conversation_id] = replace(conv, last_seq=seq)
            msg = Message(conversation_id, seq, sender_id, client_msg_id, body, now)
            self.messages[conversation_id][seq] = msg
            self.dedup[key] = seq
            return msg, True

    async def get_message(self, conversation_id: uuid.UUID, seq: int) -> Message | None:
        return self.messages.get(conversation_id, {}).get(seq)

    async def messages_before(
        self, conversation_id: uuid.UUID, before_seq: int, limit: int
    ) -> list[Message]:
        rows = self.messages.get(conversation_id, {})
        seqs = sorted((s for s in rows if s < before_seq), reverse=True)[:limit]
        return [rows[s] for s in seqs]

    async def messages_after(
        self, conversation_id: uuid.UUID, after_seq: int, until_seq: int, limit: int
    ) -> list[Message]:
        rows = self.messages.get(conversation_id, {})
        seqs = sorted(s for s in rows if after_seq < s <= until_seq)[:limit]
        return [rows[s] for s in seqs]

    async def receipts(self, conversation_id: uuid.UUID) -> list[Receipt]:
        return [r for (cid, _), r in self.receipt_rows.items() if cid == conversation_id]

    async def advance_receipt(
        self, conversation_id: uuid.UUID, user_id: uuid.UUID, delivered_seq: int, read_seq: int
    ) -> Receipt:
        async with self.lock:
            cur = self.receipt_rows.get(
                (conversation_id, user_id), Receipt(conversation_id, user_id)
            )
            new = replace(
                cur,
                delivered_seq=max(cur.delivered_seq, delivered_seq),
                read_seq=max(cur.read_seq, read_seq),
            )
            self.receipt_rows[(conversation_id, user_id)] = new
            return new

    async def ping(self) -> None:
        return None

    async def close(self) -> None:
        return None
