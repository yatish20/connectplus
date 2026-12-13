import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StartConversationIn(BaseModel):
    peer_id: uuid.UUID


class SendMessageIn(BaseModel):
    # Made by the client before sending (a UUID). Lets it show the message straight
    # away, match the server's copy when it arrives, and retry safely.
    client_msg_id: str = Field(min_length=8, max_length=64)
    body: str = Field(min_length=1, max_length=4000)

    @field_validator("body")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("empty message")
        return v


class ReceiptIn(BaseModel):
    status: Literal["delivered", "read"]
    up_to: int = Field(ge=1)  # "everything up to and including this seq"


class MessageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    conversation_id: uuid.UUID
    seq: int
    sender_id: uuid.UUID
    client_msg_id: str
    body: str
    created_at: datetime


class ReceiptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    user_id: uuid.UUID
    delivered_seq: int
    read_seq: int


class ConversationOut(BaseModel):
    id: uuid.UUID
    kind: str
    members: list[uuid.UUID]
    created_at: datetime
    last_seq: int
    last_message: MessageOut | None
    unread: int
    receipts: list[ReceiptOut]


class MessagePage(BaseModel):
    messages: list[MessageOut]
    has_more: bool
