"""The storage contract. Every test runs on MemoryStore, and on ScyllaStore too when
TEST_SCYLLA_HOSTS is set, so the fake used by the API tests can't drift from the
real database."""

import asyncio
import os
import uuid
from datetime import UTC, datetime

import pytest

from chat_svc.store import Conversation, MemoryStore

SCYLLA = os.getenv("TEST_SCYLLA_HOSTS")


@pytest.fixture(params=["memory", "scylla"])
async def chat_store(request):
    if request.param == "memory":
        yield MemoryStore()
        return
    if not SCYLLA:
        pytest.skip("set TEST_SCYLLA_HOSTS to run against ScyllaDB")
    from chat_svc.scylla import ScyllaStore

    s = await ScyllaStore.connect(SCYLLA.split(","), 9042, "chat_test")
    yield s
    await s.close()


def now() -> datetime:
    # Scylla stores milliseconds; trim so round-trips compare equal.
    t = datetime.now(UTC)
    return t.replace(microsecond=t.microsecond // 1000 * 1000)


async def new_conv(store) -> Conversation:
    a, b = uuid.uuid4(), uuid.uuid4()
    return await store.create_conversation(
        Conversation(uuid.uuid4(), "direct", frozenset({a, b}), now())
    )


async def test_create_is_idempotent_and_indexed_per_member(chat_store):
    conv = await new_conv(chat_store)
    again = await chat_store.create_conversation(conv)
    assert again.id == conv.id and again.members == conv.members and again.last_seq == 0
    for member in conv.members:
        assert conv.id in await chat_store.conversation_ids_for(member)
    receipts = await chat_store.receipts(conv.id)
    assert {(r.user_id, r.delivered_seq, r.read_seq) for r in receipts} == {
        (m, 0, 0) for m in conv.members
    }


async def test_concurrent_sends_get_unique_gapless_seqs(chat_store):
    conv = await new_conv(chat_store)
    sender = next(iter(conv.members))
    results = await asyncio.gather(
        *(chat_store.append_message(conv.id, sender, f"c-{i}", f"m{i}", now()) for i in range(20))
    )
    assert sorted(m.seq for m, _ in results) == list(range(1, 21))
    assert (await chat_store.get_conversation(conv.id)).last_seq == 20


async def test_same_client_msg_id_returns_the_stored_message(chat_store):
    conv = await new_conv(chat_store)
    sender = next(iter(conv.members))
    first, created = await chat_store.append_message(conv.id, sender, "abc12345", "hi", now())
    again, created_again = await chat_store.append_message(conv.id, sender, "abc12345", "hi", now())
    assert (created, created_again) == (True, False)
    assert again == first


async def test_paging_crosses_buckets(chat_store, monkeypatch):
    # Shrink buckets to 3 messages so a short conversation spans several partitions.
    import chat_svc.scylla as scylla

    monkeypatch.setattr(scylla, "BUCKET_SIZE", 3)
    conv = await new_conv(chat_store)
    sender = next(iter(conv.members))
    for i in range(1, 11):
        await chat_store.append_message(conv.id, sender, f"cid-{i:04}", f"m{i}", now())

    newest = await chat_store.messages_before(conv.id, 11, 4)
    assert [m.seq for m in newest] == [10, 9, 8, 7]
    older = await chat_store.messages_before(conv.id, 7, 100)
    assert [m.seq for m in older] == [6, 5, 4, 3, 2, 1]
    after = await chat_store.messages_after(conv.id, 2, 10, 5)
    assert [m.seq for m in after] == [3, 4, 5, 6, 7]
    assert (await chat_store.get_message(conv.id, 5)).body == "m5"


async def test_receipts_only_move_forward(chat_store):
    conv = await new_conv(chat_store)
    who = next(iter(conv.members))
    r = await chat_store.advance_receipt(conv.id, who, 5, 3)
    assert (r.delivered_seq, r.read_seq) == (5, 3)
    r = await chat_store.advance_receipt(conv.id, who, 2, 1)  # late and older: ignored
    assert (r.delivered_seq, r.read_seq) == (5, 3)
    r = await chat_store.advance_receipt(conv.id, who, 0, 4)
    assert (r.delivered_seq, r.read_seq) == (5, 4)
