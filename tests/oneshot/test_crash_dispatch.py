"""Real process exits after durable claim and after inert originate acceptance."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.core import oneshot_jobs as jobs, oneshot_controls as controls
from src.core.oneshot_content import CallContent, TOOLS


@pytest.fixture
def approved(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    agents = tmp_path / "agents.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setenv("AGENTS_DB_PATH", str(agents))
    with sqlite3.connect(agents) as db:
        db.execute(
            "CREATE TABLE agents(slug TEXT,is_active INTEGER,is_default INTEGER,email_enabled INTEGER,tools_json TEXT,tool_configs_json TEXT,extra_json TEXT,prompt TEXT)"
        )
        scope = {
            "transfer": {
                "destination_policy": "selected",
                "destination_keys": ["frontdesk"],
            },
            "microsoft_calendar": {
                "account_policy": "selected",
                "account_keys": ["main"],
            },
        }
        db.execute(
            "INSERT INTO agents VALUES('outbound',1,0,0,?,?,?,?)",
            (json.dumps(sorted(TOOLS)), json.dumps(scope), "{}", "Give the approved update."),
        )
    with sqlite3.connect(path) as db:
        controls.create_tables(db)
        jobs.create_tables(db)
        now = datetime.now(timezone.utc)
        start = (now - timedelta(hours=1)).strftime("%H:%M")
        end = (now + timedelta(hours=1)).strftime("%H:%M")
        db.execute(
            "UPDATE chat_calling_settings SET window_start=?,window_end=?,outbound_agent_slug='outbound' WHERE id=1",
            (start, end),
        )
    content = CallContent(
        number="15555550123",
        recipient="Synthetic",
        message="A synthetic update.",
        greeting="Hello.",
        prompt="Give the approved update.",
    )
    draft = jobs.create_draft("admin", "binding", "outbound", content)
    assert draft["saved_prompt"] == 1
    row = jobs.authorize(
        draft["job_id"], "admin", "binding", draft["version"], draft["content_hash"]
    )
    return path, agents, row


@pytest.mark.parametrize("boundary", ["after_claim", "after_originate"])
def test_killed_worker_never_gets_another_originate_right(
    approved, tmp_path, boundary, monkeypatch
):
    from src.core.oneshot_admission import poll_once
    from src.core.session_store import SessionStore

    path, agents, row = approved
    receipt = tmp_path / "inert-originate-receipt"
    script = """
import asyncio,os
from types import SimpleNamespace
from pathlib import Path
from src.core import oneshot_jobs as jobs
from src.core.oneshot_admission import poll_once
from src.core.session_store import SessionStore
if os.environ['BOUNDARY']=='after_claim':
    real=jobs.claim_dispatch
    def claim(attempt):
        bound=real(attempt)
        if bound: os._exit(23)
        return bound
    jobs.claim_dispatch=claim
class Client:
    async def send_command(self,*args,**kwargs):
        Path(os.environ['INERT_RECEIPT']).write_text('one inert originate acceptance')
        os._exit(24)
engine=SimpleNamespace(session_store=SessionStore(),ari_client=Client(),config=SimpleNamespace(asterisk=SimpleNamespace(app_name='fixture')),_outbound_extension_identity='6789',_tool_generation=object())
asyncio.run(poll_once(engine))
"""
    env = {**os.environ, "BOUNDARY": boundary, "INERT_RECEIPT": str(receipt)}
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        cwd=Path(__file__).resolve().parents[2],
        timeout=10,
        capture_output=True,
    )
    assert result.returncode == (
        23 if boundary == "after_claim" else 24
    ), result.stderr.decode()
    assert receipt.exists() == (boundary == "after_originate")
    # Expiry reconciles uncertainty, never grants another originate right.
    monkeypatch.setattr(jobs, "_clock", lambda: row["approved"] + 100)
    engine = SimpleNamespace(
        session_store=SessionStore(),
        ari_client=SimpleNamespace(send_command=AsyncMock()),
        config=SimpleNamespace(),
    )
    for _ in range(3):
        asyncio.run(poll_once(engine))
    assert all(
        call.args[0] != "POST"
        for call in engine.ari_client.send_command.await_args_list
    )
    stored = jobs.get(row["job_id"])
    assert (
        stored["state"] == "dispatch_unknown"
        and stored["attempt_id"] == row["attempt_id"]
    )
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT sum(used) FROM chat_calling_usage").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM chat_oneshot_jobs WHERE attempt_id IS NOT NULL"
            ).fetchone()[0]
            == 1
        )


def test_unused_engine_poll_never_creates_call_history(tmp_path, monkeypatch):
    from src.core.oneshot_admission import poll_once
    from src.core.session_store import SessionStore

    path = tmp_path / "missing.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    asyncio.run(poll_once(SimpleNamespace(session_store=SessionStore())))
    assert not path.exists()
