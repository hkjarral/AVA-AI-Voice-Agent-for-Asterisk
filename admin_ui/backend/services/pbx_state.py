"""Private typed read of cached signed engine PBX observations.

No ARI queries, call control, public route, alerts, or raw observation cache.
Unavailable evidence is unknown from first local detection, never from an
invented engine boot time. A long-lived client preserves that detection time;
after an Admin restart it can only report the new detection time. Engine elapsed
ages are translated using its fresh UTC sample timestamp, not Admin uptime.
"""

import asyncio
import json
import time
from typing import Annotated, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, model_validator

from services.engine_pairing import PairingUnavailable, signed_json_request
from services.pairing_checks import model_loopback_targets

PATH = "/pbx/state"
MAX_RESPONSE_BYTES = 1024 * 1024
MAX_SAMPLE_AGE = 15
MAX_FUTURE_SKEW = 5
MAX_SNAPSHOT_AGE = 60
Age = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]
Count = Annotated[StrictInt, Field(ge=0, le=500)]
Identifier = Annotated[StrictStr, Field(min_length=1, max_length=256)]


class _Data(BaseModel):
    # Project fields explicitly. Upstream private extras never leave this read.
    model_config = ConfigDict(extra="ignore", frozen=True)


class _Coverage(_Data):
    state: Literal["known", "unknown"]
    age_seconds: Age | None


class _Endpoint(_Data):
    technology: Annotated[StrictStr, Field(min_length=1, max_length=32)]
    resource: Identifier
    state: Literal["online", "offline", "unknown"]
    since_seconds: Age | None


class _Queue(_Data):
    channel_id: Identifier
    queue: Identifier
    state: Literal["known", "unknown"]
    wait_seconds: Age | None


class Waiter(_Data):
    subject: Annotated[StrictStr, Field(pattern=r"^wait:[a-p]{64}$")]
    state: Literal["known", "unknown"]
    reason: Literal[
        "ringing",
        "awaiting_acceptance",
        "awaiting_handoff",
        "destination_offline",
        "destination_busy",
        "no_destination_configured",
        "ended",
        "unknown",
    ]
    wait_seconds: Age | None

    @model_validator(mode="after")
    def consistent(self):
        timed = self.reason in {"ringing", "awaiting_acceptance", "awaiting_handoff"}
        if self.state == "unknown" and (
            self.reason != "unknown" or self.wait_seconds is not None
        ):
            raise ValueError("Unknown waiter cannot assert a cause or duration")
        if self.state == "known" and (
            self.reason == "unknown" or timed != (self.wait_seconds is not None)
        ):
            raise ValueError("Invalid waiter evidence")
        return self


class _Wire(_Data):
    schema_version: StrictInt
    observed_at: Age
    coverage: _Coverage
    live_channels: Count | None
    queued_callers: Count | None
    endpoints: Annotated[list[_Endpoint], Field(max_length=500)]
    queues: Annotated[list[_Queue], Field(max_length=500)]
    trunk_registration: Literal["unknown"]
    waiters: Annotated[list[Waiter], Field(max_length=500)] = Field(
        default_factory=list
    )

    @model_validator(mode="after")
    def consistent(self):
        if self.schema_version != 1:
            raise ValueError("Unsupported observation schema")
        ages = [self.coverage.age_seconds]
        ages += [e.since_seconds for e in self.endpoints]
        ages += [q.wait_seconds for q in self.queues]
        ages += [w.wait_seconds for w in self.waiters]
        if len({w.subject for w in self.waiters}) != len(self.waiters):
            raise ValueError("Duplicate waiter")
        if any(age is not None and age > self.observed_at for age in ages):
            raise ValueError("Invalid observation age")
        identities = [(e.technology, e.resource) for e in self.endpoints]
        if len(set(identities)) != len(identities):
            raise ValueError("Duplicate endpoint")
        if len({q.channel_id for q in self.queues}) != len(self.queues):
            raise ValueError("Duplicate queue channel")
        for identifier in [v for identity in identities for v in identity] + [
            v for q in self.queues for v in (q.channel_id, q.queue)
        ]:
            if identifier != identifier.strip() or any(
                ord(c) < 32 or ord(c) == 127 for c in identifier
            ):
                raise ValueError("Invalid observation identifier")
        if self.coverage.state == "known":
            if (
                self.coverage.age_seconds is None
                or self.coverage.age_seconds >= MAX_SNAPSHOT_AGE
                or self.live_channels is None
                or self.queued_callers is None
                or self.queued_callers != len(self.queues)
                or self.live_channels < self.queued_callers
                or any(q.state != "known" for q in self.queues)
                or any(
                    e.state != "unknown" and e.since_seconds is None
                    for e in self.endpoints
                )
            ):
                raise ValueError("Incomplete known observation")
        elif (
            any(w.state != "unknown" for w in self.waiters)
            or self.live_channels is not None
            or self.queued_callers is not None
            or any(e.state != "unknown" for e in self.endpoints)
            or any(
                q.state != "unknown" or q.wait_seconds is not None for q in self.queues
            )
        ):
            raise ValueError("Unknown coverage cannot assert current health")
        return self


class Coverage(_Data):
    state: Literal["known", "unknown"]
    since: Age


class Endpoint(_Data):
    technology: str
    resource: str
    state: Literal["online", "offline", "unknown"]
    since: Age


class Queue(_Queue):
    pass


class PBXState(_Data):
    schema_version: Literal[1] = 1
    observed_at: Age | None = None
    coverage: Coverage
    live_channels: Count | None = None
    queued_callers: Count | None = None
    endpoints: list[Endpoint] = Field(default_factory=list)
    queues: list[Queue] = Field(default_factory=list)
    trunk_registration: Literal["unknown"] = "unknown"
    waiters: list[Waiter] = Field(default_factory=list)


class PBXStateClient:
    """One request per read; caller serializes reads on a long-lived instance.

    No last-known healthy cache is served through a failure. The shared signer
    enforces the numeric-loopback destination and fixed GET-path allowlist.
    """

    def __init__(self, *, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._unknown_since: float | None = None
        self._last_sample: float | None = None
        self._last_anchor: float | None = None

    def _unknown(self, now: float, since: float | None = None) -> PBXState:
        since = min(now, since) if since is not None else now
        self._unknown_since = (
            min(self._unknown_since, since)
            if self._unknown_since is not None
            else since
        )
        return PBXState(coverage=Coverage(state="unknown", since=self._unknown_since))

    async def read(self) -> PBXState:
        try:
            async with asyncio.timeout(3):
                targets = await asyncio.to_thread(model_loopback_targets, PATH)
                if not targets:
                    return self._unknown(self._clock())
                target = targets[0]
                raw, headers = await asyncio.to_thread(
                    signed_json_request, "GET", target, None
                )
                async with httpx.AsyncClient(
                    trust_env=False,
                    follow_redirects=False,
                    timeout=httpx.Timeout(2.5, connect=0.5),
                ) as client:
                    async with client.stream(
                        "GET",
                        target,
                        content=raw,
                        headers={**headers, "Accept-Encoding": "identity"},
                    ) as response:
                        if (
                            response.status_code != 200
                            or response.headers.get("Content-Encoding", "identity")
                            != "identity"
                        ):
                            return self._unknown(self._clock())
                        body = bytearray()
                        async for chunk in response.aiter_raw(chunk_size=65536):
                            if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                                return self._unknown(self._clock())
                            body.extend(chunk)
                        wire = _Wire.model_validate(json.loads(body))
            now = self._clock()
            if not now - MAX_SAMPLE_AGE <= wire.observed_at <= now + MAX_FUTURE_SKEW:
                return self._unknown(now)
            if (
                wire.coverage.state == "known"
                and max(0, now - wire.observed_at) + wire.coverage.age_seconds
                >= MAX_SNAPSHOT_AGE
            ):
                return self._unknown(now)
            # Only this authenticated wire reader permits bounded engine clock
            # skew. Anchor elapsed ages to local receipt time when the engine is
            # ahead, without adding observation time or hiding reordered samples.
            if self._last_sample is not None and wire.observed_at < self._last_sample:
                return self._unknown(now)
            observed_at = (
                self._last_anchor
                if wire.observed_at == self._last_sample
                else min(now, wire.observed_at)
            )
            if now - observed_at > MAX_SAMPLE_AGE or (
                wire.coverage.state == "known"
                and now - observed_at + wire.coverage.age_seconds >= MAX_SNAPSHOT_AGE
            ):
                return self._unknown(now)
            self._last_sample = wire.observed_at
            self._last_anchor = observed_at
            if wire.coverage.state == "unknown":
                since = (
                    None
                    if wire.coverage.age_seconds is None
                    else observed_at - wire.coverage.age_seconds
                )
                coverage = self._unknown(now, since).coverage
            else:
                self._unknown_since = None
                coverage = Coverage(
                    state="known",
                    since=min(now, observed_at - wire.coverage.age_seconds),
                )
            return PBXState(
                observed_at=observed_at,
                coverage=coverage,
                live_channels=wire.live_channels,
                queued_callers=wire.queued_callers,
                endpoints=[
                    Endpoint(
                        technology=e.technology,
                        resource=e.resource,
                        state=e.state,
                        since=(
                            min(now, observed_at - e.since_seconds)
                            if e.since_seconds is not None
                            else coverage.since
                        ),
                    )
                    for e in wire.endpoints
                ],
                queues=[Queue.model_validate(q.model_dump()) for q in wire.queues],
                waiters=wire.waiters,
            )
        except (
            OSError,
            TimeoutError,
            ValueError,
            RecursionError,
            httpx.HTTPError,
            PairingUnavailable,
        ):
            return self._unknown(self._clock())
