"""Revision history through the assistant's read-only journal projection."""
import asyncio

from pydantic import BaseModel, Field, JsonValue

from assistant.tools import changes as journal
from catalog import adapter
from catalog.adapters import Params, is_admin


class ListParams(Params):
    cursor: str | None = Field(None, pattern=r"^[1-9][0-9]{0,18}$", description="Revision number from next_cursor.")
    limit: int = Field(25, ge=1, le=50)
    target: str | None = Field(None, max_length=512)


class Header(BaseModel):
    rev: int
    ts: str
    target: str
    summary: str
    state: str
    actor_type: str
    has_secret_change: bool


class Change(BaseModel):
    path: str
    before: JsonValue
    after: JsonValue


class Revision(Header):
    changes: list[Change]


class Page(BaseModel):
    available: bool
    revisions: list[Header] = []
    next_cursor: str | None = None


class DetailParams(Params):
    rev: int = Field(ge=1, le=2**63 - 1)


class Detail(BaseModel):
    available: bool
    found: bool = False
    revision: Revision | None = None


_HEADER = {k: "business" for k in Header.model_fields}


@adapter(policy="cap:config.read", audiences=("direct",), params=ListParams, result=Page,
         fields={"available": "business", **{f"revisions[].{k}": v for k, v in _HEADER.items()},
                 "next_cursor": "business"})
async def list_changes(actor, params: ListParams):
    args = journal.ListArgs(limit=params.limit, before=int(params.cursor) if params.cursor else None,
                            target=params.target)
    page = await asyncio.to_thread(journal._page, args, is_admin(actor))
    if page.get("available") is False:
        return Page(available=False)
    cursor = page["next_before"]
    return Page(available=True, revisions=page["revisions"], next_cursor=str(cursor) if cursor else None)


@adapter(policy="cap:config.read", audiences=("direct",), params=DetailParams, result=Detail,
         fields={"available": "business", "found": "business",
                 **{f"revision.{k}": v for k, v in _HEADER.items()},
                 # Values are redacted by the journal; viewers receive {"values_hidden": true}.
                 "revision.changes[].path": "business", "revision.changes[].before": "business",
                 "revision.changes[].after": "business"})
async def get_change(actor, params: DetailParams):
    detail = await asyncio.to_thread(journal._detail, params.rev, is_admin(actor))
    if detail.get("available") is False:
        return Detail(available=False)
    return Detail(available=True, **detail)
