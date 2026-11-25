"""Bounded read-only PBX state reducer; no I/O, tasks, logging, or call control.

The transport owner serializes calls, tags events with the connection generation,
and brackets a *complete* endpoints + channels fetch with snapshot_token/reconcile.
A raced fetch must be retried; partial or truncated inventories must not be passed
as complete. ``now`` is an injected nondecreasing monotonic seconds clock. Queue
wait is elapsed time since locally observing entry, never channel age. Adapters
must not replay events from an earlier connection under the new generation.

Endpoint states come only from reconciled ARI endpoint inventories. No endpoint,
contact, trunk-registration or queue-member event mapping is inferred here.
Authorization and alerts belong to later integration; this private internal view
contains endpoint/queue/channel identifiers and is not a public response schema.
"""

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Any


def _text(value: Any, limit: int = 256) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > limit
        or value != value.strip()
        or any(ord(c) < 32 or ord(c) == 127 for c in value)
    ):
        raise ValueError("Invalid bounded identifier")
    return value


@dataclass(frozen=True)
class _Channel:
    state: str
    queue: str | None
    entered_at: float | None = None
    entry_stamp: float | None = None


class PBXObserver:
    """Single-owner state machine with O(configured inventory cap) memory.

    Snapshots are bounded lists/tuples, not unbounded iterators. Oversize or invalid
    data makes coverage unknown rather than publishing a truncated healthy view.
    A fresh complete snapshot is required at least every ``max_age`` seconds;
    unrelated events cannot keep an old endpoint inventory healthy indefinitely.
    """

    def __init__(
        self,
        *,
        now: float,
        max_endpoints: int = 500,
        max_channels: int = 500,
        max_age: float = 60,
    ):
        if any(
            type(n) is not int or not 1 <= n <= 5000
            for n in (max_endpoints, max_channels)
        ):
            raise ValueError("Invalid inventory cap")
        if (
            type(max_age) not in (int, float)
            or not math.isfinite(max_age)
            or max_age <= 0
        ):
            raise ValueError("Invalid freshness bound")
        self._last_now = float("-inf")
        self._time(now)
        self._max_endpoints = max_endpoints
        self._max_channels = max_channels
        self._max_age = max_age
        self._generation = 0
        self._revision = 0
        self._connected = False
        self._unknown_since = now
        self._snapshot_at = None
        self._endpoints: dict[tuple[str, str], tuple[str, float]] = {}
        self._channels: dict[str, _Channel] = {}

    def _time(self, now):
        if (
            type(now) not in (float, int)
            or not math.isfinite(now)
            or now < self._last_now
        ):
            raise ValueError("Clock must be finite and nondecreasing")
        self._last_now = now

    def _invalidate(self, now):
        if self._unknown_since is None:
            self._unknown_since = now
        self._channels = {
            key: _Channel(c.state, c.queue, entry_stamp=c.entry_stamp)
            for key, c in self._channels.items()
        }

    def _freshness(self, now):
        if self._snapshot_at is not None and now >= self._snapshot_at + self._max_age:
            self._invalidate(self._snapshot_at + self._max_age)

    def connected(self, *, now: float) -> int:
        """Begin a new socket generation, still unknown until reconciliation."""
        self._time(now)
        self._freshness(now)
        self._invalidate(now)
        self._connected = True
        self._generation += 1
        self._revision += 1
        return self._generation

    def disconnected(self, *, now: float) -> None:
        self._time(now)
        self._freshness(now)
        self._connected = False
        self._revision += 1
        self._invalidate(now)

    def snapshot_token(self) -> tuple[int, int]:
        return self._generation, self._revision

    def _list(self, values, cap):
        if not isinstance(values, (list, tuple)) or len(values) > cap:
            raise ValueError("Inventory is incomplete or too large")
        return values

    def _channel(self, item):
        if not isinstance(item, dict):
            raise ValueError("Invalid channel")
        identifier = _text(item.get("id"))
        state = _text(item.get("state", "unknown"), 32)
        dialplan = item.get("dialplan", {})
        if not isinstance(dialplan, dict):
            raise ValueError("Invalid dialplan")
        queue = None
        if dialplan.get("app_name") == "Queue":
            arguments = _text(dialplan.get("app_data"), 1024)
            queue = _text(arguments.split(",", 1)[0])
        return identifier, _Channel(state, queue)

    def reconcile(self, token, endpoints, channels, *, now: float) -> bool:
        """Atomically install an exact, complete, non-raced paired snapshot."""
        self._time(now)
        self._freshness(now)
        if not self._connected or token != self.snapshot_token():
            return False
        try:
            parsed_endpoints = {}
            for item in self._list(endpoints, self._max_endpoints):
                if not isinstance(item, dict):
                    raise ValueError("Invalid endpoint")
                key = (_text(item.get("technology"), 32), _text(item.get("resource")))
                state = item.get("state", "unknown")
                if (
                    state not in ("online", "offline", "unknown")
                    or key in parsed_endpoints
                ):
                    raise ValueError("Invalid endpoint state or duplicate")
                prior = self._endpoints.get(key)
                since = (
                    prior[1]
                    if prior and prior[0] == state and self._unknown_since is None
                    else now
                )
                parsed_endpoints[key] = (state, since)
            parsed_channels = {}
            for item in self._list(channels, self._max_channels):
                key, value = self._channel(item)
                if key in parsed_channels:
                    raise ValueError("Duplicate channel")
                prior = self._channels.get(key)
                if prior and value.queue and prior.queue == value.queue:
                    value = _Channel(
                        value.state, value.queue, prior.entered_at, prior.entry_stamp
                    )
                parsed_channels[key] = value
        except (ValueError, TypeError):
            self._invalidate(now)
            self._revision += 1
            return False
        self._endpoints = parsed_endpoints
        self._channels = parsed_channels
        self._snapshot_at = now
        self._unknown_since = None
        self._revision += 1
        return True

    def observe(self, event, *, generation: int, now: float) -> bool:
        """Reduce evidenced channel events. Unknown event types are ignored."""
        self._time(now)
        self._freshness(now)
        if (
            not self._connected
            or generation != self._generation
            or not isinstance(event, dict)
        ):
            return False
        kind = event.get("type")
        if kind not in (
            "ChannelCreated",
            "ChannelStateChange",
            "ChannelDialplan",
            "ChannelDestroyed",
        ):
            return False
        try:
            raw = event.get("channel")
            if not isinstance(raw, dict):
                raise ValueError("Invalid channel event")
            key = _text(raw.get("id"))
            if kind == "ChannelDestroyed":
                self._channels.pop(key, None)
            else:
                if (
                    key not in self._channels
                    and len(self._channels) >= self._max_channels
                ):
                    raise ValueError("Channel limit exceeded")
                key, value = self._channel(raw)
                prior = self._channels.get(key)
                if kind == "ChannelDialplan":
                    # The actual fixture emits these top-level fields at app entry.
                    app = _text(event.get("dialplan_app"), 64)
                    queue = None
                    stamp = None
                    if app == "Queue":
                        queue = _text(
                            _text(event.get("dialplan_app_data"), 1024).split(",", 1)[0]
                        )
                        parsed_stamp = datetime.fromisoformat(
                            _text(event.get("timestamp"), 64)
                        )
                        if (
                            parsed_stamp.tzinfo is None
                            or parsed_stamp.utcoffset() is None
                        ):
                            raise ValueError("Event timestamp must include timezone")
                        stamp = parsed_stamp.timestamp()
                    entered = None
                    if queue:
                        same = (
                            prior
                            and prior.queue == queue
                            and prior.entry_stamp == stamp
                        )
                        entered = (
                            prior.entered_at
                            if same
                            else (now if self._unknown_since is None else None)
                        )
                    value = _Channel(value.state, queue, entered, stamp)
                elif prior:
                    # State/creation events are not proof of queue entry or exit.
                    value = _Channel(
                        value.state, prior.queue, prior.entered_at, prior.entry_stamp
                    )
                self._channels[key] = value
        except (ValueError, TypeError):
            self._invalidate(now)
            self._revision += 1
            return False
        self._revision += 1
        return True

    def view(self, *, now: float) -> dict:
        """Return a fresh minimal projection, never a reference to input payloads."""
        self._time(now)
        self._freshness(now)
        known = self._unknown_since is None
        return {
            "coverage": {
                "state": "known" if known else "unknown",
                "since": self._snapshot_at if known else self._unknown_since,
            },
            "live_channels": len(self._channels) if known else None,
            "queued_callers": (
                sum(c.queue is not None for c in self._channels.values())
                if known
                else None
            ),
            "endpoints": [
                {
                    "technology": key[0],
                    "resource": key[1],
                    "state": value[0] if known else "unknown",
                    "since": value[1] if known else self._unknown_since,
                }
                for key, value in sorted(self._endpoints.items())
            ],
            "channels": [
                {"channel_id": key, "state": value.state if known else "unknown"}
                for key, value in sorted(self._channels.items())
            ],
            "queues": [
                {
                    "channel_id": key,
                    "queue": value.queue,
                    "state": "known" if known else "unknown",
                    "wait_seconds": (
                        now - value.entered_at
                        if known and value.entered_at is not None
                        else None
                    ),
                }
                for key, value in sorted(self._channels.items())
                if value.queue
            ],
            "trunk_registration": "unknown",
        }
