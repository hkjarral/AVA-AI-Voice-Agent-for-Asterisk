"""Read-only check of the PBX path an outbound chat call would use.

Trunk registration comes from the existing sanitized registration read and its
operator switch. Dialplan route matching has no verified read-only parser yet,
so `route.matched` stays null and the verdict never claims a route was found.
"""

import time
from typing import Literal

from pydantic import BaseModel, ConfigDict

from services import pbx_commands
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


TRUNKS_PAGE = "FreePBX, Connectivity → Trunks"
ROUTES_PAGE = "FreePBX, Connectivity → Outbound Routes"


def verdict(number, observation, route):
    """Combine sanitized registration evidence with an optional route match."""
    known = observation.coverage == "known"
    trunks = [
        Trunk(name=row.default_name, state="registered" if row.status == "registered" else "unregistered")
        for row in (observation.registrations if known else [])
    ]
    registered = [trunk.name for trunk in trunks if trunk.state == "registered"]
    if trunks and not registered:
        return "no_registered_trunk", trunks, (
            f"No working trunk for {number}: no trunk is registered. Check the trunk in {TRUNKS_PAGE}."
        )
    if route.matched is False:
        return "no_route", trunks, f"No working trunk for {number}: fix the outbound route in {ROUTES_PAGE}."
    if route.matched is True:
        via = f"trunk {route.trunk}" if route.trunk else f"outbound route {route.context}"
        return "ok", trunks, f"Route found via {via} (registered)."
    if not known and observation.reason == "disabled":
        return "unknown", trunks, (
            "Trunk checks are off. Turn on Check outgoing trunks in AVA Bot → Alerts, then test the route again."
        )
    if not known:
        return "unknown", trunks, "AVA could not read the trunk status from the PBX. Try again shortly."
    names = ", ".join(registered) or "none reported"
    return "unknown", trunks, f"Registered trunks: {names} · route matching is not available on this PBX."


async def check(number) -> RouteCheck:
    digits = normalize_number(number).lstrip("+")
    observation = await pbx_commands._read_enabled(monitoring=False, identities=True)
    route = Route()
    result, trunks, message = verdict(digits, observation, route)
    return RouteCheck(checked_at=int(time.time()), trunks=trunks, route=route, verdict=result, message=message)
