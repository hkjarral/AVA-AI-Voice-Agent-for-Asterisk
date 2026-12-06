"""Scheduled, scoped daily observations. Unknown evidence never emits a notice."""

from dataclasses import dataclass
from datetime import datetime
import math
import re

CHECKS = frozenset(
    {"engine", "pbx", "providers", "history", "extensions", "registrations"}
)
GRACE = 300
FRESHNESS = 15


@dataclass(frozen=True)
class Readings:
    observed_at: float
    scope: str
    checks: tuple[str, ...]


def slot(now, selected, zone):
    if not isinstance(selected, str) or not re.fullmatch(
        r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", selected
    ):
        return None
    local = datetime.fromtimestamp(now, zone)
    civil = local.replace(
        tzinfo=None,
        hour=int(selected[:2]),
        minute=int(selected[3:]),
        second=0,
        microsecond=0,
    )
    candidates = set()
    for fold in (0, 1):
        stamp = civil.replace(tzinfo=zone, fold=fold).timestamp()
        if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == civil:
            candidates.add(stamp)
    if not candidates:
        return None
    # First occurrence only: the repeated fall-back hour is not a second slot.
    return local.date().isoformat() if 0 <= now - min(candidates) < GRACE else None


def scope_current(scope):
    try:
        return _scope()[0] == scope
    except Exception:
        return False


def emit(db, readings, *, now, policy):
    from api.calls import _get_server_timezone
    from services import (
        chat_alert_conditions as rules,
        chat_alert_evaluator as evaluator,
        chat_alert_sources as sources,
    )

    zone = _get_server_timezone()
    day_start = (
        datetime.fromtimestamp(now, zone)
        .replace(hour=0, minute=0, second=0, microsecond=0)
        .timestamp()
    )
    db.execute(
        "UPDATE alerts SET state='resolved',resolution_reason='daily_information_expired' WHERE kind='daily_all_is_well' AND state!='resolved' AND first_seen<?",
        (day_start,),
    )
    _line_verification(db, now, policy, zone)
    if (
        policy is None
        or not policy["enabled"].get("daily_all_is_well")
        or readings is None
    ):
        return
    day = slot(now, policy.get("daily_time"), zone)
    if (
        day is None
        or not math.isfinite(readings.observed_at)
        or not 0 <= now - readings.observed_at <= FRESHNESS
        or set(readings.checks) != CHECKS
        or not scope_current(readings.scope)
    ):
        return
    # Runs AFTER other new readings/episodes in this same IMMEDIATE transaction.
    # Acknowledged incidents and disabled rules' unresolved incidents still count.
    if db.execute(
        "SELECT 1 FROM alerts WHERE state!='resolved' AND kind IN ('provider_down','phone_line_down','agent_failing','extension_offline','caller_waiting') AND severity IN ('warning','danger') LIMIT 1"
    ).fetchone():
        return
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_alert_daily_days(day TEXT PRIMARY KEY,alert_id TEXT UNIQUE,checked REAL NOT NULL)"
    )
    if db.execute("SELECT 1 FROM chat_alert_daily_days WHERE day=?", (day,)).fetchone():
        return
    if db.execute("SELECT count(*) FROM chat_alert_daily_days").fetchone()[0] >= 50000:
        return
    key = db.execute(
        "SELECT value FROM chat_alert_meta WHERE name='private_key'"
    ).fetchone()[0]
    subject = sources.reference(key, "daily", day)
    signal = rules.Daily(
        subject=subject,
        observed_at=readings.observed_at,
        known=True,
        due=True,
        states=("good",) * len(CHECKS),
        open_alerts=0,
    )
    evaluator._apply_one(db, sources.Observation(signal, "scheduled_daily"), now, None)
    row = db.execute(
        "SELECT id FROM alerts WHERE kind='daily_all_is_well' AND subject=?", (subject,)
    ).fetchone()
    if row:
        db.execute(
            "INSERT INTO chat_alert_daily_days VALUES(?,?,?)", (day, row[0], now)
        )
        db.execute(
            "UPDATE alerts SET summary=?,detail=? WHERE id=?",
            (
                "Daily checks passed",
                "At the recorded check time, fresh evidence covered the engine and PBX, selected transfer extensions, applicable outbound registrations, and in-scope provider serviceability. No unresolved relevant alerts were observed. This is not a test of calls, carrier service or systems outside that scope.",
                row[0],
            ),
        )


@dataclass(frozen=True)
class Inputs:
    scope: str
    config_hash: str
    cfg: dict
    routes: tuple[str, ...]
    history_known: bool
    registrations: tuple[float, tuple[str, ...]] | None


def _scope():
    import hashlib, json
    import settings
    from src.config import load_config
    from services.agent_writes import _agent_reader
    from pathlib import Path
    import stat

    for path in (Path(settings.CONFIG_PATH), Path(settings.LOCAL_CONFIG_PATH)):
        if path.exists():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > 2 * 1024 * 1024:
                raise ValueError("configuration unavailable")
    cfg = load_config(settings.CONFIG_PATH).model_dump()
    encoded = json.dumps(cfg, sort_keys=True, default=str)
    config_hash = hashlib.sha256(encoded.encode()).hexdigest()[:16]
    with _agent_reader() as db:
        if db is None:
            raise ValueError("roster unavailable")
        rows = db.execute(
            """SELECT CASE WHEN typeof(slug)='text' AND length(slug) BETWEEN 1 AND 128 THEN slug END,
              CASE WHEN typeof(provider)='text' AND length(provider)<=128 THEN provider END,
              CASE WHEN extra_json IS NULL OR extra_json='' THEN '{}'
                   WHEN typeof(extra_json)='text' AND length(extra_json)<=65536 THEN extra_json END
              FROM agents WHERE is_active=1 ORDER BY slug LIMIT 501"""
        ).fetchall()
    if not rows or len(rows) > 500:
        raise ValueError("roster unavailable")
    bindings = []
    routes = {cfg.get("active_pipeline") or cfg.get("default_provider")}
    for slug, provider, raw in rows:
        if slug is None or provider is None:
            raise ValueError("invalid roster")
        extra = json.loads(raw)
        if not isinstance(extra, dict):
            raise ValueError("invalid route")
        # Per-agent model/provider overrides lack a matching serviceability receipt.
        if any(
            field in extra
            for field in (
                "model",
                "llm_model",
                "chat_model",
                "provider_overrides",
                "provider_config",
                "providers",
                "llm",
                "stt",
                "tts",
            )
        ):
            raise ValueError("unsupported override")
        if any(
            extra.get(field) is True
            for field in ("disable_stt", "disable_llm", "disable_tts")
        ):
            raise ValueError("disabled component")
        route = (
            extra.get("pipeline")
            or provider
            or cfg.get("active_pipeline")
            or cfg.get("default_provider")
        )
        if not isinstance(route, str) or not route:
            raise ValueError("missing route")
        routes.add(route)
        bindings.append((slug, route))
    if not all(isinstance(route, str) and route for route in routes):
        raise ValueError("missing route")
    scope = hashlib.sha256(
        json.dumps([encoded, bindings], sort_keys=True).encode()
    ).hexdigest()
    return scope, config_hash, cfg, tuple(sorted(routes))


def _history(now, policy):
    import os, json, sqlite3
    from pathlib import Path
    from services.chat_report_events import _reader
    from services.config_writers import history_incomplete
    from src.core.call_history import ordinary_call_predicate

    if (
        os.getenv("CALL_HISTORY_ENABLED", "true").lower() not in {"1", "true", "yes"}
        or history_incomplete()
    ):
        return False
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    try:
        with _reader(path) as db:
            if db is None:
                return False
            cutoff = now - policy["thresholds"]["failure_window"]
            rows = db.execute(
                f"""SELECT start_time,end_time,outcome,
              CASE WHEN length(diagnostics_snapshot)<=65536 THEN diagnostics_snapshot END
              FROM call_records WHERE {ordinary_call_predicate(db)} AND julianday(end_time)>=julianday(?,'unixepoch')
              ORDER BY end_time DESC,id LIMIT 501""",
                (cutoff,),
            ).fetchall()
        if not rows or len(rows) > 500:
            return False
        for start, end, outcome, raw in rows:
            a = datetime.fromisoformat(start.replace("Z", "+00:00"))
            b = datetime.fromisoformat(end.replace("Z", "+00:00"))
            if (
                a.tzinfo is None
                or b.tzinfo is None
                or not 0 <= a.timestamp() <= b.timestamp() <= now
            ):
                return False
            decoded = json.loads(raw or "{}")
            if not isinstance(decoded, dict):
                return False
            stages = decoded.get("stage_events")
            if (
                outcome not in {"completed", "transferred"}
                or not isinstance(stages, dict)
                or stages.get("v") != 1
                or not stages.get("events")
                or stages.get("errors")
            ):
                return False
            from src.core.call_stages import compute_stages

            computed = compute_stages(
                {
                    "start_time": start,
                    "end_time": end,
                    "outcome": outcome,
                    "diagnostics_snapshot": raw,
                }
            )
            if not any(
                stage.status == "ok" and stage.at_ms is not None for stage in computed
            ):
                return False
            if any(
                stage.status == "failed" and stage.name != "transfer"
                for stage in computed
            ):
                return False
        return True
    except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        return False


def _inputs(now, policy):
    import sqlite3
    from services import pbx_commands, alerts
    from services.chat_report_events import _reader

    scope, config_hash, cfg, routes = _scope()
    registrations = None
    if policy.get("registration_reads") and policy["enabled"].get("phone_line_down"):
        try:
            with _reader(alerts._path()) as db:
                row = (
                    db.execute(
                        "SELECT sample FROM registration_poll WHERE id=1"
                    ).fetchone()
                    if db is not None
                    else None
                )
            if row and row[0]:
                sample = pbx_commands.RegistrationObservation.model_validate_json(
                    row[0]
                )
                if sample.coverage == "known":
                    registrations = (
                        sample.observed_at,
                        tuple(r.status for r in sample.registrations),
                    )
        except (sqlite3.Error, OSError, ValueError):
            pass
    return Inputs(scope, config_hash, cfg, routes, _history(now, policy), registrations)


def _stamp(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.timestamp() if date.tzinfo is not None else None
    except (AttributeError, ValueError, OverflowError):
        return None


def _fresh(component, now):
    stamp = _stamp(component.get("updated_at"))
    return (
        component.get("state") == "ready"
        and component.get("freshness") == "fresh"
        and stamp is not None
        and 0 <= now - stamp <= FRESHNESS
    )


def _local_ready(block, live, now):
    from urllib.parse import urlsplit

    component = (live.get("components") or {}).get("local_ai_server") or {}
    if not _fresh(component, now):
        return False
    details = component.get("details") or {}
    selected = (details.get("probe") or {}).get("selected")
    expected = block.get("base_url") or block.get("ws_url") or "ws://127.0.0.1:8765"
    if not isinstance(selected, str) or urlsplit(selected) != urlsplit(expected):
        return False
    if (
        details.get("mock_models") is not False
        or details.get("runtime_mode") != "full"
        or details.get("degraded") is not False
    ):
        return False
    models = details.get("models") or {}
    if any(
        not isinstance(models.get(role), dict)
        or models[role].get("loaded") is not True
        or not isinstance(models[role].get("path"), str)
        or not models[role]["path"]
        for role in ("stt", "llm", "tts")
    ):
        return False
    # These status implementations assert actual loaded objects. Remote Kokoro
    # API's loaded=True merely means URL-present and is deliberately excluded.
    return models["stt"].get("backend") in {
        "vosk",
        "sherpa",
        "tone",
        "faster_whisper",
        "whisper_cpp",
    } and models["tts"].get("backend") in {"piper", "melotts", "matcha", "silero"}


def assess(*, now, live, pbx, inputs, policy, targets):
    from src.config.provider_instances import provider_kind

    if inputs is None or pbx is None or not inputs.history_known or not inputs.routes:
        return None
    if (
        pbx.coverage.state != "known"
        or pbx.observed_at is None
        or not 0 <= now - pbx.observed_at <= FRESHNESS
        or not 0 <= now - pbx.coverage.since <= FRESHNESS
        or pbx.live_channels is None
        or pbx.queued_callers is None
    ):
        return None
    if targets is None:
        return None
    required = {
        "agent_failing",
        "caller_waiting",
    }
    if targets or policy.get("selected_extensions"):
        required.add("extension_offline")
    if any(policy["enabled"].get(kind) is not True for kind in required):
        return None
    wait_hold = (policy.get("thresholds") or {}).get("wait_hold", 60)
    if any(
        queue.wait_seconds is None or queue.wait_seconds >= wait_hold
        for queue in pbx.queues
    ):
        return None
    available = {"/".join(identity) for identity in targets}
    selected = set(policy.get("selected_extensions", ())) or available
    if not selected <= available:
        return None
    lookup = {"/".join((e.technology, e.resource)): e for e in pbx.endpoints}
    if any(
        ident not in lookup or lookup[ident].state != "online" for ident in selected
    ):
        return None
    if not policy.get("registration_reads") or not policy["enabled"].get(
        "phone_line_down"
    ):
        return None
    registrations = inputs.registrations
    if (
        not registrations
        or not 0 <= now - registrations[0] <= FRESHNESS
        or not registrations[1]
        or any(status != "registered" for status in registrations[1])
    ):
        return None
    engine = (live.get("components") or {}).get("ai_engine") or {}
    details = engine.get("details") or {}
    if (
        not _fresh(engine, now)
        or details.get("ari_connected") is not True
        or details.get("config_hash") != inputs.config_hash
    ):
        return None
    stamps = [
        pbx.observed_at,
        pbx.coverage.since,
        registrations[0],
        _stamp(engine.get("updated_at")),
    ]
    for name in inputs.routes:
        block = (inputs.cfg.get("providers") or {}).get(name)
        if not isinstance(block, dict) or block.get("enabled", True) is not True:
            return None
        if ((details.get("providers") or {}).get(name) or {}).get("ready") is not True:
            return None
        kind = provider_kind(name, block)
        if kind == "local":
            if not _local_ready(block, live, now):
                return None
            stamps.append(
                _stamp(live["components"]["local_ai_server"].get("updated_at"))
            )
        elif kind == "openai_realtime" and block.get("api_version", "ga") == "ga":
            # Existing explicit full Realtime session receipt only. No probe is
            # launched here; credential/model-list checks for other kinds do not qualify.
            from services.chat_engine_health import receipt

            try:
                checked = receipt(name, inputs.cfg)
            except Exception:
                return None
            if checked is None or not 0 <= now - checked <= FRESHNESS:
                return None
            stamps.append(checked)
        else:
            return None
    return Readings(min(stamps), inputs.scope, tuple(sorted(CHECKS)))


# An unfinished local read keeps admission until its actual worker exits.
import threading

_io = threading.BoundedSemaphore(1)


async def collect(*, now, policy, pbx, targets, clock=None):
    import asyncio
    from api.live_status import status_hub
    from api.calls import _get_server_timezone

    if (
        not policy
        or not policy["enabled"].get("daily_all_is_well")
        or slot(now, policy.get("daily_time"), _get_server_timezone()) is None
    ):
        return None
    if not _io.acquire(blocking=False):
        return None

    def worker():
        try:
            return _inputs(now, policy)
        finally:
            _io.release()

    try:
        pending = asyncio.create_task(asyncio.to_thread(worker))
        pending.add_done_callback(
            lambda task: task.exception() if not task.cancelled() else None
        )
        inputs = await asyncio.wait_for(asyncio.shield(pending), 3)
        live = (
            await status_hub.snapshot()
        )  # cached production status; no health/provider probe
        return assess(
            now=clock() if clock is not None else now,
            live=live,
            pbx=pbx,
            inputs=inputs,
            policy=policy,
            targets=targets,
        )
    except Exception:
        return None


def status(*, now=None, db=None):
    """Read why a daily notice is withheld; a single healthy source is no all-clear."""
    import time, json, sqlite3
    from services import alerts, pbx_commands, pbx_registration_monitor
    from services.chat_report_events import _reader
    from services.chat_alert_sources import reference

    from contextlib import nullcontext

    stamp = float(time.time() if now is None else now)
    unknown = {
        "state": "withheld",
        "reason": "line_evidence_unknown",
        "message": "Daily checks are withheld until current phone-line evidence can be verified.",
    }
    if not pbx_commands.registration_reads_enabled():
        return {
            "state": "withheld",
            "reason": "line_checks_disabled",
            "message": "Daily checks are withheld while local phone-line checks are disabled. Enable them to verify the outgoing line.",
        }
    try:
        with nullcontext(db) if db is not None else _reader(alerts._path()) as db:
            if db is None:
                return unknown
            row = db.execute(
                "SELECT sample FROM registration_poll WHERE id=1"
            ).fetchone()
            key = db.execute(
                "SELECT value FROM chat_alert_meta WHERE name='private_key'"
            ).fetchone()
            if not row or not row[0] or not key or not isinstance(key[0], bytes):
                return unknown
            sample = pbx_commands.RegistrationObservation.model_validate_json(row[0])
            if (
                sample.coverage != "known"
                or not stamp - pbx_registration_monitor.MAX_AGE
                <= sample.observed_at
                <= stamp
                or not sample.registrations
            ):
                return unknown
            if any(r.status == "stopped" for r in sample.registrations):
                return unknown
            bad = [
                r
                for r in sample.registrations
                if r.status in {"unregistered", "rejected"}
            ]
            if not bad:
                return {
                    "state": "checking",
                    "reason": "other_checks_required",
                    "message": "The outgoing line check is current. A daily notice still requires fresh evidence for every applicable check.",
                }
            unseen = False
            for line in bad:
                subject = reference(key[0], "trunk", line.registration_id)
                prior = db.execute(
                    "SELECT memory FROM chat_alert_rule_memory WHERE kind='phone_line_down' AND subject=?",
                    (subject,),
                ).fetchone()
                if not prior:
                    return unknown
                memory = json.loads(prior[0])
                if (
                    memory.get("last_sample") != sample.observed_at
                    or memory.get("unknown_since") is not None
                ):
                    return unknown
                seen = db.execute(
                    "SELECT value FROM chat_alert_meta WHERE name=?",
                    ("line_seen:" + subject,),
                ).fetchone()
                if not seen and not memory.get("was_online"):
                    unseen = True
            if unseen:
                line = (
                    "The main phone line has"
                    if len(sample.registrations) == 1
                    else "One or more phone lines have"
                )
                return {
                    "state": "withheld",
                    "reason": "line_not_seen_working",
                    "message": line
                    + " not been seen working since AVA started. Daily checks are withheld; check the line in Asterisk. AVA has not measured incoming calls.",
                }
            return {
                "state": "withheld",
                "reason": "line_not_currently_working",
                "message": "The outgoing phone-line check is not currently passing. Daily checks are withheld; check the line in Asterisk.",
            }
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, KeyError):
        return unknown


def _verification_event(db, *, now, key, state, main, subject):
    from services import alerts, chat_alert_evaluator, chat_alert_facts

    if (
        db.execute("SELECT count(*) FROM chat_alert_transitions").fetchone()[0]
        >= chat_alert_evaluator.MAX_TRANSITIONS
    ):
        return None
    alerts._episode(db, "daily_all_is_well", subject, True, now)
    row = db.execute(
        "SELECT id FROM alerts WHERE kind='daily_all_is_well' AND subject=? AND state!='resolved'",
        (subject,),
    ).fetchone()
    facts = chat_alert_facts.Verification(
        kind="line_verification", state=state, main=main, key=key
    )
    db.execute(
        "UPDATE alerts SET summary=?,detail=? WHERE id=?",
        (
            (
                "Line not verified"
                if state == "unverified"
                else "Phone-line check passing"
            ),
            "Current outgoing registration checks only; incoming call service is not verified.",
            row[0],
        ),
    )
    db.execute(
        "INSERT OR IGNORE INTO chat_alert_transitions(alert_id,phase,at,facts) VALUES(?,'notice',?,?)",
        (row[0], now, facts.model_dump_json()),
    )
    return row[0]


def _line_verification(db, now, policy, zone):
    """Prospective exact-line verification; never manufacture an outage episode."""
    import hashlib, json, sqlite3
    from services import pbx_commands, pbx_registration_monitor as monitor

    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_daily_line_recovery(key TEXT PRIMARY KEY,targets TEXT NOT NULL,created REAL NOT NULL,good_since REAL,last_sample REAL,verified REAL)"
    )
    if policy is None:
        return
    enabled = bool(policy["enabled"].get("daily_all_is_well"))
    sample = None
    try:
        row = db.execute("SELECT sample FROM registration_poll WHERE id=1").fetchone()
        candidate = pbx_commands.RegistrationObservation.model_validate_json(row[0])
        if (
            policy.get("registration_reads")
            and policy["enabled"].get("phone_line_down")
            and candidate.coverage == "known"
            and 0 <= now - candidate.observed_at <= monitor.MAX_AGE
            and candidate.registrations
        ):
            sample = candidate
    except (ValueError, TypeError, IndexError, sqlite3.Error):
        pass
    for row in db.execute(
        "SELECT * FROM chat_daily_line_recovery WHERE verified IS NULL ORDER BY created LIMIT 500"
    ).fetchall():
        key, raw, created, good_since, last_sample, _ = row
        targets = set(json.loads(raw))
        current = (
            {r.registration_id: r.status for r in sample.registrations}
            if sample
            else {}
        )
        if (
            not sample
            or sample.observed_at < created
            or not targets
            or any(current.get(t) != "registered" for t in targets)
        ):
            db.execute(
                "UPDATE chat_daily_line_recovery SET good_since=NULL,last_sample=NULL WHERE key=?",
                (key,),
            )
            continue
        stamp = sample.observed_at
        if last_sample is not None and stamp <= last_sample:
            continue
        if (
            good_since is None
            or last_sample is None
            or stamp - last_sample > monitor.MAX_AGE
        ):
            good_since = stamp
        db.execute(
            "UPDATE chat_daily_line_recovery SET good_since=?,last_sample=? WHERE key=?",
            (good_since, stamp, key),
        )
        if stamp - good_since >= policy["thresholds"]["recovery_hold"]:
            db.execute(
                "UPDATE chat_daily_line_recovery SET verified=? WHERE key=?", (now, key)
            )
            if enabled:
                _verification_event(
                    db,
                    now=now,
                    key=key,
                    state="working",
                    main=len(targets) == 1,
                    subject="verification-working:" + key,
                )
    day = slot(now, policy.get("daily_time"), zone)
    if (
        not enabled
        or day is None
        or sample is None
        or status(now=now, db=db).get("reason") != "line_not_seen_working"
    ):
        return
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_alert_daily_days(day TEXT PRIMARY KEY,alert_id TEXT UNIQUE,checked REAL NOT NULL)"
    )
    if db.execute("SELECT 1 FROM chat_alert_daily_days WHERE day=?", (day,)).fetchone():
        return
    if db.execute("SELECT count(*) FROM chat_alert_daily_days").fetchone()[0] >= 50000:
        return
    targets = sorted(r.registration_id for r in sample.registrations)
    key = hashlib.sha256(json.dumps(targets).encode()).hexdigest()
    if not db.execute(
        "SELECT 1 FROM chat_daily_line_recovery WHERE key=?", (key,)
    ).fetchone():
        if (
            db.execute("SELECT count(*) FROM chat_daily_line_recovery").fetchone()[0]
            >= 500
        ):
            return
        db.execute(
            "INSERT INTO chat_daily_line_recovery(key,targets,created) VALUES(?,?,?)",
            (key, json.dumps(targets), sample.observed_at),
        )
    alert = _verification_event(
        db,
        now=now,
        key=key,
        state="unverified",
        main=len(targets) == 1,
        subject="verification-unseen:" + day + ":" + key,
    )
    if alert:
        db.execute("INSERT INTO chat_alert_daily_days VALUES(?,?,?)", (day, alert, now))
