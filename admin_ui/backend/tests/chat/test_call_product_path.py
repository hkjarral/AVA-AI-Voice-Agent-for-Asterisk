"""One full signed product path, sharing actual stores with an inert engine."""
from datetime import datetime,timedelta,timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from .test_apply import people,signed,wire,acknowledge
from .installations import source


def test_signed_call_review_engine_admission_and_original_sender_result(people,signed,tmp_path,monkeypatch):
    from agents_store import AgentsStore
    from services import bot_control,chat_authority,chat_action_settings,oneshot_controls
    from src.core import oneshot_jobs as jobs
    from services import oneshot_wake
    wake_states=[]
    def hint_after_commit():
        # Separate store read sees the durable approval, before any engine work.
        with sqlite3.connect(tmp_path/"history.db") as proof:
            wake_states.append(proof.execute("SELECT state FROM chat_oneshot_jobs").fetchone()[0])
        return False  # engine unavailable: approval and fallback dispatch survive
    monkeypatch.setattr(oneshot_wake,"hint",hint_after_commit)
    from src.core.call_history import CallHistoryStore
    from src.core.oneshot_content import TOOLS
    store,(original,other,_)=people
    store.update(original.on_behalf_of.id,extra_capabilities=("outbound.call",))
    person=chat_authority.resolve("telegram",original.external_id,**source())
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"agents.db"))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH",str(tmp_path/"history.db"))
    monkeypatch.setenv("CALL_HISTORY_ENABLED","true")
    import settings
    monkeypatch.setattr(settings,"CONFIG_PATH",str(tmp_path/"base.yaml"))
    monkeypatch.setattr(settings,"LOCAL_CONFIG_PATH",str(tmp_path/"local.yaml"))
    monkeypatch.setattr(settings,"ENV_PATH",str(tmp_path/".env"))
    (tmp_path/"base.yaml").write_text("default_provider: local\nproviders:\n  local:\n    type: local\n    enabled: true\n")
    (tmp_path/"local.yaml").write_text("{}\n")
    (tmp_path/".env").write_text("")
    scope={"transfer":{"destination_policy":"selected","destination_keys":["desk"]},
           "microsoft_calendar":{"account_policy":"selected","account_keys":["main"]}}
    with AgentsStore() as db:
        db.create(display_name="Inbound",slug="inbound",provider="local",prompt="Inbound instructions",greeting="Inbound greeting")
        db.create(display_name="Outbound",slug="outbound",provider="local",prompt="Give the approved update.",
                  greeting="Hello Alex.",tools_json=json.dumps(sorted(TOOLS)),tool_configs_json=json.dumps(scope),email_enabled=False)
    CallHistoryStore(str(tmp_path/"history.db"))
    before=oneshot_controls.view()["settings"]
    now=datetime.now(timezone.utc)
    values={key:before[key] for key in oneshot_controls.SETTING_FIELDS}
    values.update(timezone="UTC",window_start=(now-timedelta(hours=1)).strftime("%H:%M"),
                  window_end=(now+timedelta(hours=1)).strftime("%H:%M"),outbound_agent_slug="outbound")
    oneshot_controls.configure(values,{},expected=before["version"],actor=person.on_behalf_of)
    chat_action_settings.configure_action("call.place",True,expected=1,actor=person.on_behalf_of)
    install=bot_control.public()
    boot=signed("/internal/chat/control",{"op":"health","channel":"telegram","api_version":2,
        "install_id":install["install_id"],"generation":person.generation,"boot_id":"d"*32,
        "state":"ready","last_error":None,"count":0,"license_state":"trial","days_remaining":30,"warn":False})
    assert boot.status_code==200 and boot.json()=={"ok":True},boot.text
    from services.chat_call_flow import boot_current
    assert boot_current(person)
    message="The synthetic package arrived."
    identity=wire(person)
    from .test_actions_model import model
    wires=model(monkeypatch,{"name":"call.place","inputs":{"number":"15555550123","message":message,"greeting":"Hello Alex."}})
    request={**identity,"text":f"Call Alex at 15555550123, greet them with Hello Alex. and say {message}","want_receipt":True}
    review=signed("/internal/chat/message",request).json()
    if review.get("kind")=="text" and "stored" in review.get("text",""):
        acknowledge(signed,identity,review)
        review=signed("/internal/chat/message",request).json()
    assert review.get("card",{}).get("kind")=="action_review",review
    assert "15555550123" in str(review) and message in str(review)
    assert len(wires)==2 and all(any(t["function"]["name"]=="request_action" for t in wire["tools"]) for wire in wires)
    with sqlite3.connect(tmp_path/"history.db") as db:
        job_id,=db.execute("SELECT job_id FROM chat_oneshot_jobs").fetchone()
        assert db.execute("SELECT count(*) FROM chat_calling_usage").fetchone()[0]==0
    native="call-product-native"
    for kind in ("check_delivery","delivered"):
        reply=signed("/internal/chat/message",{**identity,"kind":kind,"receipt":review["receipt"],"native_ref":native})
        assert reply.json()["accepted"],reply.text
    decision={**identity,"native":native,"action":"confirm"}
    approved=signed("/internal/chat/proposal-decision",decision)
    assert approved.status_code==200 and "waiting for the engine" in str(approved.json()),approved.text
    signed("/internal/chat/proposal-decision",decision)
    job=jobs.get(job_id)
    assert job["state"]=="dispatching" and job["attempt_id"]
    assert wake_states==["dispatching"]
    agent_bytes=(tmp_path/"agents.db").read_bytes()
    script=r'''
import asyncio,json,os
from datetime import datetime,timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from src.core import oneshot_admission as admission,oneshot_jobs as jobs
from src.core.session_store import SessionStore
from src.core.call_history import CallHistoryStore,CallRecord
from src.tools.runtime_config import ToolRuntimeGeneration
attempt=os.environ['ATTEMPT']
commands=[]
class ARI:
    def __init__(self):self.values={};self.channel=None
    async def send_command(self,method,path,**kwargs):
        if method=='POST' and path=='channels':
            commands.append(kwargs)
            self.values=kwargs['data']['variables'].copy()
            self.channel={'id':attempt,'name':'Local/15555550123@from-internal-00000069;1','accountcode':self.values['AAVA_LEAD_ID'],'state':'Up','caller':{}}
            return {'id':attempt}
        if method=='GET' and path=='channels':return [self.channel] if self.channel else []
        if path.endswith('/variable'):return {'value':self.values.get(kwargs['params']['variable'])}
        raise AssertionError('Unexpected fake ARI operation')
    async def set_channel_var(self,channel,key,value):self.values[key]=value;return True
    async def hangup_channel(self,channel):self.channel=None;return True
async def run():
    e=SimpleNamespace(session_store=SessionStore())
    e._pre_stasis_channels=set();e._seen_caller_stasis_channels=set();e._seen_aux_channels=set()
    e.pending_local_channels={};e.pending_audiosocket_channels={};e.pending_websocket_channels={};e.websocket_media_channels={};e.call_media_lifecycle=None
    e.config=SimpleNamespace(asterisk=SimpleNamespace(app_name='fixture'))
    e._outbound_extension_identity='6789'
    e._tool_generation=ToolRuntimeGeneration.build(generation_id=1,config={})
    e.ari_client=ARI()
    async def startup(channel_id,channel, *, oneshot=False):
        frozen=await admission.text_overrides(e,channel_id)
        assert frozen['greeting']=='Hello Alex.' and 'The synthetic package arrived.' in frozen['prompt']
        record=CallRecord(id=str(uuid4()),call_id=channel_id,caller_number='15555550123',context_name='outbound',
          start_time=datetime.now(timezone.utc),end_time=datetime.now(timezone.utc),duration_seconds=3,
          outcome='completed',conversation_history=[{'role':'assistant','content':'The synthetic package arrived.'},
          {'role':'user','content':'Thank you.'}],tool_calls=[])
        assert await CallHistoryStore().save(record)
    e._handle_caller_stasis_start_hybrid=startup
    await admission.poll_once(e)
    await admission.poll_once(e)
    assert len(commands)==1
    assert commands[0]['params']['channelId']==attempt
    assert commands[0]['params']['callerId'].endswith('<6789>')
    assert commands[0]['params']['endpoint']=='Local/15555550123@from-internal/n'
    channel=e.ari_client.channel
    await admission.start_oneshot(e,channel,['oneshot',attempt])
    assert channel['id'] in e._seen_caller_stasis_channels
    await admission.start_oneshot(e,channel,['oneshot',attempt])
    await admission.channel_destroyed(e,attempt,{'cause':16})
    await admission.poll_once(e)
    assert len(commands)==1 and jobs.get(os.environ['JOB'])['state']=='finished'
    await admission.close(e)
    Path(os.environ['RECEIPT']).write_text(json.dumps({'originates':len(commands),'attempt':attempt}))
asyncio.run(run())
'''
    receipt=tmp_path/"engine-receipt.json"
    repo=Path(__file__).resolve().parents[4]
    env={**os.environ,"PYTHONPATH":str(repo),"ATTEMPT":job["attempt_id"],"JOB":job_id,"RECEIPT":str(receipt)}
    result=subprocess.run([sys.executable,"-c",script],cwd=repo,env=env,
                          capture_output=True,timeout=20)
    assert result.returncode==0,result.stderr.decode()+result.stdout.decode()
    assert json.loads(receipt.read_text())=={"originates":1,"attempt":job["attempt_id"]}
    assert (tmp_path/"agents.db").read_bytes()==agent_bytes
    with sqlite3.connect(tmp_path/"history.db") as db:
        assert db.execute("SELECT sum(used) FROM chat_calling_usage").fetchone()[0]==1
    final=signed("/internal/chat/proposal-decision",decision)
    assert final.status_code==200,final.text
    assert "Message spoken" in str(final.json()) and "not verified" in str(final.json()).lower(),final.text
    assert "15555550123" not in str(signed("/internal/chat/proposal-decision",{**wire(other),"native":native,"action":"confirm"}).json())
