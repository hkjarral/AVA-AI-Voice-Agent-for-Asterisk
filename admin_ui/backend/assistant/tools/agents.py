"""Read agent routing details without opening the store for writes."""

import asyncio

from pydantic import BaseModel, ConfigDict, Field

from assistant.registry import tool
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


class AgentPage(BaseModel):
    agents: list[AgentInfo]
    next_after: str | None = None


class AgentDetail(BaseModel):
    found: bool
    agent: AgentInfo | None = None


def _rows(*, slug=None, after=None, limit=1):
    with _agent_reader() as db:
        if db is None:
            return []
        # Some installed directories predate the voice column. Never migrate an
        # operator database just to answer a diagnostic read.
        fields = {row["name"] for row in db.execute("PRAGMA table_info(agents)")}
        columns = ["slug", "display_name", "provider", "is_default", "is_active", "audio_profile"]
        columns.append("voice" if "voice" in fields else "NULL AS voice")
        projection = ",".join(columns)
        if slug is not None:
            cursor = db.execute(f"SELECT {projection} FROM agents WHERE slug=?", (slug,))
        else:
            cursor = db.execute(f"SELECT {projection} FROM agents WHERE slug>? ORDER BY slug LIMIT ?",
                                (after or "", limit))
        return [dict(row) for row in cursor]


@tool("list_agents", capability="config.read", args=ListAgentsArgs, returns=AgentPage,
      summary="List configured agents and their voice routing.")
async def list_agents(principal, args):
    rows = await asyncio.to_thread(_rows, after=args.after, limit=args.limit + 1)
    page = rows[:args.limit]
    return {"agents": page, "next_after": page[-1]["slug"] if len(rows) > args.limit else None}


@tool("get_agent", capability="config.read", args=AgentArgs, returns=AgentDetail,
      summary="Look up one agent's provider, voice and routing status.")
async def get_agent(principal, args):
    rows = await asyncio.to_thread(_rows, slug=args.slug)
    return {"found": bool(rows), "agent": rows[0] if rows else None}
