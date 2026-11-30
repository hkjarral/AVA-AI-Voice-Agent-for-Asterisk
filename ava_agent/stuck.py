# SPDX-License-Identifier: Elastic-2.0
"""Deterministic stuck detector over the last 20 events since the latest user message (§3.5)."""

from dataclasses import dataclass, field
import json

WINDOW = 20
REPEAT = 3
OVERFLOW = 2


@dataclass(frozen=True)
class Stuck:
    pattern: str
    tried: str
    got: str
    evidence: list = field(default_factory=list)

    def message(self):
        return (
            f"I'm going in circles: tried {self.tried}, got {self.got}. "
            "Want me to try a different approach or stop?"
        )


def _short(value, limit=80):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _since_user(events):
    start = 0
    for index, event in enumerate(events):
        if event["kind"] == "user":
            start = index + 1
    return events[start:][-WINDOW:]


def detect(events):
    recent = _since_user(events)
    calls = {}
    order = []
    outcomes = []
    for event in recent:
        payload = event["payload"]
        if event["kind"] == "tool_call":
            calls[payload["id"]] = payload
            order.append(payload)
        elif event["kind"] in ("tool_result", "tool_result_ref"):
            call = calls.get(payload.get("tool_call_id"))
            if call is not None and not payload.get("not_run"):
                outcomes.append((call, payload))

    # A/B alternation for at least three cycles.
    signatures = [(c["name"], c.get("args_hash")) for c in order]
    if len(signatures) >= 2 * REPEAT:
        tail = signatures[-2 * REPEAT:]
        a, b = tail[0], tail[1]
        if a != b and all(sig == (a if i % 2 == 0 else b) for i, sig in enumerate(tail)):
            return Stuck("alternation", f"{a[0]} and {b[0]} in turn", "no progress between them")

    # Identical call -> identical result, or identical call -> error, three times.
    by_signature = {}
    for call, result in outcomes:
        key = (call["name"], call.get("args_hash"))
        by_signature.setdefault(key, []).append((call, result))
    for (name, _), items in by_signature.items():
        errors = [r for _, r in items if r.get("error")]
        if len(errors) >= REPEAT:
            return Stuck("repeated_error", f"{name} {_short(items[0][0].get('arguments', {}))}", f"the error {_short(errors[-1]['error'])}")
        hashes = {}
        for _, result in items:
            if not result.get("error") and result.get("result_sha256"):
                hashes[result["result_sha256"]] = hashes.get(result["result_sha256"], 0) + 1
        if any(count >= REPEAT for count in hashes.values()):
            refs = sorted({ref for _, r in items for ref in r.get("evidence_refs", [])})
            return Stuck("repeated_result", f"{name} {_short(items[0][0].get('arguments', {}))}", "the same result each time", refs)

    # Three consecutive assistant events without a tool call or a question.
    run = 0
    has_calls = {e["seq"] for e in recent if e["kind"] == "assistant" and e["payload"].get("tool_call_ids")}
    for event in recent:
        if event["kind"] == "assistant":
            content = event["payload"].get("content") or ""
            if event["seq"] in has_calls or "?" in content:
                run = 0
            else:
                run += 1
                if run >= REPEAT:
                    return Stuck("no_progress", "answering without new evidence", "no progress")
        elif event["kind"] == "user":
            run = 0

    overflows = [e for e in recent if e["kind"] == "error" and e["payload"].get("code") == "context_overflow"]
    if len(overflows) >= OVERFLOW:
        return Stuck("context_overflow", "fitting the history into the model", "context overflow twice")
    return None
