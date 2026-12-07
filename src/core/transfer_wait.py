"""Bounded private correlation of current AVA ownership and continuous ARI facts.

No call control, user text, caller numbers, logs, or public identity projection.
Fresh complete inventory + uninterrupted event stream are necessary; a missing
session alone is never recovery. Restart changes opaque subjects; old episodes
remain unknown unless their original incarnation supplied positive completion.
"""

from dataclasses import dataclass
import hashlib
import hmac
import math
import secrets
import weakref

MAX_AGE = 20
RETIRED_TTL = 120


def _id(value):
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 256
        and value == value.strip()
        and all(ord(c) >= 32 and ord(c) != 127 for c in value)
    )


@dataclass
class Binding:
    owner: object
    record_id: str
    caller: str
    leg: str | None
    identity: str
    kind: str
    first: float | None
    touched: float
    last_reason: str | None = None
    last_known: bool = False
    evidence_at: float | None = None


class TransferWaitMonitor:
    def __init__(self, *, key=None, capacity=500):
        if type(capacity) is not int or not 1 <= capacity <= 500:
            raise ValueError("Invalid capacity")
        self.key = key or secrets.token_bytes(32)
        self.capacity = capacity
        self.channels = {}
        self.endpoints = {}
        self.bindings = {}
        self.snapshot_at = None
        self.continuous = False
        self.native_after = 0.0

    def invalidate(self, now=None):
        if now is not None:
            self.native_after = max(self.native_after, now)
        self.continuous = False
        self.channels = {
            key: (state, None) for key, (state, _) in self.channels.items()
        }
        for binding in self.bindings.values():
            binding.first = None
            binding.last_known = False
            binding.evidence_at = None

    def _fresh(self, now):
        if (
            not self.continuous
            or self.snapshot_at is None
            or not self.snapshot_at <= now < self.snapshot_at + MAX_AGE
        ):
            self.invalidate(now)
            return False
        return True

    def reconcile(self, channels, *, now, endpoints=()):
        was = self._fresh(now)
        try:
            if (
                not isinstance(channels, (list, tuple))
                or len(channels) > self.capacity
                or not isinstance(endpoints, (list, tuple))
                or len(endpoints) > self.capacity
            ):
                raise ValueError()
            parsed = {}
            for row in channels:
                key, state = row.get("id"), row.get("state")
                if (
                    not _id(key)
                    or state
                    not in {
                        "Down",
                        "Rsrvd",
                        "OffHook",
                        "Dialing",
                        "Ring",
                        "Ringing",
                        "Up",
                        "Dialing Offhook",
                        "Pre-ring",
                        "Unknown",
                    }
                    or key in parsed
                ):
                    raise ValueError()
                prior = self.channels.get(key)
                parsed[key] = (
                    state,
                    (
                        prior[1]
                        if was and prior and prior[0] == state and prior[1] is not None
                        else now
                    ),
                )
            targets = {}
            for row in endpoints:
                identity = row.get("technology"), row.get("resource")
                if (
                    not all(_id(v) for v in identity)
                    or identity in targets
                    or row.get("state") not in {"online", "offline", "unknown"}
                ):
                    raise ValueError()
                targets[identity] = row["state"]
        except (TypeError, AttributeError, ValueError):
            self.invalidate()
            return False
        self.channels = parsed
        self.endpoints = targets
        self.snapshot_at = now
        self.continuous = True
        return True

    def observe(self, event, *, now):
        known = self._fresh(now)
        row = event.get("channel") or {}
        key = row.get("id")
        kind = event.get("type")
        if not _id(key):
            self.invalidate()
            return
        if kind == "ChannelDestroyed":
            self.channels.pop(key, None)
            return
        if kind not in {"ChannelCreated", "ChannelStateChange"}:
            return
        state = row.get("state")
        prior = self.channels.get(key)
        if (
            not isinstance(state, str)
            or state
            not in {
                "Down",
                "Rsrvd",
                "OffHook",
                "Dialing",
                "Ring",
                "Ringing",
                "Up",
                "Dialing Offhook",
                "Pre-ring",
                "Unknown",
            }
            or key not in self.channels
            and len(self.channels) >= self.capacity
        ):
            self.invalidate()
            return
        self.channels[key] = (
            state,
            (
                prior[1]
                if known and prior and prior[0] == state
                else now if known else None
            ),
        )

    def _subject(self, session, identity, kind):
        value = "\0".join((session.call_id, session.history_record_id, identity, kind))
        digest = hmac.new(self.key, value.encode(), hashlib.sha256).hexdigest()
        return "wait:" + "".join(chr(97 + int(c, 16)) for c in digest)

    @staticmethod
    def _attempt(session):
        action = session.current_action
        if not isinstance(action, dict):
            return None
        if action.get("type") == "predial_transfer":
            if not _id(action.get("deferred_action_id")) or not _id(
                action.get("predial_channel_id")
            ):
                return None
            action = {
                **action,
                "id": "predial:" + action["deferred_action_id"],
                "agent_channel_id": action["predial_channel_id"],
                "waiting_handoff_confirmed": action.get("bridged") is True,
                "decision": "accepted" if action.get("bridged") is True else None,
            }
        elif action.get("type") != "attended_transfer":
            return None
        if not _id(action.get("id")) or not _id(action.get("agent_channel_id")):
            return None
        return action

    def project(self, sessions, *, leg_owners, now, known):
        if type(now) not in (float, int) or not math.isfinite(now):
            raise ValueError("Invalid clock")
        if not isinstance(sessions, (list, tuple)) or len(sessions) > self.capacity:
            self.invalidate()
            return []
        fresh = bool(known and self._fresh(now))
        if not fresh:
            self.invalidate()
        current = {id(s): s for s in sessions}
        selected = {}
        for s in sessions:
            if (
                s.routing_method == "system_phone"
                or s.cleanup_in_progress
                or s.cleanup_completed
            ):
                continue
            if (
                not _id(s.call_id)
                or not _id(s.caller_channel_id)
                or not _id(s.history_record_id)
            ):
                continue
            action = self._attempt(s)
            # Current attended ownership takes precedence over request reachability.
            request = getattr(s, "human_request", None)
            if action:
                identity = action["id"] + "\0" + action["agent_channel_id"]
                kind = "transfer"
                leg = action["agent_channel_id"]
            elif isinstance(request, dict) and _id(request.get("id")):
                identity = request["id"]
                kind = "request"
                leg = None
            else:
                continue
            subject = self._subject(s, identity, kind)
            if subject not in self.bindings:
                if len(self.bindings) >= self.capacity:
                    continue
                self.bindings[subject] = Binding(
                    weakref.ref(s),
                    s.history_record_id,
                    s.caller_channel_id,
                    leg,
                    identity,
                    kind,
                    now if fresh else None,
                    now,
                )
            selected[subject] = s
        rows = []
        for subject, b in list(self.bindings.items()):
            owner = b.owner()
            s = selected.get(subject)
            row = {
                "subject": subject,
                "state": "unknown",
                "reason": "unknown",
                "wait_seconds": None,
            }
            if fresh:
                caller = self.channels.get(b.caller)
                if caller is None or b.leg and b.leg not in self.channels:
                    row.update(state="known", reason="ended")
                elif (
                    s is owner
                    and current.get(id(owner)) is owner
                    and s.history_record_id == b.record_id
                    and not s.cleanup_in_progress
                    and not s.cleanup_completed
                    and s.routing_method != "system_phone"
                    and caller[0] == "Up"
                ):
                    if b.first is None:
                        b.first = now
                    b.touched = now
                    if b.kind == "transfer":
                        action = self._attempt(s)
                        leg = self.channels.get(b.leg)
                        if (
                            action
                            and action["id"] + "\0" + action["agent_channel_id"]
                            == b.identity
                            and leg_owners.get(b.leg) == s.call_id
                        ):
                            if (
                                action.get("waiting_handoff_confirmed") is True
                                and action.get("decision") == "accepted"
                                and leg[0] == "Up"
                            ):
                                row.update(state="known", reason="ended")
                            elif action.get("decision") not in {"accepted", "declined"}:
                                reason = (
                                    "ringing"
                                    if leg[0] in {"Ring", "Ringing"}
                                    else (
                                        (
                                            "awaiting_handoff"
                                            if action.get("type") == "predial_transfer"
                                            else "awaiting_acceptance"
                                        )
                                        if leg[0] == "Up"
                                        and action.get("answered") is True
                                        else None
                                    )
                                )
                                if reason and leg[1] is not None:
                                    row.update(
                                        state="known",
                                        reason=reason,
                                        wait_seconds=max(
                                            0.0, now - max(b.first, leg[1])
                                        ),
                                    )
                    elif not getattr(s, "transfer_active", False):
                        request = s.human_request
                        if request.get("phase") == "no_destination_configured":
                            row.update(
                                state="known", reason="no_destination_configured"
                            )
                        elif request.get("phase") == "selected":
                            target = request.get("target")
                            state = (
                                self.endpoints.get(tuple(target))
                                if isinstance(target, (tuple, list))
                                and len(target) == 2
                                else None
                            )
                            identity = (
                                "/".join(target)
                                if isinstance(target, (tuple, list))
                                and len(target) == 2
                                else ""
                            )
                            native = (getattr(s, "human_availability", None) or {}).get(
                                identity, {}
                            )
                            stamp = native.get("at")
                            native_state = (
                                native.get("state")
                                if type(stamp) in (int, float)
                                and max(now - 15, self.native_after) <= stamp <= now
                                else None
                            )
                            if native_state in {
                                "BUSY",
                                "INUSE",
                                "RINGING",
                                "RINGINUSE",
                                "ONHOLD",
                            }:
                                row.update(state="known", reason="destination_busy")
                                b.last_reason = "destination_busy"
                            elif native_state == "NOT_INUSE":
                                row.update(state="known", reason="ended")
                            elif state == "offline":
                                row.update(state="known", reason="destination_offline")
                                b.last_reason = "destination_offline"
                            elif (
                                state == "online"
                                and b.last_reason != "destination_busy"
                            ):
                                row.update(state="known", reason="ended")
                elif (
                    s is None
                    and owner is not None
                    and current.get(id(owner)) is owner
                    and b.kind == "request"
                ):
                    # A newly resolved configured target positively supersedes a
                    # prior no-default request; an ambiguous new request does not.
                    request = getattr(owner, "human_request", None)
                    if (
                        isinstance(request, dict)
                        and request.get("phase") == "selected"
                        and request.get("target")
                    ):
                        row.update(state="known", reason="ended")
            b.last_known = row["state"] == "known" and row["reason"] != "ended"
            if not b.last_known:
                b.first = None
            b.evidence_at = now
            rows.append(row)
            if subject not in selected and now - b.touched > RETIRED_TTL:
                del self.bindings[subject]
        return rows

    def lookup(self, subject, sessions, *, now):
        """Private seam only. Caller must apply normal current content grants.

        No route exposes this mapping. Exact session/record/current attempt must
        still match; it must never be used as a persisted caller identity cache.
        """
        if (
            not isinstance(sessions, (list, tuple))
            or len(sessions) > self.capacity
            or not self._fresh(now)
        ):
            return None
        b = self.bindings.get(subject)
        if (
            b is None
            or not b.last_known
            or b.evidence_at is None
            or not now - 15 <= b.evidence_at <= now
        ):
            return None
        s = b.owner()
        if (
            s is None
            or not any(candidate is s for candidate in sessions)
            or s.history_record_id != b.record_id
            or s.caller_channel_id != b.caller
            or s.cleanup_in_progress
            or s.cleanup_completed
            or s.routing_method == "system_phone"
            or b.kind == "request"
            and getattr(s, "transfer_active", False)
        ):
            return None
        action = self._attempt(s)
        current = (
            action["id"] + "\0" + action["agent_channel_id"]
            if b.kind == "transfer" and action
            else (
                (getattr(s, "human_request", None) or {}).get("id")
                if b.kind == "request"
                else None
            )
        )
        if current != b.identity:
            return None
        return {
            "call_id": s.call_id,
            "record_id": s.history_record_id,
            "caller_channel_id": s.caller_channel_id,
        }
