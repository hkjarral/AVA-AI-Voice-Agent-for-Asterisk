"""Signed chat protocol. Core resolves the sender for each delivery."""
import asyncio
import sqlite3
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from assistant.dispatcher import ToolError
from assistant.limits import Limited
from assistant.redaction import redact_for
from assistant.runtime import ask
from services import chat_authority, chat_links
from services.admin_state import AdminStateError
from services.chat_boundary import verified_chat_body
from services.route_policy import CHAT_SIGNED, policy

router = APIRouter(prefix="/internal/chat")
UNLINKED = "This chat has no access. Link your account in AVA or ask your administrator."
SLOW = "Too many requests. Please try again later."


class Sender(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel: Literal["telegram","slack","whatsapp"]
    external_id: str = Field(pattern=r"^[!-~]{1,200}$")
    conversation_id: str = Field(pattern=r"^[!-~]{1,200}$")
    is_group: bool
    group_id: str | None = Field(default=None, pattern=r"^[!-~]{1,200}$")

    @model_validator(mode="after")
    def destination(self):
        if self.is_group != (self.group_id is not None) or (self.is_group and self.group_id != self.conversation_id):
            raise ValueError("Invalid conversation")
        return self


class Message(Sender):
    text: str = Field(min_length=1, max_length=4000)


class Redemption(Sender):
    code: str = Field(max_length=80)


def reply(text):
    return {"kind":"text", "text":text}


@router.post("/redeem")
@policy(CHAT_SIGNED)
async def redeem(request: Request):
    try:
        body = Redemption.model_validate(verified_chat_body(request))
        ok = not body.is_group and await asyncio.to_thread(chat_links.redeem, body.channel, body.external_id, body.code)
    except ValidationError:
        ok = False
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503, "Chat linking unavailable.") from None
    return {"linked":ok}


async def handle_message(payload):
    try:
        body = Message.model_validate(payload)
    except ValidationError:
        raise HTTPException(422, "Invalid chat message.") from None
    principal = await asyncio.to_thread(chat_authority.resolve, body.channel, body.external_id,
                                        body.group_id, record_use=True)
    if principal is None:
        return reply(UNLINKED)
    if not await asyncio.to_thread(chat_authority.admit, principal.on_behalf_of.id, body.channel):
        return reply(SLOW)
    try:
        answer = await ask(principal, body.text)
    except Limited:
        return reply(SLOW)
    except ToolError:
        return reply("This request is unavailable.")
    if not await asyncio.to_thread(chat_authority.current, principal):
        return reply(UNLINKED)
    return reply(redact_for(principal, answer.text))


@router.post("/message")
@policy(CHAT_SIGNED)
async def message(request: Request):
    try:
        return await handle_message(verified_chat_body(request))
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503, "Chat service unavailable.") from None
