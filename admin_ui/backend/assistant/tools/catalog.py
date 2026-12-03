"""Model-facing catalog tools: discover the reviewed resources, then read one."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

import catalog
from assistant.dispatcher import ToolError, _page_prefix, _size, note_taint
from assistant.registry import tool

_MAX_ROWS = 25
_PAGE_BYTES = 4 * 1024  # One discover page, well under the size at which the agent stores a result away.
_BRIEF_BYTES = 6 * 1024  # The page without arguments; generate_catalog.py keeps it under 80 % of this.
BRIEF_SUMMARY_CHARS = 72
_DATA_BYTES = 60 * 1024  # Headroom under the dispatcher's 64 KiB cap for redaction and the envelope.


def needs(principal, resource) -> str | None:
    """What access the principal lacks for a resource, or None when it may read it."""
    if getattr(principal, "kind", None) == "token":
        return "signed-in session"  # Catalog routes refuse API tokens outside /api/v1.
    if catalog.audience_of(principal) not in resource.audiences:
        return "direct conversation"
    if not principal.has(resource.capability):
        return resource.capability
    return None


class DiscoverArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: Literal[catalog.TOPICS] | None = None
    query: str | None = Field(None, min_length=1, max_length=120, description="Words matched against names and summaries.")


class Row(BaseModel):
    resource: str
    topic: str
    summary: str
    params: dict[str, JsonValue]
    needs: str | None


class Brief(BaseModel):
    resource: str  # topic.name: the topic is the prefix
    summary: str


class DiscoverResult(BaseModel):
    resources: list[Row] | list[Brief]
    total: int
    truncated: bool


def _params(schema):
    """The params schema without titles, to keep 25 rows well inside the result cap."""
    if isinstance(schema, dict):
        return {k: _params(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_params(v) for v in schema]
    return schema


def brief_summary(text):
    """A summary cut for the brief page only, with an ellipsis."""
    if len(text) <= BRIEF_SUMMARY_CHARS:
        return text
    return text[:BRIEF_SUMMARY_CHARS - 1].rstrip() + "…"


def brief_rows(index):
    return [{"resource": name, "summary": brief_summary(row["summary"])} for name, row in index.items()]


def brief_bytes(rows):
    return _size({"resources": rows, "total": len(rows), "truncated": False})


@tool("discover", capability="calls.read", args=DiscoverArgs, returns=DiscoverResult,
      summary="List reviewed AVA read resources. Call once without arguments to see every resource; then ava_read the "
              "one you need. A topic or words show each matching resource's params and, when unavailable, the access "
              "it needs. Not for working out what you may do.")
async def discover(principal, args: DiscoverArgs):
    if args.topic is None and args.query is None:
        # Every resource in one page: names and summaries only.
        rows = brief_rows(catalog.index())
        page = _fit_page(rows, _BRIEF_BYTES)
        return {"resources": page, "total": len(rows), "truncated": len(page) < len(rows)}
    words = args.query.casefold().split() if args.query else []
    rows = []
    for name, row in catalog.index().items():
        text = f"{name} {row['topic']} {row['summary']}".casefold()
        if (args.topic is None or row["topic"] == args.topic) and all(word in text for word in words):
            rows.append({"resource": name, "topic": row["topic"], "summary": row["summary"],
                         "params": _params(row["params"]), "needs": needs(principal, catalog.resources()[name])})
    page = _fit_page(rows[:_MAX_ROWS])
    return {"resources": page, "total": len(rows), "truncated": len(page) < len(rows)}


def _fit_page(rows, limit=_PAGE_BYTES):
    """The longest prefix of rows whose page stays within the limit (4 KiB; 6 KiB for the brief page)."""
    page = list(rows)
    while page and _size({"resources": page, "total": len(rows), "truncated": True}) > limit:
        page = page[:-1]
    return page


class ReadArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    resource: str = Field(min_length=3, max_length=64, pattern=r"^[a-z_]+\.[a-z_]+$")
    params: dict[str, JsonValue] = Field(default_factory=dict, description="Parameters from discover; pass next_cursor as cursor.")


class ReadResult(BaseModel):
    data: JsonValue
    truncated: bool
    next_cursor: str | None


def _fit(data):
    if _size(data) <= _DATA_BYTES:
        return data, False
    low, high, best = 0, max(1, _size(data)), None
    while low <= high:
        limit = (low + high) // 2
        candidate, _ = _page_prefix(data, limit)
        if _size(candidate) <= _DATA_BYTES:
            best, low = candidate, limit + 1
        else:
            high = limit - 1
    if best is None:
        raise ToolError("too_large")
    return best, True


@tool("ava_read", capability="calls.read", args=ReadArgs, returns=ReadResult,
      summary="Read one resource named by discover with its params. Data is projected, redacted and capped; truncated means narrow the request.")
async def ava_read(principal, args: ReadArgs):
    resource = catalog.resources().get(args.resource)
    if resource is None or args.resource not in catalog.index():
        namespace=args.resource.split('.',1)[0]+'.'
        permitted=[name for name in catalog.index() if not needs(principal,catalog.resources()[name])]
        candidates=sorted(permitted,key=lambda name:(not name.startswith(namespace),name))[:16]
        raise ToolError("bad_args", valid_arguments={"resource":"name from resource_candidates","resource_candidates":candidates,"params":{}})
    if needs(principal, resource):
        raise ToolError("forbidden")
    try:
        params = resource.adapter.params.model_validate(args.params)
    except ValidationError:
        raise ToolError("bad_args", valid_arguments={"resource": args.resource, "params_schema": _params(resource.adapter.params.model_json_schema())}) from None
    try:
        result = await resource.adapter.run(principal, params)
    except catalog.Refused:
        raise ToolError("forbidden") from None
    except HTTPException as exc:
        # Services shared with the routes raise their HTTP refusals; keep only the class.
        raise ToolError({403: "forbidden", 400: "bad_args", 422: "bad_args"}.get(exc.status_code, "failed")) from None
    data, seen = catalog.project(result.model_dump(mode="json"), resource.adapter.FIELDS)
    if "caller_pii" in seen and principal.has("calls.content"):
        note_taint()  # Without calls.content these values arrive masked.
    cursor = data.pop("next_cursor", None) if isinstance(data, dict) else None
    data, truncated = _fit(data)
    return {"data": data, "truncated": truncated, "next_cursor": cursor}
