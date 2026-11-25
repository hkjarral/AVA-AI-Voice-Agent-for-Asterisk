import asyncio
from unittest.mock import AsyncMock

import pytest

from services import alerts, chat_alert_evaluator as evaluator
from services import chat_alert_sources as sources
from services import pbx_commands, pbx_registration_monitor as monitor


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("AAVA_PBX_REGISTRATION_READ_ENABLED", "true")
    from services import chat_alert_settings
    read = chat_alert_settings.read
    def policy():
        result = read()
        result["enabled"]["phone_line_down"] = result["registration_reads"]
        return result
    monkeypatch.setattr(chat_alert_settings, "read", policy)
    return evaluator._key()


def sample(stamp, status):
    return pbx_commands.RegistrationObservation(
        observed_at=stamp, coverage="known", registrations=[{"registration_id": "a" * 24, "status": status}],
    )


async def test_one_minute_claim_and_stale_worker_cannot_publish(site, monkeypatch):
    calls = AsyncMock(return_value=sample(100., "registered"))
    monkeypatch.setattr(pbx_commands, "monitor_registrations", calls)
    await asyncio.gather(monitor.poll(now=100.), monitor.poll(now=100.))
    await monitor.poll(now=159.)
    assert calls.await_count == 1
    assert monitor.observations(site, 160.)[0].evidence.observed_at == 100.
    assert monitor.observations(site, 181.) == ()
    first = monitor.claim(200.)
    assert first and not monitor.claim(201.)
    next_claim = monitor.claim(500.)
    assert next_claim and not monitor.publish(first, sample(201., "rejected"), 501.)
    assert monitor.publish(next_claim, sample(501., "registered"), 501.)
    monkeypatch.delenv("AAVA_PBX_REGISTRATION_READ_ENABLED")
    assert monitor.observations(site, 501.) == ()
    await monitor.poll(now=1200.)
    assert calls.await_count == 1


async def test_registration_alert_uses_distinct_samples_and_reports_outage_source(site, monkeypatch):
    read = AsyncMock()
    monkeypatch.setattr(pbx_commands, "monitor_registrations", read)
    for now, status, count in (
        (100., "stopped", 0), (160., "registered", 0), (220., "rejected", 0),
        (250., None, 0), (280., "rejected", 1), (340., "stopped", 1),
        (400., "registered", 1), (460., "registered", 2),
    ):
        if status:
            read.return_value = sample(now, status)
            await monitor.poll(now=now)
        batch = sources.Batch(monitor.observations(site, now))
        evaluator.apply(batch, now=now)
        assert len(evaluator.transitions()) == count
    with alerts._db() as db:
        row = db.execute("SELECT state,detail FROM alerts WHERE kind='phone_line_down'").fetchone()
        assert row["state"] == "resolved" and "outgoing phone-line check is passing again" in row["detail"].lower()


async def test_monitor_reuses_only_previously_verified_socket_identity(site, monkeypatch):
    from services import pbx_launcher

    monkeypatch.setattr(pbx_commands, "_monitor_identity", None, raising=False)
    monkeypatch.setattr(pbx_commands, "_local", AsyncMock(return_value=True))
    identity = {"ok": True, "result": {"socket_uid": 991, "socket_gid": 992, "socket_mode": 0o750}}
    empty = {"ok": True, "result": {"registrations": []}}
    run = AsyncMock(side_effect=[identity, empty, empty, {"ok": False}, identity, empty])
    monkeypatch.setattr(pbx_launcher, "run_helper", run)
    for state in ("known", "known", "unknown", "known"):
        assert (await pbx_commands.monitor_registrations()).coverage == state
    assert [c.args[0]["op"] for c in run.await_args_list] == [
        "probe_socket", "registrations", "registrations", "registrations", "probe_socket", "registrations",
    ]
    assert all(c.kwargs["read_only"] for c in run.await_args_list)


def test_changed_socket_owner_refused_before_connect(monkeypatch):
    import stat
    from types import SimpleNamespace
    from pbx_helper import ctl

    monkeypatch.setattr(ctl, "lstat", lambda path: SimpleNamespace(
        st_mode=stat.S_IFSOCK, st_uid=999999, st_gid=999998), raising=False)
    monkeypatch.setattr(ctl.socket, "socket", lambda *args: pytest.fail("unexpected connection"))
    with pytest.raises(PermissionError):
        ctl.run(ctl.Command.REGISTRATIONS)
