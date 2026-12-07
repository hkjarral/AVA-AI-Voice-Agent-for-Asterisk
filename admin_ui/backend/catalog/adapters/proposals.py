"""Configuration proposals: state and identifiers; administrators also see target and summary."""
import asyncio
from typing import Literal

from pydantic import BaseModel, Field

from assistant import proposals
from catalog import adapter
from catalog.adapters import Params, is_admin


class ListParams(Params):
    state: Literal["pending", "approved", "rejected", "expired", "superseded", "failed"] | None = None
    target: str | None = Field(None, max_length=512)
    limit: int = Field(25, ge=1, le=100)


class Proposal(BaseModel):
    id: str
    kind: str
    version: int
    state: str
    created_at: str | None = None
    expires_at: str | None = None
    target: str | None = None
    summary: str | None = None


class Proposals(BaseModel):
    proposals: list[Proposal]


@adapter(policy="cap:config.read", audiences=("direct",), params=ListParams, result=Proposals,
         fields={f"proposals[].{k}": "business" for k in Proposal.model_fields})
async def list_proposals(actor, params: ListParams):
    items = await asyncio.to_thread(proposals.list, state=params.state, target=params.target, limit=params.limit)
    keys = ("id", "kind", "version", "state", "created_at", "expires_at")
    if is_admin(actor):
        keys += ("target", "summary")  # Changes, reasons and operator quotes stay on the review page.
    return Proposals(proposals=[{key: item.get(key) for key in keys} for item in items])
