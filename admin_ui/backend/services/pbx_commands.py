"""First curated read only: sanitized outbound PJSIP registration evidence.

No command argument, route, chat delivery, background polling or action writer.
The operator switch defaults off. Human callers need config.read. A fixed local
monitor may refresh the same typed observation when that switch is enabled.
"""

import asyncio
import time
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from services import pbx_detect, pbx_launcher


class Registration(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    registration_id: str = Field(strict=True, pattern=r"^[0-9a-f]{24}$")
    status: Literal["registered", "unregistered", "rejected", "stopped"]


class RegistrationObservation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    schema_version: Literal[1] = 1
    observed_at: float
    coverage: Literal["known", "unknown"]
    registrations: list[Registration] = Field(default_factory=list, max_length=500)
    reason: (
        Literal[
            "disabled",
            "busy",
            "remote_host",
            "unavailable",
            "invalid_evidence",
            "socket_identity_unverified",
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def coherent(self):
        ids = [r.registration_id for r in self.registrations]
        if len(ids) != len(set(ids)) or (
            self.coverage == "unknown" and self.registrations
        ):
            raise ValueError("Invalid registration evidence")
        return self


class NamedRegistration(Registration):
    default_name: str = Field(strict=True, min_length=1, max_length=128)


class RegistrationDirectory(RegistrationObservation):
    registrations: list[NamedRegistration] = Field(default_factory=list, max_length=500)


def _unknown(reason):
    return RegistrationObservation(
        observed_at=time.time(), coverage="unknown", reason=reason
    )


async def _local():
    return await asyncio.to_thread(pbx_detect._local_ari_host)


_monitor_identity = None


async def _probe_identity(paths):
    probe = await pbx_launcher.run_helper(
        {"op": "probe_socket"}, paths=paths, ids=pbx_launcher.HostIds(65534, 65534), read_only=True
    )
    if not isinstance(probe, dict) or probe.get("ok") is not True or not isinstance(probe.get("result"), dict):
        return None
    identity = probe["result"]
    if (set(identity) != {"socket_uid", "socket_gid", "socket_mode"}
            or any(type(identity[k]) is not int or not 0 < identity[k] < 2**32 - 1
                   for k in ("socket_uid", "socket_gid"))
            or type(identity["socket_mode"]) is not int or not 0 <= identity["socket_mode"] <= 0o7777):
        return None
    return pbx_launcher.HostIds(identity["socket_uid"], identity["socket_gid"])


async def _observe(*, monitoring, identities=False):
    global _monitor_identity
    try:
        if not await _local():
            return _unknown("remote_host")
        paths = pbx_launcher.HostPaths(config=None, socket=pbx_detect.DEFAULT_SOCKET)
        identity = _monitor_identity if monitoring else None
        if identity is None:
            identity = await _probe_identity(paths)
            if identity is None:
                return _unknown("socket_identity_unverified")
        if monitoring:
            # The helper checks the mounted socket owner again before each command.
            # Cache only a successfully used identity and drop it on any failure.
            _monitor_identity = None
        reply = await pbx_launcher.run_helper(
            {"op": "registrations", **({"identity_schema": 2} if identities else {})},
            paths=paths,
            ids=identity,
            read_only=True,
        )
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            return _unknown("unavailable")
        data = reply.get("result")
        if (
            not isinstance(data, dict)
            or set(data) != {"registrations"}
            or not isinstance(data["registrations"], list)
        ):
            return _unknown("invalid_evidence")
        result = (RegistrationDirectory if identities else RegistrationObservation)(
            observed_at=time.time(),
            coverage="known",
            registrations=data["registrations"],
        )
        if monitoring:
            _monitor_identity = identity
        return result
    except asyncio.CancelledError:
        raise
    except Exception:
        # Never return socket paths, server URIs, auth names or helper stderr.
        return _unknown("unavailable")


_pending = None
_identity_pending = None


async def read_registrations(principal):
    if principal.kind != "user" or not principal.has("config.read"):
        raise HTTPException(403, "Configuration read permission is required.")
    return await _read_enabled(monitoring=False)


def registration_reads_enabled():
    from services import chat_alert_settings
    try:
        return chat_alert_settings.read()["registration_reads"]
    except (chat_alert_settings.Unavailable, OSError, ValueError):
        return False


async def monitor_registrations():
    """Internal scheduler capability for this fixed read; has no caller arguments."""
    return await _read_enabled(monitoring=True)


async def _read_enabled(*, monitoring, identities=False):
    global _pending, _identity_pending
    if not await asyncio.to_thread(registration_reads_enabled):
        return _unknown("disabled")
    # Two bounded, unqueued read lanes: private naming must not make the
    # periodic line monitor report a spurious unavailable sample. Each owns
    # its task after caller cancellation while its launcher thread can run.
    pending = _identity_pending if identities else _pending
    if pending is not None and not pending.done():
        return _unknown("busy")
    pending = asyncio.create_task(
        (
            _observe(monitoring=monitoring, identities=True)
            if identities
            else _observe(monitoring=monitoring)
        ),
        name="pbx-registration-read",
    )
    if identities:
        _identity_pending = pending
    else:
        _pending = pending
    result = await asyncio.shield(pending)
    return (
        result
        if await asyncio.to_thread(registration_reads_enabled)
        else _unknown("disabled")
    )


async def read_registration_directory(principal):
    if (
        principal.kind != "user"
        or not principal.is_admin
        or not principal.has("config.read")
    ):
        raise HTTPException(
            403, "A named administrator with configuration read access is required."
        )
    return await _read_enabled(monitoring=False, identities=True)
