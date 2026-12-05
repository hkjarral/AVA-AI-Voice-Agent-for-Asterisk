"""Signed endpoints for the optional assistant container (AG1 contract §C, addendum L1).

Every request is AGENT_SIGNED. Except bootstrap and health, each body starts with the
envelope ``{turn_id, investigation, conversation_epoch, seq}``; Core re-resolves the
sender from its own admitted-turn record and answers ``409 stale_turn`` on any mismatch.
"""
import asyncio
from datetime import datetime
import json
import sqlite3
import time
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from services import agent_admission, agent_audit, agent_routing, agent_store, agent_turns
from services.admin_state import AdminStateError
from services.agent_boundary import verified_agent_body
from services.route_policy import AGENT_SIGNED, policy

router = APIRouter(prefix="/internal/agent")
CORE_API_VERSION = 1
MAX_MESSAGES = 64
MAX_WIRE = 128 * 1024
CONTEXT_TOKENS = 32768
COMPLETION_SECONDS = 30
_ID = r"^[0-9a-f]{32}$"
# Results that can carry caller details or free text mark the investigation tainted.
TAINT_TOOLS = frozenset({"find_contact", "search_knowledge", "get_call", "get_call_logs", "compare_calls"})
SENSITIVE_TOOLS = frozenset({"get_call", "get_call_logs", "compare_calls", "find_contact"})
# Schema results (assistant.dispatcher.SCHEMA_TOOLS: discover) skip identity and credential
# redaction where every tool result is redacted, so this route and Ask AVA agree; the tool
# schemas served in /context are never redacted.


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Envelope(Strict):
    turn_id: str = Field(pattern=_ID)
    investigation: str = Field(pattern=_ID)
    conversation_epoch: int = Field(ge=0)
    seq: int = Field(ge=0)


class Bootstrap(Strict):
    agent_pubkey_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    agent_api_version: int
    build: str = Field(max_length=128)


class TurnState(Strict):
    turn_id: str = Field(pattern=_ID)
    state: str = Field(max_length=32)


class Health(Strict):
    turns: list[TurnState] = Field(default_factory=list, max_length=256)


class Complete(Envelope):
    messages: list[dict] = Field(max_length=MAX_MESSAGES)
    tools: list[dict] = Field(default_factory=list, max_length=128)


class IntentStep(Envelope):
    # Optional for N-1 readers; missing declarations fail closed for writes.
    declared_intent: str | None = Field(None, max_length=160)
    wrap_up: bool = False


class Tool(IntentStep):
    capability_block: bool = False
    name: str = Field(min_length=1, max_length=128)
    arguments: dict


class Action(IntentStep):
    operator_quotes: dict[str, str] | None = None
    name: str = Field(min_length=1, max_length=128)
    inputs: dict


class CancelPending(Envelope):
    card: str = Field(pattern=_ID)


class Reply(Envelope):
    reply_seq: int = Field(ge=1, lt=1_000_000)
    # Optional (L3): `progress` is a short status line while the turn works; Core keeps the latest.
    kind: Literal["interim", "final", "progress"]
    text: str = Field(max_length=32000)
    evidence_refs: list[str] = Field(default_factory=list, max_length=64)
    # Optional (L3): the kernel judged the subject finished; the investigation closes.
    subject_closed: bool = False


class Ack(Envelope):
    resume_id: str = Field(pattern=_ID)


class Investigation(Envelope):
    action: Literal["close_and_open"]
    reason: Literal["new_subject", "budget", "user"]


def _stale():
    return JSONResponse({"error": "stale_turn"}, 409)


def _invalid():
    return JSONResponse({"error": "bad_request"}, 400)


async def _body(request, model):
    try:
        return model.model_validate(verified_agent_body(request))
    except ValidationError:
        return None


async def _resolve(body):
    try:
        return await asyncio.to_thread(agent_turns.resolve, body.turn_id, body.investigation, body.conversation_epoch)
    except agent_turns.Stale:
        return None


def _wrap(handler):
    async def run(request: Request):
        try:
            return await handler(request)
        except agent_turns.Stale:
            return _stale()
        except (AdminStateError, sqlite3.Error, OSError):
            return JSONResponse({"error": "unavailable"}, 503)
    run.__name__ = handler.__name__
    return run


@router.post("/bootstrap")
@policy(AGENT_SIGNED)
async def bootstrap(request: Request):
    body = await _body(request, Bootstrap)
    if body is None:
        return _invalid()
    verifier = getattr(request.app.state, "agent_verifier", None)
    if verifier is None:
        from services.agent_boundary import AgentVerifier
        verifier = AgentVerifier()
    if body.agent_pubkey_fingerprint != await asyncio.to_thread(verifier.public_fingerprint):
        return JSONResponse({"error": "unknown_key"}, 403)
    from services import agent_brief, agent_revocation
    now = time.time()
    with agent_store.store().transaction() as db:
        db.execute("""UPDATE agent_install SET first_bootstrapped_at=coalesce(first_bootstrapped_at,?),last_seen_at=?,
            health=?,api_version=?,install_failure=NULL,generation=generation+1 WHERE id=1""",
                   (now, now, "bootstrapped" if body.agent_api_version == agent_routing.AGENT_API_VERSION else "incompatible",
                    body.agent_api_version, ))
    revoked, purge = await asyncio.to_thread(agent_revocation.bootstrap_lists)
    await asyncio.to_thread(agent_revocation.mark_sent, revoked)
    from services import agent_client
    agent_client.pin_peer(request.scope.get("ava.socket_peer"))
    return {"agent_id": body.agent_pubkey_fingerprint[:16], "core_api_version": CORE_API_VERSION,
            "revoked": revoked, "purge": purge, "entitlement": await asyncio.to_thread(agent_brief.entitlement)}


@router.post("/health")
@policy(AGENT_SIGNED)
async def health(request: Request):
    body = await _body(request, Health)
    if body is None:
        return _invalid()
    from services import agent_brief
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_install SET last_seen_at=? WHERE id=1", (time.time(),))
        states = {r["turn_id"]: r["state"] for r in db.execute(
            f"SELECT turn_id,state FROM agent_turns WHERE turn_id IN ({','.join('?' * len(body.turns))})",
            [t.turn_id for t in body.turns])} if body.turns else {}
    from services import agent_client
    agent_client.pin_peer(request.scope.get("ava.socket_peer"))
    return {"turns": [{"turn_id": t.turn_id, "core_state": states.get(t.turn_id, "unknown")} for t in body.turns],
            "entitlement": await asyncio.to_thread(agent_brief.entitlement)}


def _authority(actor, room):
    from services import chat_action_settings, chat_actions, chat_alert_settings, chat_call_feed, chat_links
    from contextlib import closing
    offered = chat_actions.offered(actor, room)
    available = {a.name for a in offered}
    with closing(chat_links._store()._connect()) as db:
        master = chat_action_settings.master_enabled(db)
        # Only what a switch actually holds off: Undo (always on, offered only right after a change) and an action
        # at its daily limit are not "switched off".
        off = [{"name": name, "path": "Tools > AVA Bot > Actions" + ("" if master else " (all actions are off)")}
               for name, action in sorted(chat_actions.ACTIONS.items())
               if name not in available and chat_actions.authorized_in(db, actor, action)
               and not chat_actions.permitted_in(db, actor, action)]
    try:
        alerts = [{"kind": kind, "on": bool(on)} for kind, on in sorted(chat_alert_settings.read()["enabled"].items())]
    except Exception:
        alerts = []
    feed = None
    try:
        prefs = chat_call_feed.settings(actor)
        if prefs is not None:
            feed = {"level": prefs.level, "quiet_hours": [prefs.quiet_start, prefs.quiet_end],
                    "language": chat_links.reply_language(actor)}
    except Exception:
        feed = None
    person = actor.on_behalf_of
    return {"role": "admin" if person is not None and person.is_admin else "member", "audience": actor.audience,
            "capabilities_hash": agent_turns.authority_hash(actor),
            "actions_available": [{"name": a.name, "title": a.title} for a in offered],
            "actions_off": off, "alert_rules": alerts, "feed": feed}, offered


def _tools(actor, offered):
    from assistant.registry import tool_schemas
    from assistant.tools import actions as action_cards
    from services import frogman_reads
    schemas = tool_schemas(actor, frogman_available=frogman_reads.available_names(actor), agent_tools=True)
    if offered:
        schemas.append(action_cards.schema(offered))
    return sorted(schemas, key=lambda s: s["function"]["name"])


@router.post("/context")
@policy(AGENT_SIGNED)
@_wrap
async def context(request: Request):
    body = await _body(request, Envelope)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    turn, actor = resolved
    from assistant.character import VOICE
    from services.chat_style import STYLE
    from assistant.prompts import RULES, SAFETY
    from services import agent_brief, business_profile, chat_conversation, chat_intro, chat_links
    authority, offered = await asyncio.to_thread(_authority, actor, turn.room)
    from services import agent_cancellation, agent_request_safety
    pending_cards = await asyncio.to_thread(agent_cancellation.pending,actor,turn.conversation)
    budget = (await asyncio.to_thread(agent_routing.agent_config))["budget"]
    pending = await asyncio.to_thread(agent_store.read, """SELECT ref_id,kind FROM agent_action_refs
        WHERE turn_id IN (SELECT turn_id FROM agent_turns WHERE investigation=?) ORDER BY created DESC LIMIT 1""",
                                      (turn.investigation,))
    cursor = await asyncio.to_thread(agent_store.read, """SELECT max(outcome_seq) FROM agent_resumes WHERE turn_id IN
        (SELECT turn_id FROM agent_turns WHERE investigation=?)""", (turn.investigation,))
    investigation = await asyncio.to_thread(agent_store.read, "SELECT state FROM agent_investigations WHERE id=?",
                                            (turn.investigation,))
    awaiting = investigation and investigation[0]["state"] in {"awaiting_approval", "awaiting_dispatch"}
    await asyncio.to_thread(agent_turns.set_state, turn.turn_id, "running", from_states=("admitted",))
    carryover = await asyncio.to_thread(agent_turns.carryover, turn)
    zone, zone_name, _ = await asyncio.to_thread(business_profile.report_zone)
    others = await asyncio.to_thread(agent_store.read, """SELECT 1 FROM agent_turns
        WHERE investigation=? AND turn_id!=? LIMIT 1""", (turn.investigation, turn.turn_id))
    # Optional (L4): a new investigation starts with the chat's last exchanges, never stored as events.
    recent = [] if others else await asyncio.to_thread(chat_conversation.recent_exchanges, actor, turn.conversation)
    from services import chat_call_flow
    pending_call_edit = await asyncio.to_thread(chat_call_flow.pending_edit, actor, turn.room)
    from assistant.redaction import redact_for
    if pending_call_edit:
        pending_call_edit = {**pending_call_edit, "content": redact_for(actor,pending_call_edit.get("content",{}))}
    call_context = redact_for(actor, await asyncio.to_thread(agent_request_safety.call_words, actor, turn.room, turn.conversation))
    intent_state = (await asyncio.to_thread(agent_store.read, "SELECT declared_intent,intent_status FROM agent_turns WHERE turn_id=?", (turn.turn_id,)))[0]
    return {
        **({"carryover": carryover} if carryover else {}),
        **({"recent": recent} if recent else {}),
        "outbound_request": {"operator_messages": list(call_context), "pending_call_edit": pending_call_edit},
        "rules": SAFETY + "\n\n" + RULES,
        "character": VOICE,
        # Optional (L5): the chat style; the kernel appends it after the authority rules.
        "style": STYLE,
        "reply_language": await asyncio.to_thread(chat_links.reply_language, actor),
        "business_profile": {"untrusted_business_profile": await asyncio.to_thread(
            lambda: business_profile.for_assistant().provided())},
        "deployment_brief": await agent_brief.build(actor),
        # Optional (L4): relative windows ("last 2 hours") are computed from this.
        "now": datetime.now(zone).isoformat(timespec="seconds"),
        "time_zone": zone_name,
        "authority": authority,
        # Optional (L4): the chat's fixed commands, so a request one of them fulfils is answered by naming it.
        "commands": await asyncio.to_thread(chat_intro.commands, actor),
        "turn": {"turn_id": turn.turn_id, "investigation": turn.investigation, "conversation_epoch": turn.conversation_epoch,
                 "budgets_remaining": await asyncio.to_thread(agent_turns.remaining, turn, budget),
                 "declared_intent": intent_state["declared_intent"],
                 "intent_status": intent_state["intent_status"],
                 **({"intent_clarification": agent_request_safety.CLARIFICATION} if intent_state["intent_status"] == "clarification" else {}),
                 "pending_cards": pending_cards,
                 "verify_only": turn.verify_only,
                 "pending_card": {"kind": pending[0]["kind"], "ref_id": pending[0]["ref_id"],
                                  "state": investigation[0]["state"]} if pending and awaiting else None,
                 "resume_cursor": cursor[0][0] if cursor else None,
                 "investigation_remaining": await asyncio.to_thread(agent_turns.investigation_remaining, turn, budget),
                 "investigation_ceilings": {"rounds": budget["rounds"], "tool_calls": budget["tool_calls"]}},
        "entitlement": await asyncio.to_thread(agent_brief.entitlement),
        "capability_block": True,
        "intent_classifier": 1,
        "model": {"context_tokens": CONTEXT_TOKENS, "max_messages": MAX_MESSAGES, "max_bytes": MAX_WIRE},
        "tools": [*await asyncio.to_thread(_tools, actor, offered), *([agent_cancellation.schema()] if pending_cards else [])],
    }


@router.post("/complete")
@policy(AGENT_SIGNED)
@_wrap
async def complete(request: Request):
    body = await _body(request, Complete)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    turn, actor = resolved
    from services import agent_request_safety
    await asyncio.to_thread(agent_request_safety.abandon_pending, turn)
    return await _completion(body, turn, actor)


async def _completion(body, turn, actor, *, max_tokens=1200, step="complete"):
    from assistant.limits import AskLimits, Limited
    from assistant.runtime import _complete
    from assistant.settings import settings
    decision = await asyncio.to_thread(agent_admission.admit, actor, "complete", "complete", {}, turn)
    if not decision.allowed:
        return _stale() if decision.reason == "stale_turn" else {"error": f"denied({decision.reason})"}
    current = await asyncio.to_thread(settings)
    if not current["enabled"]:
        return {"error": "model_unavailable"}
    wire = {"messages": body.messages, "tools": body.tools, "max_tokens": max_tokens, "model_binding": "auto",
            "provider": current["provider"]}
    size = len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode())
    if size > MAX_WIRE:
        return {"error": "too_large"}
    budget = (await asyncio.to_thread(agent_routing.agent_config))["budget"]
    completion_seconds = COMPLETION_SECONDS
    if step == "intent":
        remaining = await asyncio.to_thread(agent_turns.remaining, turn, budget)
        if size // 4 > remaining["prompt_tokens"] or size // 4 + max_tokens > CONTEXT_TOKENS:
            return {"error": "budget(prompt_tokens)"}
        completion_seconds = min(COMPLETION_SECONDS, remaining["model_wall_s"])
    try:
        await asyncio.to_thread(agent_turns.charge, turn, rounds=1, budget=budget)
    except agent_turns.Exhausted as exc:
        return {"error": f"budget({exc.which})"}
    except agent_turns.Stale:
        return _stale()
    # The same global and per-person completion slots as Ask AVA; the turn itself was rate-limited at the gateway.
    limits = AskLimits(per_user=1_000_000)
    account = getattr(actor.on_behalf_of, "id", "operator")
    try:
        slot = await asyncio.to_thread(limits.acquire, account)
    except Limited:
        return {"error": "busy"}
    started = time.monotonic()
    cancelled = False
    try:
        async with asyncio.timeout(completion_seconds):
            raw = await _complete(wire)
        message = raw.get("message") or {}
        result = {"content": message.get("content"),
                  "tool_calls": [{"id": c.get("id"), "name": c.get("name"), "arguments": c.get("arguments")}
                                 for c in message.get("tool_calls") or []],
                  "usage": {"prompt_bytes": size, "prompt_tokens_estimate": size // 4}}
        outcome = "allow"
    except asyncio.CancelledError:
        result, outcome = {"error": "model_unavailable"}, "failed"
        cancelled = True
    except Exception:
        result, outcome = {"error": "model_unavailable"}, "failed"
    finally:
        await asyncio.to_thread(limits.release, slot)
    result.setdefault("usage", {"prompt_bytes": size, "prompt_tokens_estimate": size // 4})
    latency = int((time.monotonic() - started) * 1000)
    await asyncio.to_thread(agent_audit.record, actor, "complete", step, {}, outcome, turn=turn,
                            latency_ms=latency, model=current.get("provider"),
                            extra={"messages": len(body.messages), "prompt_tokens": size // 4})
    if cancelled:
        raise asyncio.CancelledError()
    return result


@router.post("/intent")
@policy(AGENT_SIGNED)
@_wrap
async def classify_intent(request: Request):
    from services import agent_request_safety as safety
    body = await _body(request, Envelope)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    turn, actor = resolved
    claim = await asyncio.to_thread(safety.claim_classification, turn)
    if claim is None:
        rows = await asyncio.to_thread(agent_store.read, 'SELECT declared_intent FROM agent_turns WHERE turn_id=?', (turn.turn_id,))
        return {"declared_intent": rows[0][0] or "read", "classified": False}
    result = {}
    intent = 'read'
    outcome = 'fallback'
    try:
        _, offered = await asyncio.to_thread(_authority, actor, turn.room)
        schemas = await asyncio.to_thread(_tools, actor, offered)
        allowed = sorted({a.name for a in offered} | {t['function']['name'] for t in schemas if t['function']['name'] in safety.PROPOSALS})
        rows = await asyncio.to_thread(agent_store.read, 'SELECT question FROM agent_turns WHERE turn_id=?', (turn.turn_id,))
        question = rows[0][0]
        from services import chat_call_flow
        pending_edit = await asyncio.to_thread(chat_call_flow.pending_edit, actor, turn.room)
        prior = await asyncio.to_thread(safety.call_words, actor, turn.room, turn.conversation)
        messages = safety.classification_messages(question, allowed, call_context=prior, pending_edit=pending_edit)
        if messages is None:
            result = {'error': 'missing_operator_request'}
        else:
            step = Complete(**body.model_dump(), messages=messages, tools=[])
            result = await _completion(step, turn, actor, max_tokens=128, step="intent")
            if not result.get('error') and not result.get('tool_calls'):
                intent, outcome = safety.classification_result(result.get('content'), allowed)
    except Exception:
        result = {'error': 'model_unavailable'}
    finally:
        # No SQLite transaction spans model inference. Cancellation cannot leave a late
        # action result free to replace the retry's read-safe decision.
        resolved_intent = await asyncio.shield(asyncio.to_thread(safety.finish_classification, turn, claim, intent, outcome=outcome))
    await asyncio.to_thread(safety.remember_call, actor, turn.room, turn.conversation, turn.turn_id,
                            question if 'question' in locals() else None, resolved_intent)
    return {"declared_intent": resolved_intent, "classified": True, "usage": result.get('usage', {}),
            **({"clarification": safety.CLARIFICATION} if outcome == "clarification" else {})}


def _postcondition_result(turn, name, result, arguments=None):
    from services import chat_actions
    from services.agent_postconditions import catalog_read, dispatch_record, evaluate
    name, result = catalog_read(name, arguments, result)
    rows = agent_store.read("""SELECT r.ref_id,a.name,a.inputs_json FROM agent_resumes r
        JOIN agent_action_refs a ON a.ref_id=r.ref_id WHERE r.outcome='executed' AND r.turn_id IN
        (SELECT turn_id FROM agent_turns WHERE investigation=?) ORDER BY r.rowid DESC LIMIT 1""", (turn.investigation,))
    if not rows:
        return None
    action = chat_actions.ACTIONS.get(rows[0]["name"])
    dispatch = dispatch_record(rows[0]["ref_id"], rows[0]["name"])
    verdict = evaluate(getattr(action, "postcondition", None), json.loads(rows[0]["inputs_json"]), dispatch, name, result)
    # `ok` is None for an inconclusive check so the agent never reports it as a failure.
    return {"ok": {"verified": True, "not_verified": False}.get(verdict), "observed": verdict,
            **({"summary": dispatch["summary"]} if verdict == "verified" and rows[0]["name"] == "proposal.apply" and dispatch.get("summary") else {})}


@router.post("/tool")
@policy(AGENT_SIGNED)
@_wrap
async def tool(request: Request):
    from assistant.dispatcher import Denied, ToolError
    body = await _body(request, Tool)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    turn, actor = resolved
    from services import agent_request_safety
    try:
        await asyncio.to_thread(agent_request_safety.freeze, turn, body.declared_intent, wrap_up=body.wrap_up)
    except agent_turns.Stale:
        return _stale()
    budget = (await asyncio.to_thread(agent_routing.agent_config))["budget"]
    try:
        await asyncio.to_thread(agent_turns.charge, turn, tool_calls=1, budget=budget)
    except agent_turns.Exhausted as exc:
        return {"error": f"denied(budget_{exc.which})"}
    except agent_turns.Stale:
        return _stale()
    started = time.monotonic()
    from assistant.dispatcher import call_tool_envelope
    from assistant.tools.propose import creation_receipts
    receipts = []
    receipt_token = creation_receipts.set(receipts)
    try:
        # Agent tools are offered on this path, and Core detects taint from the result.
        wrapped = await call_tool_envelope(actor, body.name, body.arguments, turn=turn, agent_tools=True)
        result, detected = wrapped["result"], bool(wrapped.get("taint_added"))
    except Denied as exc:
        await asyncio.to_thread(agent_audit.record, actor, "tool", body.name, body.arguments, f"deny:{exc.reason}", turn=turn)
        if exc.reason=='stale_turn':
            return _stale()
        from services.agent_request_safety import PROPOSALS
        from services.agent_response_words import refusal_sentence
        sentence=refusal_sentence(exc.reason) if body.name in PROPOSALS else None
        return {"error":exc.reason if exc.reason=='not_requested' else f"denied({exc.reason})",
                **({"answer_text":sentence,"terminal":True} if sentence else {})}
    except ToolError as exc:
        code = exc.code if exc.code in {"unknown_tool", "forbidden", "bad_args", "not_found", "too_large", "not_requested"} else "denied(unavailable)"
        await asyncio.to_thread(agent_audit.record, actor, "tool", body.name, body.arguments, f"error:{exc.code}", turn=turn)
        from services.agent_response_words import refusal_sentence
        from services.agent_request_safety import PROPOSALS
        sentence=refusal_sentence(exc.code) if body.name in PROPOSALS else None
        return {"error": code, **({"valid_arguments": exc.valid_arguments} if getattr(exc,"valid_arguments",None) is not None else {}),
                **({"answer_text":sentence,"terminal":True} if sentence else {})}
    finally:
        creation_receipts.reset(receipt_token)
    from services.agent_request_safety import PROPOSALS
    if body.name in PROPOSALS and isinstance(result, dict):
        receipt = (result.get('proposal_id'), result.get('version'), result.get('content_hash'))
        if receipt in receipts:
            from assistant.runtime import ProposalRef
            from services import chat_approval
            await asyncio.to_thread(agent_turns.recheck, turn)
            ref = ProposalRef(id=receipt[0], version=receipt[1], content_hash=receipt[2], summary=result.get('summary', ''))
            await asyncio.to_thread(chat_approval.grant_prepared_review, actor, turn.room, [ref])
    taint = detected or body.name in TAINT_TOOLS
    if taint and not turn.taint:
        await asyncio.to_thread(agent_turns.set_investigation, turn.investigation, taint=1)
    await asyncio.to_thread(agent_audit.record, actor, "tool", body.name, body.arguments, "allow", turn=turn,
                            result=result, latency_ms=int((time.monotonic() - started) * 1000))
    from assistant.model_results import display_fields, display_view
    # The agent's model copy gains the display fields (D137); audit and postconditions keep the raw result.
    shown = display_fields(body.name, result, body.arguments, **await display_view(actor))
    response = {"result": shown, "sensitive": body.name in SENSITIVE_TOOLS and actor.has("calls.content"),
                "taint_added": taint and not turn.taint}
    if body.name=='self_description':
        from services.agent_response_words import self_description
        canonical = self_description(actor)
        if body.capability_block:
            response['capability_text'] = canonical
        else:
            response.update(answer_text=canonical, terminal=True)
    if turn.verify_only:
        from assistant.redaction import redact_for
        response["postcondition_result"] = redact_for(actor, await asyncio.to_thread(_postcondition_result, turn, body.name, result))
    return response


def _record_card(turn, decision, name, inputs):
    ref = decision.get("id") if isinstance(decision, dict) else None
    kind = "proposal" if name.startswith("proposal.") else "action"
    if ref is None and kind == "proposal":
        ref = inputs.get("id")
    if not isinstance(ref, str):
        return None
    with agent_store.store().transaction() as db:
        live=db.execute('SELECT state,sender_link_id FROM agent_turns WHERE turn_id=?',(turn.turn_id,)).fetchone()
        if live is None or live['state'] not in agent_store.LIVE_TURN:
            if kind=='action':
                db.execute("DELETE FROM chat_action_intents WHERE id=? AND state='draft' AND link_id=? AND NOT EXISTS (SELECT 1 FROM agent_action_refs WHERE ref_id=?)",(ref,turn.sender_link_id,ref))
            return None
        from services import bot_removal, agent_card_recovery
        incoming = getattr(decision, 'origin', None)
        incoming_stale = agent_card_recovery.stale_origin_in(db, incoming)
        existing = db.execute('SELECT * FROM agent_card_origins WHERE turn_id=? AND item=?',(turn.turn_id,ref)).fetchone()
        if incoming_stale and existing and existing['boot_id'] != incoming['boot_id']:
            return None  # An older handler cannot retire a newer mint of the same proposal.
        try:
            agent_card_recovery.remember_in(db, turn.turn_id, decision)
        except agent_card_recovery.MetadataFull:
            # A proof may have been reused by another concurrent handler. There
            # is no per-handler mint token, so leave its draft/native authority
            # untouched to follow the ordinary TTL. Only release this empty wait.
            if not db.execute('SELECT 1 FROM agent_action_refs WHERE turn_id=?',(turn.turn_id,)).fetchone() and not db.execute('SELECT 1 FROM agent_resumes WHERE turn_id=?',(turn.turn_id,)).fetchone():
                db.execute("UPDATE agent_turns SET state='failed',finished_at=coalesce(finished_at,?),question=NULL,late_card=NULL WHERE turn_id=? AND state IN ('admitted','running','awaiting')",(time.time(),turn.turn_id))
                db.execute("UPDATE agent_investigations SET state='closed',closed_at=coalesce(closed_at,?),close_reason='abandoned_card' WHERE id=? AND state IN ('active','awaiting_approval')",(time.time(),turn.investigation))
            return None
        stale_boot = incoming_stale or agent_card_recovery.stale_boot_in(db,turn.turn_id,ref)
        removal = bot_removal.card_fenced_in(db, turn.turn_id)
        # A pending proposal can be reviewed again after its originating chat closes.
        # Preserve result/resume ownership whenever the earlier work has an outcome.
        if kind == "proposal":
            db.execute("""DELETE FROM agent_action_refs WHERE ref_id=? AND kind='proposal'
                AND turn_id IN (SELECT turn_id FROM agent_turns WHERE state IN ('failed','revoked','finished'))
                AND NOT EXISTS (SELECT 1 FROM agent_resumes WHERE ref_id=?)""",(ref,ref))
        if kind == 'proposal':
            inputs = {**inputs, '_proposal_proof': {'version': decision['version'], 'digest': decision['hash']}}
        db.execute("INSERT OR IGNORE INTO agent_action_refs VALUES(?,?,?,?,?,?)",
                   (ref, turn.turn_id, kind, name, json.dumps(inputs, sort_keys=True), time.time()))
        owner=db.execute('SELECT turn_id FROM agent_action_refs WHERE ref_id=?',(ref,)).fetchone()
        if owner is None or owner[0]!=turn.turn_id:
            # A later/different chat already owns this pending proposal. This
            # rejected handler must not create an awaiting turn with no ref.
            if not db.execute('SELECT 1 FROM agent_action_refs WHERE turn_id=?',(turn.turn_id,)).fetchone() and not db.execute('SELECT 1 FROM agent_resumes WHERE turn_id=?',(turn.turn_id,)).fetchone():
                db.execute("UPDATE agent_turns SET state='failed',finished_at=coalesce(finished_at,?),question=NULL,late_card=NULL WHERE turn_id=? AND state IN ('admitted','running','awaiting')",(time.time(),turn.turn_id))
                db.execute("UPDATE agent_investigations SET state='closed',closed_at=coalesce(closed_at,?),close_reason='abandoned_card' WHERE id=? AND state IN ('active','awaiting_approval')",(time.time(),turn.investigation))
            return None
        db.execute("UPDATE agent_investigations SET state='awaiting_approval' WHERE id=? AND state IN ('active','awaiting_approval')", (turn.investigation,))
        db.execute("UPDATE agent_turns SET state='awaiting' WHERE turn_id=? AND state IN ('admitted','running','awaiting')", (turn.turn_id,))
        if removal or stale_boot:
            if removal:
                bindings=[r[0] for r in db.execute('SELECT binding FROM bot_removal_turns WHERE turn_id=?',(turn.turn_id,))]
                agent_card_recovery.settle_drafts_in(db,bindings=bindings,now=time.time())
                # Erase already revoked the turn; still lapse the late action draft.
                if kind == "action":
                    bot_removal.lapse_late_card_in(db,turn.turn_id,ref)
            else:
                agent_card_recovery.settle_drafts_in(db,bindings=[stale_boot[2]],now=time.time(),boot=stale_boot)
            return None
    return ref


@router.post("/action")
@policy(AGENT_SIGNED)
@_wrap
async def action(request: Request):
    from assistant.tools.actions import request_card
    from services import chat_actions
    body = await _body(request, Action)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    turn, actor = resolved
    from services import agent_request_safety
    try:
        await asyncio.to_thread(agent_request_safety.freeze, turn, body.declared_intent, wrap_up=body.wrap_up)
    except agent_turns.Stale:
        return _stale()
    if not await asyncio.to_thread(agent_request_safety.requested, turn, body.name, body.inputs):
        return {"error": "not_requested"}
    registered = chat_actions.ACTIONS.get(body.name)
    try:
        inputs = registered.inputs.model_validate(body.inputs, strict=True, extra="forbid").model_dump(mode="json", exclude_unset=body.name == "call.place") \
            if registered else None
    except ValidationError:
        inputs = None
    if inputs is None:
        return {"error": "denied(bad_args)"}
    quotes = None
    if body.name == "call.place":
        from assistant.draft_grounding import verified_quotes
        from types import SimpleNamespace
        rows = await asyncio.to_thread(agent_store.read, 'SELECT question FROM agent_turns WHERE turn_id=?', (turn.turn_id,))
        words = await asyncio.to_thread(agent_request_safety.call_words, actor, turn.room, turn.conversation, rows[0][0])
        quotes = await asyncio.to_thread(verified_quotes, "request_action",
            {"name":body.name,"inputs":inputs,"operator_quotes":body.operator_quotes}, words,
            directory=[], conversation=SimpleNamespace(actor=actor, room=turn.room))
        if quotes is None:
            return {"error":"denied(ungrounded_call)","answer_text":"Please supply the destination and message for this call again."}
    offer, decision = await request_card(actor, turn.room, body.name, inputs, operator_quotes=quotes, turn=turn)
    await asyncio.to_thread(agent_audit.record, actor, "action", body.name, inputs,
                            decision.outcome if offer else f"deny:{decision.reason or 'unavailable'}", turn=turn)
    if not decision.allowed:
        if decision.reason == 'stale_turn':
            return _stale()
        from services.agent_response_words import refusal_sentence
        sentence=refusal_sentence(decision.reason)
        return {"error":f"denied({decision.reason})",**({"answer_text":sentence,"terminal":True} if sentence else {})}
    if not offer:
        return {"error": "denied(unavailable)"}
    card, proof = offer
    if card.get("kind") != "card":
        if body.name=='proposal.undo':
            # Undo retains the exact original-card guidance and cannot mint a card.
            agent_routing.deliver(turn.turn_id,None,agent_routing.Item('text',card.get('text','')))
            return {'error':'denied(undo_on_card)'}
        from contextlib import closing
        with closing(agent_store.store()._connect()) as db:
            can_approve=chat_actions.permitted_in(db,actor,registered,approve=True)
        if can_approve:
            if card.get('_privacy_notice') is True:
                with agent_store.store().transaction() as db:
                    db.execute("UPDATE agent_turns SET privacy_notice_text=? WHERE turn_id=? AND state IN ('admitted','running')", (card.get('text', ''), turn.turn_id))
            # Privacy/setup/size guidance is not an authorization refusal.
            return {'error':'denied(review_required)','answer_text':card.get('text',''),'terminal':True}
        from services.agent_response_words import refusal_sentence
        return {'error':'denied(approver_required)','answer_text':refusal_sentence('approver_required'),'terminal':True}
    if body.name == "call.place":
        await asyncio.to_thread(agent_request_safety.clear_call, actor, turn.room)
    ref = await asyncio.to_thread(_record_card, turn, proof, body.name, inputs)
    if proof is not None and ref is None:
        return _stale()
    if agent_routing.deliver(turn.turn_id, None, agent_routing.Item("card", offer=offer)) == "withheld":
        return _stale()
    return {"card": {"kind": "action", "ref_id": ref, "state": "prepared"}}


@router.post("/reply")
@policy(AGENT_SIGNED)
@_wrap
async def reply(request: Request):
    from assistant.redaction import redact_for
    body = await _body(request, Reply)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        # A duplicate of a reply Core already finalised is acknowledged, not refused.
        rows = await asyncio.to_thread(agent_store.read, """SELECT t.state FROM agent_replies r JOIN agent_turns t
            ON t.turn_id=r.turn_id WHERE r.turn_id=? AND r.reply_seq=?""", (body.turn_id, body.reply_seq))
        return {"ok": True, "turn_state": rows[0]["state"]} if rows else _stale()
    turn, actor = resolved
    decision = await asyncio.to_thread(agent_admission.admit, actor, "reply", "reply", {}, turn)
    if not decision.allowed:
        return _stale()
    if body.kind == "progress":
        text = redact_for(actor, body.text.strip())
        if text and turn.state in agent_routing.WORKING:
            await asyncio.to_thread(agent_routing.store_progress, turn.turn_id, text)
        return {"ok": True, "turn_state": turn.state}
    notice = (await asyncio.to_thread(agent_store.read, 'SELECT privacy_notice_text FROM agent_turns WHERE turn_id=?', (turn.turn_id,)))[0][0] if body.kind == 'final' else None
    text = redact_for(actor, notice or body.text.strip())[:4000] or "I have nothing more to add."
    if body.kind == "final":
        await asyncio.to_thread(agent_routing.withhold_progress, turn.turn_id)
    if await asyncio.to_thread(agent_routing.store_reply, turn.turn_id, body.reply_seq, body.kind, text, body.evidence_refs, privacy_notice=bool(notice)):
        mode = agent_routing.deliver(turn.turn_id, body.reply_seq, agent_routing.Item("text", text, privacy_notice=bool(notice)))
        if mode == "withheld":
            return {"ok":True,"turn_state":"finished"}
        if body.kind == "final" and mode == "due":
            await asyncio.to_thread(agent_routing.remember_answer, turn, actor, text)
        if body.kind == "final":
            await asyncio.to_thread(agent_turns.set_state, turn.turn_id, "finished")
            if body.subject_closed:
                await asyncio.to_thread(agent_turns.set_investigation, turn.investigation, verify_only=0, state="closed",
                                        closed_at=time.time(), close_reason="finished")
            else:
                await asyncio.to_thread(agent_turns.set_investigation, turn.investigation, verify_only=0, state="active")
    state = await asyncio.to_thread(agent_store.read, "SELECT state FROM agent_turns WHERE turn_id=?", (turn.turn_id,))
    return {"ok": True, "turn_state": state[0]["state"]}


@router.post("/ack")
@policy(AGENT_SIGNED)
@_wrap
async def ack(request: Request):
    body = await _body(request, Ack)
    if body is None:
        return _invalid()
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    decision = await asyncio.to_thread(agent_admission.admit, resolved[1], "resume", "ack", {}, resolved[0])
    if not decision.allowed:
        return _stale()
    with agent_store.store().transaction() as db:
        db.execute("UPDATE agent_resumes SET acked_at=coalesce(acked_at,?),delivered_at=coalesce(delivered_at,?) WHERE resume_id=? AND turn_id=?",
                   (time.time(), time.time(), body.resume_id, body.turn_id))
    return {"ok": True}


@router.post("/investigation")
@policy(AGENT_SIGNED)
@_wrap
async def investigation(request: Request):
    try:
        raw = verified_agent_body(request)
        body = Investigation.model_validate(raw)
    except ValidationError:
        return JSONResponse({"error": "bad_request"}, 400)
    resolved = await _resolve(body)
    if resolved is None:
        return _stale()
    turn, _ = resolved
    budget = (await asyncio.to_thread(agent_routing.agent_config))["budget"]
    try:
        ident = await asyncio.to_thread(agent_turns.close_and_open, turn, body.reason, budget)
    except agent_turns.Locked:
        return JSONResponse({"error": "investigation_locked"}, 409)
    except agent_turns.ReasonRefused:
        return JSONResponse({"error": "reason_refused"}, 409)
    except agent_turns.Stale:
        return _stale()
    return {"investigation": ident, "conversation_epoch": turn.conversation_epoch}


@router.post("/cancel_pending")
@policy(AGENT_SIGNED)
@_wrap
async def cancel_pending(request: Request):
    body=await _body(request,CancelPending)
    if body is None:
        return _invalid()
    resolved=await _resolve(body)
    if resolved is None:
        return _stale()
    from services import agent_cancellation
    result=await asyncio.to_thread(agent_cancellation.cancel_pending,resolved[0],resolved[1],body.card)
    if result is None:
        return {"error":"not_found"}
    await agent_cancellation.deliver_cancels()
    return result
