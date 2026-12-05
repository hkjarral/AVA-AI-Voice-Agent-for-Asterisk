"""Session decisions and delivery-bound chat decisions on private change proposals."""

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from api.chat_gateway import SLOW, Sender
from assistant import proposals
from assistant.proposal_apply import apply_bound
from services.config_writers import writer_lock
from services.principal import Principal
from services.revisions import RevisionStore
from services.route_policy import (
    CHAT_APPROVAL,
    CHAT_DECISION_PATH,
    SESSION_APPROVAL,
    cap,
    get_principal,
    policy,
)

from services.agent_writes import ProposalTargetChanged
from services.private_inputs import PrivateInputRoute

router = APIRouter(route_class=PrivateInputRoute)


class Proof(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    version: int = Field(ge=1)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class Edit(Proof):
    changes: list[dict] = Field(min_length=1, max_length=100)
    reasons: dict[str, str]


def _item(id):
    item = proposals.get(id)
    if item is None:
        raise HTTPException(404, "unknown_proposal")
    return item


def _version(item, proof):
    if (item["version"], item["content_hash"]) != (proof.version, proof.content_hash):
        raise HTTPException(409, "stale_proposal")


def _state_refusal(item):
    if item["state"] == "superseded" and item["fail_reason"] in (proposals.OTHER_INSTALLATION, proposals.PRE_BINDING):
        return HTTPException(409, {"state": "superseded", "reason": item["fail_reason"]})
    return HTTPException(409, item["state"])


def _public(item, principal):
    if principal.is_admin:
        return item
    return {
        key: item[key]
        for key in ("id", "kind", "version", "state", "created_at", "expires_at")
    }


def _settle(store, id):
    # The group ID is fixed before the write. After a crash, the journal's
    # resource reconciliation distinguishes an applied write from one that failed.
    with store._connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS proposal_decisions(
            id TEXT PRIMARY KEY, actor TEXT NOT NULL, decided_at TEXT NOT NULL)""")
        intent = db.execute(
            "SELECT * FROM proposal_decisions WHERE id=?", (id,)
        ).fetchone()
    if not intent:
        return
    item = _item(id)
    if item["state"] != "pending":
        with store._connect() as db:
            db.execute("DELETE FROM proposal_decisions WHERE id=?", (id,))
        return
    proposals.current_revision(item["target"])
    with store._connect() as db:
        rows = db.execute(
            "SELECT rev,state FROM config_revisions WHERE group_id=? ORDER BY rev",
            (id,),
        ).fetchall()
        states = {row["state"] for row in rows}
        if "pending" in states or len(states) > 1:
            raise HTTPException(503, "approval_recovery_pending")
        if rows:
            approved = states == {"committed"}
            db.execute(
                """UPDATE proposals SET state=?, decided_by=?, decided_at=?, applied_revs=?,fail_reason=? WHERE id=? AND state='pending'""",
                (
                    "approved" if approved else "failed",
                    intent["actor"],
                    intent["decided_at"],
                    json.dumps([r["rev"] for r in rows] if approved else []),
                    None if approved else "write_failed",
                    id,
                ),
            )
        db.execute("DELETE FROM proposal_decisions WHERE id=?", (id,))


def _receipt(item, store):
    rows = [store.get(rev) for rev in item["applied_revs"]]
    revisions = [
        dict(rev=r.rev, target=r.target, group_id=r.group_id, apply_plan=r.apply_plan)
        for r in rows
    ]
    return {
        **item,
        "revisions": revisions,
        "save_receipt": {"revisions": revisions},
        "agent_slug": (
            item["target"][6:] if item["target"].startswith("agent:") else None
        ),
    }


def _fresh(id, proof, store):
    _settle(store, id)
    item = _item(id)
    _version(item, proof)
    if item["state"] == "pending":
        base = proposals.current_revision(item["target"])
        item = _item(id)
        if base != item["base_rev"] and item["state"] == "pending":
            proposals.supersede_for(item["target"])
            item = _item(id)
    return item


@router.get("/assistant/proposals")
@policy(cap("config.read"))
def list_proposals(
    state: str | None = None,
    target: str | None = None,
    limit: int = Query(50, ge=1, le=100),
    principal: Principal = Depends(get_principal),
):
    try:
        items = proposals.list(state=state, target=target, limit=limit)
    except ValueError:
        raise HTTPException(422, "invalid_filter") from None
    return {"proposals": [_public(p, principal) for p in items]}


@router.get("/assistant/proposals/{id}")
@policy(cap("config.read"))
def get_proposal(id: str, principal: Principal = Depends(get_principal)):
    store = RevisionStore()
    with writer_lock(store):
        _settle(store, id)
        item = _item(id)
    if principal.is_admin and item["state"] == "pending":
        if item["kind"] != "setting_change":
            return {**item, "apply_plan": {"steps": []}}
        from api import config
        from assistant.proposal_apply import _validated
        from services.apply_advice import public_steps

        try:
            cfg = config._read_merged_config_dict()
            desired = _validated(
                item["kind"], item["target"], item["changes"], cfg, cfg
            )
            plan = {"steps": config.classify_config_change(cfg, desired).apply_plan()}
            return {**item, "apply_plan": {"steps": public_steps(plan)}}
        except (ValueError, KeyError, TypeError, HTTPException):
            pass
    return _public(item, principal)


@router.post("/assistant/proposals/{id}/approve")
@policy(SESSION_APPROVAL)
def approve(id: str, body: Proof, principal: Principal = Depends(get_principal)):
    return approve_proof(id, body, principal)


def approve_proof(id, body, principal):
    from services.chat_approval import approved_person
    from services.route_policy import permits

    actor = (
        principal
        if permits(SESSION_APPROVAL, principal, "")
        else approved_person(principal, id, body.version, body.content_hash)
    )
    if actor is None:
        raise HTTPException(403, "Access denied")
    store = RevisionStore()
    with writer_lock(store):
        from services import agent_cancellation
        if agent_cancellation.proposal_cancelled(id):
            raise HTTPException(409,"cancelled")
        item = _fresh(id, body, store)
        if item["state"] == "approved":
            return _receipt(item, store)
        if item["state"] != "pending":
            raise _state_refusal(item)
        with store._connect() as db:
            now = store._now()
            inserted = db.execute(
                """INSERT INTO proposal_decisions(id,actor,decided_at)
                   SELECT id,?,? FROM proposals WHERE id=? AND state='pending'
                   AND version=? AND content_hash=? AND expires_at>?""",
                (actor.id, now, id, body.version, body.content_hash, now),
            )
            if inserted.rowcount != 1:
                raise HTTPException(409, "proposal_no_longer_pending")
        try:
            apply_bound(item, principal)
        except ProposalTargetChanged:
            with store._connect() as db:
                db.execute("UPDATE proposals SET state='superseded' WHERE id=? AND state='pending'", (id,))
            _settle(store, id)
            raise HTTPException(409, "superseded") from None
        except Exception:
            _settle(store, id)
            item = _item(id)
            if item["state"] == "approved":
                return _receipt(item, store)
            if item["state"] == "pending":
                with store._connect() as db:
                    db.execute(
                        "UPDATE proposals SET state='failed', decided_by=?,decided_at=?,fail_reason='write_failed' WHERE id=? AND state='pending'",
                        (actor.id, store._now(), id),
                    )
            raise HTTPException(409, "write_failed") from None
        _settle(store, id)
        item = _item(id)
        if item["state"] != "approved":
            raise HTTPException(503, "approval_recovery_pending")
        return _receipt(item, store)


@router.post("/assistant/proposals/{id}/reject")
@policy(SESSION_APPROVAL)
def reject(id: str, body: Proof, principal: Principal = Depends(get_principal)):
    store = RevisionStore()
    with writer_lock(store):
        from services import agent_cancellation
        if agent_cancellation.proposal_cancelled(id):
            raise HTTPException(409,"cancelled")
        item = _fresh(id, body, store)
        if item["state"] == "rejected":
            return item
        if item["state"] != "pending":
            raise _state_refusal(item)
        with store._connect() as db:
            now = store._now()
            rejected = db.execute(
                """UPDATE proposals SET state='rejected',decided_by=?,decided_at=?
                   WHERE id=? AND state='pending' AND version=? AND content_hash=? AND expires_at>?""",
                (principal.id, now, id, body.version, body.content_hash, now),
            )
            if rejected.rowcount != 1:
                raise HTTPException(409, "proposal_no_longer_pending")
        return _item(id)


@router.patch("/assistant/proposals/{id}")
@policy(SESSION_APPROVAL)
def revise(id: str, body: Edit, principal: Principal = Depends(get_principal)):
    store = RevisionStore()
    with writer_lock(store):
        from services import agent_cancellation
        if agent_cancellation.proposal_cancelled(id):
            raise HTTPException(409,"cancelled")
        item = _fresh(id, body, store)
        if item["state"] != "pending":
            raise _state_refusal(item)
        from api import config
        from assistant.proposal_apply import _validated
        from services.agent_writes import agent_snapshot

        try:
            cfg = config._read_merged_config_dict()
            doc = (
                agent_snapshot(item["target"][6:])
                if item["kind"].startswith("agent_")
                else cfg
            )
            _validated(item["kind"], item["target"], body.changes, doc, cfg)
            return proposals.revise(
                id,
                body.changes,
                body.reasons,
                by=principal,
                expected_version=body.version,
                expected_content_hash=body.content_hash,
            )
        except (ValueError, KeyError, TypeError, HTTPException):
            raise HTTPException(422, "invalid_proposal") from None


# This fixed signed route is intentionally outside the browser router's /api prefix.

chat_router = APIRouter()


class ChatProof(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["apply", "undo", "confirm", "cancel"]
    id: str = Field(pattern=r"^[0-9a-f]{32}$")
    version: int = Field(ge=1, lt=2**63)
    hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChatDecision(Sender):
    implicit: bool = False
    action: Literal["apply", "undo", "confirm", "cancel", "call_edit", "call_edit_number", "call_edit_greeting", "call_edit_message", "call_edit_prompt", "call_edit_keep", "call_cancel", "call_refresh", "call_details", "call_page_next", "call_page_retry"]
    native: str | None = Field(None, pattern=r"^[!-~]{1,200}$")
    proof: ChatProof | None = None


@chat_router.post(CHAT_DECISION_PATH)
@policy(CHAT_APPROVAL)
def chat_decision(request: Request):
    from api.chat_gateway import ChatIdentity
    from pydantic import ValidationError
    from services import chat_approval, chat_authority, bot_control
    from services.chat_boundary import verified_chat_body

    unavailable = {"kind": "text", "text": "This change is unavailable. Open AVA to review it."}
    payload = verified_chat_body(request)
    try:
        sender = ChatIdentity.model_validate(
            {k: payload[k] for k in ChatIdentity.model_fields if k in payload}
        )
    except ValidationError:
        return unavailable
    # Resolve the linked account only for audit when the conversation is ineligible.
    person = chat_authority.resolve(
        sender.channel,
        sender.external_id,
        None,
        generation=sender.generation,
        installation_binding=sender.installation_binding,
    )

    def withheld(response=unavailable):
        if person is not None:
            from services import assistant_actions

            assistant_actions.record(
                account_id=person.on_behalf_of.id,
                channel=person.channel,
                kind="approval",
                result="withheld",
            )
        return response

    try:
        cmd = ChatDecision.model_validate(payload)
    except ValidationError:
        return withheld()
    if person is None or cmd.is_group or (cmd.proof and cmd.proof.action != ("confirm" if cmd.action.startswith("call_") else cmd.action)):
        return withheld()
    if cmd.action.startswith("call_"):
        from services import chat_call_flow
        if cmd.implicit or not chat_authority.admit(person.on_behalf_of.id,person.channel):
            return withheld()
        if cmd.action in {"call_page_next","call_page_retry"}:
            from services import chat_call_pages
            offer=chat_call_pages.control(person,cmd.delivery_room,cmd.action,cmd.native,
                                         cmd.proof.model_dump() if cmd.proof else None)
        else:
            offer=chat_call_flow.control(person,cmd.delivery_room,cmd.action,cmd.native,
                                       cmd.proof.model_dump() if cmd.proof else None)
        if not offer:
            return withheld()
        response,decision=offer
        turn=chat_approval.begin_turn(person,cmd.delivery_room)
        receipt=bot_control.issue_receipt(person,cmd.delivery_room,turn=turn,decision=decision,
                                         call_page=response.pop("_call_page",None))
        if receipt and cmd.action in {"call_edit","call_edit_number","call_edit_greeting","call_edit_message","call_edit_prompt"}:
            chat_call_flow.bind_edit_receipt(person,cmd.delivery_room,receipt)
        return {**response,"receipt":receipt} if receipt else withheld()
    from services import agent_cancellation
    if cmd.action == "cancel" and cmd.implicit:
        return withheld()
    cancellation=agent_cancellation.native_decision(person,cmd.delivery_room,action=cmd.action,native=cmd.native,
                                                   proof=cmd.proof.model_dump() if cmd.proof else None)
    if cancellation:
        from services.agent_request_safety import clear_call
        clear_call(person,cmd.delivery_room)
        receipt=bot_control.issue_receipt(person,cmd.delivery_room)
        return {"kind":"text","text":cancellation["text"],**({"receipt":receipt} if receipt else {})}
    if cmd.action=="cancel":
        return withheld()
    suspension = chat_approval.suspension_notice(
        person, cmd.delivery_room, action=cmd.action, native=cmd.native,
        proof=cmd.proof.model_dump() if cmd.proof else None, implicit=cmd.implicit)
    if suspension:
        return withheld({"kind":"text", "text":suspension})
    if cmd.action != "confirm" and not chat_approval.eligible(person, undo=cmd.action == "undo"):
        return withheld()
    if not chat_authority.admit(person.on_behalf_of.id, person.channel):
        chat_approval.begin_turn(person, cmd.delivery_room)
        return withheld({"kind": "text", "text": SLOW})
    if cmd.action == "confirm":
        from services import chat_action_dispatch

        response = chat_action_dispatch.decide(person, cmd.delivery_room, action=cmd.action, native=cmd.native,
                                               proof=cmd.proof.model_dump() if cmd.proof else None, implicit=cmd.implicit)
        if not response:
            return withheld()
        from services.chat_call_flow import result_for_native
        response=result_for_native(person,cmd.delivery_room,cmd.native,cmd.proof.model_dump() if cmd.proof else None) or response
        receipt = bot_control.issue_receipt(person, cmd.delivery_room)
        return {**response, "receipt": receipt} if receipt else withheld()
    result = chat_approval.decide(
        person,
        cmd.delivery_room,
        action=cmd.action,
        native=cmd.native,
        proof=cmd.proof.model_dump() if cmd.proof else None,
        implicit=cmd.implicit,
    )
    if not result:
        return withheld()
    if result.get('cancelled'):
        receipt=bot_control.issue_receipt(person,cmd.delivery_room)
        return {"kind":"text","text":result['text'],**({"receipt":receipt} if receipt else {})}
    rev = result["revision"]
    from services.chat_approval_settings import FIRST_USE

    if result.get("replayed"):
        label = "applied" if cmd.action == "apply" else "undone"
        receipt = bot_control.issue_receipt(person, cmd.delivery_room)
        text = f"Already {label} in revision {rev}."
        if result.get("first_use"):
            text += " " + FIRST_USE
        return {"kind": "text", "text": text, "receipt": receipt} if receipt else withheld()
    if cmd.action == "apply":
        bound = {"action": "undo", "id": result["id"], "version": rev, "hash": result["hash"]}
        from services.agent_card_recovery import stamp_in, Proof as ChatProof, MetadataFull
        from services import chat_links
        def applied_without_undo_card():
            receipt = bot_control.issue_receipt(person, cmd.delivery_room)
            text = f"Applied in revision {rev}. The Undo card could not be created because approval metadata is full. Review the applied change in Admin Change History."
            return {"kind": "text", "text": text, "receipt": receipt} if receipt else withheld()
        try:
            with chat_links._store().transaction() as db:
                bound = ChatProof(bound, stamp_in(db, person, cmd.delivery_room, bound['id']))
        except MetadataFull:
            return applied_without_undo_card()
        fields = [
            ["Result", "Applied"],
            ["Revision", str(rev)],
            ["Undo", "Only you, the approver, can undo from this result card within 10 minutes."],
        ]
        if result["first_use"]:
            fields.append(
                [
                    "Chat approval",
                    FIRST_USE + " Anyone who takes over the bot service could apply these changes.",
                ]
            )
        for step in result["steps"]:
            if step["service"] == "ai_engine":
                if step["method"] in {"restart", "recreate"}:
                    fields.append(
                        ["Next step", "Restart the engine from AVA after active calls finish."]
                    )
                elif step["method"] == "hot_reload":
                    fields.append(["Next step", "Reload the engine from AVA for new calls."])
        response = chat_approval.make_card("change_applied", fields, bound)
        turn = result["turn"]
        try:
            receipt = bot_control.issue_receipt(person, cmd.delivery_room, turn=turn, decision=bound)
        except MetadataFull:
            return applied_without_undo_card()
    else:
        response = {"kind": "text", "text": f"Undone in revision {rev}."}
        receipt = bot_control.issue_receipt(person, cmd.delivery_room)
    return {**response, "receipt": receipt} if receipt else unavailable
