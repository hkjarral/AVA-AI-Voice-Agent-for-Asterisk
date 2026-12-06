"""Read public revision metadata and an explicit projection of field changes."""

import asyncio
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, RootModel

from api import changes as history_api
from assistant.bounds import BoundedResult
from assistant.registry import direct_admin, tool
from services.config_diff import redact
from services.viewer_projection import viewer_target
from services.revisions import JournalNotReady, RevisionStore


class ListArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    limit: int = Field(25, ge=1, le=50)
    before: int | None = Field(None, ge=1, le=2**63-1)
    target: str | None = Field(None, max_length=512)


class DetailArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rev: int = Field(ge=1, le=2**63-1)


class Header(BaseModel):
    rev: int
    ts: str
    target: str
    summary: str
    state: str
    actor_type: str
    has_secret_change: bool


class FieldChange(BaseModel):
    path: str
    before: JsonValue
    after: JsonValue


class RevisionDetail(Header):
    changes: list[FieldChange]


class Page(BoundedResult):
    revisions: list[Header]
    next_before: int | None


class Result(BoundedResult):
    found: bool
    revision: RevisionDetail | None = None


class Unavailable(BaseModel):
    available: Literal[False]
    reason: Literal["journal_not_ready"]


class PageResult(RootModel[Page | Unavailable]):
    pass


class DetailResult(RootModel[Result | Unavailable]):
    pass


def _page(args, admin):
    store = RevisionStore(read_only=True)
    if (not admin and args.target is not None and args.target != viewer_target(args.target)) or not store.path.exists():
        return {"revisions": [], "next_before": None}
    try:
        rows = store.list(limit=args.limit + 1, before=args.before, target=args.target, collapse_imports=True)
    except JournalNotReady:
        return {"available": False, "reason": "journal_not_ready"}
    page = rows[:args.limit]
    summary = history_api._summary if admin else history_api._viewer_summary
    return {"revisions": [summary(row) for row in page],
            "next_before": page[-1].rev if len(rows) > args.limit else None}


def _detail(rev, admin):
    store = RevisionStore(read_only=True)
    try:
        row = store.get(rev) if store.path.exists() else None
    except JournalNotReady:
        return {"available": False, "reason": "journal_not_ready"}
    if row is None:
        return {"found": False}
    if not admin:
        fields = [{"path": field["path"], "before": {"values_hidden": True}, "after": {"values_hidden": True}}
                  for field in history_api._viewer_fields(row)]
        return {"found": True, "revision": {**history_api._viewer_summary(row), "changes": fields}}
    changes = redact(row.changes, target=row.target, secret_names=history_api._env_aliases([row.target]))
    return {"found": True, "revision": {**history_api._summary(row), "changes": changes}}


@tool("list_changes", capability="config.read", args=ListArgs, returns=PageResult,
      summary="List recent configuration revisions, optionally for one target.")
async def list_changes(principal, args):
    return await asyncio.to_thread(_page, args, direct_admin(principal))


@tool("get_change", capability="config.read", args=DetailArgs, returns=DetailResult,
      summary="Read the redacted fields and summary of one configuration revision.")
async def get_change(principal, args):
    return await asyncio.to_thread(_detail, args.rev, direct_admin(principal))
