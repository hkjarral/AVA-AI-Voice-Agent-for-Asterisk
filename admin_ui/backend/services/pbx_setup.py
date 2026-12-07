"""Admin-only PBX transaction coordinator. Candidates never leave this process."""

import asyncio
import base64
from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import hmac
import json
import re
import secrets
import shlex
from typing import Literal
import time

from pydantic import BaseModel, ConfigDict, SecretStr

from pbx_helper import extensions
from pbx_helper.blocks import apply_block, find_block, remove_block
from pbx_helper.ops import FILE_LIMIT
from services import pbx_journal as journal, pbx_plan
from services.env_writes import snapshot_env_bindings
from services.fs import STANDALONE_ENV, edit_env_text
from services.pbx_host_identity import HOST_CLI
from services.revisions import Actor
from services.pbx_detect import Detection, observe_phone_extension

_APP_TIMEOUT = 60
_APP_POLL = 1
_KEYS = ("ASTERISK_ARI_USERNAME", "ASTERISK_ARI_PASSWORD")


class Refused(ValueError):
    """Fixed public code only."""


class PreviewResult(BaseModel):
    plan_id: str
    plan: pbx_plan.Plan


class RunResult(BaseModel):
    model_config = ConfigDict(frozen=True)
    run_id: str | None = None
    outcome: Literal["applied", "already_up_to_date", "rolled_back", "rollback_failed", "refused"]
    recovery: dict | None = None
    steps: list[dict]
    message: str


@dataclass(repr=False)
class Candidate:
    actor: str
    plan: pbx_plan.Plan
    detection: Detection
    password: SecretStr
    env_hash: str
    agents: tuple
    app: str
    expires: float
    prior_extensions: dict
    planned_extensions: dict


class Candidates:
    """A bounded per-process cache. Restart or eviction requires a fresh preview."""

    def __init__(self):
        self.items = OrderedDict()

    def add(self, candidate):
        now = time.monotonic()
        while self.items:
            first = next(iter(self.items))
            if len(self.items) < 32 and self.items[first].expires > now:
                break
            self.items.popitem(last=False)
        key = secrets.token_hex(16)
        self.items[key] = candidate
        asyncio.get_running_loop().call_later(max(0, candidate.expires - now), self.items.pop, key, None)
        return key

    def lookup(self, key, actor):
        if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{32}", key):
            raise Refused("invalid_plan")
        item = self.items.get(key)
        if item is None or item.actor != actor or item.expires <= time.monotonic():
            raise Refused("plan_expired")
        return item


_candidates = Candidates()


def _runtime(given):
    if given is None:
        from services.pbx_setup_runtime import Runtime

        return Runtime()
    return given


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _env_hash(raw):
    return "absent" if raw is None else _sha(raw)


def _actor(principal, *, write):
    if principal is HOST_CLI:
        return Actor("local console", "system", principal_id=HOST_CLI.id)
    if write and (getattr(principal, "kind", None) != "user" or principal.on_behalf_of is not None):
        raise Refused("interactive_session_required")
    if (write and not principal.is_admin) or (not write and not principal.has("config.read")):
        raise Refused("not_authorized")
    return Actor(principal.name, "user", principal_id=principal.id)


def _identity(d):
    return (
        d.version,
        d.flavour,
        d.socket,
        d.socket_uid,
        d.socket_gid,
        d.socket_mode,
        d.config_dir,
        d.directory_uid,
        d.directory_gid,
        d.directory_mode,
        sorted((t.target, t.path, t.uid, t.gid, t.mode, t.include_chain, t.include_evidence) for t in d.targets),
    )


def _active(agents):
    return tuple(sorted(r["slug"] for r in agents if r.get("is_active")))


def _relative(row, kind):
    return next(t for t in row.targets if t.target == kind)


def _bound_preimage(row, result):
    try:
        if not isinstance(result["bytes_b64"], str) or len(result["bytes_b64"]) > 4 * (
            (FILE_LIMIT + 2) // 3
        ):
            raise ValueError
        raw = base64.b64decode(result["bytes_b64"], validate=True)
        if (
            len(raw) > FILE_LIMIT
            or _sha(raw) != result["sha256"]
            or _sha(raw) != row.sha256
            or (result["uid"], result["gid"], result["mode"]) != (row.uid, row.gid, row.mode)
        ):
            raise ValueError
        return raw
    except (ValueError, KeyError, TypeError):
        raise Refused("target_changed") from None


def _ownership():
    files = {}
    for run_id in journal.applied():
        entry = journal.get(run_id)
        files.update({k: (entry, v) for k, v in entry["targets"].items() if k in entry["intents"]})
    return files


def _route_digest(agents, app):
    body, _ = pbx_plan.generated_dialplan(agents, app)
    return _sha(body.encode())


async def last_verified_dialplan():
    from services import pbx_detect
    from services.connection_check import _worker_read

    proof = await _worker_read(journal.verified_dialplan)
    if not isinstance(proof, dict):
        return {}
    endpoint = await _worker_read(pbx_detect._target_digest)
    if endpoint is None or proof.get("endpoint") != endpoint.hex():
        return {}
    runtime = _runtime(None)
    agents, app = await asyncio.gather(runtime.agents(), runtime.app())
    current = proof["routes"] == _route_digest(agents, app)
    recent = await _worker_read(pbx_detect.recent_dialplan_block)
    if recent and recent.observed_at >= proof["at"]:
        current = current and recent.present and recent.body_sha256 == proof["body"]
    return {"dialplan_loaded": True, "dialplan_current": current}


def ownership_proof(owned):
    entries = sorted(
        (kind, row["run_id"], meta["written_sha256"]) for kind, (row, meta) in owned.items()
    )
    return _sha(json.dumps(entries, separators=(",", ":")).encode())


KEEP_EXTENSION = object()


def _managed_routes(raw):
    block = find_block(raw)
    if block.kind == "damaged":
        raise Refused("extension_unverified")
    try:
        routes = extensions.routes(block.body.decode("utf8", errors="replace"))
    except ValueError:
        raise Refused("extension_unverified") from None
    return {number: dest for number, (dest, _) in routes.items()}


async def _check_extensions(runtime, detection, expected, prior):
    for number in expected:
        result = await runtime.helper(detection, {"op": "check_extension", "number": number})
        wanted = {"result": "managed", "context": prior[number]} if number in prior else {"result": "free"}
        if result != wanted:
            raise Refused("extension_occupied" if result.get("result") == "occupied" else "extension_unverified")


def _select_extension(agents, prior, selection, target):
    phone_slot = target == extensions.PHONE_SLOT
    phone_context = extensions.PHONE_CONTEXT
    ordinary = {n: ctx for n, ctx in prior.items() if ctx != phone_context}
    phone_numbers = [n for n, ctx in prior.items() if ctx == phone_context]
    if len(phone_numbers) > 1 or (phone_slot and selection is KEEP_EXTENSION):
        raise Refused("extension_target_unavailable")
    planned, check = _ordinary_extension(agents, ordinary, KEEP_EXTENSION if phone_slot else selection,
                                         None if phone_slot else target)
    number = next(iter(phone_numbers), None)
    if phone_slot:
        if selection is None:
            number = None
        elif (isinstance(selection, dict) and set(selection) == {"number", "agent"}
              and selection["agent"] == phone_context and isinstance(selection["number"], str)
              and extensions.NUMBER.fullmatch(selection["number"])):
            number = selection["number"]
        else:
            raise Refused("extension_target_unavailable")
    if number is None:
        return planned, check, None
    if number in planned:
        raise Refused("extension_occupied")
    return {**planned, number: phone_context}, check, pbx_plan.ExtensionCheck(number, phone_context, "free")


def _ordinary_extension(agents, prior, selection, target):
    active = {pbx_plan.context_name(slug): slug for slug in _active(agents)}
    if target == "ava-system-phone" or (target and selection is KEEP_EXTENSION):
        raise Refused("extension_target_unavailable")
    if selection is None:
        if target and prior and pbx_plan.context_name(target) not in prior.values():
            raise Refused("extension_target_unavailable")
        return {}, None
    if selection is KEEP_EXTENSION:
        if not prior:
            return {}, None
        if len(prior) != 1:
            raise Refused("extension_target_unavailable")
        number, context = next(iter(prior.items()))
        selection = {"number": number, "agent": active.get(context)}
    if not isinstance(selection, dict) or set(selection) != {"number", "agent"}:
        raise Refused("extension_target_unavailable")
    number, slug = selection["number"], selection["agent"]
    if (not isinstance(number, str) or not extensions.NUMBER.fullmatch(number)
            or slug not in active.values() or slug == "ava-system-phone" or target not in (None, slug)):
        raise Refused("extension_target_unavailable")
    return {number: pbx_plan.context_name(slug)}, pbx_plan.ExtensionCheck(number, slug, "free")


async def installed_extensions(detection, runtime):
    observe_phone_extension(detection, None)
    if detection.mode != "automatic":
        return None
    try:
        row = _relative(detection, "dialplan")
        raw = _bound_preimage(row, await runtime.helper(detection, {"op": "read_target", "target": "dialplan"}))
        previous = _managed_routes(raw)
        owned = _ownership().get("dialplan")
        if owned and row.body_sha256 != owned[1]["written_body_sha256"]:
            return None
        if not previous:
            return []
        if not owned or _identity(detection) != _identity(Detection.model_validate(owned[0]["detection"])):
            return None
        await _check_extensions(runtime, detection, previous, previous)
        agents = {pbx_plan.context_name(slug): slug for slug in _active(await runtime.agents())}
        if extensions.PHONE_CONTEXT in previous.values():
            context = extensions.PHONE_CONTEXT
            request = {**_state_req(owned[0]), "contexts": [context]}
            state = await runtime.helper(detection, request)
            expected = _expected(extensions.phone_context(await runtime.app()))
            if not _verify(state.get("contexts"), expected, row.path):
                return None
            agents[context] = context
        result = [{"number": number, "agent": agents[context]} for number, context in previous.items()]
        observe_phone_extension(detection, next((n for n, dest in previous.items() if dest == extensions.PHONE_CONTEXT), None))
        return result
    except Exception:
        return None


async def preview(principal, *, runtime=None, test_extension=KEEP_EXTENSION, extension_target=None):
    _actor(principal, write=True)
    runtime = _runtime(runtime)
    d = await runtime.detect()
    if d.mode != "automatic" or d.reason != "ready":
        raise Refused("automatic_plan_unavailable")
    facts = await runtime.helper(d, {"op": "detect"})
    if facts.get("config_dir") != d.config_dir:
        raise Refused("target_changed")
    agents = await runtime.agents()
    app = await runtime.app()
    owned = _ownership()
    previous = {k: meta["written_body_sha256"] for k, (_, meta) in owned.items() if k != "env"}
    username = owned["ari"][0]["username"] if "ari" in owned else None
    password = pbx_plan.generate_password()
    materials = {}
    for target in d.targets:
        if target.target == "ari" and d.already_connected:
            continue
        reply = await runtime.helper(d, {"op": "read_target", "target": target.target})
        materials[target.target] = _bound_preimage(target, reply)
    prior = _managed_routes(materials["dialplan"])
    if prior and (previous.get("dialplan") != find_block(materials["dialplan"]).body_sha256
                  or _identity(d) != _identity(Detection.model_validate(owned["dialplan"][0]["detection"]))):
        raise Refused("extension_unverified")
    planned, check, phone = _select_extension(agents, prior, test_extension, extension_target)
    await _check_extensions(runtime, d, prior | planned, prior)
    try:
        plan = pbx_plan.build_plan(
            d,
            agents,
            pbx_plan.PlanOptions(
                preimages=materials,
                test_extension=check.number if check else None,
                extension_check=check,
                phone_extension=phone,
                loaded_ari_users=facts.get("ari_users"),
                password=password,
                app=app,
                recorded_body_hashes=previous,
                recorded_username=username,
            ),
        )
    finally:
        materials.clear()
    candidate = Candidate(
        (
            principal.id
            if principal is HOST_CLI or principal.kind == "user"
            else principal.kind + ":" + principal.id
        ),
        plan,
        d,
        password,
        _env_hash(await runtime.read_env()),
        _active(agents),
        app,
        time.monotonic() + 600,
        prior,
        planned,
    )
    return PreviewResult(plan_id=_candidates.add(candidate), plan=plan)


def _result(row, outcome, message):
    return RunResult(
        run_id=row["run_id"] if row else None,
        outcome=outcome,
        recovery=row.get("recovery") if row and outcome == "rollback_failed" else None,
        steps=list(row["steps"]) if row else [],
        message=message,
    )


def _step(row, name, status):
    row["step"] = name
    row["steps"].append(
        {
            "name": name,
            "outcome": status,
            "detail": {
                "running": "Started.",
                "pass": "Verified.",
                "fail": "Could not verify this step.",
            }[status],
        }
    )
    journal.save(row)


def _intent(row, kind):
    if kind not in row["intents"]:
        row["intents"].append(kind)
        journal.save(row)


def _verify_route(entries, expected, source):
    if not isinstance(entries, list) or len(entries) != len(expected):
        return False
    for n, (line, operation) in enumerate(zip(entries, expected), 1):
        prefix = r"'s'\s*=>\s*" if n == 1 else ""
        if not isinstance(line, str) or not re.fullmatch(
            prefix + str(n) + r"\.\s+" + re.escape(operation) + r"\s+\[" + re.escape(source) + r"\]",
            line,
        ):
            return False
    return True


def _expected(body):
    sections = {}
    for raw in body.splitlines():
        if raw.startswith("["):
            context = raw[1:-1]
            sections[context] = []
        elif raw.strip().startswith("exten =>"):
            sections[context].append(raw.split(",", 2)[2])
        elif raw.strip().startswith("same =>"):
            sections[context].append(raw.split(",", 1)[1])
    return sections


def _verify(detected, expected, source=None):
    return (
        isinstance(detected, dict)
        and set(detected) == set(expected)
        and all(
            _verify_route(detected[k], v, source) if v is not None else detected[k] is None
            for k, v in expected.items() if k != extensions.CONTEXT
        )
    )


def _private_digest(row, key, value):
    if value is None:
        typed = b"absent"
    elif value is STANDALONE_ENV:
        typed = b"bare"
    else:
        typed = b"text:" + value.encode()
    return hmac.digest(
        bytes.fromhex(row["proof_key"]),
        key.encode() + b"\0" + typed,
        "sha256",
    ).hex()


async def _idle(runtime, d):
    from services.pbx_audio import require_available

    try:
        await require_available()
        facts = await runtime.helper(d, {"op": "detect"})
        engine_idle = await runtime.engine_idle()
    except Exception:
        raise Refused("idle_not_verified") from None
    if facts.get("config_dir") != d.config_dir or type(facts.get("channels")) is not int:
        raise Refused("pbx_idle_unverified")
    if facts["channels"] > 0:
        raise Refused("calls_in_progress")
    if facts["channels"] != 0 or engine_idle is not True:
        raise Refused("idle_not_verified")


async def _access(runtime, d):
    try:
        access = await runtime.helper(d, {"op": "check_access"}, write=True)
        rows = access.get("targets")
    except Exception:
        raise Refused("write_access_unverified") from None
    if (
        not isinstance(rows, list)
        or len(rows) != 2
        or {r.get("target") for r in rows} != {"dialplan", "ari"}
        or any(r.get("writable") is not True for r in rows)
    ):
        raise Refused("write_access_unverified")


def _checked_state(state, row):
    names = row["contexts"]
    from pbx_helper.ops import _SAFE_ENTRY

    if (
        not isinstance(state, dict)
        or set(state) != {"contexts", "user_listed", "read_only"}
        or not isinstance(state["contexts"], dict)
        or set(state["contexts"]) != set(names)
        or type(state["user_listed"]) is not bool
        or (
            type(state["read_only"]) is not bool
            if state["user_listed"]
            else state["read_only"] is not None
        )
    ):
        raise Refused("loaded_state_unverified")
    for items in state["contexts"].values():
        if items is not None and (
            not isinstance(items, list)
            or len(items) > 8192
            or any(
                not isinstance(line, str)
                or len(line) > 512
                or not (_SAFE_ENTRY.fullmatch(line) or re.fullmatch(r"hmac:[0-9a-f]{64}", line))
                for line in items
            )
        ):
            raise Refused("loaded_state_unverified")
    # Store fingerprints even for syntactically safe AVA-looking entries: an
    # operator may have put arbitrary text in a previously managed NoOp.
    return {
        **state,
        "contexts": {
            name: None if lines is None else [_private_digest(row, name, line) for line in lines]
            for name, lines in state["contexts"].items()
        },
    }


def _state_req(row):
    return {
        "op": "read_state",
        "contexts": row["contexts"],
        "username": row["username"] or "ava",
        "proof_key": row["proof_key"],
    }


async def _capture(runtime, d, row, candidate):
    _step(row, "capture", "running")
    row.update(
        detection=d.model_dump(exclude={"already_connected"}),
        proof_key=secrets.token_hex(32),
        app=candidate.app,
        username=candidate.plan.ari_username,
        contexts=list(candidate.plan.contexts),
    )
    plan_targets = {t.target: t for t in candidate.plan.targets}
    for kind in plan_targets:
        item = plan_targets[kind]
        raw = _bound_preimage(
            _relative(d, kind), await runtime.helper(d, {"op": "read_target", "target": kind})
        )
        journal.save_preimage(row, kind, raw, path=item.path, existed=True)
        row["targets"][kind].update(
            written_sha256=_sha(apply_block(raw, item.block_body.encode())),
            written_body_sha256=_sha(item.block_body.encode()),
            masked_preview=item.masked_preview,
        )
        if kind == "dialplan":
            ownership = _ownership().get("dialplan")
            prior = ownership[0]["contexts"] if ownership else ()
            row["contexts"] = sorted(set(prior) | set(row["contexts"]))
            if len(row["contexts"]) > 32:
                raise Refused("too_many_contexts")
        del raw
    raw = await runtime.read_env()
    if _env_hash(raw) != candidate.env_hash:
        raise Refused("environment_changed")
    journal.save_preimage(row, "env", raw or b"", path=await runtime.env_path(), existed=raw is not None)
    if candidate.plan.ari_username:
        updates = dict(zip(_KEYS, (candidate.plan.ari_username, candidate.password.get_secret_value())))
        after = edit_env_text((raw or b"").decode(), updates, prequoted=False)[0].encode()
        existing = snapshot_env_bindings((raw or b"").decode(), _KEYS)
        prior = _ownership().get("env")
        created = [
            k
            for k in _KEYS
            if existing[k] is None
            or (
                prior
                and k in prior[1]["created"]
                and _private_digest(prior[0], k, existing[k]) == prior[1]["values"][k]
            )
        ]
        row["targets"]["env"].update(
            written_sha256=_sha(after),
            created=created,
            values={k: _private_digest(row, k, v) for k, v in updates.items()},
            masked_preview="",
        )
    del raw
    row["before_state"] = _checked_state(await runtime.helper(d, _state_req(row)), row)
    _step(row, "capture", "pass")


def _target_req(row, kind):
    identity = {"run_id": row["run_id"], "stage": row["stages"][kind]}
    return identity | (
        {"contexts": row["contexts"], "proof_key": row["proof_key"]}
        if kind == "dialplan"
        else {"username": row["username"]}
    )


async def _write(runtime, d, row, item):
    k = item.target
    _step(row, k, "running")
    meta = row["targets"][k]
    if item.changed:
        _intent(row, k)
        request = {
            "op": "write_dialplan" if k == "dialplan" else "write_ari_user",
            "body": item.block_body,
            "expected_sha256": meta["sha256"],
            **_target_req(row, k),
        }
        if k == "dialplan":
            request["contexts"] = list(_expected(item.block_body))
        try:
            applied = await runtime.helper(d, request, write=True)
        except Exception as exc:
            if getattr(exc, "before_write", False) is True:
                row["intents"].remove(k)
                journal.save(row)
            raise
        if applied.get("written_sha256") != meta["written_sha256"]:
            raise Refused("unverified_publication")
    state = await runtime.helper(d, _state_req(row))
    if k == "dialplan":
        required = {name: None for name in row["contexts"]} | _expected(item.block_body)
        if not _verify(state.get("contexts"), required, _relative(d, "dialplan").path):
            raise Refused("dialplan_not_loaded")
    elif state.get("user_listed") is not True or state.get("read_only") is not False:
        raise Refused("ari_not_loaded")
    _step(row, k, "pass")


async def _app(runtime, d, row):
    async with asyncio.timeout(_APP_TIMEOUT):
        while row["app"] not in (await runtime.helper(d, {"op": "apps"})).get("apps", []):
            await asyncio.sleep(_APP_POLL)
    if await runtime.engine_matches_env() is not True:
        raise Refused("engine_settings_unverified")


def _entries(row, *, reverse=False):
    return [
        {
            "target": k,
            "path": v["path"],
            "before_sha256": v["sha256"],
            "after_sha256": v["written_sha256"],
            "masked_preview": "" if reverse else v.get("masked_preview", ""),
        }
        for k, v in row["targets"].items()
        if k in row["intents"]
    ]


async def _fence(runtime, *, kill_run=None):
    try:
        await runtime.writer_barrier(kill_run=kill_run)
    except Exception:
        raise Refused(
            "A writing helper could not be confirmed stopped. Retry when the helper has exited."
        ) from None


async def apply(plan_id, principal, *, consent=False, replace_edit=False, runtime=None):
    runtime = _runtime(runtime)
    try:
        actor = _actor(principal, write=True)
        if (
            consent is not True
            or not isinstance(plan_id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", plan_id)
        ):
            raise Refused("explicit_consent_required")
        with journal.lock():
            await _fence(runtime)
            if journal.open_run():
                raise Refused("open_run")
            try:
                old = journal.get(plan_id)
            except FileNotFoundError:
                old = None
            if old is not None:
                if old["actor_id"] != principal.id:
                    raise Refused("plan_expired")
                return _result(old, old["state"], old.get("message", "This plan has already run."))
            item = _candidates.lookup(plan_id, principal.id)
            if item.plan.status == "needs_decision" and replace_edit is not True:
                raise Refused("replacement_consent_required")
            from services import pbx_detect
            endpoint = await asyncio.to_thread(pbx_detect._target_digest)
            d = await runtime.detect()
            if (
                d.mode != "automatic"
                or d.reason != "ready"
                or _identity(d) != _identity(item.detection)
                or d.connection_status != item.detection.connection_status
                or {t.target: t.sha256 for t in d.targets}
                != {t.target: t.sha256 for t in item.detection.targets}
                or _active(await runtime.agents()) != item.agents
                or await runtime.app() != item.app
                or _env_hash(await runtime.read_env()) != item.env_hash
            ):
                raise Refused("preview_changed")
            await _check_extensions(runtime, d, item.prior_extensions | item.planned_extensions, item.prior_extensions)
            await _idle(runtime, d)
            await _access(runtime, d)
            row = journal.create(plan_id, principal.id, action="apply")
            try:
                await _capture(runtime, d, row, item)
                for target in item.plan.targets:
                    await _write(runtime, d, row, target)
                    if target.target == "dialplan":
                        await _check_extensions(runtime, d, item.prior_extensions | item.planned_extensions, item.planned_extensions)
                if item.plan.ari_username:
                    _step(row, "engine_login", "running")
                    if (
                        await runtime.probe(item.plan.ari_username, item.password.get_secret_value())
                        is not True
                    ):
                        raise Refused("login_rejected")
                    _step(row, "engine_login", "pass")
                    _step(row, "env", "running")
                    original = (
                        journal.read_preimage(row, "env") if row["targets"]["env"]["existed"] else None
                    )
                    updates = dict(
                        zip(_KEYS, (item.plan.ari_username, item.password.get_secret_value()))
                    )
                    after = edit_env_text((original or b"").decode(), updates, prequoted=False)[
                        0
                    ].encode()
                    if original != after:
                        _intent(row, "env")
                        await runtime.persist_env(original, after, actor)
                        if _env_hash(await runtime.read_env()) != _sha(after):
                            raise Refused("environment_not_verified")
                    _step(row, "env", "pass")
                _step(row, "engine", "running")
                if "env" in row["intents"]:
                    _intent(row, "engine")
                    if await runtime.recreate() is not True:
                        raise Refused("engine_recreate_failed")
                _step(row, "engine", "pass")
                _step(row, "apps", "running")
                await _app(runtime, d, row)
                _step(row, "apps", "pass")
                outcome = "applied" if row["intents"] else "already_up_to_date"
                if outcome == "applied":
                    _step(row, "history", "running")
                    _intent(row, "history")
                    row["revision"] = await runtime.history(row["run_id"], actor, _entries(row))
                    if type(row["revision"]) is not int or row["revision"] < 1:
                        raise Refused("history_unverified")
                    _step(row, "history", "pass")
                row["message"] = (
                    "PBX setup verified."
                    if outcome == "applied"
                    else "The loaded PBX setup is already up to date."
                )
                await _fence(runtime)
                if (d.socket == pbx_detect.DEFAULT_SOCKET and endpoint is not None
                        and endpoint == await asyncio.to_thread(pbx_detect._target_digest)):
                    row["verified_dialplan"] = {
                        "at": time.time(), "endpoint": endpoint.hex(),
                        "body": row["targets"]["dialplan"]["written_body_sha256"],
                        "routes": _route_digest([{"slug": slug, "is_active": True} for slug in item.agents], item.app),
                    }
                journal.finish(row, outcome)
                return _result(row, outcome, row["message"])
            except Exception:
                failed = row["step"]
                _step(row, failed, "fail")
                return await _rollback(runtime, d, row, actor, failed)
    except (Refused, journal.JournalError) as exc:
        return _result(None, "refused", str(exc))
    except Exception:
        if "row" in locals() and row["intents"]:
            return _result(
                row,
                "rollback_failed",
                "The journal could not verify the transaction. Finish cleanup before retrying.",
            )
        return _result(None, "refused", "The setup preconditions could not be verified.")


def _env_values(raw):
    return snapshot_env_bindings((raw or b"").decode(), _KEYS)


def _remember_recovery_hash(row, kind, raw, *, before):
    meta = row["targets"][kind]
    name = "recovery_before_sha256" if before else "recovery_after_sha256"
    # A retry must retain the original observed starting point of the recovery.
    if not before or name not in meta:
        meta[name] = _sha(raw or b"")
        journal.save(row)


async def _restore_env(runtime, row, actor):
    meta = row["targets"]["env"]
    before = journal.read_preimage(row, "env") if meta["existed"] else None
    current = await runtime.read_env()
    _remember_recovery_hash(row, "env", current, before=True)
    if current == before:
        _remember_recovery_hash(row, "env", current, before=False)
        return False
    if (current is None and meta.get("written_exists") is False) or _env_hash(current) == meta[
        "written_sha256"
    ]:
        await runtime.persist_env(current, before, actor)
        if await runtime.read_env() != before:
            raise Refused("environment_restore_unverified")
        _remember_recovery_hash(row, "env", before, before=False)
        return False
    # Preserve other dotenv bindings added or replaced while setup was running.
    values = _env_values(current)
    previous = _env_values(before)
    restore = {}
    for key, expected in meta["values"].items():
        if _private_digest(row, key, values[key]) == expected:
            restore[key] = previous[key]
        elif values[key] != previous[key]:
            raise Refused("owned_environment_binding_changed")
    if restore:
        new = edit_env_text((current or b"").decode(), restore, prequoted=False)[0].encode()
        await runtime.persist_env(current, new, actor)
        if await runtime.read_env() != new:
            raise Refused("environment_restore_unverified")
    _remember_recovery_hash(row, "env", new if restore else current, before=False)
    return True


def _observed_raw(observation):
    encoded = observation.get("bytes_b64")
    if not isinstance(encoded, str) or len(encoded) > 4 * ((FILE_LIMIT + 2) // 3):
        raise Refused("restore_unverified")
    raw = base64.b64decode(encoded, validate=True)
    if len(raw) > FILE_LIMIT or _sha(raw) != observation.get("sha256"):
        raise Refused("restore_unverified")
    return raw


async def _restore_target(runtime, d, row, kind):
    meta = row["targets"][kind]
    prior = journal.read_preimage(row, kind)
    observation = await runtime.helper(d, {"op": "read_target", "target": kind})
    current = _observed_raw(observation)
    _remember_recovery_hash(row, kind, current, before=True)
    current_block = find_block(current)
    old_block = find_block(prior)
    if current_block.kind == old_block.kind and current_block.body_sha256 == old_block.body_sha256:
        now = _checked_state(await runtime.helper(d, _state_req(row)), row)
        keys = ("contexts",) if kind == "dialplan" else ("user_listed", "read_only")
        if all(now.get(k) == row["before_state"].get(k) for k in keys):
            _remember_recovery_hash(row, kind, current, before=False)
            return current != prior
    if (
        current != prior
        and _sha(current) != meta["written_sha256"]
        and (
            current_block.kind == "damaged"
            or (current_block.body_sha256 or _sha(b"")) != meta.get("written_body_sha256")
        )
    ):
        raise Refused("unrecognized_managed_block")
    req = {
        "op": "restore",
        "target": kind,
        "preimage_sha256": meta["sha256"],
        "written_sha256": meta["written_sha256"],
        "written_body_sha256": meta.get("written_body_sha256") or _sha(b""),
        "bytes_b64": base64.b64encode(prior).decode(),
        **_target_req(row, kind),
    }
    result = await runtime.helper(d, req, write=True)
    if result.get("mode") not in {"pre_image", "surgical"}:
        raise Refused("restore_unverified")
    observed = await runtime.helper(d, {"op": "read_target", "target": kind})
    restored = _observed_raw(observed)
    block = find_block(restored)
    if (result["mode"] == "pre_image" and restored != prior) or (block.kind, block.body_sha256) != (
        old_block.kind,
        old_block.body_sha256,
    ):
        raise Refused("restore_unverified")
    _remember_recovery_hash(row, kind, restored, before=False)
    return result["mode"] == "surgical"


def _recovery(row):
    directory = journal.directory(row)
    files = []
    for kind, meta in row["targets"].items():
        state = row.get("file_states", {}).get(
            kind, "unverified" if kind in row["intents"] else "untouched"
        )
        name = meta["file"]
        location = f"{directory}/{name}"
        # Keep raw pre-images inside the owner's private working directory. A
        # whole-file manual restore is safe only after the expected-hash check.
        commands = [
            "umask 077",
            f"docker cp {shlex.quote('admin_ui:'+location)} ./{name}",
            f"sha256sum ./{name}",
            f"sha256sum -- {shlex.quote(meta['path'])}",
        ]
        if kind in ("ari", "dialplan"):
            target = _relative(Detection.model_validate(row["detection"]), kind)
            guards = meta.get("written_sha256")
            if guards:
                path = shlex.quote(meta["path"])
                commands.append(
                    f'test "$(sha256sum -- {path} | cut -d " " -f 1)" = {guards} && '
                    f"sudo install -o {target.uid} -g {target.gid} -m {target.mode:04o} -- ./{name} {path}"
                )
        files.append(
            {
                "target": kind,
                "path": meta["path"],
                "preimage": location,
                "preimage_sha256": meta["sha256"],
                "state": state,
                "commands": commands,
            }
        )
    return {
        "preimage_directory": directory,
        "files": files,
        "instructions": "Use a private recovery directory. Compare both hashes first. Preserve intervening changes. "
        "Restore environment bindings through the Admin settings writer, then finish cleanup to reload and verify.",
    }


async def _rollback(runtime, d, row, actor, failed):
    try:
        await _fence(runtime, kill_run=row["run_id"])
    except Refused as exc:
        row.update(state="rollback_failed", message=str(exc))
        row.pop("recovery", None)  # Manual restoration must also wait for writer removal.
        journal.save(row)
        return _result(row, "rollback_failed", row["message"])
    if not row["intents"]:
        row["message"] = f"Setup stopped at {failed} before any change."
        journal.finish(row, "refused")
        return _result(row, "refused", row["message"])
    row["failed_step"] = row.get("failed_step") or failed
    row["state"] = "rolling_back"
    journal.save(row)
    errors = []
    surgical = False
    try:
        # A recovery run may occur after the host, bind mount or socket changed.
        fresh = await runtime.detect()
        if _identity(fresh) != _identity(d):
            raise Refused("target_changed")
        await _idle(runtime, fresh)
        await _access(runtime, fresh)
        for kind in ("ari", "dialplan"):
            if kind in row["intents"]:
                if not row.get("stages", {}).get(kind):
                    raise Refused("unknown_staging_name")
                cleaned = await runtime.helper(
                    fresh, {"op": "cleanup_stage", "target": kind, "run_id": row["run_id"],
                            "stage": row["stages"][kind]}, write=True,
                )
                if cleaned.get("clean") is not True:
                    raise Refused("stage_cleanup_failed")
    except Refused as exc:
        errors.append({
            "target_changed": "the detected Asterisk files or control socket changed",
            "unknown_staging_name": "the private journal lacks the name of the staged PBX file",
            "stage_cleanup_failed": "the staged PBX file could not be removed",
            "calls_in_progress": "calls in progress, try again when idle",
            "pbx_idle_unverified": "Asterisk did not confirm its active channel count",
            "idle_not_verified": "engine or diagnostic activity could not be verified; retry when idle",
            "write_access_unverified": "write access to the managed files could not be verified",
        }.get(str(exc), "recovery preconditions could not be verified"))
    except Exception:
        errors.append("identity or access")
    if not errors:
        for kind in ("env", "engine", "ari", "dialplan"):
            if kind not in row["intents"]:
                continue
            name = "restore_" + kind
            _step(row, name, "running")
            try:
                if kind == "env":
                    surgical |= await _restore_env(runtime, row, actor)
                elif kind == "engine":
                    if "env" in errors or await runtime.recreate() is not True:
                        raise Refused("engine_restore_unverified")
                else:
                    surgical |= await _restore_target(runtime, fresh, row, kind)
                if kind != "engine":
                    row.setdefault("file_states", {})[kind] = "restored"
                _step(row, name, "pass")
            except Exception:
                errors.append(kind)
                if kind != "engine":
                    row.setdefault("file_states", {})[kind] = "unverified"
                _step(row, name, "fail")
                if kind in {"ari", "dialplan"}:
                    try:
                        await _fence(runtime, kill_run=row["run_id"])
                    except Refused:
                        errors.append("writing helper still unverified")
                        break
        try:
            await _fence(runtime, kill_run=row["run_id"])
            observed = _checked_state(await runtime.helper(fresh, _state_req(row)), row)
            if observed != row["before_state"] or (
                "engine" in row["intents"] and await runtime.engine_matches_env() is not True
            ):
                raise Refused("prior_state_unverified")
        except Exception:
            errors.append("loaded state")
    if not errors and "history" in row["intents"]:
        try:
            from services.pbx_history import revision_for

            if revision_for(row["run_id"]) is not None:
                recovery_id = row.setdefault("recovery_receipt_id", secrets.token_hex(16))
                journal.save(row)
                if revision_for(recovery_id) is None:
                    reverse = []
                    for entry in _entries(row):
                        meta = row["targets"][entry["target"]]
                        reverse.append(
                            {
                                **entry,
                                "before_sha256": meta["recovery_before_sha256"],
                                "after_sha256": meta["recovery_after_sha256"],
                                "masked_preview": "",
                            }
                        )
                    receipt = await runtime.history(recovery_id, actor, reverse, recovered=True)
                    if type(receipt) is not int or receipt < 1:
                        raise Refused("history_unverified")
        except Exception:
            errors.append("history")
    if errors:
        outcome = "rollback_failed"
        row["recovery"] = _recovery(row)
        row["message"] = (
            f"Setup stopped at {failed}. Recovery remains open for {', '.join(errors)}. "
            f"Inspect the saved pre-images in the private Admin state directory under pbx-setup/{row['run_id']}."
        )
    else:
        outcome = "rolled_back"
        row["message"] = f"Setup stopped at {failed}. The prior loaded state was verified."
        if surgical:
            row["message"] += " Other operator edits were preserved."
    journal.finish(row, outcome)
    return _result(row, outcome, row["message"])


async def resolve(run_id, principal, *, runtime=None):
    try:
        actor = _actor(principal, write=True)
        runtime = _runtime(runtime)
        with journal.lock():
            opened = journal.open_run()
            if not opened or opened["run_id"] != run_id:
                raise Refused("run_not_open")
            row = journal.get(run_id)
            if not row["intents"]:
                return await _rollback(runtime, None, row, actor, row["step"])
            detection = Detection.model_validate(row["detection"])
            return await _rollback(runtime, detection, row, actor, row.get("failed_step", row["step"]))
    except journal.DamagedJournal as exc:
        return RunResult(outcome="rollback_failed", steps=[], message="The setup journal requires manual recovery.",
                         recovery=journal.manual_recovery(exc.run_id))
    except (Refused, journal.JournalError) as exc:
        return _result(None, "refused", str(exc))
    except Exception:
        return _result(None, "rollback_failed", "Recovery could not verify the local journal.")


async def undo(principal, *, expected_ownership=None, runtime=None):
    try:
        actor = _actor(principal, write=True)
        runtime = _runtime(runtime)
        with journal.lock():
            await _fence(runtime)
            if journal.open_run():
                raise Refused("open_run")
            owned = _ownership()
            if expected_ownership is not None and expected_ownership != ownership_proof(owned):
                raise Refused("ownership_changed")
            if not owned:
                return _result(None, "already_up_to_date", "There are no recorded AVA changes to undo.")
            d = await runtime.detect()
            if any(
                _identity(d) != _identity(Detection.model_validate(old["detection"]))
                for old, _ in owned.values()
            ):
                raise Refused("target_changed")
            await _idle(runtime, d)
            await _access(runtime, d)
            row = journal.create(secrets.token_hex(16), principal.id, action="undo")
            try:
                row.update(
                    detection=d.model_dump(exclude={"already_connected"}),
                    proof_key=secrets.token_hex(32),
                    username=owned["ari"][0]["username"] if "ari" in owned else None,
                    contexts=owned["dialplan"][0]["contexts"] if "dialplan" in owned else [],
                    app=await runtime.app(),
                )
                _step(row, "capture", "running")
                previous_routes = {}
                for kind in ("dialplan", "ari"):
                    if kind not in owned:
                        continue
                    target = _relative(d, kind)
                    raw = _bound_preimage(
                        target, await runtime.helper(d, {"op": "read_target", "target": kind})
                    )
                    current = find_block(raw)
                    if current.kind == "damaged" or (
                        current.kind == "present"
                        and current.body_sha256 != owned[kind][1]["written_body_sha256"]
                    ):
                        raise Refused("managed_body_changed")
                    if kind == "dialplan":
                        previous_routes = _managed_routes(raw)
                        await _check_extensions(runtime, d, previous_routes, previous_routes)
                    journal.save_preimage(row, kind, raw, path=owned[kind][1]["path"], existed=True)
                    row["targets"][kind].update(
                        written_sha256=_sha(remove_block(raw)),
                        written_body_sha256=_sha(b""),
                        masked_preview="",
                    )
                env = await runtime.read_env()
                journal.save_preimage(
                    row, "env", env or b"", path=await runtime.env_path(), existed=env is not None
                )
                row["before_state"] = _checked_state(await runtime.helper(d, _state_req(row)), row)
                _step(row, "capture", "pass")
                for kind in ("ari", "dialplan"):
                    if kind not in owned:
                        continue
                    _step(row, kind, "running")
                    _, source = owned[kind]
                    meta = row["targets"][kind]
                    if meta["sha256"] != meta["written_sha256"]:
                        _intent(row, kind)
                        result = await runtime.helper(
                            d,
                            {
                                "op": "restore",
                                "target": kind,
                                **_target_req(row, kind),
                                "written_sha256": source["written_sha256"],
                                "written_body_sha256": source["written_body_sha256"],
                            },
                            write=True,
                        )
                        if result.get("mode") != "surgical":
                            raise Refused("removal_unverified")
                    if (await runtime.helper(d, {"op": "read_target", "target": kind})).get(
                        "sha256"
                    ) != meta["written_sha256"]:
                        raise Refused("removal_unverified")
                    _step(row, kind, "pass")
                state = await runtime.helper(d, _state_req(row))
                if ("ari" in owned and state.get("user_listed") is not False) or (
                    "dialplan" in owned
                    and not _verify(state.get("contexts"), {k: None for k in row["contexts"]})
                ):
                    raise Refused("removal_unverified")
                await _check_extensions(runtime, d, previous_routes, {})
                left = []
                replaced_at_setup = False
                if "env" in owned:
                    _step(row, "env", "running")
                    source, old = owned["env"]
                    values = _env_values(env)
                    remove = {}
                    replaced_at_setup = bool(old["values"].keys() - old["created"])
                    for key, expected in old["values"].items():
                        if _private_digest(source, key, values[key]) == expected:
                            remove[key] = None
                        elif values[key] is not None:
                            left.append(key)
                    if remove:
                        after = edit_env_text((env or b"").decode(), remove, prequoted=False)[0].encode()
                        if not after and not old["existed"]:
                            after = None
                        meta = row["targets"]["env"]
                        meta.update(
                            written_exists=after is not None,
                            written_sha256=_sha(after or b""),
                            values={k: _private_digest(row, k, None) for k in remove},
                            created=[],
                            masked_preview="",
                        )
                        _intent(row, "env")
                        await runtime.persist_env(env, after, actor)
                        if await runtime.read_env() != after:
                            raise Refused("environment_not_verified")
                        _intent(row, "engine")
                        if (
                            await runtime.recreate() is not True
                            or await runtime.engine_matches_env() is not True
                        ):
                            raise Refused("engine_recreate_failed")
                    _step(row, "env", "pass")
                _step(row, "history", "running")
                _intent(row, "history")
                row["revision"] = await runtime.history(
                    row["run_id"], actor, _entries(row, reverse=True), undo=True
                )
                if type(row["revision"]) is not int or row["revision"] < 1:
                    raise Refused("history_unverified")
                _step(row, "history", "pass")
                row["message"] = "Managed PBX setup was removed and verified."
                if replaced_at_setup:
                    row["message"] += " Previous values replaced at setup were not kept for undo."
                if left:
                    row["message"] += (
                        " Preserved operator environment bindings: " + ", ".join(left) + "."
                    )
                await _fence(runtime)
                journal.finish(row, "applied")
                return _result(row, "applied", row["message"])
            except Exception:
                name = row["step"]
                _step(row, name, "fail")
                return await _rollback(runtime, d, row, actor, name)
    except (Refused, journal.JournalError) as exc:
        return _result(None, "refused", str(exc))
    except Exception:
        if "row" in locals() and row["intents"]:
            return _result(
                row,
                "rollback_failed",
                "The journal could not verify undo. Finish cleanup before retrying.",
            )
        return _result(None, "refused", "The undo preconditions could not be verified.")
