"""Best-effort call moments for live call cards: ringing, answered and ended.

Moments ride the live-status push credential to Core. ``note`` never awaits, blocks
or raises: it records the latest moment per call and one debounced task posts the
batch from a worker thread, so the audio path never waits on Admin.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from datetime import datetime
import time
from typing import Any, Awaitable, Callable, Mapping

from src.live_status_publisher import LiveStatusPublisherConfig, _post_json

PHASES = ("ringing", "answered", "ended")
_RANK = {phase: index for index, phase in enumerate(PHASES)}
DEBOUNCE_SECONDS = 1.0  # Lets the agent resolve after admission and folds quick sequences.
MAX_PENDING = 64
MAX_TRACKED = 512
FACTS = ("caller_number", "caller_name", "called_number", "agent", "started_at")

Resolver = Callable[[], Awaitable[Mapping[str, Any] | None]]


def _fact(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and value.strip() and value.strip().lower() not in ("unknown", "anonymous"):
        return value.strip()[:64]
    return None


class CallMoments:
    def __init__(self, config: LiveStatusPublisherConfig, *, logger: Any | None = None,
                 post: Callable[[str, dict, str, float], Any] | None = None,
                 debounce: float = DEBOUNCE_SECONDS, clock: Callable[[], float] = time.time) -> None:
        self.config = config
        self._logger = logger
        self._post = post or _post_json
        self._debounce = debounce
        self._clock = clock
        self._pending: dict[str, dict] = {}
        self._resolvers: dict[str, Resolver] = {}
        self._tracked: "OrderedDict[str, bool]" = OrderedDict()  # call -> AVA answered
        self._task: asyncio.Task | None = None

    @classmethod
    def from_env(cls, *, logger: Any | None = None) -> "CallMoments":
        return cls(LiveStatusPublisherConfig.from_env("ai_engine"), logger=logger)

    @property
    def enabled(self) -> bool:
        return self.config.enabled

    @property
    def endpoint(self) -> str:
        return f"{self.config.admin_url}/api/system/live-status/call-moments"

    def note(self, call_id: str, phase: str, facts: Mapping[str, Any] | None = None, *,
             resolve: Resolver | None = None) -> None:
        """Queue a moment. An end is sent only for calls announced earlier."""
        try:
            if not self.enabled or phase not in _RANK or not isinstance(call_id, str) or not call_id:
                return
            if phase == "ended" and call_id not in self._tracked:
                return
            current = self._pending.get(call_id)
            if current is None and len(self._pending) >= MAX_PENDING:
                return
            answered = self._tracked.pop(call_id, False) or phase == "answered"
            if phase != "ended":
                self._tracked[call_id] = answered
                while len(self._tracked) > MAX_TRACKED:
                    self._tracked.popitem(last=False)
            moment = dict(current or {"call": call_id, "phase": phase})
            if _RANK[phase] >= _RANK[moment["phase"]]:
                moment["phase"] = phase
            moment["answered"] = answered
            for key in FACTS:
                value = _fact((facts or {}).get(key))
                if value:
                    moment[key] = value
            self._pending[call_id] = moment
            if resolve is not None:
                self._resolvers[call_id] = resolve
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._flush(), name="call-moments-publish")
        except Exception as exc:  # Never disturb the call path.
            self._log(exc)

    async def _flush(self) -> None:
        try:
            while self._pending:
                await asyncio.sleep(self._debounce)
                pending, self._pending = self._pending, {}
                resolvers, self._resolvers = self._resolvers, {}
                batch = []
                for call_id, moment in pending.items():
                    resolve = resolvers.get(call_id)
                    if resolve is not None:
                        try:
                            extra = await resolve()
                        except Exception as exc:
                            self._log(exc)
                            extra = {}
                        if extra is None:  # Not an ordinary inbound call: forget it entirely.
                            self._tracked.pop(call_id, None)
                            continue
                        for key in FACTS:
                            value = _fact(extra.get(key))
                            if value:
                                moment[key] = value
                    batch.append(moment)
                if batch:
                    await asyncio.to_thread(self._post, self.endpoint, {"moments": batch},
                                            self.config.token, self.config.timeout_seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._log(exc)

    def _log(self, exc: BaseException) -> None:
        if self._logger:
            try:
                self._logger.debug("Call moment publish failed", error=str(exc))
            except Exception:
                pass
