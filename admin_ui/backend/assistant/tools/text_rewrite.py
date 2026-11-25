"""Exact-field preparation for an isolated text rewrite; never executes a change."""
import asyncio
import hashlib
import json
from typing import Literal

from pydantic import Field

from agents_store import AgentsStore
from assistant.dispatcher import ToolError
from assistant.tools.propose import Strict, Slug, Reason, Text, require_qualified_model
from services.admin_state_migration import journal_path
from services.config_writers import writer_lock


class RewriteArgs(Strict):
    slug: Slug
    field: Literal["greeting", "prompt"]
    instruction: Reason


class PreparedText(Strict):
    slug: Slug
    field: Literal["greeting", "prompt"]
    current_value: Text
    revision: int
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    instruction: Reason


def snapshot(args):
    from assistant.proposals import current_revision
    with AgentsStore() as store:
        agent = store.get_by_slug(args.slug)
    if not agent:
        raise ToolError("target_not_found")
    value = agent.get(args.field)
    if not isinstance(value, str) or not value or len(value.encode()) > 24000:
        raise ToolError("not_proposable")
    return PreparedText(slug=args.slug, field=args.field, current_value=value,
                        revision=current_revision("agent:" + args.slug),
                        fingerprint=hashlib.sha256(value.encode()).hexdigest(), instruction=args.instruction)


def _read(principal, args):
    from assistant.redaction import redact_for
    with writer_lock(journal_path()):
        require_qualified_model()
        prepared = snapshot(args)
        if redact_for(principal, prepared.current_value) != prepared.current_value:
            raise ToolError("not_proposable")
        return prepared


def schema():
    return {"type":"function", "function":{
        "name":"prepare_agent_text_update",
        "description":"Prepare a rewrite of the exact existing Agent greeting or prompt named by the operator, e.g. shortening or translating. Copy the operator's rewrite instruction verbatim; never guess a target.",
        "parameters":RewriteArgs.model_json_schema()}}


def authorize(principal):
    from assistant.registry import REGISTRY, load_tools, permits_tool
    load_tools()
    if not permits_tool(principal, REGISTRY["propose_agent_update"]):
        raise ToolError("forbidden")
    if getattr(principal, "audience", None):
        from services.chat_authority import current
        if not current(principal):
            raise ToolError("forbidden")


async def prepare(principal, raw_args):
    # Internal-only typed read: never registered on the public tool dispatcher.
    authorize(principal)
    args = RewriteArgs.model_validate(raw_args)
    return await asyncio.to_thread(_read, principal, args)


def unique_scope(words, slug, field):
    """Resolve ambiguity using trusted identities without giving a directory to the model."""
    from assistant.draft_grounding import _agent_target, _label
    if any(_label(words, other) for other in ("greeting", "prompt") if other != field):
        return False
    with AgentsStore() as store:
        named = {agent["slug"] for agent in store.list_all() if _agent_target(words, agent["slug"])}
    return named == {slug}


def save(principal, prepared, value, session):
    from assistant.tools.propose import _create
    authorize(principal)
    current = {prepared.field: prepared.current_value}
    session.seen.add(json.dumps(["agent_update", "agent:" + prepared.slug, current], sort_keys=True))
    session.scoped_fields.add(("agent_update", "agent:" + prepared.slug, (prepared.field,)))
    return _create(principal, "agent_update", "agent:" + prepared.slug,
                   {prepared.field:value}, {prepared.field:prepared.instruction},
                   "Update Agent " + prepared.slug, expected_text=prepared)
