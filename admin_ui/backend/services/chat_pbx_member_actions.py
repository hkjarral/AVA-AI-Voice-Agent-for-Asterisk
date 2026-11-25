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

_CHANNEL = r"^[A-Za-z][A-Za-z0-9_-]{0,31}/[A-Za-z0-9_.@;:+/-]{1,160}$"
_QUEUE = r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$"
_MEMBER = r"^(?:(?:PJSIP|SIP)/[A-Za-z0-9_-]{1,64}|Local/[0-9]{1,16}@[A-Za-z0-9_-]{1,64}(?:/n)?)$"
_io = threading.BoundedSemaphore(1)


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class HangupInput(Strict):
    channel: str = Field(pattern=_CHANNEL)


class QueueInput(Strict):
    queue: str = Field(pattern=_QUEUE)
    member: str = Field(pattern=_MEMBER)
    paused: bool


class SocketProof(Strict):
    instance: str = Field(pattern="^[a-f0-9]{64}$")
    version: Literal["20.20.1"]


class HangupProof(SocketProof, HangupInput):
    operation: Literal["hangup"]
    uniqueid: str = Field(pattern=r"^[0-9]{10,12}\.[0-9]{1,12}$")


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
        return before == after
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
            "This action needs a currently linked administrator with the required read and approval permissions. Nothing was changed."
        )
    try:
        reply, uid, gid = _call(
            {
                "op": "member_inspect",
                "operation": operation,
                "inputs": inputs.model_dump(mode="json"),
            }
        )
        data = _data(reply)
        bound = BoundInput(proof=data["proof"], uid=uid, gid=gid, run_id=uuid4().hex)
        if bound.proof.operation != operation or _target(
            bound.proof
        ) != inputs.model_dump(mode="json"):
            raise ValueError()
        if (
            isinstance(bound.proof, QueueProof)
            and bound.proof.before is bound.proof.paused
        ):
            return Refuse(
                "That queue interface already has the requested paused state. Nothing was changed."
            )
        return bound
    except Exception:
        return Refuse(
            "AVA could not securely identify that local PBX target and current state. Re-check it on the PBX, then request a new card. This action currently requires the reviewed Asterisk 20.20.1 CLI shape. Nothing was changed."
        )


def preview(inputs):
    proof = inputs.proof
    if isinstance(proof, HangupProof):
        return [
            ["Channel", proof.channel],
            ["Live incarnation", proof.uniqueid],
            ["Effect", "Request hangup once on this exact native unique ID."],
            [
                "Verification",
                "AVA checks that the reviewed unique ID is absent; absence does not establish why the call ended.",
            ],
        ]
    return [
        ["Queue", proof.queue],
        ["Interface", proof.member],
        ["Before", "Paused" if proof.before else "Unpaused"],
        ["After", "Paused" if proof.paused else "Unpaused"],
        [
            "Identity",
            "This acts on queue + interface, not a pinned person. Membership can be replaced between observations.",
        ],
        [
            "Persistence",
            "Asterisk may persist this state under its own member settings. The existing pause reason is cleared.",
        ],
    ]


def precheck(person, inputs):
    if type(inputs) is not BoundInput or not _allowed(
        person, _name(inputs.proof.operation)
    ):
        return Refuse("The action or its authorization changed. Nothing was changed.")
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
                "The PBX target or paused state changed. Request a fresh card. Nothing was changed."
            )
    except Exception:
        return Refuse(
            "The current PBX target could not be reverified. Nothing was changed."
        )
    return None


def _fence():
    from services import pbx_journal, pbx_launcher

    if pbx_journal.open_run() is not None:
        raise RuntimeError("pbx_setup_open")
    asyncio.run(pbx_launcher.writer_barrier())


def _verified(proof, state):
    if isinstance(proof, HangupProof) and state == "ended":
        return "The reviewed channel unique ID is absent from the current PBX. AVA cannot establish the cause of its ending."
    if isinstance(proof, QueueProof) and state == (
        "paused" if proof.paused else "unpaused"
    ):
        return (
            "The reviewed queue + interface is now "
            + ("paused" if proof.paused else "unpaused")
            + " (verified). This does not identify a person."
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
            "There is no current approved dispatch for this exact action. Nothing was changed."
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
                return Refuse("The approved dispatch changed. Nothing was changed.")
            if not _claim(inputs.run_id):
                return AwaitingEvidence(
                    "This exact operation was already claimed or result storage is unavailable. AVA will check the target without repeating the operation."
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
                    "The PBX request result is uncertain. AVA will check the reviewed target and will not repeat the operation."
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
                    "The PBX target changed or could not be verified before dispatch. Nothing was changed."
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
                "AVA attempted this PBX operation once. The result is not yet verified; AVA will check without repeating it."
            )
    except Exception:
        if dispatched:
            return AwaitingEvidence(
                "The PBX request result is uncertain. AVA will check without repeating it."
            )
        return Refuse(
            "Another PBX operation or an unfinished setup prevents this change. Nothing was changed."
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
            title="Hang up one named PBX channel",
            risk="This can immediately end an active call. It cannot be undone.",
            inputs=HangupInput,
            **common
        ),
        "pbx.queue_member_pause": Action(
            name="pbx.queue_member_pause",
            title="Set one queue interface paused state",
            risk="Changes queue call offers; unpausing may immediately offer waiting callers. Asterisk may persist this state and clears the previous pause reason.",
            inputs=QueueInput,
            **common
        ),
    }
