"""Registered chat operations. A request can produce a preview, never an execution."""
import asyncio
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass
import logging
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from services import chat_agent_operations, chat_authority, chat_call_action, chat_engine_switch, chat_links, chat_service_restart, chat_pbx_operations, chat_pbx_member_actions
from services.accounts import AccountStore
from services.chat_authority import ChatPrincipal


@dataclass(frozen=True)
class Action:
    name: str
    title: str
    risk: str
    request_capability: str
    approve_capability: str
    inputs: type[BaseModel]
    default_enabled: bool
    daily_ceiling: int | None
    preview: Callable
    precheck: Callable
    execute: Callable
    version: int = 1  # Bump when the preview, inputs or execution semantics change.
    prepare: Callable | None = None
    bound_inputs: type[BaseModel] | None = None
    observe: Callable | None = None
    observation_timeout: int = 300
    reports_delayed_refusal: bool = False
    postcondition: object | None = None  # agent_postconditions.Postcondition, declared for every action


class ProposalInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-f0-9]{32}$")


def _review(person, room, inputs):
    from services import chat_approval
    return chat_approval.review_exact(person, room, inputs.id)


def _undo_card(db, person, room=None, item=None):
    from services import chat_approval
    # Only the original delivered Undo carries authority. Asking for it again
    # must not mint another ten-minute window or cross a native room/thread.
    where = ["c.action='undo'", "c.native IS NOT NULL", "c.used=0", "c.expires>?"]
    args = [int(chat_approval._now())]
    tables = "chat_decision_cards c"
    if room is not None:
        where.append("c.scope=?")
        args.append(chat_approval._scope(person, room))
    else:
        tables += " JOIN chat_decision_turns t ON t.scope=c.scope"
        where.append("t.link_id=?")
        args.append(person.link_id)
    if item is not None:
        where.append("c.item=?")
        args.append(item)
    return db.execute("SELECT 1 FROM " + tables + " WHERE " + " AND ".join(where) + " LIMIT 1", args).fetchone() is not None


def _undo_preview(person, room, inputs):
    with closing(chat_links._store()._connect()) as db:
        if permitted_in(db, person, ACTIONS["proposal.undo"]) and _undo_card(db, person, room, inputs.id):
            return {"kind":"text", "text":"Press Undo on your original change card. It is available for ten minutes after the change."}, None
    return None


def _pending(item, proof, actor, journal):
    from api.proposals import Proof, _fresh
    from fastapi import HTTPException
    try:
        checked = Proof(version=proof["version"], content_hash=proof["hash"])
        return _fresh(item["id"], checked, journal)["state"] == "pending"
    except HTTPException:
        return False


def _own_revision(item, proof, actor, journal):
    return (item["decided_by"] == actor.id and item["state"] == "approved"
            and bool(item["applied_revs"]) and item["applied_revs"][-1] == proof["version"])


def _apply(person, bound, **binding):
    from services import chat_approval
    return chat_approval._decide_bound(person, action="apply", proof=bound, **binding)


def _undo(person, bound, **binding):
    from services import chat_approval
    return chat_approval._decide_bound(person, action="undo", proof=bound, **binding)


ACTIONS = {
    **chat_service_restart.actions(),
    **chat_pbx_operations.actions(),
    **chat_pbx_member_actions.actions(),
    **chat_call_action.actions(),
    **chat_engine_switch.actions(),
    **chat_agent_operations.actions(),
    "proposal.apply": Action("proposal.apply", "Apply a proposed change",
        "Applying the reviewed change updates the live agent configuration.",
        "config.approve", "config.approve", ProposalInput, True, 5, _review, _pending, _apply),
    "proposal.undo": Action("proposal.undo", "Undo your own applied change",
        "Undo restores the previous value for that change.",
        "config.approve", "config.approve", ProposalInput, True, None, _undo_preview, _own_revision, _undo),
}
from services.agent_postconditions import declare as _declare_postconditions  # noqa: E402
ACTIONS = _declare_postconditions(ACTIONS)


def create_tables(db):
    from services import chat_action_settings, chat_action_dispatch
    chat_action_settings.create_tables(db)
    chat_action_dispatch.create_tables(db)
    from services import chat_call_flow, chat_call_pages, chat_call_web
    chat_call_web.create_tables(db)
    chat_call_flow.create_tables(db)
    chat_call_pages.create_tables(db)


def direct(person):
    return (isinstance(person, ChatPrincipal) and person.kind == "service"
            and person.id == "gateway" and person.group_id is None and person.audience == "direct"
            and person.on_behalf_of is not None and person.on_behalf_of.kind == "user")


def authorized_in(db, person, action, *, approve=False):
    """Current identity and capability only; never sufficient to issue or execute."""
    if not direct(person):
        return False
    capability = action.approve_capability if approve else action.request_capability
    actor = person.on_behalf_of
    if not person.has(capability) or not actor.has(capability):
        return False
    if (approve or action.name in {"proposal.apply", "proposal.undo", "call.place"}) and not actor.is_admin:
        return False
    return chat_authority.current_in(db, AccountStore, person)


def permitted_in(db, person, action, *, approve=False):
    from services import chat_action_settings
    return (authorized_in(db, person, action, approve=approve)
            and chat_action_settings.master_enabled(db) and chat_action_settings.policy_in(db, action.name)[0])


def _available(db, person, action, room):
    from services import chat_action_dispatch, chat_action_settings
    if not permitted_in(db, person, action):
        return False
    if action.name == "proposal.undo":
        return _undo_card(db, person, room)
    _, ceiling = chat_action_settings.policy_in(db, action.name)
    return ceiling is None or chat_action_dispatch.usage_in(db, action.name) < ceiling


def offered(person, room=None):
    if not direct(person):
        return ()
    with closing(chat_links._store()._connect()) as db:
        return tuple(action for action in ACTIONS.values() if _available(db, person, action, room))


def link_titles(link):
    """The actions this linked direct chat can propose now (its account's grants and the switches), for People."""
    with closing(chat_links._store()._connect()) as db:
        install = chat_links.active(db, link["channel"])
    if install is None:
        return []
    person = chat_authority.resolve(link["channel"], link["external_id"], generation=install["generation"],
                                    installation_binding=install["binding"])
    return [action.title for action in offered(person)] if person is not None else []


def request(person, room, name, inputs, *, operator_quotes=None):
    from services import chat_action_dispatch
    if not direct(person) or not isinstance(name, str) or (action := ACTIONS.get(name)) is None:
        return None
    try:
        checked = action.inputs.model_validate(inputs, strict=True, extra="forbid")
    except ValidationError:
        return None
    with closing(chat_links._store()._connect()) as db:
        if not _available(db, person, action, room):
            return None
        can_approve = permitted_in(db, person, action, approve=True)
    from assistant.review_quotes import checked_quotes
    try:
        quotes = checked_quotes(operator_quotes)
        if quotes:
            from assistant.redaction import redact_for
            if any(redact_for(person, quote) != quote for quote in quotes.values()):
                return None
    except ValueError:
        return None
    if action.prepare:
        try:
            checked = action.prepare(person, checked, room=room, **({"operator_quotes":quotes} if name == "call.place" else {}))
        except Exception:
            return None
        if isinstance(checked, chat_action_dispatch.Refuse):
            if can_approve and chat_action_dispatch._text(checked.text):
                return {"kind":"text", "text":checked.text}, None
            return None
        if action.bound_inputs is None or type(checked) is not action.bound_inputs:
            return None
    if not can_approve:
        # A direct-chat card cannot be handed to somebody else. Validate the
        # request before offering generic guidance; never echo resource details.
        try:
            check = action.precheck(person, checked)
        except Exception:
            return None
        if check is not None and not isinstance(check, chat_action_dispatch.Defer):
            return None
        return {"kind":"text", "text":
                "An administrator authorized to approve this action can approve it. "
                "Ask them to request it from their own linked direct chat and review its confirmation card."}, None
    if name in {"proposal.apply", "proposal.undo"}:
        # A proposal's original evidence follows its content hash. An explicit
        # request to retrieve that proposal does not change its evidence.
        return action.preview(person, room, checked)
    return card_for_bound(person, room, action, checked, quotes)


def card_for_bound(person, room, action, checked, quotes=None):
    from assistant.review_quotes import fields_for_chat
    from services import chat_action_dispatch
    quotes = quotes or {}
    fields = action.preview(checked) if action.name == "call.place" else [["Action", action.title], *action.preview(checked), ["Risk", action.risk]]
    if action.name != "call.place":
        fields.extend(fields_for_chat(quotes))
    if len(fields) > 24 or sum(len(k) + len(v) + 4 for k, v in fields) > 3000:
        if action.name == "call.place":
            from services.chat_call_pages import start
            return start(person,room,action,checked,fields,quotes)
        return {"kind":"text", "text":"The complete change is too large to review in chat. Request a smaller change or use the Admin UI."}, None
    if action.name == "call.place":
        from services.chat_call_flow import issue_card
        return issue_card(person,room,action,checked,fields,quotes)
    proof = chat_action_dispatch._issue_bound(person, room, action.name, checked, operator_quotes=quotes)
    if not proof:
        return None
    from services import chat_approval
    card=chat_approval.make_card("action_review", fields, proof)
    return card, proof

@asynccontextmanager
async def maintenance():
    """Resume authorized waiting actions on Core even when the bot is disconnected."""
    from services import chat_action_dispatch, oneshot_controls, chat_call_maintenance
    stop = asyncio.Event()

    async def run():
        while not stop.is_set():
            for operation in (chat_call_maintenance.purge,chat_action_dispatch.recover,oneshot_controls.flush_audit):
                try:
                    await asyncio.to_thread(operation)
                except Exception:
                    logging.getLogger(__name__).warning("Chat action maintenance will retry.")
            try:
                await asyncio.wait_for(stop.wait(), timeout=10)
            except asyncio.TimeoutError:
                pass

    task = asyncio.create_task(run(), name="chat-action-recovery")
    try:
        yield
    finally:
        stop.set()
        await task
