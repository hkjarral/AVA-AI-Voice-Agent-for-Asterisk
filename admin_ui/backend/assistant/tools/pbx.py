"""Bounded P1 projections and an opt-in typed P4 registration observation.

Only the fixed curated helper may supply registration evidence. Raw CLI output,
configuration and private registration identities never enter tool results.
"""

import asyncio
import re
import hashlib
import math
import time
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from assistant.registry import tool
from services.pbx_state import PBXStateClient

NAMES = frozenset(
    {"pbx_trunk_status", "pbx_extension_status", "pbx_live_calls", "pbx_diagnose"}
)
SOURCE = "Current phone-system observation from the AI engine."
LIMITS = "These observations do not identify device roles. A reachable device is not proof that an outgoing line is connected or calls can arrive. Outgoing line state is unknown without the separate line check. Only observed queue waits are available; other phone-system queues and ring groups may be invisible."
DIAGNOSIS = "The underlying cause is not established by this observation."
REGISTRATION_SOURCE = "Read-only outgoing phone-line connection check; device observations come from the AI engine."
REGISTRATION_LIMITS = (
    "This outgoing connection check is not a test of an extension phone or proof that calls can arrive. "
    "An outgoing line that is not registered, or is stopped, may be intentional. These observations do not identify device roles."
)
_now = time.time
_client = PBXStateClient()
_lock = asyncio.Lock()
Health = Literal["healthy", "not_healthy", "unknown"]
Identifier = Annotated[
    str,
    Field(
        strict=True,
        min_length=1,
        max_length=64,
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$",
    ),
]


class NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Selection(NoArgs):
    resource: Identifier | None = Field(
        default=None,
        description="Only an identifier supplied by the operator or a verified scoped lookup. Never guess a person's extension or a registration object.",
    )
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=80,
        description="The configured destination or phone-line display name. Unknown or ambiguous names require clarification.",
    )
    agent: str | None = Field(
        default=None,
        min_length=1,
        max_length=160,
        description="Configured agent display name to scope its effective transfer destinations; this does not identify a person's own phone.",
    )

    @model_validator(mode="after")
    def one_selector(self):
        if self.resource is not None and (
            self.name is not None or self.agent is not None
        ):
            raise ValueError(
                "Choose an explicit identifier or a configured name, not both."
            )
        return self

    @field_validator("resource")
    @classmethod
    def safe(cls, value):
        if value is not None and _identifier(value) is None:
            raise ValueError("Use a public endpoint identifier")
        return value


class DiagnoseArgs(NoArgs):
    subject: Annotated[
        str,
        Field(
            strict=True,
            max_length=80,
            pattern=r"^(pbx|(?:extension|trunk):[A-Za-z0-9_][A-Za-z0-9_.-]{0,63})$",
        ),
    ]

    @field_validator("subject")
    @classmethod
    def safe(cls, value):
        if ":" in value and _identifier(value.split(":", 1)[1]) is None:
            raise ValueError("Use a public endpoint identifier")
        return value


class Endpoint(BaseModel):
    technology: str
    resource: str
    state: Literal["online", "offline", "unknown"]
    since: float


class Wait(BaseModel):
    state: Literal["known", "unknown"]
    wait_seconds: float | None


class Result(BaseModel):
    state: Health
    source: str = SOURCE
    limitations: str = LIMITS
    observed_at: float | None = None
    unknown_since: float | None = None
    endpoints: list[Endpoint] = Field(default_factory=list, max_length=50)
    omitted: int = 0
    registration: Literal[
        "unknown", "registered", "unregistered", "rejected", "stopped", "mixed"
    ] = "unknown"
    live_channels: int | None = None
    queued_callers: int | None = None
    waits: list[Wait] = Field(default_factory=list, max_length=50)
    cause: str = DIAGNOSIS
    clarification: str | None = Field(default=None, max_length=1000)
    choices: list[str] = Field(default_factory=list, max_length=20)


def _identifier(value):
    from services.credential_spans import credential_spans
    from services.viewer_projection import routing_id

    if (
        not isinstance(value, str)
        or re.search(r"(?:\d[_.-]*){7}", value)
        or credential_spans(value, template=True)
    ):
        return None
    # Numeric extension labels are public selectors, not telephone identities.
    if re.fullmatch(r"\d{1,6}", value):
        return value
    return routing_id(value, None)


async def _read():
    async with asyncio.timeout(4):
        async with _lock:
            return await _client.read()


def _state(snapshot, endpoints=None):
    if snapshot.coverage.state != "known":
        return "unknown"
    rows = snapshot.endpoints if endpoints is None else endpoints
    if any(e.state == "offline" for e in rows):
        return "not_healthy"
    if not rows or any(e.state == "unknown" for e in rows):
        return "unknown"
    return "healthy"


def _base(snapshot, state):
    return {
        "state": state,
        "observed_at": snapshot.observed_at,
        "unknown_since": (
            snapshot.coverage.since if snapshot.coverage.state == "unknown" else None
        ),
    }


async def health_word(name, args):
    # Audience projection occurs before any detail is returned to dispatcher/model.
    if (
        getattr(args, "name", None) is not None
        or getattr(args, "agent", None) is not None
    ):
        return {"state": "unknown"}
    snapshot = await _read()
    if (
        name == "pbx_trunk_status"
        or name == "pbx_diagnose"
        and args.subject.startswith("trunk:")
    ):
        state = "unknown"
    elif name == "pbx_live_calls":
        state = "healthy" if snapshot.coverage.state == "known" else "unknown"
    else:
        resource = getattr(args, "resource", None) or (
            args.subject.split(":", 1)[1]
            if name == "pbx_diagnose" and ":" in args.subject
            else None
        )
        state = _state(
            snapshot,
            (
                [e for e in snapshot.endpoints if e.resource == resource]
                if resource
                else None
            ),
        )
    return {"state": state}


async def _endpoints(args, trunk=False, technology=None):
    snapshot = await _read()
    rows = [
        e
        for e in snapshot.endpoints
        if (args.resource is None or e.resource == args.resource)
        and (technology is None or e.technology == technology)
    ]
    safe = [e for e in rows if _identifier(e.resource) and _identifier(e.technology)]
    return {
        **_base(snapshot, "unknown" if trunk else _state(snapshot, rows)),
        "endpoints": [e.model_dump() for e in safe[:50]],
        "omitted": len(rows) - min(50, len(safe)),
    }


async def _registration_reader(principal):
    """Only direct human authority can cross the curated-helper boundary."""
    from services.pbx_commands import registration_reads_enabled

    if not await asyncio.to_thread(registration_reads_enabled):
        return None
    if not principal.has("config.read"):
        return None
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
    ):
        if not await asyncio.to_thread(current, principal):
            from assistant.dispatcher import ToolError

            raise ToolError("forbidden")
        return principal.on_behalf_of
    return None


async def _registration(principal, resource):
    person = await _registration_reader(principal)
    if person is None:
        return None
    from services.pbx_commands import read_registrations, RegistrationObservation

    unknown = {
        "state": "unknown",
        "registration": "unknown",
        "source": REGISTRATION_SOURCE,
        "limitations": REGISTRATION_LIMITS,
        "observed_at": None,
        "unknown_since": None,
    }
    try:
        async with asyncio.timeout(4):
            sample = await read_registrations(person)
    except Exception:
        sample = None
    # Recheck the exact signed-channel binding after helper I/O, before output.
    if getattr(principal, "audience", None):
        from services.chat_authority import current

        if not await asyncio.to_thread(current, principal):
            from assistant.dispatcher import ToolError

            raise ToolError("forbidden")
    now = _now()
    if (
        not isinstance(sample, RegistrationObservation)
        or not math.isfinite(sample.observed_at)
        or not now - 15 <= sample.observed_at <= now + 5
        or sample.coverage != "known"
    ):
        return unknown
    rows = sample.registrations
    if resource is not None:
        # The selector names a registration object directly. Do not classify an
        # endpoint as a trunk or infer a registration from an endpoint's state.
        wanted = hashlib.sha256(resource.encode()).hexdigest()[:24]
        rows = [row for row in rows if row.registration_id == wanted]
    if not rows:
        return {**unknown, "observed_at": sample.observed_at}
    if resource is None and len(rows) > 1:
        return {
            **unknown,
            "observed_at": sample.observed_at,
            "clarification": "Which phone line do you mean? More than one outgoing registration is configured; choose its verified name in a direct administrator chat.",
        }
    statuses = {row.status for row in rows}
    registration = next(iter(statuses)) if len(statuses) == 1 else "mixed"
    return {
        **unknown,
        "state": "healthy" if statuses == {"registered"} else "not_healthy",
        "registration": registration,
        "observed_at": sample.observed_at,
    }


@tool(
    "pbx_trunk_status",
    capability="config.read",
    args=Selection,
    returns=Result,
    summary="Read one verified outgoing phone line by its configured display name. The main line resolves only with exactly one current registration; multiple or missing matches require the returned clarification. Never infer a trunk from endpoint state or invent a registration identifier.",
)
async def trunk_status(principal, args):
    if (
        args.name is not None
        or args.resource is None
        and (
            getattr(principal, "is_admin", False)
            or getattr(getattr(principal, "on_behalf_of", None), "is_admin", False)
        )
    ):
        from services import chat_phone_lines

        snapshot = await chat_phone_lines.view(principal)
        resolved = chat_phone_lines.resolve(snapshot, args.name)
        if resolved["state"] != "resolved":
            return {
                "state": "unknown",
                "source": REGISTRATION_SOURCE,
                "limitations": REGISTRATION_LIMITS,
                "clarification": resolved["question"],
                "choices": resolved["choices"],
                "observed_at": snapshot["observed_at"],
            }
        line = resolved["line"]
        return {
            "state": "healthy" if line["status"] == "registered" else "not_healthy",
            "source": REGISTRATION_SOURCE,
            "limitations": REGISTRATION_LIMITS,
            "observed_at": snapshot["observed_at"],
            "registration": line["status"],
        }
    try:
        result = await _endpoints(args, True)
    except Exception:
        # ARI coverage and registration are independent sources. A missing
        # endpoint snapshot must not suppress a fresh curated observation.
        result = {
            "state": "unknown",
            "observed_at": None,
            "unknown_since": None,
            "endpoints": [],
            "omitted": 0,
        }
    registration = await _registration(principal, args.resource)
    return {**result, **registration} if registration is not None else result


@tool(
    "pbx_extension_status",
    capability="config.read",
    args=Selection,
    returns=Result,
    summary="Read a configured transfer phone by name/agent scope, or a user-supplied public endpoint identifier. Resolve names from current aliases; never guess a person's extension. If missing or ambiguous, ask the returned one question.",
)
async def extension_status(principal, args):
    if args.name is not None or args.agent is not None:
        from services import chat_pbx_names

        resolved = await asyncio.to_thread(
            chat_pbx_names.resolve_extension, principal, args.name, args.agent
        )
        if resolved["state"] != "resolved":
            return {
                "state": "unknown",
                "clarification": resolved["question"],
                "choices": resolved["choices"],
            }
        result = await _endpoints(
            Selection(resource=resolved["resource"]), technology=resolved["technology"]
        )
        current = await asyncio.to_thread(
            chat_pbx_names.resolve_extension, principal, args.name, args.agent
        )
        if current != resolved:
            return {
                "state": "unknown",
                "clarification": "Which extension phone do you mean? Its current transfer configuration changed; check it before trying again.",
            }
        result["endpoints"] = [
            e for e in result["endpoints"] if e["technology"] == resolved["technology"]
        ]
        if not result["endpoints"]:
            result["state"] = "unknown"
        return result
    return await _endpoints(args)


@tool(
    "pbx_live_calls",
    capability="calls.read",
    args=NoArgs,
    returns=Result,
    summary="Read observed live-channel and queue counts and waits, without caller or channel identity.",
)
async def live_calls(principal, args):
    snapshot = await _read()
    known = snapshot.coverage.state == "known"
    return {
        **_base(snapshot, "healthy" if known else "unknown"),
        "live_channels": snapshot.live_channels if known else None,
        "queued_callers": snapshot.queued_callers if known else None,
        "waits": [
            {"state": q.state, "wait_seconds": q.wait_seconds if known else None}
            for q in snapshot.queues[:50]
        ],
        "omitted": max(0, len(snapshot.queues) - 50),
    }


@tool(
    "pbx_diagnose",
    capability="config.read",
    args=DiagnoseArgs,
    returns=Result,
    summary="Explain limited observed pbx, extension:<identifier> or trunk:<registration object> state; only the enabled fixed registration read may query the helper.",
)
async def diagnose(principal, args):
    if args.subject.startswith("trunk:"):
        result = await trunk_status(
            principal, Selection(resource=args.subject.split(":", 1)[1])
        )
        return {
            **result,
            "cause": DIAGNOSIS,
            "limitations": result.get("limitations", LIMITS)
            + " A fuller diagnosis needs the FreePBX add-on; it was not queried.",
        }
    snapshot = await _read()
    rows = (
        [e for e in snapshot.endpoints if e.resource == args.subject.split(":", 1)[1]]
        if ":" in args.subject
        else snapshot.endpoints
    )
    state = "unknown" if args.subject.startswith("trunk:") else _state(snapshot, rows)
    cause = (
        "AVA observed an offline endpoint. " + DIAGNOSIS
        if state == "not_healthy"
        else DIAGNOSIS
    )
    return {
        **_base(snapshot, state),
        "cause": cause,
        "limitations": LIMITS
        + " A fuller diagnosis needs the FreePBX add-on; it was not queried.",
    }
