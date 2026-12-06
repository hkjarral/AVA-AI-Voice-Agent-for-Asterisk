# SPDX-License-Identifier: Elastic-2.0
"""The bot's channel contract. Core resolves identity and authorizes each action."""

from dataclasses import dataclass
from typing import Awaitable, Callable, Literal, Protocol, runtime_checkable


EXPIRED_CARD = "That card is for another chat or has expired. Repeat your request to get a new one."


@dataclass(frozen=True)
class Capabilities:
    buttons: bool
    proactive: bool
    groups: bool
    edit_message: bool
    proactive_claim_required: bool = False


@dataclass(frozen=True)
class Message:
    user: str
    conversation: str
    group: str | None
    text: str
    reply_to: str | None = None
    thread_ts: str | None = None
    occurred_at: int | None = None
    language: str | None = None


@dataclass(frozen=True)
class ButtonPress:
    user: str
    conversation: str
    item_id: str
    version: int
    hash: str
    group: str | None = None
    action: str | None = None
    reply_to: str | None = None
    thread_ts: str | None = None
    language: str | None = None


Event = Message | ButtonPress
OnEvent = Callable[[Event], Awaitable[None]]


@dataclass(frozen=True)
class Button:
    label: str
    action: str
    item_id: str
    version: int
    hash: str


@dataclass(frozen=True)
class Card:
    kind: str
    fields: tuple[tuple[str, str], ...]
    buttons: tuple[Button, ...] = ()


@dataclass(frozen=True)
class SentRef:
    conversation: str
    id: str


@dataclass(frozen=True)
class ChannelHealth:
    state: Literal["stopped", "connecting", "ready", "degraded", "reconnecting"]
    last_error: str | None = None


class Channel(Protocol):
    name: str
    capabilities: Capabilities

    async def start(self, on_event: OnEvent) -> None: ...
    async def stop(self) -> None: ...
    async def send_text(self, conversation: str, text: str) -> SentRef: ...
    async def send_card(self, conversation: str, card: Card) -> SentRef: ...
    def health(self) -> ChannelHealth: ...


CHANNELS: dict[str, type[Channel]] = {}


def register_channel(channel_type: type[Channel]):
    if channel_type.name in CHANNELS:
        raise ValueError("duplicate_channel_name")
    CHANNELS[channel_type.name] = channel_type
    return channel_type


@runtime_checkable
class Editable(Protocol):
    async def edit(self, ref: SentRef, value: str | Card) -> SentRef: ...


async def send_reply(
    channel: Channel,
    conversation: str,
    reply: str | Card,
    *,
    group: str | None = None,
    proactive: bool = False,
    replace: SentRef | None = None,
) -> SentRef:
    if group is not None and not channel.capabilities.groups:
        raise ValueError("group_unsupported")
    if proactive and not channel.capabilities.proactive:
        raise ValueError("proactive_unsupported")
    if proactive and channel.capabilities.proactive_claim_required:
        raise ValueError("delivery_claim_required")
    if replace is not None and replace.conversation != conversation:
        raise ValueError("wrong_conversation")
    if isinstance(reply, Card) and not channel.capabilities.buttons:
        numbered = getattr(channel, "send_numbered_card", None)
        if numbered is not None and not channel.capabilities.edit_message:
            return await numbered(conversation, reply)
        lines = [f"{label}: {value}" for label, value in reply.fields]
        lines.extend(f"{number}. {button.label}" for number, button in enumerate(reply.buttons, 1))
        reply = "\n".join(lines) or reply.kind
    if replace is not None and channel.capabilities.edit_message:
        if not isinstance(channel, Editable):
            raise TypeError("edit_method_required")
        return await channel.edit(replace, reply)
    if isinstance(reply, Card):
        return await channel.send_card(conversation, reply)
    return await channel.send_text(conversation, reply)
