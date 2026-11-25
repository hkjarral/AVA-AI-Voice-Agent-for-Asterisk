import json
import sqlite3

import pytest

from services import chat_call_results as results
from services.principal import Principal
from src.core import oneshot_jobs, oneshot_controls


@pytest.fixture
def call(tmp_path, monkeypatch):
    path = tmp_path / "history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(path))
    monkeypatch.setattr(results, "_now", lambda: 1800000000)
    monkeypatch.setenv("AVA_UI_BASE_URL", "https://ava.example.test")
    job_id, attempt = "a"*32, "b"*32
    content = {"number":"15551234567","recipient":"Casey","message":"The delivery arrives tomorrow.","greeting":"Hello","prompt":"Approved instructions"}
    with sqlite3.connect(path) as db:
        oneshot_controls.create_tables(db)
        oneshot_jobs.create_tables(db)
        db.execute("""INSERT INTO chat_oneshot_jobs(job_id,account_id,binding,version,content_hash,agent_slug,baseline,
            content,state,attempt_id,created,expires,outcome) VALUES(?,?,?,1,?,?,?,?,?,?,?,?,'completed')""",
            (job_id,"owner","scope","c"*64,"outbound","d"*64,json.dumps(content),"finished",attempt,1799999900,1800001700))
        db.execute("CREATE TABLE call_records(id TEXT,call_id TEXT,duration_seconds REAL,outcome TEXT,conversation_history TEXT,tool_calls TEXT)")
        db.execute("INSERT INTO call_records VALUES(?,?,?,?,?,?)",("11111111-2222-4333-8444-555555555555",attempt,42,"completed",
            json.dumps([{"role":"assistant","content":"The DELIVERY arrives  tomorrow."},{"role":"user","content":"Thanks"}]),
            json.dumps([{"name":"hangup_call","status":"success","arguments":{"private":"never display"}}])))
    actor=Principal("user","owner","Owner",frozenset({"calls.read","calls.content","config.approve"}),True)
    return path, job_id, actor


def test_result_uses_exact_attempt_assistant_evidence_and_tools(call):
    path, job, actor=call
    card=results.result_card(job,actor)
    text=str(card)
    assert "Update delivered" in text and "42" in text and "Thanks" in text
    assert "hangup_call" in text and "never display" not in text
    assert "https://ava.example.test/history?id=11111111-2222-4333-8444-555555555555" in text
    with sqlite3.connect(path) as db:
        db.execute("UPDATE call_records SET call_id='unrelated'")
    text=str(results.result_card(job,actor))
    assert "Update delivered" not in text and "Thanks" not in text


@pytest.mark.parametrize("outcome,label",[("busy","Busy"),("no_answer","No answer"),("no_route","Bad route"),("unknown","Unknown")])
def test_real_recorded_failures_never_imply_delivery(call,outcome,label):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute("UPDATE chat_oneshot_jobs SET outcome=?,state=?",(outcome,"dispatch_unknown" if outcome=="unknown" else "finished"))
        db.execute("DELETE FROM call_records")
    text=str(results.result_card(job,actor))
    assert label in text and "Update delivered" not in text


def test_recipient_only_message_never_proves_delivery_and_response_is_bounded(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute("UPDATE call_records SET conversation_history=?",(json.dumps([{"role":"user","content":"The delivery arrives tomorrow."+"x"*1000}]),))
    fields=dict(results.result_card(job,actor)["card"]["fields"])
    assert "Update delivered" not in str(fields)
    assert len(fields["Last recipient response"])<=700


def test_exact_seven_day_boundary_exposes_no_private_details_or_link(call,monkeypatch):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute("UPDATE chat_oneshot_jobs SET created=?",(1800000000-7*86400,))
    monkeypatch.setattr(results,"_history",lambda *args:pytest.fail("expired jobs must not read call content"))
    text=str(results.result_card(job,actor))
    assert "expired" in text and "15551234567" not in text and "tomorrow" not in text and "history?id" not in text


def test_content_grant_required_for_private_result(call):
    _,job,_=call
    actor=Principal("user","owner","Owner",frozenset({"calls.read"}),True)
    text=str(results.result_card(job,actor))
    assert "15551234567" not in text and "tomorrow" not in text and "Thanks" not in text and "history?id" not in text


def test_real_record_failure_is_not_replaced_by_generic_completed_job(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute("UPDATE call_records SET outcome='error'")
    assert dict(results.result_card(job,actor)["card"]["fields"])["Recorded outcome"] == "Failed"


def test_recent_attempts_do_not_claim_empty_history_when_unavailable(call,monkeypatch):
    _,_,actor=call
    monkeypatch.setenv("CALL_HISTORY_ENABLED","false")
    assert results.recent(actor) is None


def test_expiry_crossed_during_history_read_removes_details_before_return(call,monkeypatch):
    _,job,actor=call
    original=results._history
    def read(attempt):
        row=original(attempt)
        monkeypatch.setattr(results,"_now",lambda:1799999900+7*86400)
        return row
    monkeypatch.setattr(results,"_history",read)
    text=str(results.result_card(job,actor))
    assert "expired" in text and "15551234567" not in text and "Thanks" not in text and "history?id" not in text
