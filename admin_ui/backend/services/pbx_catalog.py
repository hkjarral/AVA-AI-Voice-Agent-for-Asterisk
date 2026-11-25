"""Opt-in human-only curated PBX reads; no caller text reaches the helper."""

import asyncio
import time
from fastapi import HTTPException
from pbx_helper import catalog
from services import pbx_commands, pbx_launcher, pbx_detect

_pending = None


def unknown(reason):
    return {
        "coverage": "unknown",
        "observed_at": time.time(),
        "data": None,
        "reason": reason,
    }


def enabled(key):
    from services import pbx_catalog_settings

    try:
        return pbx_catalog_settings.read()["enabled"][catalog.GROUP_FOR[key]]
    except (OSError, ValueError, pbx_catalog_settings.Unavailable):
        return False


def validate(key, data):
    from pbx_helper import catalog_media

    if key in catalog_media.KEYS:
        return catalog_media.validate(key, data)
    if type(data) is not dict:
        raise ValueError()
    expected = {
        "queues": {
            "observed_queues",
            "queued_callers",
            "observed_members",
            "inventory_complete",
        },
        "endpoints": {
            "observed_endpoints",
            "unavailable_endpoints",
            "active_channels",
            "inventory_complete",
        },
        "contacts": {"observed_contacts", "available_contacts", "inventory_complete"},
        "version": {"version"},
        "uptime_seconds": {"uptime_seconds", "reload_seconds"},
        "calls": {"active_calls", "calls_processed", "max_active_calls"},
        "calls_uptime": {
            "active_calls",
            "calls_processed",
            "max_active_calls",
            "uptime_seconds",
        },
        "calls_uptime_seconds": {
            "active_calls",
            "calls_processed",
            "max_active_calls",
            "uptime_seconds",
        },
        "uptime": {"uptime_seconds", "reload_seconds"},
        "channels": {"active_channels", "active_calls", "calls_processed"},
        "pjsip_module": {"state", "use_count"},
    }["queues" if key == "queue" else key]
    if set(data) != expected:
        raise ValueError()
    for name, value in data.items():
        if key == "version":
            import re

            if type(value) is not str or not re.fullmatch(
                r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:-cert[0-9]{1,4})?", value
            ):
                raise ValueError()
        elif name == "max_active_calls":
            if value is not None and (
                type(value) is not int or not 1 <= value <= 2**31 - 1
            ):
                raise ValueError()
        elif name == "inventory_complete":
            if type(value) is not bool or value is not (key == "contacts"):
                raise ValueError()
        elif key in {"queue", "queues", "endpoints", "contacts"}:
            if type(value) is not int or not 0 <= value <= 500:
                raise ValueError()
        elif name == "state":
            if value not in ("running", "not_loaded"):
                raise ValueError()
        elif type(value) is not int or not 0 <= value <= (
            2**53 - 1 if name in {"uptime_seconds", "reload_seconds"} else 2**31 - 1
        ):
            raise ValueError()
    if (
        key in {"uptime", "uptime_seconds"}
        and data["reload_seconds"] > data["uptime_seconds"]
    ):
        raise ValueError()
    if key == "channels" and data["active_calls"] > data["active_channels"]:
        raise ValueError()
    if (
        key == "pjsip_module"
        and data["state"] == "not_loaded"
        and data["use_count"] != 0
    ):
        raise ValueError()
    if key == "endpoints" and (
        data["observed_endpoints"] != data["unavailable_endpoints"]
        or data["active_channels"] != 0
        or data["observed_endpoints"] == 0
    ):
        raise ValueError()
    if key == "contacts" and data["observed_contacts"] != data["available_contacts"]:
        raise ValueError()
    if key == "queue" and data["observed_queues"] != 1:
        raise ValueError()
    if key == "queues" and (
        data["queued_callers"] != 0 or data["observed_queues"] == 0
    ):
        raise ValueError()
    return data


async def _observe(key, *, queue=None):
    try:
        if not await pbx_commands._local():
            return unknown("remote_host")
        paths = pbx_launcher.HostPaths(config=None, socket=pbx_detect.DEFAULT_SOCKET)
        ids = await pbx_commands._probe_identity(paths)
        if ids is None:
            return unknown("socket_identity_unverified")
        request = {"op": "catalog_read", "check": key}
        if key == "queue":
            request["queue"] = queue
        reply = await pbx_launcher.run_helper(
            request, paths=paths, ids=ids, read_only=True
        )
        if type(reply) is not dict or reply.get("ok") is not True:
            return unknown(
                "invalid_evidence"
                if isinstance(reply, dict)
                and reply.get("error") == "unrecognised_asterisk_output"
                else "unavailable"
            )
        data = validate(key, reply.get("result"))
        return {
            "coverage": "known",
            "observed_at": time.time(),
            "data": data,
            "reason": None,
        }
    except asyncio.CancelledError:
        raise
    except ValueError:
        return unknown("invalid_evidence")
    except Exception:
        return unknown("unavailable")


async def read(principal, key, *, queue=None):
    global _pending
    if (
        principal.kind != "user"
        or not principal.has("config.read")
        or (
            catalog.GROUP_FOR.get(key) in {"channels", "queues"}
            and not principal.has("calls.read")
        )
    ):
        raise HTTPException(
            403,
            "Current human configuration read permission is required; channel and queue counts also require calls read.",
        )
    if key not in catalog.COMMANDS:
        raise HTTPException(400, "Unreviewed display form.")
    if (key == "queue" and not catalog.valid_queue(queue)) or (
        key != "queue" and queue is not None
    ):
        raise HTTPException(400, "Unreviewed display form.")
    if not await asyncio.to_thread(enabled, key):
        return unknown("disabled")
    if _pending is not None and not _pending.done():
        return unknown("busy")
    observation = _observe(key, queue=queue) if key == "queue" else _observe(key)
    _pending = asyncio.create_task(observation, name="pbx-curated-read")
    result = await asyncio.shield(_pending)
    return result if await asyncio.to_thread(enabled, key) else unknown("disabled")
