"""Ask-scoped draft budget, shared by the serialized store writes for one conversation."""

import json
from contextvars import ContextVar
from dataclasses import dataclass, field

from assistant.dispatcher import ToolError


@dataclass
class DraftSession:
    created: dict[str, str] = field(default_factory=dict)

    def store(self, kind, target, changes, create):
        from assistant.proposals import current_revision, get

        # Validation and the proposal store use the same live target under writer_lock.
        canonical = sorted(changes, key=lambda change: change["path"])
        key = json.dumps(
            [kind, target, canonical], sort_keys=True, separators=(",", ":")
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
