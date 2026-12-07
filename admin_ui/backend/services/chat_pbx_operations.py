"""Private-admin fixed PBX operation cards through the Stage4 durable dispatcher."""

import asyncio
from contextlib import closing
import json
import secrets
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from services.chat_action_dispatch import Refuse, Defer, AwaitingEvidence, Unknown
from services.pbx_action_guidance import InspectionUnavailable, unavailable

Kind = Literal["dialplan_reload", "pjsip_reload", "endpoint_qualify"]
NAMES = {
    "dialplan_reload": "pbx.reload_dialplan",
    "pjsip_reload": "pbx.reload_pjsip",
    "endpoint_qualify": "pbx.qualify_endpoint",
}
TITLES = {
    "dialplan_reload": "Reload the dialplan",
    "pjsip_reload": "Reload SIP phone connections",
    "endpoint_qualify": "Ask one phone or device to respond",
}


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class ReloadInput(Strict):
    pass


class QualifyInput(Strict):
    endpoint: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class Snapshot(Strict):
    schema_version: Literal[1]
    instance: str = Field(pattern=r"^[0-9a-f]{64}$")
    config_proof: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    target_proof: str | None = Field(pattern=r"^[0-9a-f]{64}$")
    idle: bool
    module_running: bool | None
    endpoint_available: bool | None


class BoundOperation(Strict):
    operation: Kind
    endpoint: str | None = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    run_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    socket_uid: int = Field(gt=0, lt=2**32 - 1)
    socket_gid: int = Field(gt=0, lt=2**32 - 1)
    snapshot: Snapshot


class Result(Strict):
    dispatch: Literal["sent", "refused", "uncertain"]
    acceptance: Literal["unknown", "not_sent"]
    postcondition: Literal["unknown"]
    current: Snapshot | None
    reason: Literal["changed", "busy", "changed_or_busy", "unavailable"] | None

    @model_validator(mode="after")
    def consistent(self):
        if self.dispatch == "refused":
            if (
                self.acceptance != "not_sent"
                or self.reason is None
                or self.current is not None
            ):
                raise ValueError("ambiguous_refusal")
        elif self.acceptance != "unknown" or self.reason is not None:
            raise ValueError("ambiguous_result")
        return self


def quoted_endpoint(inputs, quotes, words):
    """Endpoint IDs are exact identifiers, not case-folded aliases or read output."""
    import re

    value = inputs.endpoint
    quote = quotes.get("inputs.endpoint")
    pattern = r"(?<![A-Za-z0-9_.-])" + re.escape(value) + r"(?![A-Za-z0-9_.-])"
    return (
        isinstance(quote, str)
        and bool(re.search(pattern, quote))
        and any(re.search(pattern, word) for word in words)
    )


def _private(person):
    from services.chat_actions import direct

    return (
        direct(person)
        and person.on_behalf_of.is_admin
        and person.has("config.read")
        and person.on_behalf_of.has("config.read")
        and person.has("config.approve")
        and person.on_behalf_of.has("config.approve")
    )


def _paths(kind):
    from services.pbx_launcher import HostPaths
    from services.pbx_detect import DEFAULT_SOCKET

    return HostPaths(
        config=None if kind == "endpoint_qualify" else "/etc/asterisk",
        socket=DEFAULT_SOCKET,
    )


async def _inspect(kind, endpoint):
    from services import pbx_launcher, pbx_detect, pbx_commands

    if not await asyncio.to_thread(pbx_detect._local_ari_host):
        raise ValueError("local_pbx_required")
    ids = await pbx_commands._probe_identity(
        pbx_launcher.HostPaths(config=None, socket=pbx_detect.DEFAULT_SOCKET)
    )
    if ids is None:
        raise ValueError("identity_unverified")
    op = "endpoint_inspect" if kind == "endpoint_qualify" else "curated_inspect"
    reply = await pbx_launcher.run_helper(
        {"op": op, "kind": kind, "endpoint": endpoint},
        paths=_paths(kind),
        ids=ids,
        read_only=True,
    )
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        raise InspectionUnavailable(reply)
    return ids, Snapshot.model_validate(reply.get("result"))


def prepare(kind, person, inputs, *, room=None):
    if not _private(person):
        return Refuse(
            "This operation requires a linked administrator in a private chat with configuration read and approval permission."
        )
    if kind not in NAMES or type(inputs) is not (
        QualifyInput if kind == "endpoint_qualify" else ReloadInput
    ):
        return Refuse("Request one supported operation with its exact typed target.")
    endpoint = inputs.endpoint if kind == "endpoint_qualify" else None
    try:
        ids, snapshot = asyncio.run(_inspect(kind, endpoint))
        if kind == "endpoint_qualify" and snapshot.target_proof is None:
            raise ValueError("unbound_target")
        if kind != "endpoint_qualify" and snapshot.config_proof is None:
            raise ValueError("unbound_configuration")
        if kind == "pjsip_reload" and snapshot.module_running is not True:
            raise ValueError("module_unavailable")
        return BoundOperation(
            operation=kind,
            endpoint=endpoint,
            run_id=secrets.token_hex(16),
            socket_uid=ids.uid,
            socket_gid=ids.gid,
            snapshot=snapshot,
        )
    except Exception as error:
        return Refuse(unavailable(getattr(error, "reply", None)) + (" For a FreePBX reload, use its normal Apply Config workflow when AVA cannot verify the saved file chain." if kind != "endpoint_qualify" else ""))


def preview(inputs):
    rows = [
        ["Operation", TITLES[inputs.operation]],
        [
            "PBX",
            "This local phone system. A changed control connection requires a new review.",
        ],
    ]
    if inputs.operation == "endpoint_qualify":
        rows += [
            ["Phone or device", inputs.endpoint],
            [
                "Effect",
                "Approving sends a test request to the phone shown above. Its response checks device reachability. A separate test call is needed to verify outbound dialing.",
            ],
        ]
    else:
        rows += [
            [
                "Before dispatch",
                "Wait until Asterisk confirms there are no active calls or call connections.",
            ],
            [
                "Saved changes on the PBX",
                "A reload reads configuration files already saved on the PBX, including changes made outside AVA. It does not publish FreePBX GUI edits awaiting Apply Config. Use FreePBX’s normal Apply Config workflow for those edits. Review saved changes before approving; changed files need a new card.",
            ],
            [
                "Scope",
                (
                    "Reload only the component that handles SIP phone connections; other phone components are unchanged."
                    if inputs.operation == "pjsip_reload"
                    else "Reload the dialplan only."
                ),
            ],
        ]
    rows += [
        [
            "Result",
            "Sending this request does not prove it completed. Check the phone system before requesting another change; AVA will not repeat an uncertain request automatically.",
        ]
    ]
    return rows


def precheck(person, inputs):
    if not _private(person) or type(inputs) is not BoundOperation:
        return Refuse("Private administrator approval is required. Nothing was sent.")
    try:
        ids, current = asyncio.run(_inspect(inputs.operation, inputs.endpoint))
        if (ids.uid, ids.gid) != (inputs.socket_uid, inputs.socket_gid) or any(
            getattr(current, k) != getattr(inputs.snapshot, k)
            for k in ("instance", "config_proof", "target_proof")
        ):
            return Refuse(
                "The phone system, selected device or saved configuration changed. Check the new saved changes and request a fresh card; nothing was changed."
            )
        if inputs.operation == "pjsip_reload" and current.module_running is not True:
            return Refuse(
                "The SIP phone connection component is not currently running. Check System → Asterisk with your PBX administrator before requesting a new card; nothing was changed."
            )
        if inputs.operation != "endpoint_qualify" and not current.idle:
            return Defer(
                "Calls or call connections are currently present. Wait for them to finish, then review again; nothing was reloaded."
            )
    except Exception as error:
        return Refuse(unavailable(getattr(error, "reply", None)))
    return None


def _approved(person, inputs):
    from services import chat_actions, chat_action_dispatch as dispatch, chat_links

    try:
        with closing(chat_links._store()._connect()) as db:
            action = chat_actions.ACTIONS[NAMES[inputs.operation]]
            if not chat_actions.permitted_in(db, person, action, approve=True):
                return False
            rows = db.execute(
                """SELECT * FROM chat_action_intents WHERE name=? AND state='dispatching'
              AND account_id=? AND link_id=? AND deadline>? AND COALESCE(json_extract(payload,'$._review_inputs.run_id'),json_extract(payload,'$.run_id'))=? LIMIT 2""",
                (
                    action.name,
                    person.on_behalf_of.id,
                    person.link_id,
                    int(dispatch._now()),
                    inputs.run_id,
                ),
            ).fetchall()
        if len(rows) != 1:
            return False
        row = rows[0]
        if (
            row["version"] != action.version
            or row["digest"]
            != dispatch._digest(action.name, row["version"], row["payload"])
            or row["channel"] != person.channel
            or row["binding"] != person.installation_binding
            or row["generation"] != person.generation
        ):
            return False
        return dispatch._stored_inputs(action, row["payload"]) == inputs
    except Exception:
        return False


def _message(result):
    prefix = (
        "AVA sent the change, but Asterisk has not confirmed whether it accepted or completed it."
        if result and result.dispatch == "sent"
        else "The phone-system request may have been sent. AVA cannot confirm whether it was accepted or completed."
    )
    if result and result.current:
        if result.current.endpoint_available is not None:
            prefix += (
                " The device currently appears "
                + ("reachable" if result.current.endpoint_available else "not reachable")
                + ". That reading may be from before this request and does not prove that calls work."
            )
        if result.current.module_running is not None:
            prefix += (
                " The SIP phone connection component is currently "
                + ("running" if result.current.module_running else "not running")
                + ". This does not prove that this reload completed."
            )
    return (
        prefix
        + " Check the PBX before requesting another operation; AVA will not retry it automatically."
    )


def _claim(run_id):
    from services import chat_links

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
        changed = db.execute(
            "INSERT OR IGNORE INTO chat_pbx_operation_results VALUES(?,?,strftime('%s','now'))",
            (run_id, _message(None)),
        )
        return changed.rowcount == 1


def _save(run_id, message):
    from services import chat_links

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
            raise ValueError("result_capacity")
        db.execute(
            "UPDATE chat_pbx_operation_results SET message=? WHERE run_id=?",
            (message, run_id),
        )


def _execute_locked(person, inputs):
    if (
        type(inputs) is not BoundOperation
        or not _private(person)
        or not _approved(person, inputs)
    ):
        return Refuse(
            "A delivered, approved exact review is required. Nothing was sent."
        )
    checked = precheck(person, inputs)
    if checked is not None:
        return Refuse(checked.text + " Request a fresh review.")
    from services import pbx_launcher

    if not _claim(inputs.run_id):
        return AwaitingEvidence(
            "This exact reviewed operation may already have been sent. Its result is not verified; AVA will not send it again."
        )
    try:
        op = (
            "endpoint_execute"
            if inputs.operation == "endpoint_qualify"
            else "curated_execute"
        )
        reply = asyncio.run(
            pbx_launcher.run_helper(
                {
                    "op": op,
                    "kind": inputs.operation,
                    "endpoint": inputs.endpoint,
                    "run_id": inputs.run_id,
                    "expected": inputs.snapshot.model_dump(mode="json"),
                },
                paths=_paths(inputs.operation),
                ids=pbx_launcher.HostIds(inputs.socket_uid, inputs.socket_gid),
                read_only=False,
            )
        )
        result = (
            Result.model_validate(reply["result"])
            if isinstance(reply, dict) and reply.get("ok") is True
            else None
        )
        if (
            result
            and result.current
            and any(
                getattr(result.current, key) != getattr(inputs.snapshot, key)
                for key in ("instance", "config_proof", "target_proof")
            )
        ):
            result = result.model_copy(update={"current": None})
        if result and result.dispatch == "refused":
            return Refuse(
                "AVA did not send the change because the selected device, saved settings or current calls could not be confirmed. Check System → Asterisk, then request a new card. Nothing was changed."
            )
    except Exception:
        result = None
    message = _message(result)
    try:
        _save(inputs.run_id, message)
    except Exception:
        pass
    return AwaitingEvidence(message)


def execute(person, inputs):
    if (
        type(inputs) is not BoundOperation
        or not _private(person)
        or not _approved(person, inputs)
    ):
        return Refuse(
            "A delivered, approved exact review is required. Nothing was sent."
        )
    from services import pbx_journal, pbx_launcher

    may_dispatch = False
    try:
        with pbx_journal.lock():
            asyncio.run(pbx_launcher.writer_barrier())
            if pbx_journal.open_run():
                return Refuse("PBX setup or recovery is unfinished. Nothing was sent.")
            may_dispatch = True
            return _execute_locked(person, inputs)
    except Exception:
        if may_dispatch:
            return AwaitingEvidence(_message(None))
        return Refuse(
            "Another phone-system change or incomplete AVA setup is still in progress. Wait for it to finish or check System → Asterisk, then request a new card. Nothing was changed."
        )


def observe(inputs):
    from services import chat_links

    try:
        with closing(chat_links._store()._connect()) as db:
            row = db.execute(
                "SELECT message FROM chat_pbx_operation_results WHERE run_id=?",
                (inputs.run_id,),
            ).fetchone()
        return Unknown(row[0] if row else _message(None))
    except Exception:
        return Unknown(_message(None))


def actions():
    from services.chat_actions import Action

    return {
        name: Action(
            name,
            TITLES[kind],
            (
                "Approval sends a test request to the phone. Select the exact device you intend to check."
                if kind == "endpoint_qualify"
                else "This changes the live phone system. A reload can apply files already saved on the PBX, but not unpublished FreePBX GUI edits. Sending it does not prove it completed."
            ),
            "config.approve",
            "config.approve",
            QualifyInput if kind == "endpoint_qualify" else ReloadInput,
            False,
            5,
            preview,
            precheck,
            execute,
            prepare=lambda person, inputs, room=None, _kind=kind: prepare(
                _kind, person, inputs, room=room
            ),
            bound_inputs=BoundOperation,
            observe=observe,
            observation_timeout=60,
        )
        for kind, name in NAMES.items()
    }
