import uuid

from conftest import Person

from chat_svc.api import direct_conversation_id
from cp_common import mark_devices_revoked


async def start(client, me, peer) -> dict:
    r = await client.post("/chat/conversations", json={"peer_id": str(peer.id)}, headers=me.headers)
    assert r.status_code in (200, 201), r.text
    return r.json()


async def send(client, me, cid: str, body: str, client_msg_id: str | None = None):
    return await client.post(
        f"/chat/conversations/{cid}/messages",
        json={"client_msg_id": client_msg_id or uuid.uuid4().hex, "body": body},
        headers=me.headers,
    )


async def test_direct_conversation_is_the_same_from_both_sides(client, bus, asha, ben):
    r = await client.post(
        "/chat/conversations", json={"peer_id": str(ben.id)}, headers=asha.headers
    )
    assert r.status_code == 201
    conv = r.json()
    assert conv["id"] == str(direct_conversation_id(asha.id, ben.id))
    assert sorted(conv["members"]) == sorted([str(asha.id), str(ben.id)])

    again = await client.post(
        "/chat/conversations", json={"peer_id": str(asha.id)}, headers=ben.headers
    )
    assert again.status_code == 200  # Ben opening it finds the same conversation
    assert again.json()["id"] == conv["id"]
    assert len(bus.of_type("conversation.created")) == 1


async def test_cannot_chat_with_yourself(client, asha):
    r = await client.post(
        "/chat/conversations", json={"peer_id": str(asha.id)}, headers=asha.headers
    )
    assert r.status_code == 422


async def test_messages_get_gapless_seqs_and_events(client, bus, asha, ben):
    cid = (await start(client, asha, ben))["id"]
    first = await send(client, asha, cid, "hi Ben")
    second = await send(client, ben, cid, "hey!")
    assert first.status_code == second.status_code == 201
    assert [first.json()["seq"], second.json()["seq"]] == [1, 2]

    created = bus.of_type("message.created")
    assert [e["message"]["body"] for e in created] == ["hi Ben", "hey!"]
    assert sorted(created[0]["to"]) == sorted([str(asha.id), str(ben.id)])


async def test_retried_send_is_not_duplicated(client, bus, asha, ben):
    cid = (await start(client, asha, ben))["id"]
    r1 = await send(client, asha, cid, "only once", client_msg_id="retry-me-123")
    r2 = await send(client, asha, cid, "only once", client_msg_id="retry-me-123")
    assert (r1.status_code, r2.status_code) == (201, 200)
    assert r1.json()["seq"] == r2.json()["seq"] == 1
    assert len(bus.of_type("message.created")) == 1


async def test_outsiders_cannot_see_or_post(client, asha, ben):
    cid = (await start(client, asha, ben))["id"]
    eve = Person("Eve")
    assert (
        await client.get(f"/chat/conversations/{cid}/messages", headers=eve.headers)
    ).status_code == 404
    assert (await send(client, eve, cid, "let me in")).status_code == 404
    assert (await client.get("/chat/conversations", headers={})).status_code == 401


async def test_history_paging_both_ways(client, asha, ben):
    cid = (await start(client, asha, ben))["id"]
    for i in range(1, 8):
        await send(client, asha, cid, f"m{i}")

    page = (
        await client.get(f"/chat/conversations/{cid}/messages?limit=3", headers=ben.headers)
    ).json()
    assert [m["seq"] for m in page["messages"]] == [7, 6, 5] and page["has_more"]
    older = (
        await client.get(
            f"/chat/conversations/{cid}/messages?before=5&limit=10", headers=ben.headers
        )
    ).json()
    assert [m["seq"] for m in older["messages"]] == [4, 3, 2, 1] and not older["has_more"]

    # Ben was offline after seq 4: catch up, oldest first.
    newer = (
        await client.get(f"/chat/conversations/{cid}/messages?after=4", headers=ben.headers)
    ).json()
    assert [m["seq"] for m in newer["messages"]] == [5, 6, 7] and not newer["has_more"]


async def test_receipts_unread_and_ticks(client, bus, asha, ben):
    cid = (await start(client, asha, ben))["id"]
    for i in range(3):
        await send(client, asha, cid, f"m{i}")

    convs = (await client.get("/chat/conversations", headers=ben.headers)).json()
    assert convs[0]["unread"] == 3
    assert convs[0]["last_message"]["body"] == "m2"

    # Ben's phone receives them: delivered (two grey ticks for Asha).
    r = await client.post(
        f"/chat/conversations/{cid}/receipts",
        json={"status": "delivered", "up_to": 3},
        headers=ben.headers,
    )
    assert r.json() == {"user_id": str(ben.id), "delivered_seq": 3, "read_seq": 0}

    # Ben opens the chat: read (blue ticks). Read implies delivered.
    r = await client.post(
        f"/chat/conversations/{cid}/receipts",
        json={"status": "read", "up_to": 2},
        headers=ben.headers,
    )
    assert r.json()["read_seq"] == 2
    # A late, older receipt can't move the watermark back.
    r = await client.post(
        f"/chat/conversations/{cid}/receipts",
        json={"status": "read", "up_to": 1},
        headers=ben.headers,
    )
    assert r.json()["read_seq"] == 2
    # Marking past the end is clamped to the last message.
    r = await client.post(
        f"/chat/conversations/{cid}/receipts",
        json={"status": "read", "up_to": 99},
        headers=ben.headers,
    )
    assert r.json()["read_seq"] == 3

    convs = (await client.get("/chat/conversations", headers=ben.headers)).json()
    assert convs[0]["unread"] == 0
    ben_receipts = [
        e["receipt"]
        for e in bus.of_type("receipt.updated")
        if e["receipt"]["user_id"] == str(ben.id)
    ]
    assert [(r["delivered_seq"], r["read_seq"]) for r in ben_receipts] == [(3, 0), (3, 2), (3, 3)]


async def test_sending_marks_earlier_messages_read(client, asha, ben):
    cid = (await start(client, asha, ben))["id"]
    await send(client, asha, cid, "question?")
    await send(client, ben, cid, "answer")
    convs = (await client.get("/chat/conversations", headers=ben.headers)).json()
    assert convs[0]["unread"] == 0


async def test_conversation_list_is_newest_first(client, asha, ben):
    cara = Person("Cara")
    c1 = (await start(client, asha, ben))["id"]
    c2 = (await start(client, asha, cara))["id"]
    await send(client, asha, c2, "to cara")
    await send(client, asha, c1, "to ben")
    ids = [c["id"] for c in (await client.get("/chat/conversations", headers=asha.headers)).json()]
    assert ids == [c1, c2]


async def test_revoked_device_is_refused(client, redis, asha, ben):
    await mark_devices_revoked(redis, [asha.device_id], ttl_s=60)
    r = await client.post(
        "/chat/conversations", json={"peer_id": str(ben.id)}, headers=asha.headers
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "device_revoked"
