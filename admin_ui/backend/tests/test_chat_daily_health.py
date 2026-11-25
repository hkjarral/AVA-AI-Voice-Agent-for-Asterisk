"""Synthetic scheduled checks; real settings/evaluator/alert transactions."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import pytest
from services import chat_daily_health as daily
from services import (
    alerts,
    chat_alert_evaluator as evaluator,
    chat_alert_sources as sources,
)
from services import chat_alert_settings as settings, account_audit
from services.accounts import AccountStore
from services.principal import Principal

NOW = datetime(2026, 11, 20, 9, 0, 10, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def site(tmp_path, monkeypatch):
    root = tmp_path / "state"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setenv("TZ", "UTC")
    import auth

    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = AccountStore()
    user = store.create("operator", "synthetic-password", "admin")
    actor = Principal("user", user.id, user.username, user.capabilities, True)
    monkeypatch.setattr(settings, "eligible_extensions", lambda: [])
    return actor


def enable(actor):
    value = settings.read()
    value.pop("version")
    value["enabled"]["daily_all_is_well"] = True
    value["daily_time"] = "09:00"
    settings.configure(value, expected=1, actor=actor)
    return settings.read()


def good(now=NOW):
    return daily.Readings(
        observed_at=now,
        scope="opaque-current-scope",
        checks=("engine", "pbx", "providers", "history", "extensions", "registrations"),
    )


def test_selected_time_validation_default_on_and_audited_roundtrip(site):
    initial = settings.read()
    assert initial["enabled"]["daily_all_is_well"] and initial["daily_time"] == "09:00"
    saved = enable(site)
    assert saved["daily_time"] == "09:00" and settings.view()["daily_timezone"] == "UTC"
    assert settings.read()["daily_time"] == "09:00"
    for invalid in ("9:00", "24:00", "12:60", "private text", ""):
        value = settings.read()
        value.pop("version")
        value["daily_time"] = invalid
        with pytest.raises(ValueError):
            settings.Policy.model_validate(value)


def test_dst_skip_missing_slot_and_first_repeated_slot_only():
    zone = ZoneInfo("America/New_York")
    spring = datetime.fromisoformat("2026-03-08T03:00:00-04:00").timestamp()
    assert daily.slot(spring, "02:30", zone) is None
    first = datetime.fromisoformat("2026-11-01T01:30:10-04:00").timestamp()
    second = datetime.fromisoformat("2026-11-01T01:30:10-05:00").timestamp()
    assert daily.slot(first, "01:30", zone) == "2026-11-01"
    assert daily.slot(second, "01:30", zone) is None
    assert daily.slot(NOW + 301, "09:00", ZoneInfo("UTC")) is None
    assert daily.slot(NOW - 20, "09:00", ZoneInfo("UTC")) is None


def test_daily_one_per_date_across_concurrent_workers_and_restart(site, monkeypatch):
    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    batch = sources.Batch((), daily=good())
    with ThreadPoolExecutor(4) as pool:
        list(
            pool.map(lambda _: evaluator.apply(batch, now=NOW, policy=policy), range(4))
        )
    evaluator.apply(batch, now=NOW + 1, policy=policy)
    assert [t["phase"] for t in evaluator.transitions()] == ["opened"]
    tomorrow = NOW + 86400
    evaluator.apply(
        sources.Batch((), daily=good(tomorrow)), now=tomorrow, policy=policy
    )
    assert [t["phase"] for t in evaluator.transitions()] == ["opened", "opened"]
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM alerts WHERE kind='daily_all_is_well'"
            ).fetchone()[0]
            == 2
        )


def test_after_other_alerts_transactional_gate_includes_acknowledged_and_disabled(
    site, monkeypatch
):
    from services.chat_alert_conditions import Waiter

    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    callback = sources.Observation(
        Waiter(
            known=True,
            observed_at=NOW,
            subject="call:opaque",
            reason="no_destination_configured",
        ),
        "fixture",
    )
    evaluator.apply(sources.Batch((callback,), daily=good()), now=NOW, policy=policy)
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM alerts WHERE kind='daily_all_is_well'"
            ).fetchone()[0]
            == 0
        )
        db.execute("UPDATE alerts SET state='acknowledged'")
    evaluator.apply(sources.Batch((), daily=good(NOW + 1)), now=NOW + 1, policy=policy)
    assert len(evaluator.transitions()) == 1


@pytest.mark.parametrize(
    "change",
    [{"observed_at": NOW - 16}, {"observed_at": NOW + 1}, {"checks": ("engine",)}],
)
def test_stale_future_or_incomplete_health_never_emits(site, monkeypatch, change):
    from dataclasses import replace

    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    evaluator.apply(
        sources.Batch((), daily=replace(good(), **change)), now=NOW, policy=policy
    )
    assert evaluator.transitions() == []


def test_disabled_changed_policy_or_changed_scope_never_emits(site, monkeypatch):
    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: False)
    evaluator.apply(sources.Batch((), daily=good()), now=NOW, policy=policy)
    assert evaluator.transitions() == []
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    current = {**policy, "enabled": {**policy["enabled"], "daily_all_is_well": False}}
    version = current.pop("version")
    settings.configure(current, expected=version, actor=site)
    evaluator.apply(sources.Batch((), daily=good()), now=NOW, policy=policy)
    assert evaluator.transitions() == []


@pytest.mark.asyncio
async def test_real_scheduled_evaluator_consumes_health_after_collection(
    site, monkeypatch
):
    enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    from unittest.mock import AsyncMock

    monkeypatch.setattr(
        sources, "collect", AsyncMock(return_value=sources.Batch((), daily=good()))
    )
    await evaluator.evaluate(now=NOW)
    assert len(evaluator.transitions()) == 1


def evidence():
    from services.pbx_state import PBXState
    from datetime import datetime, timezone

    stamp = datetime.fromtimestamp(NOW, timezone.utc).isoformat()
    live = {
        "components": {
            "ai_engine": {
                "state": "ready",
                "freshness": "fresh",
                "updated_at": stamp,
                "details": {
                    "ari_connected": True,
                    "config_hash": "synthetic-config",
                    "providers": {"local": {"ready": True}},
                },
            },
            "local_ai_server": {
                "state": "ready",
                "freshness": "fresh",
                "updated_at": stamp,
                "details": {
                    "runtime_mode": "full",
                    "mock_models": False,
                    "degraded": False,
                    "probe": {"selected": "ws://127.0.0.1:8765"},
                    "models": {
                        "stt": {
                            "loaded": True,
                            "backend": "vosk",
                            "path": "synthetic-stt",
                        },
                        "llm": {"loaded": True, "path": "synthetic-llm"},
                        "tts": {
                            "loaded": True,
                            "backend": "piper",
                            "path": "synthetic-tts",
                        },
                    },
                },
            },
        }
    }
    pbx = PBXState(
        observed_at=NOW,
        coverage={"state": "known", "since": NOW},
        live_channels=0,
        queued_callers=0,
        endpoints=[
            {"technology": "PJSIP", "resource": "100", "state": "online", "since": NOW}
        ],
    )
    inputs = daily.Inputs(
        scope="opaque",
        config_hash="synthetic-config",
        cfg={
            "providers": {
                "local": {
                    "type": "local",
                    "enabled": True,
                    "ws_url": "ws://127.0.0.1:8765",
                }
            }
        },
        routes=("local",),
        history_known=True,
        registrations=(NOW, ("registered",)),
    )
    policy = {
        "registration_reads": True,
        "enabled": {
            "phone_line_down": True,
            "agent_failing": True,
            "unanswered_transfer": True,
            "caller_waiting": True,
            "callback_requested": True,
            "extension_offline": True,
        },
        "selected_extensions": ["PJSIP/100"],
    }
    return live, pbx, inputs, policy


def test_fresh_positive_local_runtime_evidence_not_idle_absence():
    live, pbx, inputs, policy = evidence()
    reading = daily.assess(
        now=NOW,
        live=live,
        pbx=pbx,
        inputs=inputs,
        policy=policy,
        targets={("PJSIP", "100")},
    )
    assert reading is not None and set(reading.checks) == daily.CHECKS


@pytest.mark.parametrize(
    "problem",
    [
        "engine_stale",
        "engine_missing",
        "engine_disabled",
        "ari_missing",
        "hash_old",
        "models_missing",
        "models_mock",
        "model_not_loaded",
        "model_config_only",
        "wrong_endpoint",
        "local_stale",
        "history_unknown",
        "registration_disabled",
        "registration_old",
        "registration_empty",
        "registration_bad",
        "extension_missing",
        "extension_offline",
        "pbx_unknown",
        "provider_disabled",
        "provider_missing",
    ],
)
def test_missing_uncertain_config_only_and_stale_evidence_withhold(problem):
    from dataclasses import replace

    live, pbx, inputs, policy = evidence()
    targets = {("PJSIP", "100")}
    engine = live["components"]["ai_engine"]
    local = live["components"]["local_ai_server"]
    if problem == "engine_stale":
        engine["updated_at"] = "1970-01-01T00:00:00+00:00"
    if problem == "engine_missing":
        live["components"].pop("ai_engine")
    if problem == "engine_disabled":
        engine["state"] = "disabled"
    if problem == "ari_missing":
        engine["details"].pop("ari_connected")
    if problem == "hash_old":
        engine["details"]["config_hash"] = "old"
    if problem == "models_missing":
        local["details"]["models"] = {}
    if problem == "models_mock":
        local["details"]["mock_models"] = True
    if problem == "model_not_loaded":
        local["details"]["models"]["llm"]["loaded"] = False
    if problem == "model_config_only":
        local["details"]["models"]["tts"]["backend"] = "kokoro"
    if problem == "wrong_endpoint":
        local["details"]["probe"]["selected"] = "ws://127.0.0.2:8765"
    if problem == "local_stale":
        local["freshness"] = "stale"
    if problem == "history_unknown":
        inputs = replace(inputs, history_known=False)
    if problem == "registration_disabled":
        policy["registration_reads"] = False
    if problem == "registration_old":
        inputs = replace(inputs, registrations=(NOW - 16, ("registered",)))
    if problem == "registration_empty":
        inputs = replace(inputs, registrations=(NOW, ()))
    if problem == "registration_bad":
        inputs = replace(inputs, registrations=(NOW, ("unregistered",)))
    if problem == "extension_missing":
        pbx = pbx.model_copy(update={"endpoints": []})
    if problem == "extension_offline":
        pbx = pbx.model_copy(
            update={
                "endpoints": [pbx.endpoints[0].model_copy(update={"state": "offline"})]
            }
        )
    if problem == "pbx_unknown":
        pbx = pbx.model_copy(
            update={"coverage": pbx.coverage.model_copy(update={"state": "unknown"})}
        )
    if problem == "provider_disabled":
        inputs.cfg["providers"]["local"]["enabled"] = False
    if problem == "provider_missing":
        inputs.cfg["providers"].pop("local")
    assert (
        daily.assess(
            now=NOW, live=live, pbx=pbx, inputs=inputs, policy=policy, targets=targets
        )
        is None
    )


def test_cloud_config_ready_and_old_pipeline_results_never_mean_serviceability():
    from dataclasses import replace

    live, pbx, inputs, policy = evidence()
    cloud = replace(
        inputs,
        cfg={"providers": {"cloud": {"type": "deepgram", "enabled": True}}},
        routes=("cloud",),
    )
    live["components"]["ai_engine"]["details"]["providers"] = {"cloud": {"ready": True}}
    assert (
        daily.assess(
            now=NOW,
            live=live,
            pbx=pbx,
            inputs=cloud,
            policy=policy,
            targets={("PJSIP", "100")},
        )
        is None
    )
    pipeline = replace(
        inputs,
        cfg={"pipelines": {"pipe": {"stt": "local", "llm": "local", "tts": "local"}}},
        routes=("pipe",),
    )
    live["components"]["ai_engine"]["details"]["pipelines"] = {
        "pipe": {"valid": True, "healthy": True}
    }
    assert (
        daily.assess(
            now=NOW,
            live=live,
            pbx=pbx,
            inputs=pipeline,
            policy=policy,
            targets={("PJSIP", "100")},
        )
        is None
    )


@pytest.mark.asyncio
async def test_full_cached_production_sources_to_real_daily_evaluator(
    site, tmp_path, monkeypatch
):
    import json
    import settings as paths
    from agents_store import AgentsStore
    from src.core.call_history import CallHistoryStore, CallRecord
    from services import pbx_registration_monitor as registrations, pbx_commands
    from api import live_status
    from services.status_hub import StatusHub
    from unittest.mock import AsyncMock

    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "synthetic")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "synthetic")
    config = tmp_path / "ai-agent.yaml"
    local = tmp_path / "ai-agent.local.yaml"
    env = tmp_path / ".env"
    config.write_text("""asterisk:
  host: 127.0.0.1
  username: synthetic
  password: synthetic
  app_name: synthetic
  port: 8088
default_provider: local
providers:
  local:
    type: local
    enabled: true
    ws_url: ws://127.0.0.1:8765
""")
    local.write_text("{}")
    env.write_text("")
    monkeypatch.setattr(paths, "CONFIG_PATH", str(config))
    monkeypatch.setattr(paths, "LOCAL_CONFIG_PATH", str(local))
    monkeypatch.setattr(paths, "ENV_PATH", str(env))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "calls.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    with AgentsStore() as db:
        db.create(
            slug="desk",
            display_name="Desk",
            provider="local",
            prompt="Synthetic",
            greeting="Hello",
            tools_json="[]",
        )
    history = CallHistoryStore(str(tmp_path / "calls.db"))
    assert await history.save(
        CallRecord(
            call_id="synthetic-success",
            caller_number="+15555550123",
            context_name="desk",
            routing_method="ai_agent",
            start_time=datetime.fromtimestamp(NOW - 20, timezone.utc),
            end_time=datetime.fromtimestamp(NOW - 10, timezone.utc),
            outcome="completed",
            diagnostics_snapshot={
                "stage_events": {
                    "v": 1,
                    "events": {
                        "greeting_audio_first_sent": {"at_ms": 10, "source": "engine"}
                    },
                }
            },
        )
    )
    # Real historical pending work must not veto a fresh scoped daily observation.
    from types import SimpleNamespace
    from src.core import callback_requests
    old_call = CallRecord(
        call_id="historical-pending", context_name="desk", routing_method="ai_agent",
        start_time=datetime.fromtimestamp(NOW-1000,timezone.utc),
        end_time=datetime.fromtimestamp(NOW-900,timezone.utc),
        diagnostics_snapshot={"stage_events":{"v":1,"events":{},"transfer":{"observations":[
            {"kind":"attended_transfer","attempt":1,"state":"requested"},
            {"kind":"attended_transfer","attempt":1,"state":"failed","outcome":"unanswered","source":"engine"}]}}},
    )
    pending=callback_requests.queued(SimpleNamespace(call_id=old_call.call_id,history_record_id=old_call.id,context_name="desk"),
        {"reason":"Synthetic callback"},now=datetime.fromtimestamp(NOW-900,timezone.utc).isoformat())
    assert await history.save(old_call,callback_request=pending)
    value = settings.read()
    value.pop("version")
    value.update(daily_time="09:00", registration_reads=True)
    value["enabled"].update(daily_all_is_well=True, phone_line_down=True)
    settings.configure(value, expected=1, actor=site)
    holder = registrations.claim(NOW)
    assert registrations.publish(
        holder,
        pbx_commands.RegistrationObservation(
            observed_at=NOW,
            coverage="known",
            registrations=[{"registration_id": "a" * 24, "status": "registered"}],
        ),
        NOW,
    )
    live, pbx, _, _ = evidence()
    pbx = pbx.model_copy(update={"endpoints": []})
    scope, expected_hash, _, _ = daily._scope()
    live["components"]["ai_engine"]["details"]["config_hash"] = expected_hash
    hub = StatusHub(
        wall_clock=lambda: datetime.fromtimestamp(NOW, timezone.utc).isoformat()
    )
    await hub.upsert_components(live["components"])
    monkeypatch.setattr(live_status, "status_hub", hub)
    monkeypatch.setattr(sources.PBXStateClient, "read", AsyncMock(return_value=pbx))
    # Cached hub is the only engine/provider source. Any surprise probe fails.
    monkeypatch.setattr(
        live_status,
        "probe_live_status",
        AsyncMock(side_effect=AssertionError("no new probe")),
    )
    assert daily._history(NOW, settings.read())
    await evaluator.evaluate(now=NOW)
    assert [t["phase"] for t in evaluator.transitions()] == ["opened"] * 3
    with alerts._db() as db:
        assert {r[0] for r in db.execute("SELECT kind FROM alerts")} == {"unanswered_transfer","callback_requested","daily_all_is_well"}
        row = db.execute("SELECT kind,summary,detail FROM alerts WHERE kind='daily_all_is_well'").fetchone()
        assert (
            row["kind"] == "daily_all_is_well"
            and row["summary"] == "Daily checks passed"
        )
        assert "provider serviceability" in row["detail"]
    assert live_status.probe_live_status.await_count == 0
    # A current missing model supersedes yesterday's successful notice.
    live["components"]["local_ai_server"]["details"]["models"]["llm"]["loaded"] = False
    await hub.upsert_components(live["components"])
    assert (
        await daily.collect(now=NOW, policy=settings.read(), pbx=pbx, targets=set())
        is None
    )

    import os, sqlite3

    with sqlite3.connect(os.environ["AGENTS_DB_PATH"]) as db:
        db.execute("UPDATE agents SET extra_json=?", ("x" * 65537,))
    assert not daily.scope_current(scope)


def test_oldest_source_timestamp_fences_notice_after_slow_final_read(site, monkeypatch):
    live, pbx, inputs, policy = evidence()
    live["components"]["local_ai_server"]["updated_at"] = datetime.fromtimestamp(
        NOW - 14, timezone.utc
    ).isoformat()
    readings = daily.assess(
        now=NOW,
        live=live,
        pbx=pbx,
        inputs=inputs,
        policy=policy,
        targets={("PJSIP", "100")},
    )
    assert readings.observed_at == NOW - 14
    stored = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    evaluator.apply(sources.Batch((), daily=readings), now=NOW + 2, policy=stored)
    assert evaluator.transitions() == []
    pbx = pbx.model_copy(
        update={"coverage": pbx.coverage.model_copy(update={"since": NOW - 16})}
    )
    assert (
        daily.assess(
            now=NOW,
            live=live,
            pbx=pbx,
            inputs=inputs,
            policy=policy,
            targets={("PJSIP", "100")},
        )
        is None
    )


def test_yesterday_notice_expires_without_resolution_delivery_even_on_missing_health(
    site, monkeypatch
):
    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    evaluator.apply(sources.Batch((), daily=good()), now=NOW, policy=policy)
    evaluator.apply(sources.Batch(()), now=NOW + 86400, policy=policy)
    with alerts._db() as db:
        row = db.execute(
            "SELECT state,resolution_reason FROM alerts WHERE kind='daily_all_is_well'"
        ).fetchone()
        assert tuple(row) == ("resolved", "daily_information_expired")
    assert [t["phase"] for t in evaluator.transitions()] == ["opened"]


def test_legacy_update_preserves_selected_time_and_daily_requires_explicit_choice(site):
    initial = settings.read()
    initial.pop("version")
    initial["enabled"]["daily_all_is_well"] = True
    initial["daily_time"] = None
    with pytest.raises(ValueError):
        settings.configure(initial, expected=1, actor=site)
    current = enable(site)
    version = current.pop("version")
    current.pop("daily_time")
    current["thresholds"]["wait_hold"] = 90
    settings.configure(current, expected=version, actor=site)
    assert settings.read()["daily_time"] == "09:00"


def test_existing_full_realtime_session_receipt_must_be_fresh(monkeypatch):
    from dataclasses import replace
    from services import chat_engine_health

    live, pbx, inputs, policy = evidence()
    cfg = {
        "providers": {
            "cloud": {"type": "openai_realtime", "api_version": "ga", "enabled": True}
        }
    }
    inputs = replace(inputs, cfg=cfg, routes=("cloud",))
    live["components"]["ai_engine"]["details"]["providers"] = {"cloud": {"ready": True}}
    seen = []

    def receipt(name, config):
        seen.append((name, config))
        return NOW - 14

    monkeypatch.setattr(chat_engine_health, "receipt", receipt)
    reading = daily.assess(
        now=NOW,
        live=live,
        pbx=pbx,
        inputs=inputs,
        policy=policy,
        targets={("PJSIP", "100")},
    )
    assert reading.observed_at == NOW - 14 and seen == [("cloud", cfg)]
    monkeypatch.setattr(chat_engine_health, "receipt", lambda *args: NOW - 16)
    assert (
        daily.assess(
            now=NOW,
            live=live,
            pbx=pbx,
            inputs=inputs,
            policy=policy,
            targets={("PJSIP", "100")},
        )
        is None
    )


@pytest.mark.parametrize(
    "kind",
    [
        "agent_failing",
        "caller_waiting",
        "extension_offline",
    ],
)
def test_disabled_applicable_check_cannot_manufacture_zero_alerts(kind):
    live, pbx, inputs, policy = evidence()
    policy["enabled"][kind] = False
    assert (
        daily.assess(
            now=NOW,
            live=live,
            pbx=pbx,
            inputs=inputs,
            policy=policy,
            targets={("PJSIP", "100")},
        )
        is None
    )


def test_unknown_or_overdue_queue_wait_cannot_be_an_all_clear():
    from services.pbx_state import Queue

    live, pbx, inputs, policy = evidence()
    for age in (None, 60.0, 300.0):
        queued = pbx.model_copy(
            update={
                "live_channels": 1,
                "queued_callers": 1,
                "queues": [
                    Queue(
                        channel_id="opaque-leg",
                        queue="opaque-queue",
                        state="known",
                        wait_seconds=age,
                    )
                ],
            }
        )
        assert (
            daily.assess(
                now=NOW,
                live=live,
                pbx=queued,
                inputs=inputs,
                policy=policy,
                targets={("PJSIP", "100")},
            )
            is None
        )


def test_daily_restart_and_same_day_time_edit_do_not_duplicate(site, monkeypatch):
    import subprocess, sys

    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    evaluator.apply(sources.Batch((), daily=good()), now=NOW, policy=policy)
    script = f"""from services import chat_daily_health as d,chat_alert_evaluator as e,chat_alert_sources as s,chat_alert_settings as p
d.scope_current=lambda _:True
e.apply(s.Batch((),daily=d.Readings({NOW+1},'opaque',tuple(sorted(d.CHECKS)))),now={NOW+1},policy=p.read())
assert len(e.transitions())==1
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, timeout=8
    )
    assert result.returncode == 0, result.stderr.decode()
    value = settings.read()
    value.pop("version")
    value["daily_time"] = "09:02"
    settings.configure(value, expected=policy["version"], actor=site)
    evaluator.apply(
        sources.Batch((), daily=good(NOW + 120)), now=NOW + 120, policy=settings.read()
    )
    assert len(evaluator.transitions()) == 1


def test_route_legacy_update_preserves_time_before_full_policy_validation(site):
    from fastapi import FastAPI, Depends
    from fastapi.testclient import TestClient
    from services.route_policy import enforce
    from services.principal import get_principal
    from api.chat_alerts import router

    current = enable(site)
    version = current.pop("version")
    current.pop("daily_time")
    current["thresholds"]["wait_hold"] = 90
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(router, prefix="/api/chat")
    app.dependency_overrides[get_principal] = lambda: site
    with TestClient(app) as client:
        response = client.put(
            "/api/chat/alert-settings", json={**current, "expected": version}
        )
    assert response.status_code == 200
    assert (
        response.json()["daily_time"] == "09:00"
        and settings.read()["daily_time"] == "09:00"
    )


@pytest.mark.asyncio
async def test_daily_assesses_after_cached_reads_on_local_receive_clock(monkeypatch):
    from unittest.mock import AsyncMock
    from api.live_status import status_hub

    live, pbx, inputs, policy = evidence()
    policy["enabled"]["daily_all_is_well"] = True
    policy["daily_time"] = "09:00"
    pbx = pbx.model_copy(
        update={
            "observed_at": NOW + 1,
            "coverage": pbx.coverage.model_copy(update={"since": NOW + 1}),
        }
    )
    monkeypatch.setattr(daily, "_inputs", lambda *args: inputs)
    monkeypatch.setattr(status_hub, "snapshot", AsyncMock(return_value=live))
    result = await daily.collect(
        now=NOW,
        policy=policy,
        pbx=pbx,
        targets={("PJSIP", "100")},
        clock=lambda: NOW + 1,
    )
    assert result is not None

def test_automatic_transfer_target_requires_positive_daily_evidence():
    live, pbx, inputs, policy = evidence()
    policy["selected_extensions"] = []
    # A newly enabled transfer destination has no fresh phone observation.
    assert daily.assess(now=NOW, live=live, pbx=pbx, inputs=inputs, policy=policy,
                        targets={("PJSIP", "100"), ("PJSIP", "101")}) is None

def test_historical_unanswered_after_window_and_callback_do_not_suppress_daily(
    site, monkeypatch
):
    from services.chat_alert_conditions import Callback, Transfer

    policy = enable(site)
    monkeypatch.setattr(daily, "scope_current", lambda scope: True)
    for kind, evidence in [
        (
            "history_transfer",
            Transfer(
                known=True,
                observed_at=NOW - 600,
                subject="transfer:old",
                outcome="unanswered",
            ),
        ),
        (
            "callback_note",
            Callback(
                known=True,
                observed_at=NOW - 600,
                subject="callback:old",
                source="agent_callback_note",
                completed=False,
            ),
        ),
    ]:
        evaluator.apply(
            sources.Batch((sources.Observation(evidence, kind),)),
            now=NOW - 600,
            policy=policy,
        )
    evaluator.apply(sources.Batch((), daily=good()), now=NOW, policy=policy)
    with alerts._db() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM alerts WHERE kind='daily_all_is_well'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.asyncio
async def test_history_health_does_not_require_a_historical_transfer_answer_or_callback_completion(
    site, tmp_path, monkeypatch
):
    import json, sqlite3
    from src.core.call_history import CallHistoryStore, CallRecord

    path = tmp_path / "daily-history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED", "true")
    saved = CallRecord(
        call_id="daily-history-fixture",
        routing_method="ai_agent",
        context_name="desk",
        outcome="completed",
        start_time=datetime.fromtimestamp(NOW - 20, timezone.utc),
        end_time=datetime.fromtimestamp(NOW - 10, timezone.utc),
        diagnostics_snapshot={
            "stage_events": {
                "v": 1,
                "events": {
                    "greeting_audio_first_sent": {"at_ms": 10, "source": "engine"}
                },
                "transfer": {
                    "kind": "attended_transfer",
                    "attempt": 1,
                    "state": "failed",
                    "outcome": "unanswered",
                    "source": "engine",
                    "at_ms": 100,
                    "observations": [
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "requested",
                        },
                        {
                            "kind": "attended_transfer",
                            "attempt": 1,
                            "state": "failed",
                            "outcome": "unanswered",
                            "source": "engine",
                        },
                    ],
                },
            }
        },
    )
    assert await CallHistoryStore(str(path)).save(saved)
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO call_notes(id,record_id,author_id,author_name,text,kind,origin,follow_up,done,created_at,updated_at,version) VALUES('callback',?,'agent','AVA','Callback','call_back','agent',1,0,'2020-01-01','2020-01-01',1)",
            (saved.id,),
        )
    assert daily._history(NOW, settings.read())
    # Live engine/provider-stage failures and uncertain source data still withhold.
    raw = saved.diagnostics_snapshot
    raw["stage_events"]["errors"] = [{"stage": "llm", "at_ms": 10, "source": "engine"}]
    with sqlite3.connect(path) as db:
        db.execute(
            "UPDATE call_records SET diagnostics_snapshot=? WHERE id=?",
            (json.dumps(raw), saved.id),
        )
    assert not daily._history(NOW, settings.read())
