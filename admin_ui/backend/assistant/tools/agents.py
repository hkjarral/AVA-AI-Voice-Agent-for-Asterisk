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
    include_greeting: bool = Field(False, description="Request saved greeting text (direct administrators and their linked direct chats only); does not resolve inherited or effective call text.")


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
    effective_resolved: Literal[False] = False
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


@tool("get_agent", capability="config.read", args=AgentArgs, returns=AgentDetail,
      summary="Look up one agent's provider, voice and routing status. For configured greeting questions, set include_greeting; saved_opening reports saved text and unset/empty state only to direct administrators and their current linked direct chats; it does not resolve inherited/effective call text.")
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
        # Sanitize before shortening so a cut token is never exposed as prose.
        safe = redact_for(principal, {"text": value})["text"]
        text = safe.encode()[:4096].decode("utf-8", "ignore") if safe is not None else None
        result["saved_opening"] = {
            "state": "unavailable" if not available else "unset" if value is None else "empty" if not value.strip() else "saved",
            "text": text, "effective_resolved": False,
            "truncated": bool((length and length > 8192) or (safe is not None and len(safe.encode()) > 4096)),
        }
    return result
