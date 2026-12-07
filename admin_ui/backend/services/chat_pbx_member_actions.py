"""Approved, default-off exact-channel and explicit queue-member operations.

Stage 4 owns review, ceilings, native receipts and at-most-once dispatch. This
adapter also requires a current matching dispatching intent before any effect.
No generic CLI strings, direct route, config writer or runtime sudo is exposed.
"""

import asyncio
from contextlib import closing
import threading
import re
from typing import Annotated, Literal
from uuid import uuid4
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.chat_action_dispatch import Refuse, AwaitingEvidence
from services.pbx_action_guidance import unavailable
from pbx_helper.action_evidence import (VERSION_PATTERN, MASK_PATTERN,
    connected_requires_ack, risk_confirmation, same_hangup)

_CHANNEL = r"^[A-Za-z][A-Za-z0-9_-]{0,31}/[A-Za-z0-9_.@;:+/-]{1,160}$"
_QUEUE = r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$"
_MEMBER = r"^(?:(?:PJSIP|SIP)/[A-Za-z0-9_-]{1,64}|Local/[0-9]{1,16}@[A-Za-z0-9_-]{1,64}(?:/n)?)$"
_io = threading.BoundedSemaphore(1)


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class HangupInput(Strict):
    channel: str = Field(pattern=_CHANNEL)
    confirm_risk: str | None = Field(default=None, max_length=1000)


class QueueInput(Strict):
    queue: str = Field(pattern=_QUEUE)
    member: str = Field(pattern=_MEMBER)
    paused: bool


class SocketProof(Strict):
    instance: str = Field(pattern="^[a-f0-9]{64}$")
    version: str = Field(pattern="^" + VERSION_PATTERN + "$")


class HangupProof(SocketProof):
    channel: str = Field(pattern=_CHANNEL)
    operation: Literal["hangup"]
    uniqueid: str = Field(pattern=r"^[0-9]{10,12}\.[0-9]{1,12}$")
    state: Literal["Down", "Ring", "Ringing", "Up", "Busy"]
    duration_seconds: int = Field(ge=0, le=31536000)
    observed_at: int = Field(ge=946684800, le=4102444800)
    caller_masked: str = Field(pattern="^" + MASK_PATTERN + "$")
    caller_hash: str = Field(pattern="^[a-f0-9]{64}$")
    risk_ack: bool



class QueueProof(SocketProof, QueueInput):
    operation: Literal["queue_pause"]
    before: bool
    member_hash: str = Field(pattern="^[a-f0-9]{64}$")
    member_epoch: int = Field(ge=946684800, le=4102444800)
    pause_epoch: int | None = Field(default=None, ge=946684800, le=4102444800)
    pause_reason_hash: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")

    @model_validator(mode="after")
    def coherent(self):
        if self.before != (
            self.pause_epoch is not None and self.pause_reason_hash is not None
        ):
            raise ValueError("Missing pause event proof")
        if not self.before and (
            self.pause_epoch is not None or self.pause_reason_hash is not None
        ):
            raise ValueError("Unexpected pause event proof")
        return self


class BoundInput(Strict):
    proof: Annotated[HangupProof | QueueProof, Field(discriminator="operation")]
    uid: int = Field(gt=0, lt=2**32 - 1)
    gid: int = Field(gt=0, lt=2**32 - 1)
    run_id: str = Field(pattern="^[a-f0-9]{32}$")


def exact_operand_quote(value, quote, sources):
    if not isinstance(value, str) or not isinstance(quote, str):
        return False
    # Identifier boundaries include routing punctuation: a quoted prefix cannot
    # silently select a different, shorter channel/interface. No case folding
    # or Unicode compatibility normalization is authority for a live target.
    pattern = (
        r"(?<![A-Za-z0-9_./@;:+-])" + re.escape(value) + r"(?![A-Za-z0-9_./@;:+-])"
    )
    return bool(re.search(pattern, quote)) and any(
        quote in source and re.search(pattern, source) for source in sources
    )


def _name(operation):
    return "pbx.channel_hangup" if operation == "hangup" else "pbx.queue_member_pause"


def _allowed(person, name):
    from services import chat_actions, chat_links

    try:
        action = chat_actions.ACTIONS[name]
        if not chat_actions.direct(person):
            return False
        actor = person.on_behalf_of
        grants = (
            ("calls.read", "calls.content")
            if name == "pbx.channel_hangup"
            else ("config.read",)
        )
        if not all(person.has(cap) and actor.has(cap) for cap in grants):
            return False
        with closing(chat_links._store()._connect()) as db:
            return chat_actions.permitted_in(db, person, action, approve=True)
    except Exception:
        return False


def _intent(inputs, person=None, *, observing=False):
    """Prepared helper proof is not approval authority on its own."""
    from services import chat_actions, chat_action_dispatch as dispatch, chat_links

    try:
        name = _name(inputs.proof.operation)
        action = chat_actions.ACTIONS[name]
        with closing(chat_links._store()._connect()) as db:
            rows = db.execute(
                "SELECT * FROM chat_action_intents WHERE name=? AND state IN ('dispatching','observing') LIMIT 64",
                (name,),
            ).fetchall()
            matched = []
            for row in rows:
                if not observing and row["state"] != "dispatching":
                    continue
                if row["version"] != action.version or row[
                    "digest"
                ] != dispatch._digest(name, row["version"], row["payload"]):
                    continue
                if dispatch._stored_inputs(action, row["payload"]) != inputs:
                    continue
                if int(dispatch._now()) >= row["deadline"]:
                    continue
                if person is not None and (
                    row["account_id"] != person.on_behalf_of.id
                    or row["link_id"] != person.link_id
                    or row["channel"] != person.channel
                    or row["binding"] != person.installation_binding
                    or row["generation"] != person.generation
                ):
                    continue
                matched.append(row)
            return len(matched) == 1
    except Exception:
        return False


def _call(request, *, uid=None, gid=None):
    """Synchronous Stage 4 worker facade over the existing bounded helper API."""
    from services import pbx_launcher, pbx_detect, pbx_commands

    if not _io.acquire(blocking=False):
        raise RuntimeError("helper_busy")

    async def run():
        if not await asyncio.to_thread(pbx_detect._local_ari_host):
            raise RuntimeError("not_local")
        paths = pbx_launcher.HostPaths(config=None, socket=pbx_detect.DEFAULT_SOCKET)
        ids = (
            pbx_launcher.HostIds(uid, gid)
            if uid is not None and gid is not None
            else await pbx_commands._probe_identity(paths)
        )
        if ids is None:
            raise RuntimeError("identity_unverified")
        reply = await pbx_launcher.run_helper(
            request, paths=paths, ids=ids, read_only=request["op"] != "member_execute"
        )
        return reply, ids.uid, ids.gid

    try:
        return asyncio.run(run())
    finally:
        _io.release()


def _data(reply):
    if (
        not isinstance(reply, dict)
        or reply.get("ok") is not True
        or not isinstance(reply.get("result"), dict)
    ):
        raise ValueError("unavailable")
    return reply["result"]


def _target(proof):
    keys = (
        ("channel",) if proof.operation == "hangup" else ("queue", "member", "paused")
    )
    return {key: getattr(proof, key) for key in keys}


def _same(before, after):
    if type(before) is not type(after):
        return False
    if isinstance(before, HangupProof):
        return same_hangup(before.model_dump(), after.model_dump())
    left = before.model_dump(exclude={"member_epoch", "pause_epoch"})
    right = after.model_dump(exclude={"member_epoch", "pause_epoch"})
    pause_same = (
        before.pause_epoch is after.pause_epoch is None
        or isinstance(before.pause_epoch, int)
        and isinstance(after.pause_epoch, int)
        and abs(before.pause_epoch - after.pause_epoch) <= 1
    )
    return (
        left == right
        and abs(before.member_epoch - after.member_epoch) <= 1
        and pause_same
    )


def prepare(person, inputs, *, room=None):
    operation = "hangup" if isinstance(inputs, HangupInput) else "queue_pause"
    name = _name(operation)
    if not _allowed(person, name):
        return Refuse(
            "This action needs a linked administrator with the required read and approval permissions in a private chat. Ask that administrator to review it in AVA Bot → Operations; nothing was changed."
        )
    reply = None
    target = inputs.model_dump(mode="json", exclude={"confirm_risk"})
    try:
        reply, uid, gid = _call(
            {
                "op": "member_inspect",
                "operation": operation,
                "inputs": target,
            }
        )
        data = _data(reply)
        bound = BoundInput(proof=data["proof"], uid=uid, gid=gid, run_id=uuid4().hex)
        if bound.proof.operation != operation or _target(
            bound.proof
        ) != target:
            raise ValueError()
        if (
            isinstance(bound.proof, QueueProof)
            and bound.proof.before is bound.proof.paused
        ):
            return Refuse(
                "That queue device is already paused or unpaused as requested. Nothing was changed."
            )
        if isinstance(bound.proof, HangupProof) and connected_requires_ack(bound.proof.model_dump()):
            line = risk_confirmation(bound.proof.model_dump())
            if inputs.confirm_risk != line:
                return Refuse("Asterisk reports this call connected. Its channel age cannot establish time since answer, so it could be a recently answered call. Hanging up will end it; age alone does not show it is stuck. Nothing was changed. To request a review, explicitly confirm this exact risk:\n" + line)
            bound = bound.model_copy(update={"proof": bound.proof.model_copy(update={"risk_ack": True})})
        elif isinstance(inputs, HangupInput) and inputs.confirm_risk is not None:
            return Refuse("The call no longer matches that connected-call risk. Request a fresh review; nothing was changed.")
        return bound
    except Exception:
        return Refuse(unavailable(reply))


def preview(inputs):
    proof = inputs.proof
    if isinstance(proof, HangupProof):
        seconds = proof.duration_seconds
        duration = (f"{seconds // 3600} h {(seconds % 3600) // 60} m" if seconds >= 3600
                    else f"{seconds // 60} m {seconds % 60} s" if seconds >= 60 else f"{seconds} s")
        rows = [
            ["Call connection", proof.channel], ["Call identity", proof.uniqueid],
            ["State", "Connected" if proof.state == "Up" else proof.state],
            ["Observed duration", duration], ["Caller", proof.caller_masked],
            ["Time since answer", "Not verified. A long connection age does not prove an old conversation."],
            ["Effect", "End only this identified call once. If it is still connected, this disconnects it and cannot be undone."],
            ["What this proves", "Asterisk reported this connection state and age. The age is not connected talk time, waiting time or proof the call is stuck."],
            ["Verification", "AVA checks whether this call is no longer listed. That does not establish why it ended."],
        ]
        if connected_requires_ack(proof.model_dump()):
            rows += [["Connected-call risk confirmed", risk_confirmation(proof.model_dump())],
                     ["Answer-age boundary", "Under 10 minutes is the provisional recent-call boundary. Time since answer is not verified here, so every connected call requires this specific risk confirmation."]]
        return rows
    return [
        ["Queue", proof.queue],
        ["Device", proof.member],
        ["Before", "Paused" if proof.before else "Unpaused"],
        ["After", "Paused" if proof.paused else "Unpaused"],
        [
            "Identity",
            "This changes the selected queue entry for this device. It does not identify the person using it; check who will receive calls before approving.",
        ],
        [
            "Persistence",
            "The phone system may remember this paused state after a restart, depending on its settings. The previous pause reason is cleared.",
        ],
    ]


def precheck(person, inputs):
    if type(inputs) is not BoundInput or not _allowed(
        person, _name(inputs.proof.operation)
    ):
        return Refuse("The action or your permissions changed. Ask an authorized administrator for a fresh private review; nothing was changed.")
    if isinstance(inputs.proof, HangupProof) and connected_requires_ack(inputs.proof.model_dump()) and not inputs.proof.risk_ack:
        return Refuse("This call is connected, its time since answer is unknown, and its specific risk was not confirmed. Request a new card; nothing was changed.")
    reply = None
    try:
        reply, uid, gid = _call(
            {
                "op": "member_inspect",
                "operation": inputs.proof.operation,
                "inputs": _target(inputs.proof),
            },
            uid=inputs.uid,
            gid=inputs.gid,
        )
        current = BoundInput(
            proof=_data(reply)["proof"], uid=uid, gid=gid, run_id=inputs.run_id
        )
        if (
            current.uid != inputs.uid
            or current.gid != inputs.gid
            or not _same(inputs.proof, current.proof)
        ):
            return Refuse(
                "The selected call or queue device changed since review. Request a fresh card; nothing was changed."
            )
    except Exception:
        return Refuse(unavailable(reply))
    return None


def _fence():
    from services import pbx_journal, pbx_launcher

    if pbx_journal.open_run() is not None:
        raise RuntimeError("pbx_setup_open")
    asyncio.run(pbx_launcher.writer_barrier())


def _verified(proof, state):
    if isinstance(proof, HangupProof) and state == "ended":
        return "Asterisk no longer lists this reviewed call. AVA cannot establish why it ended."
    if isinstance(proof, QueueProof) and state == (
        "paused" if proof.paused else "unpaused"
    ):
        return (
            "The selected queue entry for this device is now "
            + ("paused" if proof.paused else "unpaused")
            + " (verified). This does not identify the person using the device."
        )
    return None


def _claim(run_id):
    from services import chat_links

    # Compatible with the common curated-operation result table. This is an
    # effect fence, never an independent approval/authorization mechanism.
    with chat_links._store().transaction() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS chat_pbx_operation_results(run_id TEXT PRIMARY KEY,message TEXT NOT NULL,at REAL NOT NULL)"
        )
        db.execute(
            "DELETE FROM chat_pbx_operation_results WHERE at<strftime('%s','now')-604800"
        )
        if (
            db.execute("SELECT count(*) FROM chat_pbx_operation_results").fetchone()[0]
            >= 4096
        ):
            return False
        return (
            db.execute(
                "INSERT OR IGNORE INTO chat_pbx_operation_results VALUES(?,?,strftime('%s','now'))",
                (run_id, "PBX operation claimed; outcome unverified."),
            ).rowcount
            == 1
        )


def _save(run_id, message):
    from services import chat_links

    with chat_links._store().transaction() as db:
        db.execute(
            "UPDATE chat_pbx_operation_results SET message=?,at=strftime('%s','now') WHERE run_id=?",
            (message, run_id),
        )


def execute(person, inputs):
    from services import pbx_journal

    if type(inputs) is not BoundInput or not _intent(inputs, person):
        return Refuse(
            "This request has no current approval for this exact call or queue change. Request a fresh private card; nothing was changed."
        )
    dispatched = False
    try:
        with pbx_journal.lock():
            _fence()
            checked = precheck(person, inputs)
            if checked is not None:
                return checked
            if not _allowed(person, _name(inputs.proof.operation)) or not _intent(
                inputs, person
            ):
                return Refuse("This approval no longer matches the current request or permissions. Nothing was changed.")
            if not _claim(inputs.run_id):
                return AwaitingEvidence(
                    "AVA cannot prove whether this request already ran. It will check the current call or queue state without sending it again. Check the phone system before requesting another change."
                )
            dispatched = True
            try:
                reply, _, _ = _call(
                    {
                        "op": "member_execute",
                        "proof": inputs.proof.model_dump(mode="json"),
                        "run_id": inputs.run_id,
                    },
                    uid=inputs.uid,
                    gid=inputs.gid,
                )
            except Exception:
                return AwaitingEvidence(
                    "AVA cannot confirm whether this request changed the call or queue. It will check without sending it again. Check System → Asterisk before requesting another change."
                )
            if (
                isinstance(reply, dict)
                and reply.get("ok") is False
                and reply.get("error")
                in {
                    "invalid_request",
                    "target_changed",
                    "target_unverified",
                    "socket_changed",
                    "socket_unverified",
                    "unsupported_version",
                }
            ):
                return Refuse(
                    "The selected call or queue device changed or could not be checked before the request was sent. Nothing was changed; check System → Asterisk and request a new card."
                )
            try:
                result = _data(reply)
                if (
                    set(result) == {"dispatched", "verified", "state"}
                    and result["dispatched"] is True
                    and result["verified"] is True
                ):
                    verified = _verified(inputs.proof, result["state"])
                    if verified:
                        _save(inputs.run_id, verified)
                        return verified
            except ValueError:
                pass
            return AwaitingEvidence(
                "This call or queue request may have been sent, but AVA cannot yet confirm what happened. It will check without repeating it. Check System → Asterisk before requesting another change."
            )
    except Exception:
        if dispatched:
            return AwaitingEvidence(
                "AVA cannot confirm whether the call or queue changed. It will check without repeating the request. Check System → Asterisk before requesting another change."
            )
        return Refuse(
            "Another phone-system change or incomplete AVA setup is still in progress. Wait for it to finish, then check System → Asterisk and request a new card; nothing was changed."
        )


def observe(inputs):
    if type(inputs) is not BoundInput or not _intent(inputs, observing=True):
        return None
    try:
        reply, _, _ = _call(
            {"op": "member_observe", "proof": inputs.proof.model_dump(mode="json")},
            uid=inputs.uid,
            gid=inputs.gid,
        )
        result = _data(reply)
        if set(result) != {"state"}:
            return None
        verified = _verified(inputs.proof, result["state"])
        if verified:
            _save(inputs.run_id, verified)
        return verified
    except Exception:
        return None


def actions():
    from services.chat_actions import Action

    common = dict(
        request_capability="config.approve",
        approve_capability="config.approve",
        default_enabled=False,
        daily_ceiling=5,
        preview=preview,
        prepare=prepare,
        bound_inputs=BoundInput,
        precheck=precheck,
        execute=execute,
        observe=observe,
        observation_timeout=300,
    )
    return {
        "pbx.channel_hangup": Action(
            name="pbx.channel_hangup",
            version=2,
            title="Hang up one named PBX channel",
            risk="This can immediately end an active call. It cannot be undone.",
            inputs=HangupInput,
            **common
        ),
        "pbx.queue_member_pause": Action(
            name="pbx.queue_member_pause",
            title="Pause or unpause one queue device",
            risk="This changes which queue device receives call offers. Unpausing can immediately offer a waiting call. The phone system may remember the state, and the previous pause reason is cleared.",
            inputs=QueueInput,
            **common
        ),
    }
