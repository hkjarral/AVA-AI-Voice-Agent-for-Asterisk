"""Signed chat protocol. Core resolves the sender for each delivery."""
import asyncio
import inspect
import re
import sqlite3
from typing import Literal

from fastapi.responses import JSONResponse
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from assistant.dispatcher import ToolError
from assistant.limits import Limited
from assistant.redaction import redact_for
from assistant.runtime import ASK_DISABLED, ask
from services import business_profile, call_feed_actions, chat_call_feed, chat_conversation, chat_intro, chat_memory, chat_report_commands, chat_operator_notices
from services import assistant_actions, bot_control, chat_approval, chat_authority, chat_links, chat_subscriptions, contact_candidates
from services.chat_operator_cards import Supported as OperatorButtons
from services import agent_routing
from services.admin_state import AdminStateError
from services.chat_boundary import verified_chat_body, verified_chat_timestamp
from services.route_policy import CHAT_SIGNED, policy

router = APIRouter(prefix="/internal/chat")
UNLINKED = "This chat has no access. Link your account in AVA or ask your administrator."
# No message in the chat. Groups never receive the direct-chat refusal.
SILENT = {"kind": "none"}
SLOW = "Too many requests. Please try again later."

NO_PERMISSION = "This question needs a permission your chat does not have. Ask your AVA administrator to check your access."
CHAT_HELP = "Try Calls today, Live calls or System status. Send /reports for scheduled summaries."
MODEL_HELP = f"Ask AVA is off. {CHAT_HELP} For other questions, ask an administrator to enable Ask AVA on the Providers page."
TRY_AGAIN = "AVA could not confirm this request. Try again, or open AVA and check System."
# The bot's Telegram setup link sends this text; a completed reply counts as the setup test.
SETUP_TEST = "how many calls today"


class ChatIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel: Literal["telegram","slack","whatsapp"]
    generation: bot_control.Count
    installation_binding: bot_control.Install
    external_id: str = Field(pattern=r"^[!-~]{1,200}$")


class Sender(ChatIdentity):
    conversation_id: str = Field(pattern=r"^[!-~]{1,200}$")
    is_group: bool
    thread_ts: str | None = Field(None, pattern=r"^[0-9]{1,12}\.[0-9]{6}$")
    reply_to: str | None = Field(None, pattern=r"^[!-~]{1,200}$")
    group_id: str | None = Field(default=None, pattern=r"^[!-~]{1,200}$")
    # The sender's chat app language, sent only to a Core that offers the chat_language feature.
    language: str | None = Field(None, pattern=r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

    @model_validator(mode="after")
    def destination(self):
        if self.is_group != (self.group_id is not None) or (self.is_group and self.group_id != self.conversation_id):
            raise ValueError("Invalid conversation")
        if self.thread_ts is not None and self.channel != "slack":
            raise ValueError("Invalid thread")
        if self.channel == "slack" and not self.conversation_id.startswith(("C","G") if self.is_group else "D"):
            raise ValueError("Invalid Slack destination")
        if self.channel in {"telegram","whatsapp"} and not self.is_group and self.external_id != self.conversation_id:
            raise ValueError("Invalid private conversation")
        return self

    @property
    def delivery_room(self):
        # Slack has a separate thread within a room. Its validated room and timestamp cannot contain a newline.
        return self.conversation_id if self.thread_ts is None else self.conversation_id + "\n" + self.thread_ts


class Delivery(Sender):
    native_ref: str | None = Field(None, pattern=r"^[!-~]{1,200}$")
    kind: Literal["check_delivery", "delivered"]
    receipt: str = Field(pattern=r"^[a-zA-Z0-9_-]{32}$")


class Message(Sender):
    operator_buttons: OperatorButtons = Field(default_factory=list)
    customer_message_at: int | None = Field(default=None, gt=0, lt=2**53)

    @model_validator(mode="after")
    def customer_event(self):
        if self.customer_message_at is not None and (self.channel != "whatsapp" or self.is_group):
            raise ValueError("A customer timestamp requires a WhatsApp direct message")
        return self

    want_receipt: bool = False
    text: str = Field(min_length=1, max_length=4000)


class Redemption(Sender):
    code: str = Field(max_length=80)


def reply(text):
    return {"kind":"text", "text":text}


@router.post("/redeem")
@policy(CHAT_SIGNED)
async def redeem(request: Request):
    try:
        body = Redemption.model_validate(verified_chat_body(request))
        if not body.is_group:
            previous = await asyncio.to_thread(
                chat_authority.resolve,
                body.channel,
                body.external_id,
                None,
                generation=body.generation,
                installation_binding=body.installation_binding,
            )
            await asyncio.to_thread(chat_approval.begin_turn, previous, body.delivery_room)
        ok = not body.is_group and await asyncio.to_thread(chat_links.redeem, body.channel, body.external_id, body.code,
                                                          generation=body.generation, installation_binding=body.installation_binding)
    except ValidationError:
        ok = False
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503, "Chat linking unavailable.") from None
    result = {"linked": ok}
    if ok:
        await asyncio.to_thread(chat_links.observe_language, body.channel, body.external_id, body.language,
                                installation_binding=body.installation_binding)
        actor = await asyncio.to_thread(
            chat_authority.resolve, body.channel, body.external_id,
            generation=body.generation, installation_binding=body.installation_binding,
        )
        if actor:
            await asyncio.to_thread(chat_conversation.first_use, actor, arm=True)
            result["memory_welcome"] = True
            if await asyncio.to_thread(chat_call_feed.settings, actor):
                result["feed_welcome"] = True
    return result


def _capability_list(principal):
    lines = []
    if principal.has("calls.read"):
        lines.append("Show call counts. Try Calls today or Live calls.")
    if principal.has("config.read"):
        line = "Check the phone system. Ask for System status."
        if principal.audience == "direct":
            line += " Your chat provider receives the Asterisk measurements you request here."
        lines.append(line)
    if principal.group_id is None:
        actions = ["Use /remember … to save a personal note"]
        if chat_approval.eligible(principal):
            actions.append("review a pending change on its approval card")
        lines.append(" or ".join(actions) + ".")
    return "\n".join(f"{number}. {line}" for number, line in enumerate(lines, start=1)) or NO_PERMISSION


async def _welcome(principal):
    greeting = await asyncio.to_thread(business_profile.current_greeting, principal.channel)
    capabilities = await asyncio.to_thread(_capability_list, principal)
    notice = chat_conversation.memory_notice(agent=await asyncio.to_thread(agent_routing.available, principal))
    return f"{greeting}\n{capabilities}\n{notice}"


def _addressed(body):
    """Mention-only groups answer a message that names the assistant or mentions its bot account."""
    from contextlib import closing
    text = body.text.casefold()
    names = {"ava", (business_profile.for_assistant().bot_name or "ava").casefold()}
    with closing(chat_links._store()._connect()) as db:
        username = db.execute("SELECT telegram_username FROM bot_install WHERE id=1").fetchone()[0]
        slack = db.execute("SELECT bot_user_id FROM chat_slack_identity WHERE id=1").fetchone()[0]
    mentions = [f"@{username}".casefold()] if username else []
    if slack:
        mentions.append(f"<@{slack}>".casefold())
    return (any(m in text for m in mentions)
            or any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text) for name in names if name))


async def _guest_message(body, principal):
    """An unlinked member of an active group: the group's audience only, nothing remembered or proposed."""
    async def finish(result, text):
        receipt = None
        if result == "completed" and body.want_receipt:
            receipt = await asyncio.to_thread(bot_control.issue_receipt, principal, body.delivery_room)
            if receipt is None:
                return SILENT
        elif not await asyncio.to_thread(chat_authority.current, principal):
            return SILENT
        # The activity row names no person; the member's chat identity is never recorded.
        await asyncio.to_thread(assistant_actions.record, account_id=None, channel=body.channel,
                                kind="message", result=result)
        response = reply(text)
        if receipt:
            response["receipt"] = receipt
        return response

    if not await asyncio.to_thread(chat_authority.admit, None, body.channel, principal.id):
        return await finish("rate_limited", SLOW)
    question = _question(body.text)
    try:
        if question == "/help":
            outcome, text = "completed", _capability_list(principal)
        elif question in {"hello", "hi", "hey"}:
            greeting = await asyncio.to_thread(business_profile.current_greeting, principal.channel)
            outcome, text = "completed", f"{greeting}\n{_capability_list(principal)}"
        else:
            answer = await _ask(principal, body.text)
            text = redact_for(principal, answer.text)
            outcome = "completed" if answer.model else "unavailable"
            if outcome == "unavailable" and answer.text == ASK_DISABLED:
                text = MODEL_HELP
    except Limited:
        return await finish("rate_limited", SLOW)
    except (ToolError, TimeoutError, OSError, sqlite3.Error, AdminStateError):
        return await finish("unavailable", TRY_AGAIN)
    if not await asyncio.to_thread(chat_authority.current, principal):
        return SILENT
    return await finish(outcome, text)


async def _ask(principal, text):
    """The assistant call, with the chat's reply language once the assistant accepts it."""
    language = await asyncio.to_thread(chat_links.reply_language, principal)
    if "reply_language" in inspect.signature(ask).parameters:
        return await ask(principal, text, reply_language=language)
    return await ask(principal, text)


async def _agent_answer(principal, conversation, body):
    """The assistant container's answer when it is ready; None keeps today's runtime."""
    if not await asyncio.to_thread(agent_routing.available, principal):
        return None
    language = await asyncio.to_thread(chat_links.reply_language, principal)
    import secrets
    return await agent_routing.route(principal, conversation.state.epoch, secrets.token_hex(16), body.text, language)


def _question(text):
    return " ".join(text.casefold().split()).rstrip(" ?.!")


def _fixed_message(text, memory_command):
    """Recognize command syntax and existing button payloads, never user intent."""
    words = " ".join(text.casefold().split())
    if text.lstrip().startswith("/"):
        return True
    if words in {"privacy", "alerts", "send pages again", "send page again"} or chat_call_feed.fixed_command(text):
        return True
    if memory_command and memory_command[0] in {"list", "delete", "forget"}:
        return True
    if call_feed_actions.is_command(text, exact=True):
        return True
    return bool(re.fullmatch(r"(?:waitdetails|pbxdetails) [0-9a-f]{32}|"
                             r"alertreview (?:switch|restart) [0-9a-f]{32}|pick cc_[a-z]{24}", words))


async def handle_message(payload):
    if payload.get("kind") in {"check_delivery", "delivered"}:
        try:
            event = Delivery.model_validate(payload)
        except ValidationError:
            return {"accepted":False}
        sender = await asyncio.to_thread(chat_authority.resolve, event.channel, event.external_id, event.group_id,
                                         generation=event.generation, installation_binding=event.installation_binding,
                                         guest=True)
        guest = chat_authority.is_guest(sender)
        from services import chat_wait_details, chat_pbx_alert_details
        pbx_validation = (await chat_pbx_alert_details.validate_pending(sender,event.delivery_room,event.receipt)
                          if sender and not guest and event.kind == "check_delivery" else None)
        wait_validation = (await chat_wait_details.validate_pending(sender, event.delivery_room, event.receipt)
                           if sender and not guest and event.kind == "check_delivery" else None)
        accepted = bool(
            sender
            and await asyncio.to_thread(
                bot_control.accept_receipt,
                sender,
                event.delivery_room,
                event.receipt,
                check_delivery=event.kind == "check_delivery",
                native_ref=event.native_ref,
                wait_validation=wait_validation,
                pbx_validation=pbx_validation,
            )
        )
        response={"accepted":accepted}
        if accepted and event.kind == "delivered" and not guest:
            from services.chat_call_pages import advance,receipt_response
            import hashlib
            offered=await asyncio.to_thread(advance,sender,event.delivery_room,hashlib.sha256(event.receipt.encode()).hexdigest())
            if offered:
                following=await asyncio.to_thread(receipt_response,sender,event.delivery_room,offered)
                if following:response["next"]=following
        return response
    try:
        body = Message.model_validate(payload)
    except ValidationError:
        raise HTTPException(422, "Invalid chat message.") from None
    principal = await asyncio.to_thread(chat_authority.resolve, body.channel, body.external_id,
                                        body.group_id, record_use=True, generation=body.generation,
                                        installation_binding=body.installation_binding, guest=True)
    if principal is None and body.is_group:
        # A pending, paused, removed or unknown group: stay quiet.
        return SILENT
    if principal is not None and principal.reply_mode == "addressed" and not await asyncio.to_thread(_addressed, body):
        return SILENT
    if chat_authority.is_guest(principal):
        return await _guest_message(body, principal)
    if principal is not None and body.language is not None:
        await asyncio.to_thread(chat_links.observe_language, body.channel, body.external_id, body.language,
                                installation_binding=body.installation_binding)
    account_id = principal.on_behalf_of.id if principal else None

    turn = (
        await asyncio.to_thread(chat_approval.begin_turn, principal, body.delivery_room)
        if principal
        else None
    )
    decision = None
    setup_test = False
    privacy_notice = False
    feed_protection = None
    feed_welcome = False
    memory_welcome = False
    from services import chat_wait_details, chat_pbx_alert_details
    pbx_action = chat_pbx_alert_details.is_command(body.text)
    wait_action = chat_wait_details.is_command(body.text)
    feed_action = call_feed_actions.is_command(body.text) or wait_action or pbx_action
    command = chat_conversation.memory_command(body.text)
    harness_prose = (principal is not None and not _fixed_message(body.text, command)
                     and await asyncio.to_thread(agent_routing.available, principal))
    if harness_prose:
        command = None
        feed_action = False
    conversation = None
    private_call = harness_prose

    async def finish(result, text, card=None):
        receipt = None
        memory = None
        if conversation and result == "completed" and not memory_welcome:
            if command:
                question_text, reply_text = None, None
            else:
                question_text, reply_text = conversation.retained_text(body.text, text, card=card)
            memory = (conversation.state.epoch, question_text, reply_text, conversation.refs)
        if body.want_receipt and principal and result == "completed":
            receipt = await asyncio.to_thread(
                bot_control.issue_receipt,
                principal,
                body.delivery_room,
                setup_test,
                turn=turn,
                decision=decision,
                privacy_notice=privacy_notice,
                feed_protection=feed_protection,
                feed_welcome=feed_welcome, memory=memory, memory_welcome=memory_welcome,
                call_page=card.pop("_call_page",None) if isinstance(card,dict) else None,
            )
            if receipt is None:
                result, text, card = "withheld", TRY_AGAIN if decision else UNLINKED, None
        elif memory is not None:
            # Older signed clients have no native-delivery handshake. Commit
            # synchronous replies only if the same account and room epoch survive.
            epoch, question_text = memory[:2]
            if question_text is not None:
                await asyncio.to_thread(chat_memory.append, principal, body.delivery_room, *memory)
            if not await asyncio.to_thread(chat_memory.is_current, principal, body.delivery_room, epoch):
                result, text, card = "withheld", TRY_AGAIN, None
        if memory_welcome and not body.want_receipt and result == "completed":
            await asyncio.to_thread(chat_conversation.clear_first_use, principal)
        await asyncio.to_thread(
            assistant_actions.record, account_id=account_id, channel=body.channel,
            kind="message", result=result,
            message_text=body.text if result == "completed" and not feed_action and not command and not memory_welcome
                and not private_call and not (conversation and conversation.action_name == "call.place") else None,
        )
        if body.is_group and result == "withheld" and text == UNLINKED:
            return SILENT
        response = card if card is not None else reply(text)
        if receipt:
            response["receipt"] = receipt
        return response

    if principal is None:
        await asyncio.to_thread(assistant_actions.count_unlinked, body.channel, generation=body.generation,
                                installation_binding=body.installation_binding)
        return reply(UNLINKED)
    if body.customer_message_at is not None:
        await asyncio.to_thread(chat_subscriptions.observe_customer,body.external_id,body.customer_message_at,
                                generation=body.generation,installation_binding=body.installation_binding)
    group = chat_authority.group_key(body.channel, body.group_id) if body.is_group else None
    if not await asyncio.to_thread(chat_authority.admit, account_id, body.channel, group):
        return await finish("rate_limited", SLOW)
    card = None
    try:
        from services import chat_call_flow
        from services import chat_call_pages
        from services import chat_notice_actions
        if not harness_prose and chat_notice_actions.is_command(body.text):
            private_call = True
            if not body.want_receipt:
                return await finish("withheld", chat_notice_actions.UNAVAILABLE)
            card, decision = await asyncio.to_thread(chat_notice_actions.review, principal, body.delivery_room, body.text)
            return await finish("completed", card.get("text", ""), card=card if card["kind"] == "card" else None)
        edited = await asyncio.to_thread(chat_call_flow.keep_edit,principal,body.delivery_room,body.reply_to) if (
            body.want_receipt and body.text.strip().casefold() in {"cancel","keep current wording"}) else None
        if not edited:
            edited=await asyncio.to_thread(chat_call_pages.typed,principal,body.delivery_room,body.text) if body.want_receipt else None
        if not edited:
            edited=await asyncio.to_thread(chat_call_flow.accept_edit,principal,body.delivery_room,body.text,body.reply_to) if body.want_receipt else None
        if not edited and body.want_receipt:
            edited=await asyncio.to_thread(chat_call_flow.review_existing,principal,body.delivery_room,body.text)
        if edited:
            private_call = True
            card,decision=edited
            return await finish("completed",card.get("text", ""),card=card if card["kind"] == "card" else None)
        question = _question(body.text)
        memory_welcome = await asyncio.to_thread(chat_conversation.first_use, principal)
        if memory_welcome and question != "/feed welcome" and not (command and command[0] in {"forget", "delete"}):
            notice = await _welcome(principal)
            if question not in {"/help", "hello", "hi", "hey"}:
                notice += " Please send your request again to continue."
            return await finish("completed", notice)
        if command and command[0] in {"forget", "delete"}:
            memory_welcome = False
        if not command or command[0] in {"list", "save"}:
            state = await asyncio.to_thread(chat_memory.snapshot, principal, body.delivery_room)
            if not state.epoch:
                return await finish("withheld", UNLINKED)
            conversation = chat_conversation.Conversation(principal, body.delivery_room, state, allow_action_requests=body.want_receipt)
        if command:
            text = await asyncio.to_thread(chat_conversation.manage, principal, body.delivery_room, body.text, command)
            if not await asyncio.to_thread(chat_authority.current, principal):
                return await finish("withheld", UNLINKED)
            return await finish("completed", text)
        if feed_action:
            if not body.want_receipt:
                return await finish("withheld", TRY_AGAIN)
            if pbx_action:
                offered = await chat_pbx_alert_details.dispatch(principal,body.text,supported=body.operator_buttons)
            elif wait_action:
                offered = await chat_wait_details.dispatch(
                    principal, body.text, supported=body.operator_buttons
                )
            else:
                offered = await call_feed_actions.dispatch(principal, body.text)
            if not await asyncio.to_thread(chat_authority.current, principal):
                return await finish("withheld", UNLINKED)
            feed_protection = offered.protection
            for record_id in offered.memory_calls:
                conversation.remember_ref("feed_call", record_id)
            conversation.private = True
            return await finish("completed", "", offered.body)
        feed_text = body.text
        if question == "feed" or question.startswith(("feed quiet hours", "feed digest at ")):
            feed_text = "/" + feed_text.strip()
        feed_reply = None if harness_prose else await asyncio.to_thread(chat_call_feed.handle, principal, feed_text)
        report_reply = None if harness_prose else await asyncio.to_thread(chat_report_commands.handle, principal, body.text)
        notice_reply = None if harness_prose else await asyncio.to_thread(chat_operator_notices.handle, principal, body.text)
        if notice_reply is not None:
            text, outcome = notice_reply, "completed"
        elif feed_reply is not None:
            text, outcome = feed_reply, "completed"
            if question == "/feed welcome":
                feed_welcome = await asyncio.to_thread(chat_call_feed.settings, principal) is not None
                text = await chat_intro.intro(principal)
            elif question in {"feed", "/feed"}:
                if await asyncio.to_thread(chat_call_feed.settings, principal) is not None:
                    card = call_feed_actions.menu(text.replace("/feed", "feed") if principal.channel == "slack" else text)
        elif report_reply is not None:
            text, outcome = report_reply, "completed"
        elif question in {"privacy", "/privacy"}:
            text, outcome = await asyncio.to_thread(chat_intro.privacy, principal), "completed"
        elif question in {"hello", "hi", "hey"}:
            text, outcome = await chat_intro.intro(principal), "completed"
        elif question == "/help":
            text, outcome = await _welcome(principal), "completed"
        else:
            with contact_candidates.conversation(principal, body.conversation_id, body.text, thread_ts=body.thread_ts) as lookup:
                card = lookup.pick(body.text)
                if card:
                    outcome, text = "completed", ""
                elif re.fullmatch(r"pick cc_[a-z]{24}", body.text.strip()):
                    outcome, text = "withheld", "That card is for another chat or has expired. Repeat your request to get a new one."
                elif (routed := await _agent_answer(principal, conversation, body)) is not None:
                    private_call = True  # Activity retains metadata, never agent request text.
                    privacy_notice = routed.privacy_notice
                    # Accepted by the assistant container: its reply or card, never Core's runtime as well.
                    if routed.kind == "none":
                        # A progress line already shows in this chat; the answer follows by the poll.
                        return SILENT
                    if routed.kind == "card":
                        card, decision = routed.offer
                        conversation.retain_operator_request = True
                        text = ""
                    else:
                        text = redact_for(principal, routed.text)
                        if routed.text in {agent_routing.STILL_WORKING, agent_routing.QUEUED}:
                            # The answer follows by the poll, which records the exchange with it.
                            conversation = None
                        # A reply that points to the feed command alone brings its menu, to tap instead of typing.
                        named = await asyncio.to_thread(chat_intro.named_command, principal, text)
                        if named is not None and named == chat_intro.feed_command(principal.channel):
                            card = call_feed_actions.menu(text)
                    outcome = "completed"
                    # A progress or queue notice is not an answer, so it never counts as the setup test.
                    setup_test = (question == SETUP_TEST and body.channel == "telegram" and not body.is_group
                                  and routed.text not in {agent_routing.STILL_WORKING, agent_routing.QUEUED,
                                                          agent_routing.QUEUE_FULL})
                else:
                    with chat_conversation.bind(conversation):
                        answer = await _ask(principal, body.text)
                    card = lookup.card()
                    if conversation.action_offer:
                        if conversation.action_name == "call.place":
                            conversation.private = True
                            conversation.call_content_observed = True
                        conversation.retain_operator_request = True
                        card, decision = conversation.action_offer
                        privacy_notice = conversation.action_name == "proposal.apply" and card["kind"] == "text"
                    elif answer.proposals and not card:
                        conversation.retain_operator_request = True
                        offered = await asyncio.to_thread(
                            chat_approval.review_card, principal, body.delivery_room, answer.proposals
                        )
                        if offered:
                            card, decision = offered
                            for ref in answer.proposals:
                                conversation.remember_ref("proposal", ref.id)
                            privacy_notice = card["kind"] == "text"
                    text = "" if card else redact_for(principal, answer.text)
                    outcome = "completed" if card or answer.model or answer.proposals else "unavailable"
                    if outcome == "unavailable" and answer.text == ASK_DISABLED:
                        text = MODEL_HELP
                    setup_test = (outcome == "completed" and question == SETUP_TEST and body.channel == "telegram"
                                  and not body.is_group)
    except Limited:
        return await finish("rate_limited", SLOW)
    except (ToolError, TimeoutError, OSError, sqlite3.Error, AdminStateError):
        return await finish("unavailable", TRY_AGAIN)
    if not await asyncio.to_thread(chat_authority.current, principal):
        return await finish("withheld", UNLINKED)
    return await finish(outcome, text, card)


@router.post("/message")
@policy(CHAT_SIGNED)
async def message(request: Request):
    try:
        from contextlib import closing
        from services import bot_removal
        with closing(chat_links._store()._connect()) as db:
            if bot_removal.state(db):
                raise HTTPException(503, 'AVA Bot was removed or removal is in progress.')
        return await handle_message(verified_chat_body(request))
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503, "Chat service unavailable.") from None


@router.post("/control")
@policy(CHAT_SIGNED)
async def control(request: Request):
    try:
        payload = verified_chat_body(request)
        order = verified_chat_timestamp(request) if payload.get("op") == "health" and payload.get("boot_id") else None
        response = await asyncio.to_thread(bot_control.control, payload, verified_order_ns=order)
        if payload.get("op") == "connected" and payload.get("channel") == "telegram":
            # Outside the control transaction, after it committed; never delays the bot.
            from services import telegram_admin
            telegram_admin.schedule_sync()
        return JSONResponse(response, headers={"Cache-Control":"no-store"})
    except bot_control.Stale:
        raise HTTPException(409,"Bot configuration changed.") from None
    except ValueError:
        raise HTTPException(422,"Invalid bot control operation.") from None
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503,"Bot control unavailable.") from None

@router.post("/deliveries")
@policy(CHAT_SIGNED)
async def deliveries(request: Request):
    try:
        data = await chat_subscriptions.exchange(verified_chat_body(request))
        return JSONResponse(data, headers={"Cache-Control":"no-store"})
    except ValidationError:
        raise HTTPException(422,"Invalid delivery operation.") from None
    except chat_subscriptions.Conflict:
        raise HTTPException(409,"Delivery unavailable.") from None
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503,"Delivery storage unavailable.") from None


@router.post("/live-calls")
@policy(CHAT_SIGNED)
async def live_calls(request: Request):
    from services import chat_live_calls

    try:
        data = await asyncio.to_thread(chat_live_calls.exchange, verified_chat_body(request))
        return JSONResponse(data, headers={"Cache-Control":"no-store"})
    except ValidationError:
        raise HTTPException(422,"Invalid live call card operation.") from None
    except chat_live_calls.Conflict:
        raise HTTPException(409,"Live call card unavailable.") from None
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503,"Live call card storage unavailable.") from None
