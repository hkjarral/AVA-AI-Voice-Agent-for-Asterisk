"""Ask-scoped draft budget, shared by the serialized store writes for one conversation."""

import json
from contextvars import ContextVar
from dataclasses import dataclass, field

from assistant.dispatcher import CurrentValues, ToolError
from assistant.review_setting import ReviewSetting
from assistant.model_results import model_result
from assistant.redaction import redact_for


@dataclass
class DraftSession:
    created: dict[str, str] = field(default_factory=dict)

    review: ReviewSetting | None = None
    directory: list[dict] | None = None
    directory_words: tuple[str, ...] = ()
    operator_quotes: dict[str, str] = field(default_factory=dict)
    seen: set[str] = field(default_factory=set)
    pending: set[str] = field(default_factory=set)
    scoped_fields: set[tuple] = field(default_factory=set)

    # A parallel call in the same completion has not seen its sibling's result.
    def next_turn(self):
        self.seen.update(self.pending)
        self.pending.clear()

    def check_scope(self, kind, target, changes):
        scope = (kind, target, tuple(sorted(change["path"] for change in changes)))
        if self.seen and scope not in self.scoped_fields:
            # Prose in a reviewed field cannot authorize editing a different field.
            raise ToolError("forbidden")
        self.scoped_fields.add(scope)

    def require_current(self, principal, kind, target, changes):
        current = {row["path"]: row["before"] for row in changes}
        key = json.dumps([kind, target, current], sort_keys=True)
        if key not in self.seen:
            payload = {
                "current_values": {path: redact_for(principal, value) for path, value in current.items()},
                "instruction": "Review these values. To draft a change, request the same target and fields again.",
            }
            # A truncated model result cannot acknowledge the fields' actual current values.
            if json.loads(model_result("", payload, {})).get("untrusted_tool_result") != payload:
                raise ToolError("too_large")
            self.pending.add(key)
            raise CurrentValues(payload)

    def store(self, kind, target, changes, create):
        from assistant.proposals import current_revision, get

        # Validation and the proposal store use the same live target under writer_lock.
        canonical = sorted(changes, key=lambda change: change["path"])
        key = json.dumps(
            [kind, target, canonical, self.operator_quotes], sort_keys=True, separators=(",", ":")
        )
        if key in self.created:
            saved = get(self.created[key])
            if (
                saved
                and saved["state"] == "pending"
                and saved["version"] == 1
                and saved["base_rev"] == current_revision(target)
            ):
                return saved
            raise ToolError("superseded")
        if len(self.created) >= 3:
            raise ToolError("proposal_limit")
        saved = create()
        self.created[key] = saved["id"]
        return saved


active_session: ContextVar[DraftSession | None] = ContextVar(
    "ask_draft_session", default=None
)
