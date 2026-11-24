"""Read agent routing details without opening the store for writes."""

import asyncio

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


class AgentDetail(BaseModel):
    found: bool
    agent: AgentInfo | None = None


def _rows(*, slug=None, after=None, limit=1, public=False):
    with _agent_reader() as db:
        if db is None:
            return []
        # Some installed directories predate the voice column. Never migrate an
        # operator database just to answer a diagnostic read.
        fields = {row["name"] for row in db.execute("PRAGMA table_info(agents)")}
        columns = ["slug", "display_name", "provider", "is_default", "is_active", "audio_profile"]
        columns.append("voice" if "voice" in fields else "NULL AS voice")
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


@tool("get_agent", capability="config.read", args=AgentArgs, returns=AgentDetail,
      summary="Look up one agent's provider, voice and routing status.")
async def get_agent(principal, args):
    rows = await asyncio.to_thread(_rows, slug=args.slug, public=not direct_admin(principal))
    return {"found": bool(rows), "agent": rows[0] if rows else None}
