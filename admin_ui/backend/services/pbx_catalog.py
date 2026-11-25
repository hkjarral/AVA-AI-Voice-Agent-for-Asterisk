"""Opt-in human-only curated PBX reads; no caller text reaches the helper."""

import asyncio
import time
from fastapi import HTTPException
from pbx_helper import catalog, installed_displays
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


def validate(key, data, *, listing_schema=1):
    if key in {"applications", "application"}:
        from pbx_helper.catalog_applications import validate as validate_applications

        return validate_applications(key, data)
    if type(listing_schema) is not int or listing_schema not in {1, 2, 3}:
        raise ValueError()
    if listing_schema in {2, 3}:
        return _validate_pjsip(key, data, listing_schema=listing_schema)
    from pbx_helper import catalog_media, catalog_workload, catalog_bridges

    if key in catalog_bridges.KEYS:
        return catalog_bridges.validate(key, data)

    if key in catalog_workload.KEYS:
        return catalog_workload.validate(key, data)

    if key in catalog_media.KEYS:
        return catalog_media.validate(key, data)
    if type(data) is not dict:
        raise ValueError()
    expected = {
        "modules": {"observed_modules", "running_modules", "not_running_modules"},
        "module": {"state", "use_count"},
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
            if value not in (
                ("running", "not_loaded", "not_running")
                if key == "module"
                else ("running", "not_loaded")
            ):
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
        key in {"pjsip_module", "module"}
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
    if key == "modules" and (
        any(type(v) is not int or not 0 <= v <= 500 for v in data.values())
        or data["running_modules"] + data["not_running_modules"]
        != data["observed_modules"]
    ):
        raise ValueError()
    return data


async def _observe(key, *, queue=None, module=None, application=None, form=None, raw=False, listing_schema=1):
    try:
        if not await pbx_commands._local():
            return unknown("remote_host")
        paths = pbx_launcher.HostPaths(config=None, socket=pbx_detect.DEFAULT_SOCKET)
        ids = await pbx_commands._probe_identity(paths)
        if ids is None:
            return unknown("socket_identity_unverified")
        request = {"op": "catalog_read", "check": key}
        if key == "installed_display":
            request["form"] = form
        if key == "application":
            request["application"] = application
        if key == "queue":
            request["queue"] = queue
        if key == "module":
            request["module"] = module
        if listing_schema in {2, 3}:
            request["listing_schema"] = listing_schema
        reply = await pbx_launcher.run_helper(
            request, paths=paths, ids=ids, read_only=True
        )
        if type(reply) is not dict or reply.get("ok") is not True:
            if key == "installed_display" and isinstance(reply, dict) and reply.get("error") == "display_not_advertised":
                return unknown("display_not_advertised")
            return unknown(
                "invalid_evidence"
                if isinstance(reply, dict)
                and reply.get("error") == "unrecognised_asterisk_output"
                else "unavailable"
            )
        projection = (
            {"listing_schema": listing_schema} if listing_schema in {2, 3} else {}
        )
        data = reply.get("result")
        if key == "installed_display":
            data = installed_displays.validate(form, data, raw=raw)
        else:
            data = validate(key, data, **projection)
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


def _bridge_reader(principal, key, form=None):
    """Read current account grants before and after an operator display."""
    from services.accounts import AccountStore, recovery_account

    account = (
        recovery_account(principal.name)
        if principal.id == "recovery"
        else AccountStore().get(principal.id)
    )
    required = {"config.read"}
    if key == "bridges" or (key == "installed_display" and installed_displays.needs_call_read(form)):
        required.add("calls.read")
    if (
        principal.kind != "user"
        or not required <= principal.capabilities
        or account is None
        or account.disabled
        or account.username != principal.name
        or not required <= account.capabilities
    ):
        raise HTTPException(
            403, "Current human read permission is required for this Asterisk display."
        )
    if account.is_recovery:
        import auth

        user = auth.get_user(principal.name)
        if user is None or user.disabled:
            raise HTTPException(403, "Current recovery read permission is required.")
        return "recovery", auth.recovery_password_version(
            principal.name, user.hashed_password
        )
    return account.token_version, account.session_generation


async def read(
    principal, key, *, queue=None, module=None, application=None, form=None, raw=False, listing_schema=1
):
    global _pending
    if (
        principal.kind != "user"
        or not principal.has("config.read")
        or (
            (
                catalog.GROUP_FOR.get(key) in {"channels", "queues"}
                or listing_schema == 3
                or (key == "installed_display" and installed_displays.needs_call_read(form))
            )
            and not principal.has("calls.read")
        )
    ):
        raise HTTPException(
            403,
            "Current human configuration read permission is required; channel, queue and active endpoint counts also require calls read.",
        )
    if (
        type(listing_schema) is not int
        or listing_schema not in {1, 2, 3}
        or listing_schema == 2
        and key not in {"endpoints", "contacts"}
        or listing_schema == 3
        and key != "endpoints"
    ):
        raise HTTPException(400, "Unsupported listing schema.")
    if key in {"bridges", "bridge_technologies", "installed_display"}:
        bridge_authority = await asyncio.to_thread(_bridge_reader, principal, key, form)
    if key == "registrations":
        if queue is not None or module is not None:
            raise HTTPException(400, "Unreviewed display form.")
        return await registration_counts(principal)
    if (
        key == "installed_display" and not installed_displays.eligible(form)
        or key != "installed_display" and (form is not None or raw)
    ):
        raise HTTPException(400, "Unsupported display form.")
    if key != "installed_display" and key not in catalog.COMMANDS:
        raise HTTPException(400, "Unreviewed display form.")
    if (key == "queue" and not catalog.valid_queue(queue)) or (
        key != "queue" and queue is not None
    ):
        raise HTTPException(400, "Unreviewed display form.")
    from pbx_helper.catalog_modules import valid_module

    if (key == "module" and not valid_module(module)) or (
        key != "module" and module is not None
    ):
        raise HTTPException(400, "Unreviewed display form.")
    from pbx_helper.catalog_applications import valid_application

    if (key == "application" and not valid_application(application)) or (
        key != "application" and application is not None
    ):
        raise HTTPException(400, "Unreviewed display form.")
    if not await asyncio.to_thread(enabled, key):
        return unknown("disabled")
    if _pending is not None and not _pending.done():
        return unknown("busy")
    projection = {"listing_schema": listing_schema} if listing_schema in {2, 3} else {}
    if key == "queue":
        projection["queue"] = queue
    if key == "application":
        projection["application"] = application
    if key == "module":
        projection["module"] = module
    if key == "installed_display":
        projection.update(form=form, raw=raw)
    observation = _observe(key, **projection)
    _pending = asyncio.create_task(observation, name="pbx-curated-read")
    result = await asyncio.shield(_pending)
    if key in {"bridges", "bridge_technologies", "installed_display"}:
        if await asyncio.to_thread(_bridge_reader, principal, key, form) != bridge_authority:
            raise HTTPException(403, "Access changed during the read. Retry with current credentials.")
    if listing_schema == 3 and (
        not principal.has("config.read") or not principal.has("calls.read")
    ):
        raise HTTPException(
            403, "Current calls read permission is required for active endpoint counts."
        )
    return result if await asyncio.to_thread(enabled, key) else unknown("disabled")


def _validate_pjsip(key, data, *, listing_schema=2):
    fields = {
        "endpoints": {
            "observed_endpoints",
            "unavailable_endpoints",
            "not_in_use_endpoints",
            "active_channels",
            "listed_contacts",
            "available_contacts",
            "nonqualified_contacts",
            "unavailable_contacts",
        },
        "contacts": {
            "observed_contacts",
            "available_contacts",
            "nonqualified_contacts",
            "unavailable_contacts",
        },
    }
    if listing_schema == 3:
        if key != "endpoints":
            raise ValueError()
        fields["endpoints"].add("in_use_endpoints")
    if (
        key not in fields
        or type(data) is not dict
        or set(data) != fields[key] | {"schema_version", "inventory_complete"}
        or type(data["schema_version"]) is not int
        or data["schema_version"] != listing_schema
        or type(data["inventory_complete"]) is not bool
    ):
        raise ValueError()
    if any(
        type(data[name]) is not int or not 0 <= data[name] <= 500
        for name in fields[key]
    ):
        raise ValueError()
    if key == "contacts":
        if (
            not data["inventory_complete"]
            or data["observed_contacts"]
            != data["available_contacts"]
            + data["nonqualified_contacts"]
            + data["unavailable_contacts"]
        ):
            raise ValueError()
    elif (
        data["observed_endpoints"]
        != data["unavailable_endpoints"]
        + data["not_in_use_endpoints"]
        + data.get("in_use_endpoints", 0)
        or data["active_channels"] != data.get("in_use_endpoints", 0)
        or data.get("in_use_endpoints", 0) > 0
        and not data["inventory_complete"]
        or data["listed_contacts"]
        != data["available_contacts"]
        + data["nonqualified_contacts"]
        + data["unavailable_contacts"]
        or data["not_in_use_endpoints"] + data.get("in_use_endpoints", 0)
        > data["available_contacts"] + data["nonqualified_contacts"]
        or data["not_in_use_endpoints"] + data.get("in_use_endpoints", 0) == 0
        and data["available_contacts"] + data["nonqualified_contacts"] != 0
        or data["unavailable_contacts"] > 0
        and data["unavailable_endpoints"] == 0
        or data["observed_endpoints"] == 0
        and not data["inventory_complete"]
    ):
        raise ValueError()
    return data


async def registration_counts(principal):
    """One existing bounded reader/switch/task budget; no identities leave this projection."""
    import math

    try:
        async with asyncio.timeout(4):
            sample = await pbx_commands.read_registrations(principal)
    except Exception:
        return unknown("unavailable")
    if not isinstance(sample, pbx_commands.RegistrationObservation):
        return unknown("invalid_evidence")
    if sample.coverage != "known":
        return unknown(sample.reason or "unavailable")
    if (
        not math.isfinite(sample.observed_at)
        or not time.time() - 15 <= sample.observed_at <= time.time() + 5
    ):
        return unknown("invalid_evidence")
    counts = {
        state + "_registrations": 0
        for state in ("registered", "unregistered", "rejected", "stopped")
    }
    for row in sample.registrations:
        counts[row.status + "_registrations"] += 1
    if not await asyncio.to_thread(pbx_commands.registration_reads_enabled):
        return unknown("disabled")
    return {
        "coverage": "known",
        "observed_at": sample.observed_at,
        "data": {"observed_registrations": len(sample.registrations), **counts},
        "reason": None,
    }
