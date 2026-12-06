"""Checked local diagnostic origination and independently attested human audio evidence."""

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import sqlite3
import stat
import time
from contextlib import closing
from typing import Literal
from weakref import WeakKeyDictionary

import httpx
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from services import alerts, pbx_journal, pbx_plan, pbx_setup
from services.agent_writes import _agent_reader
from services.dialplan import agent_dialplan, stasis_app
from services.engine_pairing import PairingUnavailable, signed_json_request
from services.pairing_checks import model_loopback_targets
from services.pbx_setup_runtime import Runtime
from src.pbx_contexts import context_name

# Includes the 30s signed admission window, 15s originate/route wait, 10s media
# budget and 3s cleanup. Expiry requires a fresh PBX AND engine idle observation.
RESERVATION_SECONDS = 90
_now = time.time
_watchers = WeakKeyDictionary()
_POLL_SECONDS = 2
_RUN_ID = re.compile(r"[a-f0-9]{32}")


class Unavailable(RuntimeError):
    pass


class Busy(RuntimeError):
    pass


class Missing(LookupError):
    pass


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Started(Strict):
    test_run_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class Observation(Strict):
    status: Literal["pass", "fail", "unknown"]
    detail: str = Field(
        min_length=1, max_length=160, pattern=r"^[A-Za-z][A-Za-z .-]*\.$"
    )


# The engine publishes fixed observations; never reflect arbitrary text from a receiver.
_DETAILS = {
    "route_reached": {
        "pass": ("The local channel reached the requested agent in Stasis.",),
        "unknown": (
            "The engine stopped before originating.",
            "Waiting for the agent route.",
        ),
        "fail": (
            "Asterisk declined the local originate.",
            "The local agent route did not arrive within the time limit.",
            "The local channel did not identify the requested agent and test.",
            "The local originate could not be verified.",
        ),
    },
    "test_audio_exchanged": {
        "unknown": (
            "The agent route was not verified.",
            "The selected transport has no supported audio self-test.",
            "This ExternalMedia wire codec is not verified for the self-test.",
            "This sample rate has no supported self-test.",
            "Waiting for the audio check.",
        ),
        "pass": (
            "The engine received the ordered marker back on the selected transport.",
        ),
        "fail": (
            "The diagnostic media path could not be established.",
            "The ordered marker was absent from the returned audio.",
            "The selected transport did not return the marker in time.",
        ),
    },
    "cleanup": {
        "pass": ("Diagnostic resources were released.", "No channel was created."),
        "unknown": (
            "Asterisk could not confirm complete cleanup.",
            "Cleanup did not finish within the time limit.",
            "Waiting for cleanup.",
        ),
    },
}


class Report(Started):
    route_reached: Observation
    test_audio_exchanged: Observation
    cleanup: Observation
    finished: StrictBool

    @model_validator(mode="after")
    def fixed_details(self):
        for field, statuses in _DETAILS.items():
            value = getattr(self, field)
            if value.detail not in statuses.get(value.status, ()):
                raise ValueError("Unrecognized diagnostic evidence")
        return self


class Attestation(Strict):
    confirmed_by: str
    confirmed_at: str


class Confirmation(Strict):
    confirmation: Attestation | None


def _binding(slug):
    from api.config import _read_merged_config_dict
    from api.system import _ari_env_settings

    with _agent_reader() as db:
        row = (
            db.execute(
                "SELECT id FROM agents WHERE slug=? AND is_active=1", (slug,)
            ).fetchone()
            if db
            else None
        )
    if not row:
        return None
    target = _ari_env_settings()
    config = _read_merged_config_dict()
    if not config:
        raise Unavailable()
    transport = config.get("audio_transport", "externalmedia")
    if transport not in {"audiosocket", "externalmedia", "websocket"}:
        raise Unavailable()
    origin = [target[k] for k in ("scheme", "host", "port")]
    return {
        "id": row["id"],
        "target": origin,
        "app": stasis_app(config),
        "transport": transport,
    }


def _key(binding):
    # Only this fingerprint persists; no connection addresses or credentials are stored.
    return hashlib.sha256(
        json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _read_row(table, query, params=()):
    # These are installation-owned tables. GETs and preflight checks do not
    # create or migrate a state database just to discover the first observation.
    path = alerts._path()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise Unavailable()
    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)
    ) as db:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone():
            return None
        return db.execute(query, params).fetchone()


def confirmation(slug, *, actor=None):
    binding = _binding(slug)
    if binding is None:
        raise Missing()
    key = _key(binding)
    if actor is None:
        row = _read_row(
            "pbx_audio_confirmations",
            "SELECT confirmed_by,confirmed_at FROM pbx_audio_confirmations WHERE binding=?",
            (key,),
        )
        return {
            "confirmation": (
                {"confirmed_by": row[0], "confirmed_at": row[1]} if row else None
            )
        }
    stamp = datetime.now(timezone.utc).isoformat()
    with alerts._db() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS pbx_audio_confirmations(
                    binding TEXT PRIMARY KEY, actor_id TEXT NOT NULL, confirmed_by TEXT NOT NULL, confirmed_at TEXT NOT NULL)"""
        )
        db.execute(
            "INSERT OR REPLACE INTO pbx_audio_confirmations VALUES(?,?,?,?)",
            (key, actor.id, actor.name, stamp),
        )
    return {"confirmation": {"confirmed_by": actor.name, "confirmed_at": stamp}}


def _reservation():
    return _read_row(
        "pbx_test_reservation",
        "SELECT expires_at,run_id FROM pbx_test_reservation WHERE slot=1",
    )


def _reserve():
    with alerts._db() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS pbx_test_reservation(
            slot INTEGER PRIMARY KEY CHECK(slot=1), expires_at REAL NOT NULL, run_id TEXT, intent TEXT NOT NULL)"""
        )
        intent = secrets.token_hex(16)
        now = _now()
        cursor = db.execute(
            """INSERT INTO pbx_test_reservation(slot,expires_at,run_id,intent) VALUES(1,?,NULL,?)
            ON CONFLICT(slot) DO UPDATE SET expires_at=excluded.expires_at, run_id=NULL, intent=excluded.intent
            WHERE pbx_test_reservation.expires_at<=?""",
            (now + RESERVATION_SECONDS, intent, now),
        )
        if cursor.rowcount != 1:
            raise Busy()
        return intent


def _set_id(ident, intent, slug=None, binding=None):
    with alerts._db() as db:
        updated = db.execute(
            "UPDATE pbx_test_reservation SET run_id=? WHERE slot=1 AND intent=?",
            (ident, intent),
        )
        if updated.rowcount and binding is not None:
            db.execute("""CREATE TABLE IF NOT EXISTS pbx_test_subject(
                slot INTEGER PRIMARY KEY CHECK(slot=1), run_id TEXT NOT NULL,
                agent TEXT NOT NULL, binding TEXT NOT NULL)""")
            db.execute("INSERT OR REPLACE INTO pbx_test_subject VALUES(1,?,?,?)",
                       (ident, slug, _key(binding)))


def _finish_test(result, release):
    reservation = _reservation()
    if not reservation or reservation[1] != result.test_run_id:
        return
    with alerts._db() as db:
        if not db.execute("SELECT 1 FROM pbx_test_reservation WHERE slot=1 AND run_id=?",
                          (result.test_run_id,)).fetchone():
            return
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pbx_test_subject'").fetchone():
            db.execute("""CREATE TABLE IF NOT EXISTS pbx_last_selftest(
                slot INTEGER PRIMARY KEY CHECK(slot=1), agent TEXT NOT NULL, binding TEXT NOT NULL,
                route TEXT NOT NULL, audio TEXT NOT NULL)""")
            db.execute("""INSERT OR REPLACE INTO pbx_last_selftest
                        SELECT 1,agent,binding,?,? FROM pbx_test_subject WHERE slot=1 AND run_id=?""",
                       (result.route_reached.status, result.test_audio_exchanged.status, result.test_run_id))
        if release and result.cleanup.status == "pass":
            db.execute("DELETE FROM pbx_test_reservation WHERE slot=1 AND run_id=?", (result.test_run_id,))


def latest_test_facts():
    recorded = _read_row("pbx_last_selftest", "SELECT agent,binding,route,audio FROM pbx_last_selftest WHERE slot=1")
    if not recorded:
        return {}
    slug, fingerprint, route, audio = recorded
    binding = _binding(slug)
    if not binding or _key(binding) != fingerprint:
        return {}
    known = {"pass": True, "fail": False}
    facts = {"test_call": known.get(route)}
    transport = {"externalmedia": "rtp_from_asterisk", "audiosocket": "audiosocket_from_asterisk"}.get(binding["transport"])
    if transport:
        facts[transport] = known.get(audio)
    return facts


async def _engine_request(method, path, payload=None):
    try:
        async with asyncio.timeout(6):
            targets = await asyncio.to_thread(model_loopback_targets, path)
            if not targets:
                raise Unavailable()
            # A POST might have reached the engine even if no response arrived.
            # Send once. A second address is never a retry for this operation.
            target = targets[0]
            raw, headers = await asyncio.to_thread(
                signed_json_request, method, target, payload
            )
            async with httpx.AsyncClient(
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(5, connect=0.5),
            ) as client:
                async with client.stream(
                    method,
                    target,
                    content=raw,
                    headers={**headers, "Accept-Encoding": "identity"},
                ) as response:
                    if response.status_code == 404:
                        raise Missing()
                    if response.status_code == 409:
                        raise Busy()
                    if (
                        response.status_code != (202 if method == "POST" else 200)
                        or response.headers.get("Content-Encoding", "identity")
                        != "identity"
                    ):
                        raise Unavailable()
                    data = bytearray()
                    async for chunk in response.aiter_raw():
                        if len(chunk) + len(data) > 2048:
                            raise Unavailable()
                        data.extend(chunk)
                    return json.loads(data)
    except (OSError, TimeoutError, ValueError, httpx.HTTPError, PairingUnavailable):
        raise Unavailable() from None


async def report(ident, *, release=True):
    if not isinstance(ident, str) or not _RUN_ID.fullmatch(ident):
        raise Missing()
    raw = await _engine_request("GET", "/pbx/selftest/" + ident)
    try:
        result = Report.model_validate(raw)
    except ValueError:
        raise Unavailable() from None
    if result.test_run_id != ident:
        raise Unavailable()
    if result.finished:
        await asyncio.to_thread(_finish_test, result, release)
    return result


def _observe(ident):
    loop = asyncio.get_running_loop()
    active = _watchers.get(loop)
    if active is not None and active[0] == ident:
        return
    if active is not None:
        active[1].cancel()

    async def poll():
        try:
            async with asyncio.timeout(RESERVATION_SECONDS):
                while True:
                    await asyncio.sleep(_POLL_SECONDS)
                    reservation = await asyncio.to_thread(_reservation)
                    if not reservation or reservation[1] != ident:
                        break
                    try:
                        if (await report(ident)).finished:
                            break
                    except Missing:
                        break
                    except Unavailable:
                        continue
        except (TimeoutError, OSError, sqlite3.Error):
            pass
        finally:
            if _watchers.get(loop, (None,))[0] == ident:
                _watchers.pop(loop, None)

    _watchers[loop] = (ident, loop.create_task(poll()))


async def resume_observing_test():
    try:
        reservation = await asyncio.to_thread(_reservation)
        if reservation and isinstance(reservation[1], str) and _RUN_ID.fullmatch(reservation[1]):
            _observe(reservation[1])
    except (Unavailable, OSError, sqlite3.Error):
        pass


async def stop_observing_tests():
    active = _watchers.pop(asyncio.get_running_loop(), None)
    if active is not None:
        active[1].cancel()
        await asyncio.gather(active[1], return_exceptions=True)


async def require_available():
    reservation = await asyncio.to_thread(_reservation)
    if not reservation:
        return
    expiry, ident = reservation
    if _now() < expiry:
        raise Busy()
    if ident:
        try:
            previous = await report(ident, release=False)
        except Missing:
            return  # The engine restarted or aged out the run. Caller still proves both counts.
        if not previous.finished:
            raise Busy()


async def start(slug):
    runtime = Runtime()
    with pbx_journal.lock():
        if pbx_journal.open_run():
            raise Busy()
        binding = await asyncio.to_thread(_binding, slug)
        if binding is None:
            raise Missing()
        detection = await runtime.detect()
        if (
            detection.mode not in ("automatic", "guided_same_host")
            or detection.connection_status != "connected"
            or not detection.config_dir
            or not detection.socket_uid
            or not detection.socket_gid
        ):
            raise Unavailable()
        await pbx_setup._idle(runtime, detection)
        expected = pbx_setup._expected(
            agent_dialplan(slug, binding["app"], context=context_name(slug))
            + "\n"
            + pbx_plan._SELFTEST
        )
        state = await runtime.helper(
            detection,
            {
                "op": "read_state",
                "contexts": list(expected),
                "username": "ava",
                "proof_key": secrets.token_hex(32),
            },
        )
        source = next(
            (
                target.path
                for target in detection.targets
                if target.target == "dialplan"
            ),
            None,
        )
        if not source or not pbx_setup._verify(state.get("contexts"), expected, source):
            raise Busy()
        if binding != await asyncio.to_thread(_binding, slug):
            raise Busy()
        intent = await asyncio.to_thread(_reserve)
        raw = await _engine_request("POST", "/pbx/selftest", {"agent": slug})
        try:
            result = Started.model_validate(raw)
        except ValueError:
            raise Unavailable() from None
        await asyncio.to_thread(_set_id, result.test_run_id, intent, slug, binding)
        _observe(result.test_run_id)
        return result
