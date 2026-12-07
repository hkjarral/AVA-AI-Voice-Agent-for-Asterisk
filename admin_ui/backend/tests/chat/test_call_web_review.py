"""Web and native confirmations compete for the same real, inert attempt."""
from datetime import datetime,timedelta,timezone
import json
import sqlite3
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .test_apply import people,delivered
from .installations import source
from services import chat_authority,chat_approval,chat_action_settings,chat_action_dispatch as dispatch
from services.principal import get_principal
from src.core import oneshot_jobs as jobs,oneshot_controls as controls
from src.core.oneshot_content import CallContent,TOOLS


@pytest.fixture
def web_draft(people,tmp_path,monkeypatch):
    from api.chat_calling import router
    from services import chat_call_action,chat_call_web
    from services.chat_call_flow import observe_boot_in
    store,(old,_,_)=people
    store.update(old.on_behalf_of.id,extra_capabilities=("outbound.call",))
    person=chat_authority.resolve("telegram",old.external_id,**source())
    chat_action_settings.configure_action("call.place",True,expected=1,actor=person.on_behalf_of)
    path=tmp_path/"history.db"
    monkeypatch.setenv("CALL_HISTORY_DB_PATH",str(path))
    monkeypatch.setenv("CALL_HISTORY_ENABLED","true")
    row={"slug":"outbound","is_active":1,"is_default":0,"email_enabled":0,"prompt":"Approved instructions","greeting":"Hello",
         "tools_json":json.dumps(sorted(TOOLS)),"extra_json":"{}",
         "tool_configs_json":json.dumps({"transfer":{"destination_policy":"selected","destination_keys":["desk"]},
              "microsoft_calendar":{"account_policy":"selected","account_keys":["main"]}})}
    monkeypatch.setattr(jobs,"agent_row",lambda slug:dict(row))
    now=datetime.now(timezone.utc)
    with sqlite3.connect(path) as db:
        controls.create_tables(db);jobs.create_tables(db)
        db.execute("UPDATE chat_calling_settings SET window_start=?,window_end=?,outbound_agent_slug='outbound'",
                   ((now-timedelta(hours=1)).strftime('%H:%M'),(now+timedelta(hours=1)).strftime('%H:%M')))
    with store.transaction() as db:
        observe_boot_in(db,person.channel,person.generation,person.installation_binding,"0"*32,int(time.time()))
    job=jobs.create_draft(person.on_behalf_of.id,chat_approval._scope(person,person.external_id),"outbound",
        CallContent(number="15551234567",recipient="Example",message="Exact message",greeting="Hello",prompt="Approved instructions"))
    chat_call_web.remember(person,person.external_id,job)
    card,proof=chat_call_action.for_bound(person,person.external_id,job)
    delivered(store,person,proof,"native-review")
    app=FastAPI();app.include_router(router,prefix='/api/chat')
    app.dependency_overrides[get_principal]=lambda:person.on_behalf_of
    return store,person,job,proof,TestClient(app)


def web_approve(fixture,**updates):
    _,_,job,_,client=fixture
    return client.post('/api/chat/calling/drafts/'+job['job_id']+'/approve',json={
        'version':job['version'],'content_hash':job['content_hash'],**updates})


def native_approve(fixture):
    _,person,_,proof,_=fixture
    return dispatch.decide(person,person.external_id,action='confirm',native='native-review',proof=proof)


@pytest.mark.parametrize('first',['web','native'])
def test_sequential_web_and_native_approve_charge_and_claim_once(web_draft,first):
    store,person,job,_,_=web_draft
    if first=='web':
        assert web_approve(web_draft).status_code==200
        native_approve(web_draft)
    else:
        native_approve(web_draft)
        assert web_approve(web_draft).status_code==200
    assert web_approve(web_draft).status_code==200
    native_approve(web_draft)
    saved=jobs.get(job['job_id'])
    assert saved['state']=='dispatching' and saved['attempt_id']
    with store.transaction() as db:
        assert dispatch.usage_in(db,'call.place')==1
        assert db.execute('SELECT count(*) FROM chat_call_approvals').fetchone()[0]==1
    assert jobs.claim_dispatch(saved['attempt_id']) is not None
    assert jobs.claim_dispatch(saved['attempt_id']) is None
    with jobs._database() as db:
        assert db.execute('SELECT used FROM chat_calling_usage').fetchone()[0]==1


def test_stale_or_disabled_web_and_native_approvals_never_create_attempt(web_draft):
    store,person,job,_,_=web_draft
    assert web_approve(web_draft,content_hash='f'*64).status_code==409
    chat_action_settings.configure_master(False,expected=1,actor=person.on_behalf_of)
    assert web_approve(web_draft).status_code==403
    native_approve(web_draft)
    assert jobs.get(job['job_id'])['attempt_id'] is None
    with store.transaction() as db:
        assert dispatch.usage_in(db,'call.place')==0
        assert db.execute('SELECT count(*) FROM chat_call_approvals').fetchone()[0]==0


def test_web_read_requires_original_live_link_and_refuses_peer(web_draft,people):
    from services import chat_links
    _,person,job,_,client=web_draft
    path='/api/chat/calling/drafts/'+job['job_id']
    assert client.get(path).status_code==200
    other=people[1][1]
    client.app.dependency_overrides[get_principal]=lambda:other.on_behalf_of
    response=client.get(path)
    assert response.status_code==404 and 'Exact message' not in response.text
    client.app.dependency_overrides[get_principal]=lambda:person.on_behalf_of
    chat_links.remove_link(person.link_id,owner=person.on_behalf_of.id)
    response=client.get(path)
    assert response.status_code==404 and 'Exact message' not in response.text
