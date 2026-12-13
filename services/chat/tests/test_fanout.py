import json

import cp_realtime
from chat_svc.fanout import handle


async def test_event_reaches_online_members_without_the_to_list(redis, asha, ben):
    await cp_realtime.register(redis, asha.id, "laptop", "gw-1")  # Ben is offline
    pubsub = redis.pubsub()
    await pubsub.subscribe(cp_realtime.gateway_channel("gw-1"))
    await pubsub.get_message(timeout=1)

    event = {
        "type": "message.created",
        "conversation_id": "c1",
        "to": [str(asha.id), str(ben.id)],
        "message": {"seq": 1, "body": "hi"},
    }
    assert await handle(redis, event) == 1

    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=2)
    data = json.loads(msg["data"])
    assert data["users"] == [str(asha.id)]
    assert "to" not in data["event"]  # the recipient list stays server-side
    assert data["event"]["message"]["body"] == "hi"
    await pubsub.aclose()
