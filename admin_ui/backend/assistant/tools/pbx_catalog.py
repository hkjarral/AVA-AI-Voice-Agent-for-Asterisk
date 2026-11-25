"""Human-authorized closed display grammar, without raw command execution."""

import asyncio
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field
from assistant.registry import tool
from assistant.dispatcher import ToolError
from services import pbx_catalog
from pbx_helper.catalog import resolve_request, Refused


class Read(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(strict=True, max_length=128)


class Uptime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    uptime_seconds: int = Field(strict=True, ge=0, le=2**53 - 1)
    reload_seconds: int = Field(strict=True, ge=0, le=2**53 - 1)


class Channels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active_channels: int = Field(strict=True, ge=0, le=2**31 - 1)
    active_calls: int = Field(strict=True, ge=0, le=2**31 - 1)
    calls_processed: int = Field(strict=True, ge=0, le=2**31 - 1)


class Module(BaseModel):
    model_config = ConfigDict(extra="forbid")
    state: Literal["running", "not_loaded"]
    use_count: int = Field(strict=True, ge=0, le=2**31 - 1)


class Queues(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_queues: int = Field(strict=True, ge=1, le=500)
    queued_callers: Literal[0]
    observed_members: int = Field(strict=True, ge=0, le=500)
    inventory_complete: Literal[False]


class NamedQueue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_queues: Literal[1]
    queued_callers: int = Field(strict=True, ge=0, le=500)
    observed_members: int = Field(strict=True, ge=0, le=500)
    inventory_complete: Literal[False]


class Endpoints(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_endpoints: int = Field(strict=True, ge=1, le=500)
    unavailable_endpoints: int = Field(strict=True, ge=1, le=500)
    active_channels: Literal[0]
    inventory_complete: Literal[False]


class Contacts(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_contacts: int = Field(strict=True, ge=0, le=500)
    available_contacts: int = Field(strict=True, ge=0, le=500)
    inventory_complete: Literal[True]


class Version(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(
        strict=True, pattern=r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:-cert[0-9]{1,4})?$"
    )


class Calls(BaseModel):
    model_config = ConfigDict(extra="forbid")
    active_calls: int = Field(strict=True, ge=0, le=2**31 - 1)
    calls_processed: int = Field(strict=True, ge=0, le=2**31 - 1)
    max_active_calls: int | None = Field(strict=True, ge=1, le=2**31 - 1)
    uptime_seconds: int | None = Field(default=None, strict=True, ge=0, le=2**53 - 1)


class Codecs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    observed_codecs: int = Field(strict=True, ge=1, le=500)
    audio_codecs: int = Field(strict=True, ge=0, le=500)
    video_codecs: int = Field(strict=True, ge=0, le=500)
    image_codecs: int = Field(strict=True, ge=0, le=500)
    text_codecs: int = Field(strict=True, ge=0, le=500)
    inventory_complete: Literal[False]


class Channeltypes(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registered_channeltypes: int = Field(strict=True, ge=1, le=500)
    inventory_complete: Literal[True]


class FileFormats(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registered_file_formats: int = Field(strict=True, ge=1, le=500)
    inventory_complete: Literal[True]


class ImageFormats(BaseModel):
    model_config = ConfigDict(extra="forbid")
    registered_image_formats: Literal[0]
    inventory_complete: Literal[True]


class PjsipVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pjproject_version: str = Field(
        strict=True, pattern=r"^[0-9]{1,3}\.[0-9]{1,3}(?:\.[0-9]{1,3})?$"
    )


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid")
    coverage: Literal["known", "unknown"]
    observed_at: float | None = None
    data: (
        Codecs
        | Channeltypes
        | FileFormats
        | ImageFormats
        | PjsipVersion
        | Version
        | Calls
        | Uptime
        | Channels
        | Module
        | Queues
        | NamedQueue
        | Endpoints
        | Contacts
        | None
    ) = None
    reason: str | None = None
    limitations: str = (
        "Only the requested reviewed display is observed. Codec counts cover observed rows without a native total and do not establish configured codecs, usable media or call compatibility. Channel-driver and format registration counts establish only what was listed, not readiness. Counts do not establish call success; uptime/reload age does not prove completion of a specific requested operation; res_pjsip status does not establish overall module or phone-line health. Queue and endpoint counts cover parsed displayed rows only, not complete inventory. Only reviewed ringall queue rows (exact named queues may include Local waiting callers), unavailable zero-channel Endpoint/InAuth/Aor rows, and Avail contacts are reviewed; other layouts yield unknown. Do not interpret unknown as offline or empty."
    )


async def human(principal):
    if not principal.has("config.read"):
        raise ToolError("forbidden")
    if getattr(principal, "kind", None) == "user":
        return principal
    from services.chat_authority import ChatPrincipal, current

    if (
        isinstance(principal, ChatPrincipal)
        and principal.audience == "direct"
        and principal.kind == "service"
        and principal.id == "gateway"
        and principal.on_behalf_of is not None
        and principal.on_behalf_of.kind == "user"
        and await asyncio.to_thread(current, principal)
    ):
        return principal.on_behalf_of
    raise ToolError("forbidden")


@tool(
    "pbx_curated_read",
    capability="config.read",
    args=Read,
    returns=Result,
    summary="Read an enabled curated PBX display. Accepted forms: core show codecs; core show codecs audio; core show codecs video; core show codecs image; core show codecs text; core show channeltypes; core show file formats; core show image formats; pjsip show version; core show version; core show uptime; core show uptime seconds; core show calls; core show calls uptime; core show calls uptime seconds; core show channels count; module show like res_pjsip.so; queue show; queue show <one exact queue>; pjsip show endpoints; pjsip show contacts. Queue/endpoints/contact outputs have a restricted reviewed shape and return aggregate counts only. Other forms are refused without execution.",
)
async def curated_read(principal, args):
    person = await human(principal)
    try:
        key, queue = resolve_request(args.command)
    except Refused as error:
        return {"coverage": "unknown", "reason": str(error), "data": None}
    if pbx_catalog.catalog.GROUP_FOR.get(key) in {
        "channels",
        "queues",
    } and not person.has("calls.read"):
        raise ToolError("forbidden")
    result = (
        await pbx_catalog.read(person, key, queue=queue)
        if queue is not None
        else await pbx_catalog.read(person, key)
    )
    # Resolve the exact linked authority again after socket I/O.
    await human(principal)
    return result
