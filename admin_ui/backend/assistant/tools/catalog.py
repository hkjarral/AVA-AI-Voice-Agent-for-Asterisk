"""Model-facing catalog tools: discover the reviewed resources, then read one."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

import catalog
from assistant.dispatcher import ToolError, _page_prefix, _size, note_taint
from assistant.registry import tool

_MAX_ROWS = 25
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


class DiscoverResult(BaseModel):
    resources: list[Row]
    total: int
    truncated: bool


def _params(schema):
    """The params schema without titles, to keep 25 rows well inside the result cap."""
    if isinstance(schema, dict):
        return {k: _params(v) for k, v in schema.items() if k != "title"}
    if isinstance(schema, list):
        return [_params(v) for v in schema]
    return schema


@tool("discover", capability="calls.read", args=DiscoverArgs, returns=DiscoverResult,
      summary="List reviewed AVA read resources by topic or words. Each row shows its params and, when unavailable, the access it needs.")
async def discover(principal, args: DiscoverArgs):
    words = args.query.casefold().split() if args.query else []
    rows = []
    for name, row in catalog.index().items():
        text = f"{name} {row['topic']} {row['summary']}".casefold()
        if (args.topic is None or row["topic"] == args.topic) and all(word in text for word in words):
            rows.append({"resource": name, "topic": row["topic"], "summary": row["summary"],
                         "params": _params(row["params"]), "needs": needs(principal, catalog.resources()[name])})
    return {"resources": rows[:_MAX_ROWS], "total": len(rows), "truncated": len(rows) > _MAX_ROWS}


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
        raise ToolError("bad_args")
    if needs(principal, resource):
        raise ToolError("forbidden")
    try:
        params = resource.adapter.params.model_validate(args.params)
    except ValidationError:
        raise ToolError("bad_args") from None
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
