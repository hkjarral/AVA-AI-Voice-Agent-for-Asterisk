"""Run one typed read tool with the caller's actual grants."""
import asyncio
import contextvars
import json

from assistant import registry
from assistant.bounds import fit_turn
from assistant.redaction import redact_for
from assistant.registry import Principal, tool_schemas

__all__ = ['call_tool', 'call_tool_envelope', 'note_taint', 'ToolError', 'tool_schemas']
_MAX_BYTES = 64 * 1024
# Results that are schemas, not data: field names such as caller_name or minLength describe
# parameters and carry no values, so identity and credential redaction would only garble them.
SCHEMA_TOOLS = frozenset({"discover"})


class ToolError(Exception):
    def __init__(self, code: str, *, valid_arguments=None):
        self.code = code
        self.valid_arguments = valid_arguments
        super().__init__(code)


class Denied(ToolError):
    """Core admission refused the call; the reason is a fixed rule or state word."""

    def __init__(self, reason: str):
        super().__init__("denied")
        self.reason = reason


_CALL_ARGS = ("call_id", "other")


def _card_tokens(principal, name, raw_args):
    """A call card's token stands for its call in any call-id argument (Core minted it for this chat)."""
    if not getattr(principal, "link_id", "") or not isinstance(raw_args, dict):
        return raw_args
    from services.call_feed_actions import card_call

    def swap(args):
        out = dict(args)
        for key in _CALL_ARGS:
            call = card_call(principal, out.get(key))
            if call is not None:
                out[key] = call
        return out
    if name == "ava_read" and isinstance(raw_args.get("params"), dict):
        return {**raw_args, "params": swap(raw_args["params"])}
    return swap(raw_args)


async def _admit(principal, name, args, turn):
    from services.agent_admission import admit
    # Without an agent turn, admission reads only the loaded rules and live permissions.
    decision = (await asyncio.to_thread(admit, principal, "tool", name, args, turn, permitted=True) if turn is not None
                else admit(principal, "tool", name, args, permitted=True))
    if not decision.allowed:
        raise Denied(decision.reason or "forbidden")


class CurrentValues(ToolError):
    """Internal continuation after a validated, ask-scoped proposal field read."""

    def __init__(self, values):
        super().__init__("review_current_values")
        self.values = values


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode())


def _short_change(value):
    # A change value is arbitrary JSON. Keep its marker outside the preview
    # so a truncated dictionary is never mistaken for the original document.
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    if len(text.encode()) <= 2048:
        return value
    return {"preview": text.encode()[:2048].decode("utf-8", "ignore"),
            "truncated": True, "original_length": len(text)}


def _page_prefix(value, limit):
    if isinstance(value, list):
        return value[:limit], len(value) - min(limit, len(value))
    if isinstance(value, dict):
        copy, omitted = {}, 0
        for key, child in value.items():
            copy[key], count = _page_prefix(child, limit)
            omitted += count
        return copy, omitted
    return value, 0


def _bounded(value: dict, *, max_bytes=_MAX_BYTES) -> dict:
    if _size(value) <= max_bytes:
        return value
    revision = value.get("revision")
    if isinstance(revision, dict) and isinstance(revision.get("changes"), list):
        fields = [{**change, **{k: _short_change(change[k]) for k in ("before", "after") if k in change}}
                  for change in revision["changes"]]
        value = {**value, "revision": {**revision, "changes": fields}, "truncated": True}
        if _size(value) <= max_bytes:
            return value

    def candidate(limit):
        result, omitted = _page_prefix(value, limit)
        result.update(truncated=True, omitted=omitted)
        for array, cursor, identity in (("agents", "next_after", "slug"), ("revisions", "next_before", "rev")):
            if cursor in result and len(result[array]) < len(value[array]):
                result[cursor] = result[array][-1][identity] if result[array] else None
        call = result.get("call")
        if isinstance(call, dict) and "turns_from" in call and "conversation_history" in call:
            if len(call["conversation_history"]) < len(value["call"]["conversation_history"]):
                call["next_turn"] = call["turns_from"] + len(call["conversation_history"])
        return result

    best = candidate(0)
    if _size(best) > max_bytes:
        raise ToolError("too_large")
    call = value.get("call")
    turns = call.get("conversation_history") if isinstance(call, dict) else None
    low, high = 1, len(turns) if turns else max_bytes
    while low <= high:
        limit = (low + high) // 2
        result = candidate(limit)
        if _size(result) <= max_bytes:
            best, low = result, limit + 1
        else:
            high = limit - 1
    if turns and not best["call"]["conversation_history"]:
        # Only the first remaining turn can block this cursor. Return a marked
        # excerpt as one consumed turn, retaining the next offset (or EOF).
        result = candidate(1)
        call = result["call"]

        def fits(sample):
            call["conversation_history"] = [sample]
            return _size(result) <= max_bytes

        sample = fit_turn(turns[0], fits, max_bytes)
        if sample is None:
            raise ToolError("too_large")
        call["conversation_history"] = [sample]
        return result
    if any(cursor in best and value[array] and not best[array]
           for array, cursor in (("agents", "next_after"), ("revisions", "next_before"))):
        raise ToolError("too_large")
    return best


async def call_tool(principal: Principal, name: str, raw_args: dict, *, turn=None) -> dict:
    if getattr(principal, "kind", None) == "phone":
        from services.call_ava_tools import execute
        # The phone grant and its argument checks run inside execute; admission comes first.
        await _admit(principal, name, raw_args if isinstance(raw_args, dict) else {}, turn)
        return await execute(name, call_id=principal.call_id, grant=principal.grant, arguments=raw_args)
    if getattr(principal, "audience", None):
        from services.chat_authority import current
        if not await asyncio.to_thread(current, principal):
            raise ToolError("forbidden")
    registry.load_tools()
    spec = registry.REGISTRY.get(name) if isinstance(name, str) else None
    if spec is None:
        raise ToolError('unknown_tool')
    if not registry.permits_tool(principal, spec):
        raise ToolError('forbidden')
    if name in registry.PROPOSE_TOOLS:
        from assistant.tools.propose import require_qualified_model
        await asyncio.to_thread(require_qualified_model)
    raw_args = await asyncio.to_thread(_card_tokens, principal, name, raw_args)
    try:
        args = spec.args.model_validate(raw_args, extra='forbid') if isinstance(raw_args, dict) else None
    except (ValueError, TypeError):
        args = None
    if args is None:
        raise ToolError('bad_args')
    # After fresh authority and validated arguments, before the handler or any early return.
    await _admit(principal, name, args.model_dump(mode="json"), turn)

    # Raise outside the except block so diagnostic text/arguments never become
    # the exception context consumed by HTTP handlers or model adapters.
    code = 'failed'
    try:
        if getattr(principal, "audience", None) == "counts" and name in {"list_active_calls","system_health"}:
            from services.call_ava_tools import live_counts
            return await live_counts(name)
        if getattr(principal, "audience", None) == "counts":
            from assistant.tools.pbx import NAMES, health_word
            if name in NAMES:
                return await health_word(name, args)
        raw = await spec.handler(principal, args)
        if isinstance(raw, spec.returns):
            raw = raw.model_dump(mode='json', by_alias=True)
        result = spec.returns.model_validate(raw).model_dump(mode='json', by_alias=True)
        if name == "search_knowledge":
            # This trusted result declares "passages" as a list of typed records.
            # Its spelling also matches legacy password heuristics for arbitrary maps.
            passages = redact_for(principal, result["passages"], source=raw["passages"],
                                  field_prefix=("passages",))
            return _bounded({"status": result["status"], "passages": passages})
        if isinstance(result, dict):
            return _bounded(result if name in SCHEMA_TOOLS else redact_for(principal, result, source=raw))
    except CurrentValues:
        raise
    except ToolError as exc:
        if exc.code == 'bad_args' and exc.valid_arguments is not None:
            raise
        if name == 'ava_read' and exc.code == 'too_large' and isinstance(raw_args, dict):
            remedy = {'resource': 'home.overview', 'admin_location': '/',
                      'hint': 'Complete overview exceeds the reply limit. Open Home in Admin.'}
            if (raw_args.get('resource') == remedy['resource'] and isinstance(exc.valid_arguments, dict)
                    and all(exc.valid_arguments.get(key) == value for key, value in remedy.items())):
                # Only this fixed catalog remedy crosses the exception boundary.
                raise ToolError('too_large', valid_arguments=remedy) from None
        from assistant.tools.frogman_reads import PassiveUnavailable
        from services.frogman_reads import ASSISTANT_NAMES
        if name in ASSISTANT_NAMES and isinstance(exc, PassiveUnavailable):
            raise
        if exc.code in {'forbidden', 'too_large', 'bad_args', 'not_found', 'profile_check_required', 'proposals_disabled', 'not_proposable',
                        'secret_in_proposal', 'missing_reason', 'invalid_engine', 'invalid_tool',
                        'unknown_engine', 'unknown_tool', 'invalid_value', 'no_changes', 'target_not_found',
                        'superseded', 'proposal_limit'}:
            code = exc.code
    except Exception:
        pass
    raise ToolError(code)


# Taint sources: caller_pii projections, full log text, knowledge passages and contact candidates.
_TAINT = contextvars.ContextVar("assistant_tool_taint", default=None)
_TAINTING = frozenset({"search_knowledge", "find_contact"})
_CONTENT_TAINTING = frozenset({"list_calls", "get_call", "get_call_logs"})


def note_taint():
    """Called by a tool whose result carried caller content; the envelope reports it."""
    holder = _TAINT.get()
    if holder is not None:
        holder[0] = True


async def call_tool_envelope(principal: Principal, name: str, raw_args: dict, *, turn=None, agent_tools=False) -> dict:
    """call_tool plus `taint_added`. Core records taint from this field; the agent cannot set it.

    ``agent_tools`` marks a caller that offers the agent-phase tools (the agent path); Ask
    offers them only through ``tool_schemas(agent_tools=...)`` once the version gate passes.
    """
    holder = [False]
    token = _TAINT.set(holder)
    try:
        result = await call_tool(principal, name, raw_args, turn=turn)
    finally:
        _TAINT.reset(token)
    tainted = holder[0] or name in _TAINTING or (
        name in _CONTENT_TAINTING and getattr(principal, "has", lambda _: False)("calls.content"))
    return {"result": result, "taint_added": tainted}
