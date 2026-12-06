# SPDX-License-Identifier: Elastic-2.0
"""The per-turn loop (spec §3.3), the verification phase (§3.6) and the reply outbox."""

import asyncio
import json
import logging
import re
import time

from . import budget as limits
from . import render, request_safety, stuck, tools, view
from .budget import Budget
from .core_client import CoreRejected, CoreUnavailable, Envelope, StaleTurn
from .store import digest, resume_key

log = logging.getLogger("ava_bot.harness.loop")
EVICT_BYTES = 8 * 1024
CORE_REPLY_CHARS = 4000
DISCOVER_PER_TURN = 2
SUMMARY_WINDOW = 64 * 1024
SENSITIVE_RECEIPT = "showed call content"
TIMEOUT = "I ran out of time on this one. Say continue and I'll pick up from here."
TURN_STEPS = "I used all my steps for this message. Say continue and I'll pick up from here."
NO_MODEL = "I couldn't get an answer from the assistant model just now. Please try again."
NO_CORE = "I couldn't reach AVA to finish this. Please try again."
NO_SUMMARY = "I couldn't condense this investigation's history to keep going. Say 'new topic' to start fresh."
AWAITING = "I've asked for approval to run {name}. Nothing changes until someone approves it."
SUBJECT_PROMPT = (
    "Answer with one word, same or new. You get the previous question in this conversation, the tools used to "
    "answer it, any summary of the investigation and the new message. Say same if the new message follows up on "
    "or continues the previous one (for example continue, more, why, or the same question for another day). Say new if "
    "it asks about a different subject, for example call counts and then the health of the phone system."
)
WRAP_UP = (
    "This is your last step for this message. Do not call tools or propose actions. "
    "Answer from the evidence already read, or say what you could not finish and offer the next step in words."
)
CONTINUE = "Say continue and I'll go on."
PROGRESS = "Checking {what}…"
TURN_LIMITS = frozenset({"turn_rounds", "turn_tools", "timeout"})
OUTCOME = {
    "denied": "The request was declined, so nothing changed.",
    "expired": "The approval card expired, so nothing changed. Ask again and I'll prepare a new one.",
    "deferred": "It's queued and hasn't run yet. I'll check it once it runs.",
    "failed": "It didn't run: the action failed, so nothing changed.",
}
VERDICT = {
    "verified": "It ran and AVA confirmed the result.",
    "not_verified": "It ran, but AVA's check did not confirm the result.",
    "inconclusive": "It ran, but AVA couldn't confirm the result yet.",
}


def verdict(postcondition):
    """Core decides; the agent maps Core's `postcondition_result` and never infers `ok` itself."""
    if not isinstance(postcondition, dict):
        return "inconclusive"
    ok = postcondition.get("ok")
    if ok in VERDICT:
        return ok
    if ok is True:
        return "verified"
    if ok is False:
        return "not_verified"
    return "inconclusive"


ID_ERRORS = frozenset({"bad_args", "not_found"})
ID_HINT = "That doesn't look like a call id. Use latest_call, or a call id from a tool result."
_CALLS_IN = re.compile(r"\(calls: ([^)]+)\)")


def _call_arg(call):
    args = call.get("arguments") if isinstance(call.get("arguments"), dict) else {}
    params = args.get("params") if isinstance(args.get("params"), dict) else {}
    return args.get("call_id") or params.get("call_id")


def _latest_call(work, events):
    """The most recent call id this conversation has seen: tool results first, then the recent chat Core sent."""
    for ref in reversed(work.refs):
        if ref.startswith("call:"):
            return ref[5:]
    for event in reversed(events):
        refs = event["payload"].get("evidence_refs") if isinstance(event["payload"], dict) else None
        for ref in reversed(refs or []):
            if isinstance(ref, str) and ref.startswith("call:"):
                return ref[5:]
    for item in reversed(work.context.get("recent") or []):
        # Core's own line for a card or a referenced call: "(calls: a, b)".
        found = _CALLS_IN.findall(item.get("text", "")) if isinstance(item, dict) and item.get("role") == "assistant" else []
        if found:
            return found[-1].split(",")[0].strip()
    return None


def _turn_results(work, events):
    """This turn's tool results the kernel can still read (inline and sensitive overlay; evicted ones are skipped)."""
    out = []
    for event in events:
        if event["turn_id"] != work.turn_id or event["kind"] != "tool_result":
            continue
        body = work.overlay.get(event["seq"]) or event["payload"].get("content")
        try:
            out.append(json.loads(body)) if isinstance(body, str) else None
        except ValueError:
            continue
    return out


def envelope_for(store, turn):
    meta = turn["meta"]

    async def persist(seq):
        await store.set_seq(turn["turn_id"], seq)
    return Envelope(turn["turn_id"], turn["investigation"], meta.get("conversation_epoch", 0), meta.get("seq", 0), persist)


def _calls(response):
    calls = response.get("tool_calls") or []
    out = []
    if not isinstance(calls, list):
        return out
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function", call)
        name, args = fn.get("name"), fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"_unparsed": args[:2000]}
        if isinstance(call.get("id"), str) and isinstance(name, str):
            out.append({"id": call["id"], "name": name, "arguments": args if isinstance(args, dict) else {}})
    return out


class Outbox:
    """Persist every reply before delivery; retry until Core answers `ok` (contract §D, §2.4)."""

    def __init__(self, store, core):
        self.store = store
        self.core = core
        self.wake = asyncio.Event()
        self._lock = asyncio.Lock()

    async def send(self, turn, kind, text, refs, *, state=None, subject_closed=False, resume_identity=None):
        item = await self.store.enqueue_reply(turn["turn_id"], kind, text, refs, state=state,
                                              subject_closed=subject_closed, resume_identity=resume_identity)
        if item is None:
            return None
        await self.flush_turn(turn["turn_id"])
        return item

    async def flush_turn(self, turn_id):
        async with self._lock:
            turn = await self.store.turn(turn_id)
            if turn is None:
                return True
            for item in list(turn["meta"].get("pending", [])):
                if not await self._deliver(turn, item):
                    return False
                turn = await self.store.turn(turn_id)
            return True

    async def _deliver(self, turn, item):
        env = envelope_for(self.store, turn)
        try:
            result = await self.core.reply(env, item["reply_seq"], item["kind"], item["text"], item["evidence_refs"],
                                           subject_closed=item.get("subject_closed", False))
        except StaleTurn:
            await self.store.drop_pending(turn["turn_id"])
            await self.store.append(turn["investigation"], turn["turn_id"], "error", {"code": "stale_turn", "at": "reply"})
            return False
        except CoreRejected:
            await self.store.confirm_reply(turn["turn_id"], item["reply_seq"])
            await self.store.append(turn["investigation"], turn["turn_id"], "error", {"code": "reply_rejected"})
            return True
        except CoreUnavailable:
            self.wake.set()
            return False
        if result.get("ok"):
            await self.store.confirm_reply(turn["turn_id"], item["reply_seq"])
            return True
        if result.get("error"):
            await self.store.confirm_reply(turn["turn_id"], item["reply_seq"])
            await self.store.append(turn["investigation"], turn["turn_id"], "error", {"code": "reply_rejected", "detail": result["error"][:64]})
            return True
        self.wake.set()
        return False

    async def flush(self):
        """Deliver every pending reply. Returns True when nothing is left."""
        for turn in await self.store.turns_with_pending():
            await self.flush_turn(turn["turn_id"])
        return not await self.store.turns_with_pending()

    async def run(self, stop, *, base=1.0, ceiling=30.0):
        delay = base
        while not stop.is_set():
            done = await self.flush()
            delay = base if done else min(ceiling, delay * 2)
            self.wake.clear()
            waiter = asyncio.ensure_future(stop.wait())
            woke = asyncio.ensure_future(self.wake.wait())
            await asyncio.wait({waiter, woke}, timeout=delay if not done else ceiling, return_when=asyncio.FIRST_COMPLETED)
            waiter.cancel()
            woke.cancel()


class Work:
    """Mutable per-run state. Sensitive bodies live only in `overlay`, in memory."""

    def __init__(self, turn, env, context, budget):
        self.turn = turn
        self.env = env
        self.context = context
        self.budget = budget
        self.overlay = {}
        self.refs = []
        self.notes = []
        self.postcondition = None
        self.reads = []
        self.found = []  # reads that returned a result this turn
        self.started = time.monotonic()
        self.declared_intent=(context.get("turn") or {}).get("declared_intent")
        self.wrap_up=False
        self.resume_identity = resume_key(turn.get("meta", {}).get("resume"))

    @property
    def investigation(self):
        return self.turn["investigation"]

    @property
    def turn_id(self):
        return self.turn["turn_id"]

    def left(self):
        return limits.TURN_WALL_S - (time.monotonic() - self.started)


class Runner:
    def __init__(self, store, core, outbox):
        self.store = store
        self.core = core
        self.outbox = outbox
        self.entitlement = None
        self._runtime_interrupted = False

    def interrupt_runtime(self):
        """Retire this generation without cancelling its recoverable durable work."""
        self._runtime_interrupted = True

    # -- entry points -----------------------------------------------------------------

    async def run_turn(self, turn_id):
        await self._guard(turn_id, self._turn)

    async def run_resume(self, turn_id):
        await self._guard(turn_id, self._resume)

    async def _guard(self, turn_id, body):
        turn = await self.store.turn(turn_id)
        if turn is None or turn["state"] not in ("accepted", "running", "awaiting"):
            return
        await self.store.set_state(turn_id, "running")
        turn = await self.store.turn(turn_id)
        env = envelope_for(self.store, turn)
        try:
            async with asyncio.timeout(limits.TURN_WALL_S):
                await body(turn, env)
        except StaleTurn:
            # Core no longer admits this turn: stop without replying.
            await self.store.drop_pending(turn_id)
            await self.store.set_state(turn_id, "failed")
            await self.store.append(turn["investigation"], turn_id, "error", {"code": "stale_turn"})
        except TimeoutError:
            await self.store.set_state(turn_id, "failed")
            await self.store.append(turn["investigation"], turn_id, "error", {"code": "timeout"})
        except asyncio.CancelledError:
            if not self._runtime_interrupted:
                await asyncio.shield(self._cancelled(turn))
            raise
        except CoreUnavailable:
            await self.store.append(turn["investigation"], turn_id, "error", {"code": "core_unavailable"})
            text = await self._capability_reply(turn, NO_CORE)
            await self.outbox.send(turn, "final", text, [], state="finished")

    async def _cancelled(self, turn):
        current = await self.store.turn(turn["turn_id"])
        if current and current["state"] in ("accepted", "running"):
            await self.store.set_state(turn["turn_id"], "cancelled")
            await self.store.drop_pending(turn["turn_id"])
            await self.store.append(turn["investigation"], turn["turn_id"], "error", {"code": "cancelled"})

    # -- shared steps -----------------------------------------------------------------

    async def _context(self, turn, env):
        context = await self.core.context(env)
        if context.get("error"):
            raise CoreUnavailable()
        if isinstance(context.get("entitlement"), dict):
            self.entitlement = context["entitlement"]
        events = await self.store.events(turn["investigation"])
        mine = [e for e in events if e["turn_id"] == turn["turn_id"]]
        rounds = sum(1 for e in mine if e["kind"] in ("assistant", "condensation") or e["payload"].get("round"))
        tool_calls = sum(1 for e in mine if e["kind"] in ("tool_result", "tool_result_ref") and not e["payload"].get("not_run"))
        turn_block = context.get("turn") if isinstance(context.get("turn"), dict) else {}
        work = Work(turn, env, context, Budget(turn_block.get("budgets_remaining"), rounds_used=rounds, tool_calls_used=tool_calls,
                                               investigation=turn_block.get("investigation_remaining"),
                                               investigation_ceilings=turn_block.get("investigation_ceilings")))
        if work.declared_intent is None:
            prior=next((e for e in mine if e["kind"]=="request_intent"),None)
            if prior:work.declared_intent=prior["payload"].get("declared_intent","read")
            elif any(e["kind"] in ("tool_result","tool_result_ref") for e in mine):
                # Recovering a pre-contract turn after data: never reclassify it.
                work.declared_intent="read"
        for e in mine:
            for ref in e["payload"].get("evidence_refs", []) if isinstance(e["payload"], dict) else []:
                if ref not in work.refs:
                    work.refs.append(ref)
        return work

    async def _event(self, work, kind, payload, **kw):
        return await self.store.append(work.investigation, work.turn_id, kind, payload, **kw)

    async def _capability_reply(self, turn, text):
        """Append trusted current-turn Core wording after all model transformations.

        The complete reply must fit Core's existing 4000-character display cap.
        Persisted result metadata survives restart; a later turn cannot reuse it.
        """
        current = await self.store.turn(turn["turn_id"])
        source = (current["meta"].get("capability_source") if current else None) or turn["investigation"]
        events = await self.store.events(source)
        canonical = next((event["payload"]["capability_text"] for event in reversed(events)
                          if event["turn_id"] == turn["turn_id"] and event["kind"] == "tool_result"
                          and event["payload"].get("name") == "self_description"
                          and not event["payload"].get("error") and not event["payload"].get("not_run")
                          and isinstance(event["payload"].get("capability_text"), str)), None)
        if canonical is None:
            return text
        # Only the exact trusted current-turn string is removable; paraphrases stay prose.
        text = text.replace(canonical, "").strip()
        room = CORE_REPLY_CHARS - len(canonical) - 2
        return text[:max(0, room)].rstrip() + "\n\n" + canonical if text and room > 0 else canonical

    async def _final(self, work, text, *, rewrite=True, budget_line=True, one_shot=False):
        text = render.finish(text) or "I don't have an answer for that yet."
        if rewrite and not await self._executed_since_admission(work):
            cards=(work.context.get("turn") or {}).get("pending_cards") or []
            refs={card.get("ref_id") for card in cards if isinstance(card,dict)
                  and card.get("state") in {"prepared","awaiting","awaiting_approval","awaiting_dispatch"}}
            pending=False
            if refs:
                pending=any(e["turn_id"]==work.turn_id and e["kind"]=="approval_requested"
                    and e["payload"].get("card",{}).get("ref_id") in refs
                    for e in await self.store.events(work.investigation))
            text, changed = render.rewrite_unverified(text,pending=pending)
            if changed:
                await self._event(work, "error", {"code": "unverified_claim"})
        if rewrite:
            text, changed = render.rewrite_false_inability(text, work.context.get("authority"))
            if changed:
                await self._event(work, "error", {"code": "false_inability"})
            if await self._id_errors_only(work):
                text, changed = render.rewrite_false_permission(text)
                if changed:
                    await self._event(work, "error", {"code": "false_permission"})
        if budget_line and work.budget.near_limit():
            text = f"{text}\n\n{limits.TOPIC_WARNING}"
        closed = one_shot and await self._finished(work, text)
        text = await self._capability_reply(work.turn, text)
        await self.outbox.send(work.turn, "final", text, work.refs[: render.MAX_REFS], state="finished",
                               subject_closed=closed, resume_identity=work.resume_identity)

    async def _id_errors_only(self, work):
        """This turn had a bad-id tool error and no permission refusal, so a reply about permission is wrong."""
        errors = {e["payload"].get("error") for e in await self.store.events(work.investigation)
                  if e["turn_id"] == work.turn_id and e["kind"] == "tool_result" and not e["payload"].get("not_run")}
        return bool(errors & ID_ERRORS) and "forbidden" not in errors

    async def _finished(self, work, text):
        """The topic is finished: a one-shot answer, nothing left open, and the only turn of its investigation.

        Nothing is open when no card is pending, no verification runs, the reply carries none of the kernel's
        offer markers (`offers_more`) and it is not the short tier of a longer answer (`more_read`). Core then
        closes the investigation; a follow-up opens a fresh one that starts with the chat's recent exchanges.
        """
        block = work.context.get("turn") if isinstance(work.context.get("turn"), dict) else {}
        if block.get("pending_card") or block.get("verify_only") or render.offers_more(text):
            return False
        events = await self.store.events(work.investigation)
        if render.more_read(text, _turn_results(work, events)):
            return False
        return {e["turn_id"] for e in events if e["kind"] == "user"} <= {work.turn_id}

    async def _executed_since_admission(self, work):
        events = await self.store.events(work.investigation)
        if any(e["kind"] == "resume" and e["turn_id"] == work.turn_id and e["payload"].get("outcome") == "executed" for e in events):
            return True
        card = (work.context.get("turn") or {}).get("pending_card") if isinstance(work.context.get("turn"), dict) else None
        return isinstance(card, dict) and card.get("state") == "executed"

    @staticmethod
    def _completion_envelope(work):
        env = work.env
        return {"turn_id": env.turn_id, "investigation": env.investigation,
                "conversation_epoch": env.conversation_epoch, "seq": env.seq + 1}

    async def _complete(self, work, messages, offered):
        envelope = self._completion_envelope(work)
        if not view.fits_request(messages, offered, work.context.get("model"), envelope):
            return {"error": "context_overflow"}
        size = view.measure_request(messages, offered, envelope)
        started = time.monotonic()
        response = await self.core.complete(work.env, messages, offered)
        usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        prompt = usage.get("prompt_tokens")
        if type(prompt) is not int or prompt < 0:
            prompt = usage.get("prompt_tokens_estimate")
        if type(prompt) is not int or prompt < 0:
            prompt = size["tokens"]
        work.budget.take_round(prompt, time.monotonic() - started)
        return response

    async def _classify_intent(self, work):
        """Only Core's isolated operation may select intent on negotiated turns."""
        if work.context.get("intent_classifier") != 1:
            return  # N-1 Core retains the original declaration protocol.
        clarification = (work.context.get("turn") or {}).get("intent_clarification")
        if isinstance(clarification, str) and clarification not in work.notes:
            work.notes.append(clarification)
        persisted = work.context.get("turn") or {}
        if persisted.get("declared_intent") is not None and persisted.get("intent_status") != "pending":
            work.declared_intent = persisted["declared_intent"]
            return
        started = time.monotonic()
        response = await self.core.classify_intent(work.env)
        intent = response.get("declared_intent")
        work.declared_intent = intent if isinstance(intent, str) and intent in request_safety.intents(work.context.get("tools", [])) else "read"
        work.context.setdefault("turn", {})["declared_intent"] = work.declared_intent
        work.context["turn"]["intent_status"] = "finished"
        clarification = response.get("clarification")
        if isinstance(clarification, str) and clarification not in work.notes:
            work.notes.append(clarification)
        usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        if response.get("classified"):
            prompt = usage.get("prompt_tokens", usage.get("prompt_tokens_estimate", 0))
            work.budget.take_round(prompt if type(prompt) is int and prompt >= 0 else 0, time.monotonic() - started)
        await self._event(work, "request_intent", {"declared_intent": work.declared_intent,
                                                  "round": bool(response.get("classified"))})

    async def _budget_stop(self, work, reason, summary=None):
        """Stop on a ceiling. With something found, reply with what it was and leave it as a carryover.

        An investigation ceiling also moves the conversation to a new investigation, so the
        carryover lands where the next turn ("continue") starts.
        """
        await self._event(work, "budget", {"limit": reason, **work.budget.snapshot()})
        if reason not in TURN_LIMITS:
            try:
                await self._switch(work, "budget", carry=not work.found)
            except CoreUnavailable:
                await self._event(work, "error", {"code": "investigation_switch_failed", "reason": "budget"})
        if not work.found:
            bare = TIMEOUT if reason == "timeout" else TURN_STEPS if reason in TURN_LIMITS else limits.EXHAUSTED
            await self._final(work, bare, rewrite=False, budget_line=reason in TURN_LIMITS)
            return
        summary = render.finish(summary) or self._found_so_far(work)
        await self._event(work, "carryover", {"from": "budget", "stop": reason, "text": summary})
        line = limits.STOP_LINES.get(reason, limits.TOPIC_WARNING)
        await self._final(work, f"{summary}\n\n{line}\n{CONTINUE}", budget_line=False)

    @staticmethod
    def _found_so_far(work):
        seen = ", ".join(dict.fromkeys(tools.plain(name) for name in work.found))
        return f"So far I looked at {seen}. Next I would go through what I found to answer your question."

    # -- normal turn ------------------------------------------------------------------

    async def _turn(self, turn, env):
        work = await self._context(turn, env)
        if render.lapsed(work.context.get("entitlement") or self.entitlement):
            await self.outbox.send(turn, "final", render.LAPSED, [], state="finished")
            return
        if work.budget.investigation_exhausted():
            # Core normally opens a fresh investigation first; move on rather than refuse.
            if await self._switch(work, "budget"):
                work = await self._context(work.turn, work.env)
            if work.budget.investigation_exhausted():
                await self._event(work, "budget", {"limit": "investigation", **work.budget.snapshot()})
                await self._final(work, limits.EXHAUSTED, rewrite=False, budget_line=False)
                return
        await self._classify_intent(work)
        events = await self.store.events(work.investigation)
        summary = await self.store.latest_summary(work.investigation)
        user = next((e for e in events if e["turn_id"] == turn["turn_id"] and e["kind"] == "user"), None)
        if user is not None and not any(e["turn_id"] == turn["turn_id"] and e["kind"] == "assistant" for e in events):
            earlier = [e for e in events if e["kind"] == "user" and e["turn_id"] != turn["turn_id"] and e["seq"] < user["seq"]]
            if earlier:
                last = earlier[-1]
                used = list(dict.fromkeys(e["payload"].get("name") for e in events
                                          if e["turn_id"] == last["turn_id"] and e["kind"] == "tool_call"))
                if await self._subject_is_new(work, summary, last["payload"].get("text", ""), used,
                                              user["payload"].get("text", "")):
                    if await self._switch(work, "new_subject", user=user["payload"]):
                        await self._refresh(work)
        await self._rounds(work, verify=False)

    async def _subject_is_new(self, work, summary, previous, used, text):
        """One tool-less round on every turn after the first: does this message start a new subject?"""
        if work.budget.exhausted():
            return False
        question = {"previous_question": previous, "previous_tools": used, "message": text}
        if summary is not None:
            question["summary"] = summary["body"].get("text", "")
        messages = [
            {"role": "system", "content": SUBJECT_PROMPT},
            {"role": "user", "content": json.dumps(question, ensure_ascii=False)},
        ]
        response = await self._complete(work, messages, [])
        new = str(response.get("content") or "").strip().lower().startswith("new")
        await self._event(work, "budget", {"limit": "subject_check", "round": True, "answer": "new" if new else "same"})
        return new

    async def _switch(self, work, reason, *, user=None, carry=True):
        """Close the investigation in Core and continue the turn in the new one (L1.2).

        Only a budget close carries the last summary over, as a `carryover` event, unless the
        caller writes its own (`carry=False`).
        """
        response = await self.core.investigation(work.env, reason)
        new, epoch = response.get("investigation"), response.get("conversation_epoch")
        if response.get("error") or not isinstance(new, str) or not new or type(epoch) is not int:
            await self._event(work, "error", {"code": "investigation_switch_failed", "reason": reason})
            return False
        old = work.investigation
        summary = await self.store.latest_summary(old) if reason == "budget" and carry else None
        await self.store.rebind_turn(work.turn_id, new, epoch)
        work.turn = await self.store.turn(work.turn_id)
        work.env.investigation = new
        work.env.conversation_epoch = epoch
        if summary is not None:
            await self._event(work, "carryover", {"from": old, "seq_upto": summary["seq_upto"],
                                                  "text": summary["body"].get("text", "")})
        if user is not None:
            await self._event(work, "user", user)
        return True

    async def _refresh(self, work):
        """Read the context again for the new investigation (its `recent` block); the turn's budget stays."""
        context = await self.core.context(work.env)
        if not context.get("error"):
            work.context = context

    async def _view(self, work):
        events = await self.store.events(work.investigation)
        summary = await self.store.latest_summary(work.investigation)
        return events, summary, view.build(work.context, summary, events, overlay=work.overlay, notes=work.notes)

    async def _rounds(self, work, *, verify, note=None, max_rounds=None):
        if note:
            work.notes.append(note)
        offered = tools.offered(work.context, verify_only=verify or bool((work.context.get("turn") or {}).get("verify_only")))
        await self._classify_intent(work)
        rounds = 0
        compactions = 0
        while True:
            if max_rounds is not None and rounds >= max_rounds:
                return "rounds"
            if work.left() < limits.COMPLETION_S + 5:
                await self._event(work, "error", {"code": "timeout_near"})
                if not verify:
                    await self._budget_stop(work, "timeout")
                return "timeout"
            events, summary, messages = await self._view(work)
            if work.declared_intent is None:
                messages=request_safety.first_messages(work.context,events,work.turn_id)
            request_tools = tools.offered(work.context, verify_only=verify or bool((work.context.get("turn") or {}).get("verify_only")),
                                          declared_intent=work.declared_intent)
            if work.declared_intent is None:
                request_tools = request_safety.schemas(request_tools)
            envelope = self._completion_envelope(work)
            compact = view.needs_compaction(messages, work.context.get("model"), request_tools, envelope)
            if compact:
                after = view.start(summary, events)
                visible = [event for event in events if event["seq"] > after]
                # Soft thresholds make room by condensing older units. Once only the
                # intact latest unit remains, repeated condensation cannot shrink it.
                # Send that evidence when the full request still fits every hard cap.
                intact_tail_fits = (view.cut_point(visible) == 0
                                    and view.fits_request(messages, request_tools, work.context.get("model"), envelope))
                compact = not intact_tail_fits
            if compact:
                if compactions >= 2:
                    await self._final(work, NO_SUMMARY, rewrite=False)
                    return "compaction"
                compactions += 1
                outcome = await self._compact(work, events, summary)
                if outcome == "budget":
                    await self._budget_stop(work, work.budget.exhausted() or "investigation")
                    return "budget"
                if outcome != "ok":
                    await self._final(work, NO_SUMMARY, rewrite=False)
                    return "compaction"
                continue
            reason = work.budget.exhausted(view.measure_request(messages, request_tools, self._completion_envelope(work))["tokens"])
            if reason:
                if verify:
                    return "budget"
                await self._budget_stop(work, reason)
                return "budget"
            ceiling = None if verify else work.budget.ceiling()
            if ceiling:
                # The last step goes to a summary of what was found, not to a read nobody sees.
                messages[0] = {**messages[0], "content": messages[0]["content"] + "\n\n" + WRAP_UP}
                work.wrap_up=True
                response = await self._complete(work, messages, [])
                failed = bool(response.get("error"))
                content = response.get("content") if isinstance(response.get("content"), str) and not failed else ""
                content = content[: limits.MODEL_CONTENT_CHARS]
                calls = [] if failed else _calls(response)
                await self._event(work, "assistant", {"content": content, "tool_call_ids": [c["id"] for c in calls]})
                card = await self._run_calls(work, calls, verify, last=True) if calls else None
                if card is not None:
                    await self._awaiting(work, content, card)
                    return "awaiting"
                if not failed and not response.get("tool_calls") and render.finish(content):
                    await self._final(work, content, budget_line=False, one_shot=True)
                    return "answered"
                await self._budget_stop(work, ceiling, summary=content)
                return "budget"
            first=work.declared_intent is None
            offered=tools.offered(work.context,verify_only=verify or bool((work.context.get('turn') or {}).get('verify_only')),
                                  declared_intent=work.declared_intent)
            if first:
                messages=request_safety.first_messages(work.context,events,work.turn_id)
            response = await self._complete(work, messages, request_safety.schemas(offered) if first else offered)
            rounds += 1
            if response.get("error"):
                code = "context_overflow" if any(w in str(response["error"]).lower() for w in ("context", "too_large", "too many")) else "model_error"
                await self._event(work, "error", {"code": code, "round": True})
                found = stuck.detect(await self.store.events(work.investigation))
                if found:
                    return await self._stuck(work, found, verify)
                if code == "context_overflow":
                    continue
                if not verify:
                    await self._final(work, NO_MODEL, rewrite=False)
                return "error"
            content = response.get("content") if isinstance(response.get("content"), str) else ""
            content = content[: limits.MODEL_CONTENT_CHARS]
            calls = _calls(response)
            if first and calls:
                work.declared_intent=request_safety.declaration(calls,offered)
                await self._event(work,"request_intent",{"declared_intent":work.declared_intent})
            for call in calls:call["arguments"].pop(request_safety.FIELD,None)
            if not calls:
                await self._event(work, "assistant", {"content": content, "tool_call_ids": []})
                if not verify:
                    await self._final(work, content, one_shot=True)
                return "answered"
            await self._event(work, "assistant", {"content": content, "tool_call_ids": [c["id"] for c in calls]})
            card = await self._run_calls(work, calls, verify)
            if card and card.get("cancelled"):
                return "answered"
            if card is not None:
                await self._awaiting(work, content, card)
                return "awaiting"
            found = stuck.detect(await self.store.events(work.investigation))
            if found:
                return await self._stuck(work, found, verify)
            if verify and work.postcondition is not None:
                return "verified"

    async def _awaiting(self, work, content, card):
        text, _ = render.rewrite_unverified(render.finish(content),pending=True) if content else ("", False)
        text = text or AWAITING.format(name=card.get("title") or card.get("name") or "it")
        await self.outbox.send(work.turn, "interim", text, work.refs[: render.MAX_REFS], state="awaiting")

    async def _stuck(self, work, found, verify):
        await self._event(work, "stuck", {"pattern": found.pattern, "tried": found.tried, "got": found.got, "evidence_refs": found.evidence})
        for ref in found.evidence:
            if ref not in work.refs:
                work.refs.append(ref)
        if not verify:
            await self._final(work, found.message(), rewrite=False)
        return "stuck"

    async def _run_calls(self, work, calls, verify, *, last=False):
        """Run one round's calls. Excess calls get an error result; none is dropped silently.

        On the last step (`last`) only an action request runs: a read's result would never be seen.
        """
        allowance = min(limits.CALLS_PER_ROUND, work.budget.tool_allowance())
        card = None
        for index, call in enumerate(calls):
            await self._event(work, "tool_call", {**call, "args_hash": digest(call["arguments"])})
            if index >= allowance:
                code = "too_many_calls" if index >= limits.CALLS_PER_ROUND else "tool_budget"
                detail = (f"Only {limits.CALLS_PER_ROUND} tool calls run per round; this one did not run. Call it again if you still need it."
                          if code == "too_many_calls" else "The tool-call budget is used up; this call did not run.")
                await self._error_result(work, call, code, detail)
                continue
            if card is not None:
                await self._error_result(work, call, "awaiting_approval", "Not run: an approval card is waiting.")
                continue
            if call["name"] == "discover" and work.reads.count("discover") >= DISCOVER_PER_TURN:
                await self._error_result(work, call, "discover_limit",
                                         "discover already ran twice this turn. Use ava_read with a resource it listed.")
                continue
            if last:
                await self._error_result(work, call, "not_requested", "No operations run during the final answer.")
                continue
            if call["name"]=="cancel_pending":
                response=await self.core.cancel_pending(work.env,call["arguments"].get("card"))
                work.budget.take_tool()
                if response.get("error"):
                    await self._error_result(work,call,response["error"],"That pending request is unavailable.")
                else:
                    await self._event(work,"tool_result",{"tool_call_id":call["id"],"name":call["name"],"content":json.dumps(response)})
                    await self._final(work,response.get("text") or "This request was cancelled. Nothing was changed.",rewrite=False)
                    return {"cancelled":True}
                continue
            if call["name"] == tools.ACTION_TOOL:
                if verify:
                    await self._error_result(work, call, "verify_only", "Only reads are allowed while checking a completed action.")
                    continue
                card = await self._action(work, call)
                continue
            if work.reads:
                await self._progress(work, call["name"])
            terminal=await self._tool(work, call)
            if terminal:return {"cancelled":True}
        return card

    async def _progress(self, work, name):
        """A short status line for the chat, from the second read of a turn. Best effort: never persisted."""
        try:
            await self.core.reply(work.env, len(work.reads), "progress", PROGRESS.format(what=tools.plain(name))[:80], [])
        except CoreUnavailable:
            pass

    async def _error_result(self, work, call, code, detail):
        content = json.dumps({"error": code, "detail": detail})
        await self._event(work, "tool_result", {"tool_call_id": call["id"], "name": call["name"], "error": code,
                                                "content": content, "not_run": True, "result_sha256": digest(content)})

    async def _tool(self, work, call):
        block = call["name"] == "self_description" and work.context.get("capability_block") is True
        renderer = {"capability_block": True} if block else {}
        response = await self.core.tool(work.env, call["name"], call["arguments"],
                                        declared_intent=work.declared_intent or "read", wrap_up=work.wrap_up, **renderer)
        work.budget.take_tool()
        work.reads.append(call["name"])
        refused = work.context.get("intent_classifier") == 1 and request_safety.recoverable_write_refusal(call["name"], response)
        if response.get("terminal") is True and isinstance(response.get("answer_text"),str) and not refused:
            await self._event(work,"tool_result",{"tool_call_id":call["id"],"name":call["name"],"content":json.dumps({"text":response["answer_text"]})})
            await self._final(work,response["answer_text"],rewrite=False,budget_line=False)
            return True
        if response.get("error"):
            if response["error"] == "stale_turn":
                raise StaleTurn()
            error = {"error": response["error"]}
            if refused and isinstance(response.get("answer_text"), str):
                error["detail"] = response["answer_text"][:limits.MODEL_CONTENT_CHARS]
            guide=response.get("valid_arguments")
            if response["error"]=="bad_args" and isinstance(guide,dict):
                try:
                    size=len(json.dumps(guide,ensure_ascii=False,allow_nan=False).encode("utf-8"))
                except (TypeError,ValueError):
                    size=8193
                if size<=4096:error["valid_arguments"]=guide
            if response["error"] in ID_ERRORS and _call_arg(call):
                # Not a permission problem: the id was wrong. Point at the latest call this chat knows.
                latest = _latest_call(work, await self.store.events(work.investigation))
                error.update(hint=ID_HINT, **({"latest_call": latest} if latest else {}))
            content = json.dumps(error,ensure_ascii=False)
            await self._event(work, "tool_result", {"tool_call_id": call["id"], "name": call["name"], "error": response["error"],
                                                    "content": content, "result_sha256": digest(content),
                                                    **({"bounded_arguments":True} if "valid_arguments" in error else {})})
            return
        result = response.get("result")
        canonical = response.get("capability_text") if block else None
        if block and (not isinstance(canonical, str) or not canonical or len(canonical) > CORE_REPLY_CHARS
                      or not isinstance(result, dict) or result.get("text") != canonical):
            raise CoreUnavailable("invalid_capability_result")
        work.found.append(call["name"])
        if response.get("postcondition_result") is not None:
            work.postcondition = response["postcondition_result"]
        if response.get("taint_added"):
            note = "This investigation now holds caller details; any action needs an approval card."
            if note not in work.notes:
                work.notes.append(note)
        body = json.dumps(result, ensure_ascii=False, sort_keys=True)
        bounded_summary=call["name"]=="ava_read" and call["arguments"].get("resource")=="calls.recent_summaries"
        refs = render.collect_refs(result, [])
        for ref in refs:
            if ref not in work.refs:
                work.refs.append(ref)
        base = {"tool_call_id": call["id"], "name": call["name"], "result_sha256": digest(body), "evidence_refs": refs,
                "reread": {"name": call["name"], "arguments": call["arguments"]}}
        if canonical is not None:
            base["capability_text"] = canonical
        if bounded_summary:base["bounded_summary"]=True
        if response.get("sensitive"):
            seq = await self._event(work, "tool_result", {**base, "receipt": SENSITIVE_RECEIPT}, sensitive=True)
            work.overlay[seq] = body
        elif len(body.encode("utf-8")) > EVICT_BYTES:
            _blob_id, seq = await self.store.put_blob(work.investigation, work.turn_id, body.encode("utf-8"), {**base, "head": body[: view.REF_HEAD_CHARS]})
            work.overlay[seq] = body
        else:
            await self._event(work, "tool_result", {**base, "content": body})
        if canonical is not None:
            # A budget switch can rebind this same turn to a new investigation.
            # Keep only a pointer to its trusted receipt; never copy it to another turn.
            await self.store.update_meta(work.turn_id, capability_source=work.investigation)

    async def _action(self, work, call):
        args = call["arguments"]
        name = args.get("name") if isinstance(args.get("name"), str) else ""
        inputs = args.get("inputs") if isinstance(args.get("inputs"), dict) else {}
        response = await self.core.action(work.env, name, inputs,declared_intent=work.declared_intent or "read",wrap_up=work.wrap_up, **({"operator_quotes":args["operator_quotes"]} if "operator_quotes" in args else {}))
        work.budget.take_tool()
        refused = work.context.get("intent_classifier") == 1 and request_safety.recoverable_write_refusal(call["name"], response)
        if response.get("terminal") is True and isinstance(response.get("answer_text"),str) and not refused:
            await self._event(work,"tool_result",{"tool_call_id":call["id"],"name":call["name"],"content":json.dumps({"text":response["answer_text"]})})
            await self._final(work,response["answer_text"],rewrite=False,budget_line=False)
            return {"cancelled":True}
        card = response.get("card")
        if response.get("error") or not isinstance(card, dict) or card.get("state") != "prepared":
            error = response.get("error") or "not_prepared"
            if error == "stale_turn":
                raise StaleTurn()
            detail = {"error": error}
            if refused and isinstance(response.get("answer_text"), str):
                detail["detail"] = response["answer_text"][:limits.MODEL_CONTENT_CHARS]
            if refused and response.get("repair") == "retry_with_grounded_operator_quotes":
                detail["repair"] = "retry_with_grounded_operator_quotes"
            content = json.dumps(detail)
            await self._event(work, "tool_result", {"tool_call_id": call["id"], "name": call["name"], "error": error,
                                                    "content": content, "result_sha256": digest(content)})
            return None
        content = json.dumps({"card": card, "note": "Prepared for approval. Nothing has changed yet."})
        await self._event(work, "tool_result", {"tool_call_id": call["id"], "name": call["name"], "content": content,
                                                "result_sha256": digest(content)})
        await self._event(work, "approval_requested", {"card": card, "name": name})
        title = next((a.get("title") for a in (work.context.get("authority") or {}).get("actions_available", [])
                      if isinstance(a, dict) and a.get("name") == name), None)
        return {**card, "name": name, "title": title}

    async def _compact(self, work, events, summary):
        after = view.start(summary, events)
        visible = [e for e in events if e["seq"] > after]
        cut = view.cut_point(visible)
        if cut == 0:
            return "nothing"
        part = visible[:cut]
        window = SUMMARY_WINDOW
        for _attempt in range(2):
            if work.budget.exhausted():
                return "budget"
            response = await self._complete(work, view.summary_request(summary, part, window), [])
            text = view.valid_summary(response)
            if text:
                await self.store.add_summary(work.investigation, work.turn_id, part[-1]["seq"], {"text": text})
                return "ok"
            await self._event(work, "error", {"code": "summary_rejected", "round": True})
            # Retry once over a smaller window: the older half of the units.
            groups = view.units(part)
            if len(groups) > 1:
                part = [e for g in groups[: max(1, len(groups) // 2)] for e in g]
            window //= 2
        return "rejected"

    # -- resume and verification --------------------------------------------------------

    async def _resume(self, turn, env):
        resume = turn["meta"].get("resume")
        if not isinstance(resume, dict):
            return
        try:
            await self.core.ack(env, resume["resume_id"])
        except CoreUnavailable:
            log.warning("resume ack not delivered")
        work = await self._context(turn, env)
        if resume["outcome"] == "deferred":
            # Still queued: Core sends another outcome for the same card when it runs.
            await self.outbox.send(turn, "interim", OUTCOME["deferred"], [], state="awaiting", resume_identity=resume_key(resume))
            return
        if resume["outcome"] != "executed":
            await self._final(work, OUTCOME.get(resume["outcome"], OUTCOME["failed"]), rewrite=False)
            return
        note = (
            f"Verification: the approved {resume['kind']} {resume['ref_id']} ran. Read the current state "
            f"needed to check it: {json.dumps(resume.get('postcondition'), ensure_ascii=False)}. Dispatch observed: "
            f"{json.dumps(resume.get('observe'), ensure_ascii=False)}. Use reads only. Do not judge whether it worked; "
            "AVA evaluates the check."
        )
        # A separate allowance of 3 read-only rounds and 6 read-only tool executions: the
        # originating turn's 6/12 are not consumed; Core's investigation ceilings still are (L1.5).
        work.budget.start_verification()
        await self._rounds(work, verify=True, note=note, max_rounds=limits.VERIFY_ROUNDS)
        result = verdict(work.postcondition)
        observed = work.postcondition.get("observed") if isinstance(work.postcondition, dict) else None
        await self._event(work, "verification", {"result": result, "observed": observed, "reads": work.reads,
                                                 "ref_id": resume["ref_id"], "kind": resume["kind"]})
        text = VERDICT[result]
        if result == "verified" and isinstance(work.postcondition, dict) and isinstance(work.postcondition.get("summary"), str):
            text += " " + work.postcondition["summary"][:2000]
        if observed is not None and observed not in VERDICT:
            text += " Observed: " + (observed if isinstance(observed, str) else json.dumps(observed, ensure_ascii=False))[:500] + "."
        if work.reads:
            text += " I checked " + ", ".join(dict.fromkeys(tools.plain(name) for name in work.reads)) + "."
        text = await self._capability_reply(turn, render.finish(text))
        await self.outbox.send(turn, "final", text, work.refs[: render.MAX_REFS], state="finished", resume_identity=resume_key(resume))
