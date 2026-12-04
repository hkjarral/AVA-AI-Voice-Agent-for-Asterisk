"""The assistant's three draft-only tools. Applying a draft requires a separately authenticated human decision."""

import asyncio
import json
from contextvars import ContextVar
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

from agents_store import slugify
from assistant.dispatcher import ToolError
from assistant.draft_session import active_session
from assistant.registry import tool
from services.admin_state_migration import journal_path
from services.config_writers import writer_lock

# Populated by Ask for a real completion. A direct dispatch checks the active configuration.
completion_identity = ContextVar("proposal_completion_identity", default=None)
# Core handler-local receipts; only the real persistence path may populate these.
creation_receipts = ContextVar("proposal_creation_receipts", default=None)
Label = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=160),
]
Identifier = Annotated[
    str,
    StringConstraints(
        strict=True,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$",
    ),
]
Slug = Annotated[
    str,
    StringConstraints(
        strict=True, min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$"
    ),
]
Text = Annotated[str, StringConstraints(strict=True, max_length=65536)]
Reason = Annotated[
    str,
    StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=500),
]
Reasons = Annotated[dict[str, Reason], Field(max_length=32)]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Advanced(Strict):
    role_label: Label | None = None
    audio_profile: Identifier | None = None


class AgentChanges(Strict):
    display_name: Label | None = None
    engine: Identifier | None = None
    voice: Label | None = None
    greeting: Text | None = None
    prompt: Text | None = None
    tools: Annotated[list[Identifier], Field(max_length=50)] | None = None
    advanced: Advanced | None = None


class AgentDraft(AgentChanges):
    display_name: Label
    engine: Identifier


class CreateArgs(Strict):
    draft: AgentDraft
    reasons: Reasons


class UpdateArgs(Strict):
    slug: Slug
    changes: AgentChanges
    reasons: Reasons


class SettingArgs(Strict):
    section: Literal["vad", "barge_in"]
    changes: Annotated[dict[str, JsonValue], Field(min_length=1, max_length=32)]
    reason: Reason


class Change(Strict):
    path: str
    before: JsonValue
    after: JsonValue


class Proposed(Strict):
    proposal_id: str
    version: int
    content_hash: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
    summary: str
    changes: list[Change]
    reasons: dict[str, str]
    warnings: list[str]


def require_qualified_model():
    from assistant.gate import is_open, profile_check_required
    from assistant.settings import settings

    saved = {}
    actual = (None, None, None)
    try:
        saved = settings(include_model=True)
        actual = (saved.get("provider"), saved.get("model"), saved.get("qualification"))
        expected = completion_identity.get()
        if (
            saved["enabled"]
            and all(actual)
            and (expected is None or actual == expected)
            and is_open(*actual)
        ):
            return
    except Exception:
        pass
    try:
        if saved.get("enabled") and profile_check_required(*actual):
            raise ToolError("profile_check_required")
    except (KeyError, TypeError, OSError, ValueError):
        pass
    raise ToolError("proposals_disabled")


_LOGICAL = {
    "provider": "engine",
    "extra_json.pipeline": "engine",
    "tools_json": "tools",
    "role_label": "advanced.role_label",
    "audio_profile": "advanced.audio_profile",
}
_SAFE_ERRORS = {
    "not_proposable",
    "secret_in_proposal",
    "missing_reason",
    "invalid_engine",
    "invalid_tool",
    "unknown_engine",
    "unknown_tool",
    "invalid_value",
    "no_changes",
    "target_not_found",
    "superseded",
}


def _create(principal, kind, target, requested, reasons, summary, *, expected_text=None):
    from assistant.proposal_apply import prepare
    from assistant.proposals import create

    # Compare the same live state used to obtain the journal's base revision.
    with writer_lock(journal_path()):
        require_qualified_model()
        if expected_text is not None:
            from assistant.tools.text_rewrite import RewriteArgs, snapshot, authorize
            authorize(principal)
            actual = snapshot(RewriteArgs(slug=expected_text.slug, field=expected_text.field,
                                          instruction=expected_text.instruction))
            if actual != expected_text or kind != "agent_update" or target != "agent:" + expected_text.slug or set(requested) != {expected_text.field}:
                raise ToolError("superseded")
        try:
            session = active_session.get()
            if session and session.directory is not None:
                from assistant.draft_directory import read as current_directory
                if current_directory(session.directory_words) != session.directory:
                    raise ToolError("superseded")
            review = session.review if session else None
            if review and not review.permits(kind, target, requested):
                raise ToolError("forbidden")
            if review:
                summary = "Review this setting"
            changes = prepare(kind, target, requested, validate_only=True)
            if not changes:
                raise ToolError("no_changes")
            mapped = {}
            for change in changes:
                path = change["path"]
                if kind == "agent_create" and path == "is_active":
                    mapped[path] = "New agents are active when created."
                    continue
                if kind == "agent_create" and path == "is_default":
                    mapped[path] = ("There are no active agents yet." if change["after"]
                                    else "An active default agent already exists.")
                    continue
                reason = reasons.get(_LOGICAL.get(path, path))
                if not reason:
                    raise ToolError("missing_reason")
                mapped[path] = review.evidence if review else reason
            # Refuse an oversized preview before creating its durable pending row.
            if len(json.dumps([changes, mapped, summary]).encode()) > 59000:
                raise ToolError("too_large")

            from services.chat_approval import eligible

            chat = eligible(principal)

            def persist():
                if chat:
                    from services.chat_authority import current

                    if not current(principal):
                        raise ToolError("forbidden")
                saved = create(
                    kind,
                    target,
                    changes,
                    mapped,
                    summary,
                    requested_by=principal.on_behalf_of if chat else principal,
                    requested_via=principal.channel if chat else "web",
                    **({"operator_quotes": session.operator_quotes} if session and session.operator_quotes else {}),
                )

                receipts = creation_receipts.get()
                if receipts is not None:
                    receipts.append((saved["id"], saved["version"], saved["content_hash"]))
                return saved

            if session:
                session.check_scope(kind, target, changes)
            if session and kind != "agent_create":
                from assistant.proposals import _validate
                _validate(kind, target, changes, mapped, summary, source="web")
                session.require_current(principal, kind, target, changes)
            stored = (
                session.store(kind, target, changes, persist) if session else persist()
            )
        except ValueError as exc:
            code = str(exc)
            raise ToolError(
                code if code in _SAFE_ERRORS else "not_proposable"
            ) from None
    return {
        "proposal_id": stored["id"],
        "version": stored["version"],
        "content_hash": stored["content_hash"],
        "summary": stored["summary"],
        "changes": stored["changes"],
        "reasons": stored["reasons"],
        "warnings": [],
    }


@tool(
    "propose_agent_create",
    capability="config.approve",
    args=CreateArgs,
    returns=Proposed,
    summary="Draft a new Agent for administrator approval. Give a reason for each requested field.",
)
async def propose_agent_create(principal, args):
    slug = slugify(args.draft.display_name)
    if not slug:
        raise ToolError("bad_args")
    return await asyncio.to_thread(
        _create,
        principal,
        "agent_create",
        "agent:" + slug,
        args.draft.model_dump(exclude_unset=True),
        args.reasons,
        "Create Agent " + slug,
    )


@tool(
    "propose_agent_update",
    capability="config.approve",
    args=UpdateArgs,
    returns=Proposed,
    summary="Draft changes to one existing Agent. Give a reason for each requested field.",
)
async def propose_agent_update(principal, args):
    return await asyncio.to_thread(
        _create,
        principal,
        "agent_update",
        "agent:" + args.slug,
        args.changes.model_dump(exclude_unset=True),
        args.reasons,
        "Update Agent " + args.slug,
    )


@tool(
    "propose_setting_change",
    capability="config.approve",
    args=SettingArgs,
    returns=Proposed,
    summary="Draft a change to voice activity detection or barge-in settings for administrator approval.",
)
async def propose_setting_change(principal, args):
    reasons = {args.section + "." + key: args.reason for key in args.changes}
    return await asyncio.to_thread(
        _create,
        principal,
        "setting_change",
        "yaml",
        {args.section: args.changes},
        reasons,
        "Change " + ("barge-in" if args.section == "barge_in" else "VAD") + " settings",
    )

async def submit_text_rewrite(principal, prepared, value, session):
    """Submit a snapshot-bound text rewrite through the grouped proposal writer."""
    from assistant.tools.text_rewrite import authorize
    await asyncio.to_thread(authorize, principal)
    current = {prepared.field: prepared.current_value}
    session.seen.add(json.dumps(["agent_update", "agent:" + prepared.slug, current], sort_keys=True))
    session.scoped_fields.add(("agent_update", "agent:" + prepared.slug, (prepared.field,)))
    return await asyncio.to_thread(
        _create, principal, "agent_update", "agent:" + prepared.slug,
        {prepared.field:value}, {prepared.field:prepared.instruction},
        "Update Agent " + prepared.slug, expected_text=prepared)
