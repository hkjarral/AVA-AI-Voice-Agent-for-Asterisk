"""Run one typed read tool with the caller's actual grants."""
import json

from assistant import registry
from assistant.redaction import redact_for
from assistant.registry import Principal, tool_schemas

__all__ = ['call_tool', 'ToolError', 'tool_schemas']
_MAX_BYTES = 64 * 1024


class ToolError(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode())


def _trim(value, limit):
    if isinstance(value, list):
        return [_trim(item, limit) for item in value[:limit]]
    if isinstance(value, dict):
        return {key: _trim(child, limit) for key, child in value.items()}
    return value


def _bounded(value: dict) -> dict:
    if _size(value) <= _MAX_BYTES:
        return value
    best = _trim(value, 0)
    if _size(best) > _MAX_BYTES:
        raise ToolError('too_large')
    # Even an array of nulls cannot contain 64K elements within the byte limit.
    low, high = 1, _MAX_BYTES
    while low <= high:
        limit = (low + high) // 2
        trimmed = _trim(value, limit)
        if _size(trimmed) <= _MAX_BYTES:
            best = trimmed
            low = limit + 1
        else:
            high = limit - 1
    return best


async def call_tool(principal: Principal, name: str, raw_args: dict) -> dict:
    registry.load_tools()
    spec = registry.REGISTRY.get(name) if isinstance(name, str) else None
    if spec is None:
        raise ToolError('unknown_tool')
    if not principal.has(spec.capability):
        raise ToolError('forbidden')
    try:
        args = spec.args.model_validate(raw_args, extra='forbid') if isinstance(raw_args, dict) else None
    except (ValueError, TypeError):
        args = None
    if args is None:
        raise ToolError('bad_args')

    # Raise outside the except block so diagnostic text/arguments never become
    # the exception context consumed by HTTP handlers or model adapters.
    code = 'failed'
    try:
        raw = await spec.handler(principal, args)
        if isinstance(raw, spec.returns):
            raw = raw.model_dump(mode='json', by_alias=True)
        result = spec.returns.model_validate(raw).model_dump(mode='json', by_alias=True)
        if isinstance(result, dict):
            return _bounded(redact_for(principal, result, source=raw))
    except ToolError as exc:
        if exc.code in {'forbidden', 'too_large'}:
            code = exc.code
    except Exception:
        pass
    raise ToolError(code)
