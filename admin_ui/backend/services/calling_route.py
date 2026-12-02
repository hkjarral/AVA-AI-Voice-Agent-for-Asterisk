"""Read-only check of the PBX path an outbound chat call would use.

Trunk registration comes from the existing sanitized registration read. The
route comes from the helper's read-only outbound route match. Both use the
same operator switch and never change the PBX.
"""

import asyncio
from dataclasses import dataclass
import hashlib
import re
import time
from typing import Literal

from pydantic import BaseModel, ConfigDict

from services import pbx_commands, pbx_detect, pbx_launcher
from src.core.oneshot_content import normalize_number


class Trunk(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    name: str
    state: Literal["registered", "unregistered", "unknown"]


class Route(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    matched: bool | None = None
    context: str | None = None
    trunk: str | None = None


class RouteCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    checked_at: int
    trunks: list[Trunk]
    route: Route
    verdict: Literal["ok", "no_route", "no_registered_trunk", "unknown"]
    message: str


@dataclass(frozen=True)
class Match:
    """Typed helper evidence for one number."""

    matched: bool
    context: str | None = None
    name: str | None = None
    trunks: tuple = ()
    custom: bool = False


TRUNKS_PAGE = "FreePBX, Connectivity → Trunks"
ROUTES_PAGE = "FreePBX, Connectivity → Outbound Routes"
_CONTEXT = re.compile(r"outrt-[0-9]{1,6}")
_LABEL = re.compile(r"[\x20-\x7e]{1,64}")
_TRUNK_LABEL = re.compile(r"[\x20-\x7e]{1,81}")  # matches the helper's trunk pattern
_TRUNK_ID = re.compile(r"[0-9]{1,6}")


def _registration(observation, trunk):
    """True/False for a trunk whose registration row is known, else None (unknown, e.g. IP-auth)."""
    if observation.coverage != "known" or "/" not in trunk["name"]:
        return None
    key = hashlib.sha256(trunk["name"].split("/", 1)[1].encode()).hexdigest()[:24]
    for row in observation.registrations:
        if row.registration_id == key:
            return row.status == "registered"
    return None


def verdict(number, observation, match):
    """Combine sanitized registration evidence with an optional route match."""
    known = observation.coverage == "known"
    trunks = [
        Trunk(name=row.default_name, state="registered" if row.status == "registered" else "unregistered")
        for row in (observation.registrations if known else [])
    ]
    if number.startswith("+"):
        return "unknown", trunks, Route(), (
            "AVA can test routes for numbers dialled without a leading +. "
            "This number is dialled as entered; place a test call to check it."
        )
    if match is not None and match.custom:
        return "unknown", trunks, Route(), (
            "A custom dialplan rule handles this number before the outbound routes; place a test call to check it."
        )
    if match is not None and not match.matched:
        return "no_route", trunks, Route(matched=False), (
            f"No outbound route matches this number. Add one in {ROUTES_PAGE}."
        )
    if match is not None:
        name = match.name or match.context
        enabled = [trunk for trunk in match.trunks if not trunk["disabled"]]
        if not enabled:
            return "no_route", trunks, Route(matched=True, context=match.context), (
                f"Outbound route {name} matches this number, but every trunk on it is disabled. "
                f"Enable a trunk or add one in {ROUTES_PAGE}."
            )
        states = [(trunk, _registration(observation, trunk)) for trunk in enabled]
        usable = [(trunk, state) for trunk, state in states if state is not False]
        if not usable:
            return "no_registered_trunk", trunks, Route(matched=True, context=match.context), (
                f"No working trunk for {number}: no trunk on outbound route {name} is registered. "
                f"Check the trunk in {TRUNKS_PAGE}."
            )
        first, state = usable[0]
        suffix = " The trunk is registered." if state else ""
        return "ok", trunks, Route(matched=True, context=match.context, trunk=first["name"]), (
            f"Route found via outbound route {name}, trunk {first['name']}.{suffix}"
        )
    if not known and observation.reason == "disabled":
        return "unknown", trunks, Route(), (
            "Trunk checks are off. Turn on Check outgoing trunks in AVA Bot → Alerts, then test the route again."
        )
    if trunks and not any(trunk.state == "registered" for trunk in trunks):
        # Without the route, unrelated registrations cannot prove this number has no
        # working trunk (an IP-authenticated trunk has no registration), so never block.
        return "unknown", trunks, Route(), (
            "AVA could not read the outbound routes from the PBX, and no registered trunk was found. "
            f"If calls use a registered trunk, check it in {TRUNKS_PAGE}, then test again."
        )
    return "unknown", trunks, Route(), "AVA could not read the outbound routes from the PBX. Try again shortly."


def _label(value):
    return value is None or (isinstance(value, str) and _LABEL.fullmatch(value) is not None)


def _evidence(result):
    """Accept only the helper's typed projection."""
    if not isinstance(result, dict) or set(result) != {"matched", "custom", "context", "name", "trunks"}:
        return None
    matched, custom, context, name, trunks = (result[key] for key in ("matched", "custom", "context", "name", "trunks"))
    if type(matched) is not bool or type(custom) is not bool or not isinstance(trunks, list) or len(trunks) > 64:
        return None
    if any(not isinstance(row, dict) or set(row) != {"id", "name", "disabled"}
           or type(row["disabled"]) is not bool or not isinstance(row["id"], str) or not _TRUNK_ID.fullmatch(row["id"])
           or not isinstance(row["name"], str) or not _TRUNK_LABEL.fullmatch(row["name"]) for row in trunks):
        return None
    if matched:
        if custom or not trunks or not isinstance(context, str) or not _CONTEXT.fullmatch(context) or not _label(name):
            return None
    elif context is not None or name is not None or trunks:
        return None
    return Match(matched, context, name, tuple(trunks), custom)


_pending = None


async def _match(digits):
    """Run the read-only helper match; None when it cannot be read."""
    global _pending
    if _pending is not None and not _pending.done():
        return None
    if not await asyncio.to_thread(pbx_commands.registration_reads_enabled):
        return None

    async def read():
        if not await pbx_commands._local():
            return None
        paths = pbx_launcher.HostPaths(config=None, socket=pbx_detect.DEFAULT_SOCKET)
        identity = await pbx_commands._probe_identity(paths)
        if identity is None:
            return None
        reply = await pbx_launcher.run_helper(
            {"op": "route_match", "number": digits}, paths=paths, ids=identity, read_only=True
        )
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            return None
        return _evidence(reply.get("result"))

    _pending = asyncio.create_task(read(), name="pbx-route-match")
    try:
        return await asyncio.shield(_pending)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Never return socket paths, helper stderr or dialplan text.
        return None


async def check(number) -> RouteCheck:
    dialled = normalize_number(number)
    observation = await pbx_commands._read_enabled(monitoring=False, identities=True)
    match = None if dialled.startswith("+") else await _match(dialled)
    result, trunks, route, message = verdict(dialled, observation, match)
    return RouteCheck(checked_at=int(time.time()), trunks=trunks, route=route, verdict=result, message=message)
