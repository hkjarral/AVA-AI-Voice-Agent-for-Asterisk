"""Agent roster reads through the assistant's read-only roster reader (no prompt or greeting text)."""
import asyncio

from pydantic import BaseModel, Field

from api.agents import AgentOut
from assistant.tools.agents import AgentInfo, _rows
from catalog import adapter
from catalog.adapters import Params, is_admin

# The route's full row. Only routing identifiers and flags leave the adapter.
_ROW = {
    "id": "drop", "slug": "business", "display_name": "business", "provider": "business", "voice": "business",
    "audio_profile": "business", "is_active": "business", "is_default": "business",
    "extension": "drop", "role_label": "drop", "avatar_preset": "drop", "avatar_image": "drop",
    "greeting": "secret", "prompt": "secret", "greeting_owned_at": "drop", "prompt_owned_at": "drop",
    "tools_json": "secret", "tool_configs_json": "secret", "hangup_policy_json": "drop", "mcp_json": "secret",
    "extra_json": "drop", "is_operator_managed": "drop", "source_file": "drop", "created_at": "drop",
    "updated_at": "drop", "notes": "secret", "email_recipient": "caller_pii", "email_from": "caller_pii",
    "email_enabled": "drop",
}
assert set(_ROW) == set(AgentOut.model_fields)
_INFO = {f: _ROW[f] for f in AgentInfo.model_fields}


class ListParams(Params):
    cursor: str | None = Field(None, min_length=1, max_length=128, description="Slug from next_cursor.")
    limit: int = Field(50, ge=1, le=50)


class AgentPage(BaseModel):
    agents: list[AgentInfo]
    next_cursor: str | None = None


class DetailParams(Params):
    slug: str = Field(min_length=1, max_length=128)


class AgentDetail(BaseModel):
    found: bool
    agent: AgentInfo | None = None


@adapter(policy="cap:config.read", audiences=("direct",), params=ListParams, result=AgentPage,
         fields={**{f"agents[].{k}": v for k, v in _INFO.items()}, "next_cursor": "business",
                 **{f"[].{k}": v for k, v in _ROW.items()}})
async def list_agents(actor, params: ListParams):
    rows = await asyncio.to_thread(_rows, after=params.cursor, limit=params.limit + 1, public=not is_admin(actor))
    page = rows[:params.limit]
    return AgentPage(agents=page, next_cursor=page[-1]["slug"] if len(rows) > params.limit else None)


@adapter(policy="cap:config.read", audiences=("direct",), params=DetailParams, result=AgentDetail,
         fields={"found": "business", **{f"agent.{k}": v for k, v in _INFO.items()}, **_ROW})
async def get_agent(actor, params: DetailParams):
    rows = await asyncio.to_thread(_rows, slug=params.slug, public=not is_admin(actor))
    return AgentDetail(found=bool(rows), agent=rows[0] if rows else None)
