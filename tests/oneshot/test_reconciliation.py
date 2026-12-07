"""Recovery requires positive exact PBX/history evidence, never another dial."""

import asyncio
from datetime import datetime, timezone
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from test_admission import fixture, ATTEMPT, BOUND, event


def candidate(**changes):
    return {
        **BOUND,
        "claimed": time.time() - 1000,
        "answered": time.time() - 900,
        "state": "running",
        **changes,
    }


@pytest.mark.asyncio
async def test_restarted_running_attempt_uses_exact_terminal_installed_history(
    fixture, tmp_path, monkeypatch
):
    e, jobs, _, admission = fixture
    row = candidate()
    jobs.recovery_attempts.return_value = [row]
    e.ari_client.send_command.side_effect = None
    e.ari_client.send_command.return_value = []
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    with sqlite3.connect(path) as db:
        db.execute(
            "CREATE TABLE call_records(call_id TEXT,end_time TEXT,outcome TEXT,context_name TEXT,caller_number TEXT)"
        )
        db.execute(
            "INSERT INTO call_records VALUES(?,?,?,?,?)",
            (
                ATTEMPT,
                datetime.now(timezone.utc).isoformat(),
                "completed",
                "desk",
                BOUND["canonical_number"],
            ),
        )
    await admission.reconcile_runtime(e)
    jobs.finish.assert_called_once_with(ATTEMPT, "completed", channel_id=ATTEMPT)
    assert e.ari_client.send_command.await_args.args == ("GET", "channels")
    jobs.claim_dispatch.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "observation",
    [
        None,
        [],
        [{"id": ATTEMPT, "accountcode": "wrong", "name": event()["channel"]["name"]}],
    ],
)
async def test_no_terminal_evidence_never_reports_completion_or_hangs_up_other_identity(
    fixture, tmp_path, monkeypatch, observation
):
    e, jobs, _, admission = fixture
    jobs.recovery_attempts.return_value = [candidate()]
    e.ari_client.send_command.side_effect = None
    e.ari_client.send_command.return_value = observation
    path = tmp_path / "absent-history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    await admission.reconcile_runtime(e)
    jobs.finish.assert_not_called()
    e.ari_client.hangup_channel.assert_not_awaited()
    jobs.mark_unknown.assert_called_once_with(ATTEMPT, after_deadline=True)
    assert not path.exists()


@pytest.mark.asyncio
async def test_positive_live_attempt_is_released_at_cap_after_engine_restart(fixture):
    e, jobs, _, admission = fixture
    jobs.recovery_attempts.return_value = [candidate()]
    e.ari_client.send_command.side_effect = None
    e.ari_client.send_command.return_value = [event()["channel"]]
    await admission.reconcile_runtime(e)
    e.ari_client.hangup_channel.assert_awaited_once_with(ATTEMPT)
    jobs.finish.assert_called_once_with(ATTEMPT, "timeout", channel_id=ATTEMPT)


@pytest.mark.asyncio
async def test_recent_active_originate_not_downgraded_and_unknowns_back_off(
    fixture, tmp_path, monkeypatch
):
    e, jobs, _, admission = fixture
    jobs.recovery_attempts.return_value = [
        candidate(claimed=time.time(), answered=None, state="dispatching")
    ]
    e.ari_client.send_command.side_effect = None
    e.ari_client.send_command.return_value = []
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "missing.db"))
    await admission.reconcile_runtime(e)
    await admission.reconcile_runtime(e)
    jobs.mark_unknown.assert_not_called()
    assert e.ari_client.send_command.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cause,outcome",
    [
        (17, "busy"),
        (1, "no_route"),
        (18, "no_answer"),
        (None, "unknown"),
        (16, "unknown"),
    ],
)
async def test_nonadmitted_destroy_uses_cause_without_guessing_no_answer(
    fixture, cause, outcome
):
    e, jobs, _, admission = fixture
    await e.session_store.update_oneshot(ATTEMPT, originated=True)
    await admission.channel_destroyed(e, ATTEMPT, {"cause": cause})
    jobs.finish.assert_called_once_with(ATTEMPT, outcome, channel_id=ATTEMPT)


@pytest.mark.asyncio
async def test_unavailable_terminal_store_never_prevents_cleanup_and_is_retried(
    fixture,
):
    e, jobs, _, admission = fixture
    await e.session_store.update_oneshot(ATTEMPT, originated=True)
    jobs.finish.side_effect = RuntimeError("synthetic unavailable store")
    await admission.channel_destroyed(e, ATTEMPT, {"cause": 17})
    assert (await e.session_store.oneshot(ATTEMPT))["terminal"] == ("busy", ATTEMPT)
    jobs.finish.side_effect = None
    jobs.pending_dispatches.return_value = []
    await admission.poll_once(e)
    assert not await e.session_store.oneshot_items("terminal")


@pytest.mark.asyncio
async def test_private_ari_errors_never_log_payload_or_raw_response(monkeypatch):
    from src.ari_client import ARIClient
    import src.ari_client as module

    secret = "private-notification-and-phone-canary"

    class Response:
        status = 400

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def text(self):
            return secret

    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://127.0.0.1:8088/ari"
    client.http_session = SimpleNamespace(request=Mock(return_value=Response()))
    log = Mock()
    monkeypatch.setattr(module, "logger", log)
    result = await client.send_command(
        "POST", "channels", data={"variables": {"secret": secret}}, private=True
    )
    assert secret not in str(result) and secret not in str(log.mock_calls)
    assert result["status"] == 400


@pytest.mark.parametrize('channel,conversation,expected', [
    (ATTEMPT,'c'*32,'completed'),
    ('d'*32,'c'*32,None),
    (ATTEMPT,'d'*32,None),
])
def test_modern_terminal_history_requires_exact_channel_and_conversation(tmp_path,monkeypatch,channel,conversation,expected):
    import json
    from src.core.oneshot_admission import _history_terminal
    path=tmp_path/'history.db'
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(path))
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE call_records(call_id TEXT,end_time TEXT,outcome TEXT,context_name TEXT,caller_number TEXT,diagnostics_snapshot TEXT)')
        db.execute('INSERT INTO call_records VALUES(?,?,?,?,?,?)',(
            ATTEMPT+':'+'c'*32,datetime.now(timezone.utc).isoformat(),'completed','desk','+12025550123',
            json.dumps({'caller_channel_id':channel,'conversation_id':conversation})))
    assert _history_terminal(candidate(canonical_number='2025550123'))==expected


def test_duplicate_legacy_and_modern_terminal_history_is_ambiguous(tmp_path,monkeypatch):
    import json
    from src.core.oneshot_admission import _history_terminal
    path=tmp_path/'history.db'
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(path))
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE call_records(call_id TEXT,end_time TEXT,outcome TEXT,context_name TEXT,caller_number TEXT,diagnostics_snapshot TEXT)')
        for call_id,snapshot in ((ATTEMPT,None),(ATTEMPT+':'+'c'*32,json.dumps({'caller_channel_id':ATTEMPT,'conversation_id':'c'*32}))):
            db.execute('INSERT INTO call_records VALUES(?,?,?,?,?,?)',(call_id,datetime.now(timezone.utc).isoformat(),'completed','desk',BOUND['canonical_number'],snapshot))
    assert _history_terminal(candidate()) is None
