"""Joint qualification belongs in Core's non-shipped test tree."""
import json
from pathlib import Path
import sqlite3
import pytest


@pytest.mark.parametrize('text', ['Recorded update.', '😀'*1000])
def test_core_result_decodes_through_native_bot_and_telegram_budget(tmp_path,monkeypatch,text):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]/'admin_ui/backend'))
    from services import chat_call_results as results
    from services.principal import Principal
    from src.core import oneshot_jobs,oneshot_controls
    from ava_bot.channels.action_result import decode
    from ava_bot.channels.markup import telegram_length
    path=tmp_path/'history.db'
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(path))
    monkeypatch.setenv('AVA_UI_BASE_URL','https://ava.example.test')
    monkeypatch.setattr(results,'_now',lambda:1800000000)
    job,attempt,conversation='a'*32,'b'*32,'c'*32
    content=dict(number='+12025550123',recipient='😀'*100,message=text[:400],greeting='Hello',prompt='Background')
    with sqlite3.connect(path) as db:
        oneshot_controls.create_tables(db)
        oneshot_jobs.create_tables(db)
        db.execute('''INSERT INTO chat_oneshot_jobs(job_id,account_id,binding,version,content_hash,agent_slug,
            baseline,content,state,attempt_id,created,expires,outcome) VALUES(?,?,?,1,?,?,?,?,?,?,?,?,'failed')''',
            (job,'owner','scope','d'*64,'outbound','e'*64,json.dumps(content),'failed',attempt,1799999900,1800001700))
        db.execute('''CREATE TABLE call_records(id TEXT,call_id TEXT,duration_seconds REAL,outcome TEXT,
            conversation_history TEXT,tool_calls TEXT,diagnostics_snapshot TEXT)''')
        db.execute('INSERT INTO call_records VALUES(?,?,?,?,?,?,?)',(
            '11111111-2222-4333-8444-555555555555',attempt+':'+conversation,42,'completed',
            json.dumps([{'role':'assistant','content':'Hello'},{'role':'assistant','content':text},{'role':'user','content':text}]),
            json.dumps([{'name':'hangup_call'}]),json.dumps({'caller_channel_id':attempt,'conversation_id':conversation,
            'stage_events':{'hangup':{'cause':'17','source':'asterisk'}}})))
    actor=Principal('user','owner','Owner',frozenset({'calls.read','calls.content'}),True)
    body=results.result_card(job,actor)['card']
    assert len(body['fields'])==15
    decoded=decode(body)
    assert dict(decoded.fields)['PBX cause']=='17'
    assert dict(decoded.fields)['Message spoken']=='Not verified'
    rendered='\n'.join(f'{label}: {value}' for label,value in decoded.fields)
    assert telegram_length(rendered)<=3600
