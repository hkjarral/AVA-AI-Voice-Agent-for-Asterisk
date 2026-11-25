"""Bounded upstream dry-run disclosure; membership commits are unsupported."""

import asyncio
import json
import re
import sqlite3
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator
from services import (
    frogman as connector,
    frogman_reads as reads,
    frogman_settings as settings,
)

MANUAL_STEPS = [
    "Open Applications in FreePBX.",
    "Open Ring Groups.",
    "Choose the group.",
    "Edit the member list after checking its current members.",
    "Select Submit.",
    "Select Apply Config.",
]
LIMITATIONS = "AVA offers preview only and never requests a remote commit. Frogman requires its upstream write tier even for this dry run and records token-use and audit metadata, possibly including the preview inputs and result. AVA uses only the credential already configured; a read token remains recommended for passive reads. If preview is refused, use FreePBX rather than seeking a different token. AVA never sends confirmation and never retries an ambiguous outcome automatically. Upstream cannot bind a preimage or identify duplicate execution safely, so a competing edit or lost receipt prevents remote membership changes. A version assertion does not attest installed source or phone service."


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    operation: Literal["add", "remove"]
    group_id: str = Field(pattern=r"^[0-9]{1,6}$")
    member: str = Field(pattern=r"^[0-9]{1,6}$")

    @field_validator("group_id", "member")
    @classmethod
    def nonzero(cls, value):
        if value == "0":
            raise ValueError("Use an exact existing identifier")
        return value


class Withheld(ValueError):
    pass


def _binding(principal):
    actor, stamp, state, config = reads._snapshot(principal, "fm_get_ringgroup")
    if (
        actor.id.startswith("legacy:")
        or not actor.is_admin
        or not all(
            principal.has(cap) and actor.has(cap)
            for cap in ("config.read", "config.approve", "calls.content")
        )
    ):
        raise Withheld()
    if reads._snapshot(principal, "fm_list_extensions") != (
        actor,
        stamp,
        state,
        config,
    ):
        raise Withheld()
    return actor, stamp, state, config


def can_offer(principal):
    try:
        actor, _ = reads._authority(principal)
        return (
            actor.is_admin
            and not actor.id.startswith("legacy:")
            and all(
                principal.has(c) and actor.has(c)
                for c in ("config.read", "config.approve", "calls.content")
            )
        )
    except (ValueError, OSError, sqlite3.Error):
        return False


def _manual(state="withheld"):
    return {
        "state": state,
        "untrusted": True,
        "preview": None,
        "manual_steps": list(MANUAL_STEPS),
        "limitations": LIMITATIONS,
    }


def _project(request, document, group, extensions, actor):
    if (
        type(document) is not dict
        or set(document) - {"status", "auditId", "data"}
        or document.get("status") != "success"
    ):
        raise Withheld()
    data = document.get("data")
    if type(data) is not dict or data.get("dry_run") is not True:
        raise connector.PreviewAmbiguous("preview_unknown")
    current = group.get("members")
    if (
        type(current) is not list
        or len(current) > 64
        or len(set(current)) != len(current)
        or any(
            type(v) is not str
            or not re.fullmatch(r"[0-9]{1,6}", v)
            or v not in extensions
            for v in current
        )
    ):
        raise Withheld()
    description = group.get("description")
    if (
        type(description) is not str
        or len(description) > 256
        or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in description)
    ):
        raise Withheld()
    if data.get("noop") is True:
        if (
            request.operation != "add"
            or request.member not in current
            or set(data) != {"dry_run", "noop", "message"}
            or data["message"]
            != f"{request.member} is already a member of ring group {request.group_id}"
        ):
            raise Withheld()
    else:
        if set(data) != {"dry_run", "message", "preview"}:
            raise Withheld()
        after = list(current)
        if request.operation == "add":
            if request.member in current:
                raise Withheld()
            after.append(request.member)
            message = f"Would add {request.member} to ring group {request.group_id} ({description}). Current members: {', '.join(current)}. Pass confirm:true to execute."
        else:
            if request.member not in current:
                raise Withheld()
            after.remove(request.member)
            message = f"Would remove {request.member} from ring group {request.group_id} ({description}). Remaining members: {', '.join(after)}. Pass confirm:true to execute."
        expected = {
            "ringgroup": request.group_id,
            "description": description,
            "current_members": current,
            "new_members": after,
        }
        if data["preview"] != expected or data["message"] != message:
            raise Withheld()
    if len(json.dumps(data, ensure_ascii=False).encode()) > 1500:
        raise Withheld()
    from assistant.redaction import redact_for

    # A partial/masked preview is not a preview of the full upstream proposal.
    if redact_for(actor, data) != data:
        raise Withheld()
    return data


async def prepare(
    principal, request, *, expected_binding=None, expected_snapshot=None, transport=None
):
    try:
        request = Request.model_validate(request, strict=True)
        binding = await asyncio.to_thread(_binding, principal)
        if expected_snapshot is not None and binding != expected_snapshot:
            raise Withheld()
        actor, _, state, config = binding
        if (
            expected_binding is not None
            and (config.version, state["version"]) != expected_binding
        ):
            raise Withheld()

        async def recheck():
            if await asyncio.to_thread(_binding, principal) != binding:
                raise Withheld()

        async def bound_read(name, params):
            # Retain the original target: a nested read must not recapture a newly
            # configured origin after the operator's reviewed binding changes.
            if name not in {"fm_list_extensions", "fm_get_ringgroup"}:
                raise Withheld()
            await recheck()
            if not connector._slots.acquire(blocking=False):
                raise Withheld()
            try:
                async with asyncio.timeout(connector.TIMEOUT):
                    payload = await connector.passive_read(
                        config, name, params, recheck=recheck, transport=transport
                    )
            finally:
                connector._slots.release()
            await recheck()
            return reads.project(name, params, payload.get("data"))

        async with asyncio.timeout(15):
            directory = await bound_read("fm_list_extensions", {})
            extensions = {row["extension"] for row in directory["extensions"]}
            if (
                len(extensions) != len(directory["extensions"])
                or request.member not in extensions
            ):
                raise Withheld()
            await recheck()
            group = await bound_read("fm_get_ringgroup", {"id": request.group_id})
            from assistant.redaction import redact_for

            if redact_for(actor, group) != group:
                raise Withheld()
            # Reject unproven/private routing before requesting its upstream audit-bearing preview.
            if group["grpnum"] != request.group_id or any(
                v not in extensions for v in group["members"]
            ):
                raise Withheld()
            await recheck()
            document = await connector.ringgroup_preview(
                config,
                request.operation,
                request.group_id,
                request.member,
                recheck=recheck,
                transport=transport,
            )
            await recheck()
            data = _project(request, document, group, extensions, actor)
            return {**_manual("preview"), "preview": data}
    except (TimeoutError,):
        return _manual("unknown")
    except Exception as error:
        import httpx

        if isinstance(
            error,
            (
                connector.PreviewAmbiguous,
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.StreamError,
            ),
        ):
            return _manual("unknown")
        if isinstance(
            error,
            (
                ValueError,
                TypeError,
                KeyError,
                OSError,
                RecursionError,
                sqlite3.Error,
                httpx.HTTPError,
            ),
        ):
            return _manual()
        raise


class Membership(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ringgroup: str = Field(pattern=r"^[0-9]{1,6}$")
    description: str = Field(max_length=256)
    current_members: list[str] = Field(max_length=64)
    new_members: list[str] = Field(max_length=65)


class Proposed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dry_run: Literal[True]
    message: str = Field(max_length=4096)
    preview: Membership


class Noop(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dry_run: Literal[True]
    message: str = Field(max_length=4096)
    noop: Literal[True]


class Result(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    state: Literal["preview", "withheld", "unknown"]
    untrusted: Literal[True]
    preview: Proposed | Noop | None
    manual_steps: list[str] = Field(min_length=6, max_length=6)
    limitations: str
