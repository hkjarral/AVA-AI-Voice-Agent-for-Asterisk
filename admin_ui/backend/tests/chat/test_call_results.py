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
    assert "Not verified" in text and "42" in text and "Thanks" in text
    assert "Update delivered" not in text
    assert "hangup_call" in text and "never display" not in text
    assert "https://ava.example.test/history?id=11111111-2222-4333-8444-555555555555" in text
    with sqlite3.connect(path) as db:
        db.execute("UPDATE call_records SET call_id='unrelated'")
    text=str(results.result_card(job,actor))
    assert "Update delivered" not in text and "Thanks" not in text


@pytest.mark.parametrize("outcome,label",[("busy","busy"),("no_answer","no_answer"),("no_route","no_route"),("unknown","unknown")])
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
    assert dict(results.result_card(job,actor)["card"]["fields"])["Recorded outcome"] == "error"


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


def test_no_delivery_claim_even_when_approved_message_is_spoken_after_greeting(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute('UPDATE chat_oneshot_jobs SET answered=1799999901')
        db.execute('UPDATE call_records SET conversation_history=?', (json.dumps([
            {'role':'assistant','content':'Hello'},
            {'role':'assistant','content':'The delivery arrives tomorrow.'},
        ]),))
    fields=dict(results.result_card(job,actor)['card']['fields'])
    assert fields['Answered']=='Yes'
    assert fields['Message spoken']=='Not verified'
    assert fields['AVA after greeting']=='The delivery arrives tomorrow.'
    assert 'delivered' not in str(fields).lower()


def test_missing_answer_evidence_is_unknown_and_greeting_is_not_excerpt(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute('UPDATE call_records SET conversation_history=?', (json.dumps([
            {'role':'assistant','content':'Hello'},
        ]),))
    fields=dict(results.result_card(job,actor)['card']['fields'])
    assert fields['Answered']=='Unknown'
    assert fields['Message spoken']=='Not verified'
    assert fields['AVA after greeting']=='No post-greeting AVA text recorded.'


def test_missing_transcript_and_summary_do_not_block_factual_result(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute('UPDATE call_records SET conversation_history=NULL')
    fields=dict(results.result_card(job,actor)['card']['fields'])
    assert fields['Message spoken']=='Not verified'
    assert fields['AVA after greeting']=='No transcript recorded.'
    assert 'AI summary' not in fields
    assert fields['PBX status']=='Not recorded'


def test_excerpt_is_redacted_and_bounded(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute('UPDATE call_records SET conversation_history=?', (json.dumps([
            {'role':'assistant','content':'Hello'},
            {'role':'assistant','content':'Contact 15551234567 '+ 'x'*2000},
        ]),))
    fields=dict(results.result_card(job,actor)['card']['fields'])
    assert len(fields['AVA after greeting'])<=700


def test_pbx_cause_is_recorded_verbatim_without_diagnosis_and_card_decodes(call):
    from ava_bot.channels.action_result import decode
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE call_records ADD COLUMN diagnostics_snapshot TEXT')
        db.execute('UPDATE call_records SET diagnostics_snapshot=?',(json.dumps({
            'stage_events':{'hangup':{'cause':'17','source':'asterisk'}}}),))
    card=results.result_card(job,actor)['card']
    assert dict(card['fields'])['PBX cause']=='17'
    assert 'incorrect number' not in str(card).lower()
    assert decode(card).kind=='action_result'


def test_duplicate_attempt_records_do_not_supply_excerpt(call):
    path,job,actor=call
    with sqlite3.connect(path) as db:
        db.execute('INSERT INTO call_records SELECT * FROM call_records')
    fields=dict(results.result_card(job,actor)['card']['fields'])
    assert fields['AVA after greeting']=='No transcript recorded.'
    assert 'Last recipient response' not in fields


def test_maximal_unicode_result_fits_native_dto_and_telegram(call):
    from ava_bot.channels.action_result import decode
    from ava_bot.channels import markup
    path,job,actor=call
    with sqlite3.connect(path) as db:
        raw=json.loads(db.execute('SELECT content FROM chat_oneshot_jobs').fetchone()[0])
        raw['message']='😀'*400
        raw['recipient']='😀'*100
        db.execute('UPDATE chat_oneshot_jobs SET content=?,state="failed",outcome="failed"',(json.dumps(raw),))
        db.execute('ALTER TABLE call_records ADD COLUMN diagnostics_snapshot TEXT')
        db.execute('UPDATE call_records SET diagnostics_snapshot=?,conversation_history=?',(
            json.dumps({'stage_events':{'hangup':{'cause':'17','source':'asterisk'}}}),
            json.dumps([{'role':'assistant','content':'Hello'},{'role':'assistant','content':'😀'*1000},{'role':'user','content':'😀'*1000}]),))
    card=results.result_card(job,actor)['card']
    assert len(card['fields'])==15
    decoded=decode(card)
    rendered='\n'.join(f'{label}: {value}' for label,value in decoded.fields)
    assert markup.telegram_length(rendered)<=3600


def test_modern_history_identity_requires_both_diagnostic_channel_and_conversation(call):
    path,job,actor=call
    attempt='b'*32
    conversation='c'*32
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE call_records ADD COLUMN diagnostics_snapshot TEXT')
        db.execute('UPDATE call_records SET call_id=?, diagnostics_snapshot=?,conversation_history=?',(
            attempt+':'+conversation,json.dumps({'caller_channel_id':attempt,'conversation_id':conversation}),
            json.dumps([{'role':'assistant','content':'Hello'},{'role':'assistant','content':'Actual modern excerpt'}]),))
    assert dict(results.result_card(job,actor)['card']['fields'])['AVA after greeting']=='Actual modern excerpt'
    for snapshot in ({'caller_channel_id':'d'*32,'conversation_id':conversation},
                     {'caller_channel_id':attempt,'conversation_id':'d'*32},
                     {'caller_channel_id':attempt}, {}):
        with sqlite3.connect(path) as db:
            db.execute('UPDATE call_records SET diagnostics_snapshot=?',(json.dumps(snapshot),))
        assert dict(results.result_card(job,actor)['card']['fields'])['AVA after greeting']=='No transcript recorded.'


def test_legacy_and_modern_duplicate_history_identity_fails_closed(call):
    path,job,actor=call
    attempt='b'*32
    conversation='c'*32
    with sqlite3.connect(path) as db:
        db.execute('ALTER TABLE call_records ADD COLUMN diagnostics_snapshot TEXT')
        db.execute('INSERT INTO call_records SELECT * FROM call_records')
        db.execute('UPDATE call_records SET call_id=?,diagnostics_snapshot=? WHERE rowid=(SELECT max(rowid) FROM call_records)',
                   (attempt+':'+conversation,json.dumps({'caller_channel_id':attempt,'conversation_id':conversation})))
    assert dict(results.result_card(job,actor)['card']['fields'])['AVA after greeting']=='No transcript recorded.'
