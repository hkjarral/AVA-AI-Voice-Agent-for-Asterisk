import sqlite3

import pytest

from services import call_ava, call_ava_gate as gate
from services.revisions import Actor

ACTOR = Actor("fixture", "user", "fixture-account")


@pytest.fixture
def site(tmp_path, monkeypatch):
    state = tmp_path / "admin"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    now = [1234567890.]
    monkeypatch.setattr(gate, "_now", lambda: now[0])
    settings = call_ava.read(reveal=True)
    return settings["pin"], now, state


def test_verification_precedence_and_grant_binding(site, caplog):
    pin, now, state = site
    call_ava.update(expected=1, actor=ACTOR, settings=(True, ["100"], None))
    assert gate.verify("c1", "101", pin)["reason"] == "caller_not_allowed"
    assert gate.verify("c1", "100", "12345")["reason"] == "invalid_pin"
    ok = gate.verify("c1", "100", pin)
    assert ok["granted"] and ok["engine"] is None
    assert gate.authorize("c1", ok["grant"]) == "100"
    assert gate.authorize("c2", ok["grant"]) is None
    assert gate.authorize("c1", "wrong") is None
    assert ok["grant"].encode() not in (state / "accounts.db").read_bytes()
    now[0] += 600
    assert gate.authorize("c1", ok["grant"]) is None
    call_ava.update(expected=2, actor=ACTOR, settings=(False, ["100"], None))
    assert gate.verify("c1", "101", pin)["reason"] == "disabled"
    assert pin not in caplog.text and "12345" not in caplog.text


def test_lockout_window_survives_reopen_and_raises_redacted_episode(site):
    pin, now, state = site
    for i in range(5):
        result = gate.verify(f"bad{i}", "108932", "111111")
    assert result["reason"] == "locked_out"
    assert gate.verify("c2", "108932", pin)["reason"] == "locked_out"
    assert gate.verify("c3", "other", pin)["granted"]
    with sqlite3.connect(state / "alerts.db") as db:
        alerts = db.execute("SELECT kind,subject,summary,detail,state FROM alerts").fetchall()
        assert len(alerts) == 1 and alerts[0][0] == "call_ava_caller_lockout"
        assert "108932" not in str(alerts) and pin not in str(alerts)
    now[0] += 900
    assert gate.verify("c4", "108932", pin)["granted"]
    gate.sync_alerts()
    with sqlite3.connect(state / "alerts.db") as db:
        assert db.execute("SELECT state FROM alerts").fetchone()[0] == "resolved"


def test_global_lockout_revokes_active_grants_and_requires_explicit_enable(site):
    pin, now, state = site
    good = gate.verify("live", "900", pin)
    for i in range(20):
        last = gate.verify(f"attempt-{i}", str(300 + i), "111111")
    assert last["reason"] == "disabled"
    saved = call_ava.read(reveal=False)
    assert saved["locked_out"] and not saved["enabled"]
    assert gate.authorize("live", good["grant"]) is None
    now[0] += 3601
    assert gate.verify("after-hour", "900", pin)["reason"] == "disabled"
    call_ava.update(expected=saved["version"], actor=ACTOR, settings=(True, [], None))
    assert gate.verify("new", "900", pin)["granted"]
    with sqlite3.connect(state / "alerts.db") as db:
        assert db.execute("SELECT state FROM alerts WHERE kind='call_ava_global_lockout'").fetchone()[0] == "resolved"


def test_rotation_revokes_grant_and_expired_failures_do_not_trigger(site):
    pin, now, _ = site
    for _ in range(4):
        gate.verify("bad", "100", "111111")
    now[0] += 901
    assert gate.verify("bad", "100", "111111")["reason"] == "invalid_pin"
    good = gate.verify("test", "100", pin)
    call_ava.update(expected=1, actor=ACTOR)
    assert gate.authorize("test", good["grant"]) is None
    assert gate.verify("test", "100", pin)["reason"] == "invalid_pin"


def test_parallel_failures_count_atomically_and_durable_alert_replays(site, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from services import alerts
    pin, _, state = site

    def unavailable():
        raise sqlite3.OperationalError("fixture")

    with monkeypatch.context() as fault:
        fault.setattr(alerts, "_db", unavailable)
        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(lambda i: gate.verify(f"try-{i}", "42", "111111"), range(5)))
    assert sum(r["reason"] == "locked_out" for r in results) == 1
    gate.sync_alerts()
    gate.sync_alerts()
    assert gate.verify("other-call", "42", pin)["reason"] == "locked_out"
    with sqlite3.connect(state / "alerts.db") as db:
        assert db.execute("SELECT count(*) FROM alerts").fetchone()[0] == 1


def test_no_digits_never_consume_failure_budget(site):
    pin, _, state = site
    for i in range(21):
        assert not gate.verify(f"silent-{i}", "711", "")["granted"]
    assert gate.verify("real", "711", pin)["granted"]
    with sqlite3.connect(state / "accounts.db") as db:
        assert db.execute("SELECT COUNT(*) FROM call_ava_failures").fetchone()[0] == 0


def test_revocation_matches_both_grant_and_call_and_is_idempotent(site):
    pin, _, _ = site
    first = gate.verify("one", "811", pin)["grant"]
    second = gate.verify("two", "812", pin)["grant"]
    gate.revoke("two", first)
    assert gate.authorize("two", second) == "812"
    gate.revoke("one", first)
    gate.revoke("one", first)
    assert gate.authorize("one", first) is None
    assert gate.authorize("two", second) == "812"
