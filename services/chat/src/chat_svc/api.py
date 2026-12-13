"""Chat HTTP API. Sending and receipts go over HTTP; WebSockets only carry events
back to clients (see ws-gateway). That keeps auth, rate limits, retries and
idempotency in one familiar place, and the socket layer stays tiny."""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from chat_svc.events import EventBus, publish_safely
from chat_svc.schemas import (
    ConversationOut,
    MessageOut,
    MessagePage,
    ReceiptIn,
    ReceiptOut,
    SendMessageIn,
    StartConversationIn,
)
from chat_svc.settings import get_settings
from chat_svc.store import ChatStore, Conversation, DuplicateInFlight, Receipt
from cp_common import AuthUser, client_ip, current_user
from cp_ratelimit import RateLimit

settings = get_settings()
router = APIRouter(prefix="/chat", tags=["chat"])
require_user = current_user(settings)

send_limit = RateLimit("chat-send", per_minute=settings.send_limit_per_min, key=client_ip)
create_limit = RateLimit("chat-create", per_minute=settings.create_limit_per_min, key=client_ip)

# Fixed namespace: the same two people always get the same direct-conversation id.
DIRECT_NS = uuid.UUID("6f1c3c3e-6a52-4c0e-9d0e-6c1b0f6e7a11")


def direct_conversation_id(a: uuid.UUID, b: uuid.UUID) -> uuid.UUID:
    low, high = sorted((str(a), str(b)))
    return uuid.uuid5(DIRECT_NS, f"direct:{low}:{high}")


def _store(request: Request) -> ChatStore:
    return request.app.state.store


def _bus(request: Request) -> EventBus:
    return request.app.state.bus


def _json(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


async def _member_conversation(store: ChatStore, cid: uuid.UUID, who: AuthUser) -> Conversation:
    conv = await store.get_conversation(cid)
    # 404 rather than 403: outsiders can't even tell the conversation exists.
    if conv is None or who.user_id not in conv.members:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation_not_found")
    return conv


async def _conversation_out(
    store: ChatStore, conv: Conversation, viewer: uuid.UUID
) -> ConversationOut:
    receipts, last = await asyncio.gather(
        store.receipts(conv.id),
        store.get_message(conv.id, conv.last_seq) if conv.last_seq else asyncio.sleep(0),
    )
    mine = next((r for r in receipts if r.user_id == viewer), None)
    return ConversationOut(
        id=conv.id,
        kind=conv.kind,
        members=sorted(conv.members, key=str),
        created_at=conv.created_at,
        last_seq=conv.last_seq,
        last_message=MessageOut.model_validate(last) if last else None,
        unread=max(0, conv.last_seq - (mine.read_seq if mine else 0)),
        receipts=[ReceiptOut.model_validate(r) for r in receipts],
    )


def _receipt_event(conv: Conversation, r: Receipt) -> dict[str, Any]:
    return {
        "type": "receipt.updated",
        "conversation_id": str(conv.id),
        "to": [str(m) for m in conv.members],
        "receipt": _json(ReceiptOut.model_validate(r)),
    }


# ---------- conversations ----------


@router.post(
    "/conversations",
    response_model=ConversationOut,
    dependencies=[Depends(create_limit)],
    responses={201: {"description": "Created"}, 200: {"description": "Already existed"}},
)
async def start_conversation(
    data: StartConversationIn,
    response: Response,
    who: AuthUser = Depends(require_user),
    store: ChatStore = Depends(_store),
    bus: EventBus = Depends(_bus),
) -> ConversationOut:
    """Open (or reopen) the direct conversation with `peer_id`."""
    if data.peer_id == who.user_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "cannot_chat_with_self")
    cid = direct_conversation_id(who.user_id, data.peer_id)
    existed = await store.get_conversation(cid) is not None
    conv = await store.create_conversation(
        Conversation(cid, "direct", frozenset({who.user_id, data.peer_id}), datetime.now(UTC))
    )
    if not existed:
        response.status_code = status.HTTP_201_CREATED
        await publish_safely(
            bus,
            str(cid),
            {
                "type": "conversation.created",
                "conversation_id": str(cid),
                "to": [str(m) for m in conv.members],
            },
        )
    return await _conversation_out(store, conv, who.user_id)


@router.get("/conversations", response_model=list[ConversationOut])
async def list_conversations(
    who: AuthUser = Depends(require_user), store: ChatStore = Depends(_store)
) -> list[ConversationOut]:
    """My conversations, most recent activity first."""
    ids = await store.conversation_ids_for(who.user_id)
    convs = [c for c in await asyncio.gather(*map(store.get_conversation, ids)) if c]
    out = await asyncio.gather(*(_conversation_out(store, c, who.user_id) for c in convs))
    return sorted(
        out,
        key=lambda c: c.last_message.created_at if c.last_message else c.created_at,
        reverse=True,
    )


@router.get("/conversations/{conversation_id}", response_model=ConversationOut)
async def get_conversation(
    conversation_id: uuid.UUID,
    who: AuthUser = Depends(require_user),
    store: ChatStore = Depends(_store),
) -> ConversationOut:
    conv = await _member_conversation(store, conversation_id, who)
    return await _conversation_out(store, conv, who.user_id)


# ---------- messages ----------


@router.get("/conversations/{conversation_id}/messages", response_model=MessagePage)
async def list_messages(
    conversation_id: uuid.UUID,
    before: int | None = Query(default=None, ge=1, description="Older than this seq"),
    after: int | None = Query(default=None, ge=0, description="Newer than this seq"),
    limit: int = Query(default=50, ge=1, le=100),
    who: AuthUser = Depends(require_user),
    store: ChatStore = Depends(_store),
) -> MessagePage:
    """Page through history.

    - no params:   the latest `limit` messages, newest first
    - `before=N`:  older messages (scrolling up), newest first
    - `after=N`:   newer messages (catching up after a reconnect), oldest first
    """
    conv = await _member_conversation(store, conversation_id, who)
    if after is not None:
        msgs = await store.messages_after(conv.id, after, conv.last_seq, limit)
        has_more = bool(msgs) and msgs[-1].seq < conv.last_seq
    else:
        start = min(before or conv.last_seq + 1, conv.last_seq + 1)
        msgs = await store.messages_before(conv.id, start, limit)
        has_more = bool(msgs) and msgs[-1].seq > 1
    return MessagePage(messages=[MessageOut.model_validate(m) for m in msgs], has_more=has_more)


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=MessageOut,
    dependencies=[Depends(send_limit)],
    responses={201: {"description": "Sent"}, 200: {"description": "Already sent (retry)"}},
)
async def send_message(
    conversation_id: uuid.UUID,
    data: SendMessageIn,
    response: Response,
    who: AuthUser = Depends(require_user),
    store: ChatStore = Depends(_store),
    bus: EventBus = Depends(_bus),
) -> MessageOut:
    conv = await _member_conversation(store, conversation_id, who)
    try:
        msg, created = await store.append_message(
            conv.id, who.user_id, data.client_msg_id, data.body, datetime.now(UTC)
        )
    except DuplicateInFlight:
        raise HTTPException(status.HTTP_409_CONFLICT, "send_in_progress") from None
    out = MessageOut.model_validate(msg)
    if not created:
        return out  # a retry: already stored and announced, nothing more to do

    response.status_code = status.HTTP_201_CREATED
    to = [str(m) for m in conv.members]
    await publish_safely(
        bus,
        str(conv.id),
        {
            "type": "message.created",
            "conversation_id": str(conv.id),
            "to": to,
            "message": _json(out),
        },
    )
    # Replying means you've read everything before it.
    mine = await store.advance_receipt(conv.id, who.user_id, msg.seq, msg.seq)
    await publish_safely(bus, str(conv.id), _receipt_event(conv, mine))
    return out


# ---------- receipts ----------


@router.post("/conversations/{conversation_id}/receipts", response_model=ReceiptOut)
async def mark(
    conversation_id: uuid.UUID,
    data: ReceiptIn,
    who: AuthUser = Depends(require_user),
    store: ChatStore = Depends(_store),
    bus: EventBus = Depends(_bus),
) -> ReceiptOut:
    """Mark everything up to `up_to` as delivered (reached a device) or read (seen).
    Read implies delivered. Watermarks only move forward."""
    conv = await _member_conversation(store, conversation_id, who)
    up_to = min(data.up_to, conv.last_seq)
    before = next(
        (r for r in await store.receipts(conv.id) if r.user_id == who.user_id),
        Receipt(conv.id, who.user_id),
    )
    after = await store.advance_receipt(
        conv.id, who.user_id, up_to, up_to if data.status == "read" else 0
    )
    if after != before:
        await publish_safely(bus, str(conv.id), _receipt_event(conv, after))
    return ReceiptOut.model_validate(after)


@router.get("/conversations/{conversation_id}/receipts", response_model=list[ReceiptOut])
async def receipts(
    conversation_id: uuid.UUID,
    who: AuthUser = Depends(require_user),
    store: ChatStore = Depends(_store),
) -> list[ReceiptOut]:
    conv = await _member_conversation(store, conversation_id, who)
    return [ReceiptOut.model_validate(r) for r in await store.receipts(conv.id)]
