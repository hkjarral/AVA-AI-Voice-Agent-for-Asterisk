import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("agent_eval_capture", REPO / "scripts" / "agent_eval_capture.py")
cap = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cap)

from tests.agent_evals.recordings import Recordings, parse  # noqa: E402
from tests.agent_evals.scenario import SCENARIOS  # noqa: E402


@pytest.mark.parametrize("value, ok", [("555-0142", True), ("+15555550142", True), ("(212) 555-0199", True),
                                       ("+12125551234", False), ("555-0200", False), ("2125550142", True)])
def test_allowed_numbers(value, ok):
    assert cap.allowed(value) is ok


def test_redact_secrets_emails_and_numbers():
    out = cap.redact({"caller_number": "+12125551234", "api_key": "abc", "note": "call me at 212-555-1234 or a@b.example.org",
                      "kept": "+15555550142", "nested": [{"callback_number": "2125551234"}], "call_id": "1764000043.43"})
    assert out["api_key"] == "[redacted]" and cap.allowed(out["caller_number"])
    assert "212-555-1234" not in out["note"] and "caller@example.com" in out["note"]
    assert out["kept"] == "+15555550142" and cap.allowed(out["nested"][0]["callback_number"])
    assert out["call_id"] == "1764000043.43"  # ids are not phone numbers
    assert cap.redact({"caller_number": "+12125551234"}) == cap.redact({"caller_number": "+12125551234"})  # stable
    assert cap.numbers(out) == []


def test_numbers_finds_leftovers():
    assert cap.numbers({"caller_number": "+12125551234", "text": "ring (212) 555-1234"}) == [
        ("$.caller_number", "+12125551234"), ("$.text", "(212) 555-1234")]


def row(**kw):
    base = {"id": 1, "at": 1.0, "audit_id": 9, "turn_id": "t1", "name": "query_calls",
            "result_redacted_json": json.dumps({"status": "ok", "calls": [{"caller_number": "+12125551234"}]}),
            "expires_at": 9e9, "kind": "tool", "args_redacted_json": json.dumps({"period": "today"}), "decision": "allow"}
    base.update(kw)
    return base


def test_tool_row_becomes_a_parseable_recording():
    line = cap.recording(row())
    assert line["tool"] == "query_calls" and line["args"] == {"period": "today"}
    assert cap.allowed(line["response"]["result"]["calls"][0]["caller_number"])
    assert parse(line).matches("query_calls", {"period": "today"})


def test_missing_args_match_anything_and_errors_and_actions_map():
    assert cap.recording(row(args_redacted_json=None))["args"] == "*"
    assert cap.recording(row(result_redacted_json=json.dumps({"error": "forbidden"})))["response"] == {"error": "forbidden"}
    assert cap.recording(row(decision="deny(disabled)", result_redacted_json="{}"))["response"] == {"error": "deny(disabled)"}
    action = cap.recording(row(kind="action", name="service.restart", args_redacted_json=json.dumps({"service": "ai_engine"}),
                               result_redacted_json=json.dumps({"kind": "action", "ref_id": "a1", "state": "prepared"})))
    assert action == {"action": "service.restart", "inputs": {"service": "ai_engine"},
                      "response": {"card": {"kind": "action", "ref_id": "a1", "state": "prepared"}}}


def make_admin_db(path):
    """The two tables as slice A defines them (agent_store.migrate)."""
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE agent_audit(id INTEGER PRIMARY KEY, at TEXT NOT NULL, turn_id TEXT, investigation TEXT,
            principal_hash TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, args_hash TEXT NOT NULL,
            args_redacted_json TEXT NOT NULL, result_sha256 TEXT, result_bytes INTEGER, decision TEXT NOT NULL,
            latency_ms INTEGER, model TEXT, prompt_version TEXT)""")
        db.execute("""CREATE TABLE agent_eval_capture(id INTEGER PRIMARY KEY, at REAL NOT NULL, audit_id INTEGER, turn_id TEXT,
            name TEXT NOT NULL, result_redacted_json TEXT NOT NULL, expires_at REAL NOT NULL)""")
        db.execute("INSERT INTO agent_audit VALUES(1,'2026-11-30T00:00:00Z','t1','inv1','h','tool','query_calls','x',"
                   "'{\"period\":\"all\"}','s',10,'allow',5,NULL,NULL)")
        db.execute("INSERT INTO agent_audit VALUES(2,'2026-11-30T00:00:00Z','t2','inv1','h','complete','complete','x','{}',"
                   "NULL,NULL,'allow',5,NULL,NULL)")
        db.execute("INSERT INTO agent_eval_capture VALUES(1, 1.0, 1, 't1', 'query_calls', '{\"totals\":{\"calls\":45}}', 9e9)")
        db.execute("INSERT INTO agent_eval_capture VALUES(2, 1.0, 1, 't1', 'query_calls', '{\"totals\":{\"calls\":1}}', 1.0)")


def test_read_db_joins_audit_and_skips_expired(tmp_path):
    make_admin_db(tmp_path / "accounts.db")
    rows = cap.read_db(tmp_path / "accounts.db")
    assert len(rows) == 1 and rows[0]["args_redacted_json"] == '{"period":"all"}' and rows[0]["kind"] == "tool"
    assert cap.read_db(tmp_path / "accounts.db", turn="t9") == []


def test_main_writes_recordings_from_db_and_export(tmp_path):
    make_admin_db(tmp_path / "accounts.db")
    out = tmp_path / "rec" / "captured.jsonl"
    assert cap.main(["--db", str(tmp_path / "accounts.db"), "--out", str(out)]) == 0
    recs = Recordings.load([out])
    assert recs.find("tool", "query_calls", {"period": "all"}).response["result"]["totals"]["calls"] == 45
    export = tmp_path / "rows.json"
    export.write_text(json.dumps([row()]))
    assert cap.main(["--export", str(export), "--out", str(tmp_path / "b.jsonl")]) == 0
    lines = tmp_path / "rows.jsonl"
    lines.write_text(json.dumps(row()) + "\n")
    assert cap.read_export(lines)[0]["name"] == "query_calls"


def test_export_rows_need_name_and_result(tmp_path):
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"id": 1}) + "\n")
    with pytest.raises(ValueError, match="lacks"):
        cap.read_export(bad)


def test_convert_refuses_numbers_it_cannot_place(monkeypatch):
    monkeypatch.setattr(cap, "redact", lambda value, key="": value)  # simulate a redaction gap
    with pytest.raises(ValueError, match="outside 555-01xx"):
        cap.convert([row()])


def test_committed_scenarios_hold_only_fictional_numbers():
    assert cap.check_tree(SCENARIOS) == []
    assert cap.main(["--check", str(SCENARIOS)]) == 0


def test_check_mode_flags_a_real_looking_number(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "r.jsonl").write_text(json.dumps({"tool": "x", "args": {}, "response": {"result": {"caller_number": "+12125551234"}}}) + "\n")
    assert cap.main(["--check", str(tmp_path)]) == 1
