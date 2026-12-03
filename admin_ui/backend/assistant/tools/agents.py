"""Read routing and explicitly requested saved opening text without store writes."""

import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from assistant.bounds import BoundedResult
from assistant.registry import direct_admin, tool
from services.viewer_projection import display_id, routing_id
from services.agent_writes import _agent_reader


class ListAgentsArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(50, ge=1, le=50)
    after: str | None = Field(None, max_length=128)


class AgentArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    slug: str = Field(min_length=1, max_length=128)
    include_greeting: bool = Field(False, description="Request saved greeting text (direct administrators and their linked direct chats only); also resolves the configured default route greeting template.")


class AgentInfo(BaseModel):
    slug: str
    display_name: str
    provider: str | None
    voice: str | None
    is_default: bool
    is_active: bool
    audio_profile: str | None


class AgentPage(BoundedResult):
    agents: list[AgentInfo]
    next_after: str | None = None


class GreetingRead(BaseModel):
    source: Literal["saved_agent"] = "saved_agent"
    state: Literal["saved", "empty", "unset", "unavailable"]
    text: str | None
    effective_resolved: bool = False
    effective_text: str | None = None
    effective_source: str | None = None
    display_text: str | None = None
    scope: Literal["configured_route_template"] = "configured_route_template"
    truncated: bool = False


class AgentDetail(BaseModel):
    found: bool
    agent: AgentInfo | None = None
    saved_opening: GreetingRead | None = Field(None, exclude_if=lambda value: value is None)


def _rows(*, slug=None, after=None, limit=1, public=False, include_greeting=False):
    with _agent_reader() as db:
        if db is None:
            return []
        # Some installed directories predate the voice column. Never migrate an
        # operator database just to answer a diagnostic read.
        fields = {row["name"] for row in db.execute("PRAGMA table_info(agents)")}
        columns = ["slug", "display_name", "provider", "is_default", "is_active", "audio_profile"]
        columns.append("voice" if "voice" in fields else "NULL AS voice")
        if include_greeting:
            # Read a bounded prefix without adding columns to legacy stores.
            columns.extend(["substr(greeting,1,8192) AS saved_greeting", "length(greeting) AS greeting_length"]
                           if "greeting" in fields else ["NULL AS saved_greeting", "NULL AS greeting_length"])
        if include_greeting:
            for key in ("greeting_owned_at", "greeting_owned_hash", "extra_json"):
                columns.append(("substr(" + key + ",1,8192)" if key == "extra_json" else key) + " AS " + key
                               if key in fields else "NULL AS " + key)
        projection = ",".join(columns)
        where = "slug=?" if slug is not None else "slug>?"
        params = [slug if slug is not None else after or ""]
        if public:
            # Invalid legacy identifiers cannot serve as public cursors. Filter
            # in the query so each returned page can advance to the next.
            db.create_function("public_slug", 1, lambda value: routing_id(value, None), deterministic=True)
            where += " AND public_slug(slug) IS NOT NULL"
        params.append(limit)
        cursor = db.execute(f"SELECT {projection} FROM agents WHERE {where} ORDER BY slug LIMIT ?", params)
        rows = [dict(row) for row in cursor]
        if include_greeting:
            for row in rows:
                row["greeting_column_available"] = "greeting" in fields
        if public:
            for row in rows:
                row["display_name"] = row["slug"]
                for key in ("provider", "voice", "audio_profile"):
                    row[key] = display_id(row[key], None)
        return rows


@tool("list_agents", capability="config.read", args=ListAgentsArgs, returns=AgentPage,
      summary="List configured agents and their voice routing.")
async def list_agents(principal, args):
    rows = await asyncio.to_thread(_rows, after=args.after, limit=args.limit + 1, public=not direct_admin(principal))
    page = rows[:args.limit]
    return {"agents": page, "next_after": page[-1]["slug"] if len(rows) > args.limit else None}


def _greeting_reader(principal):
    """Saved prose is limited to an admin or their still-current linked direct chat."""
    if not principal.has("config.read"):
        return False
    if direct_admin(principal):
        return True
    from services import chat_actions, chat_authority
    from services.admin_state import AdminStateError
    import sqlite3

    if not chat_actions.direct(principal) or not direct_admin(principal.on_behalf_of):
        return False
    if not principal.on_behalf_of.has("config.read"):
        return False
    try:
        return chat_authority.current(principal)
    except (AdminStateError, OSError, sqlite3.Error):
        return False


def _effective_opening(row, value):
    """Resolve the configured route template through the runtime's pure resolver.

    This is a configuration read, not a claim about overrides on a live call.
    The read-only config loader does not migrate stores or start providers.
    """
    from types import SimpleNamespace
    import json
    import settings
    from src.config import load_config
    from src.core.agent_text_markers import owns_text
    from src.core.route_persona import resolve_persona
    from src.config.provider_instances import is_full_agent_provider

    if value and value.strip():
        return value.strip(), "agent", True
    try:
        cfg = load_config(settings.CONFIG_PATH)
        extra = json.loads(row.get("extra_json") or "{}")
        context = SimpleNamespace(greeting=value, prompt=None, prompt_owned_at=None,
                                  greeting_owned_at=row.get("greeting_owned_at") if owns_text(
                                      {**row, "greeting": value}, "greeting") else None)
        provider = row["provider"] or cfg.default_provider
        pipeline = extra.get("pipeline")
        if not pipeline and provider in cfg.pipelines:
            pipeline = provider
        if not pipeline and not is_full_agent_provider(provider, cfg.providers.get(provider, {})):
            pipeline = cfg.active_pipeline
        if pipeline and pipeline not in cfg.pipelines:
            return None, None, False
        if not pipeline and provider not in cfg.providers:
            return None, None, False
        selected = resolve_persona(cfg, context, None if pipeline else provider, pipeline)
        # A hosted provider owns an unavailable default; never invent its text.
        known = selected.greeting is not None or not selected.greeting_source.startswith("provider:")
        return selected.greeting, selected.greeting_source, known
    except (OSError, ValueError, TypeError, KeyError):
        return None, None, False


@tool("get_agent", capability="config.read", args=AgentArgs, returns=AgentDetail,
      summary="Look up one agent's provider, voice and routing status. For configured greeting questions, set include_greeting; saved_opening distinguishes the saved override and effective configured route template, only for direct administrators and their current linked direct chats. Live call overrides may differ.")
async def get_agent(principal, args):
    include = args.include_greeting and await asyncio.to_thread(_greeting_reader, principal)
    rows = await asyncio.to_thread(_rows, slug=args.slug, public=not direct_admin(principal), include_greeting=include)
    result = {"found": bool(rows), "agent": rows[0] if rows else None}
    if rows and include:
        from assistant.redaction import redact_for
        row = rows[0]
        value = row.pop("saved_greeting")
        length = row.pop("greeting_length")
        available = row.pop("greeting_column_available")
        effective, origin, resolved = await asyncio.to_thread(_effective_opening, row, value)
        for key in ("extra_json", "greeting_owned_at", "greeting_owned_hash"):
            row.pop(key, None)
        # Recheck authority after the potentially slower config read.
        if not await asyncio.to_thread(_greeting_reader, principal):
            return result
        # Sanitize before shortening so a cut token is never exposed as prose.
        safe = redact_for(principal, {"text": value})["text"]
        text = safe.encode()[:1024].decode("utf-8", "ignore") if safe is not None else None
        effective_safe = redact_for(principal, {"text": effective})["text"]
        effective_text = effective_safe.encode()[:1024].decode("utf-8", "ignore") if effective_safe is not None else None
        display = ("Greeting: " + (effective_text or "(empty)")) if origin == "agent" else (
            "Greeting: uses the default greeting (" + (effective_text or "empty") + ")") if resolved else (
            "Greeting: uses a default greeting whose text is unavailable from the saved configuration.")
        result["saved_opening"] = {
            "state": "unavailable" if not available else "unset" if value is None else "empty" if not value.strip() else "saved",
            "text": text, "effective_resolved": resolved,
            "effective_text": effective_text, "effective_source": origin, "display_text": display,
            "truncated": bool((length and length > 8192) or (safe is not None and len(safe.encode()) > 1024) or
                              (effective_safe is not None and len(effective_safe.encode()) > 1024)),
        }
    return result
