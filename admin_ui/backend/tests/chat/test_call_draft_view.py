"""Full web review never broadens the original account or link binding."""
from copy import deepcopy
import json
import time

import pytest

from .test_apply import people
from .installations import source
from services import chat_authority, chat_approval
from src.core import oneshot_jobs as jobs
from src.core.oneshot_content import CallContent, TOOLS, agent_hash
from services import chat_call_draft_view as view


@pytest.fixture
def draft(people,monkeypatch):
    store,(original,other,viewer)=people
    store.update(original.on_behalf_of.id,extra_capabilities=("outbound.call",))
    owner=chat_authority.resolve("telegram",original.external_id,**source())
    agent={"slug":"outbound","is_active":1,"is_default":0,"email_enabled":0,
           "tools_json":json.dumps(sorted(TOOLS)),"extra_json":"{}",
           "tool_configs_json":json.dumps({"transfer":{"destination_policy":"selected","destination_keys":["desk"]},
                "microsoft_calendar":{"account_policy":"selected","account_keys":["main"]}})}
    content=CallContent(number="15551234567",recipient="Example",message="Exact message",greeting="Exact greeting",prompt="p"*9000)
    baseline=agent_hash(agent)
    job={"job_id":"a"*32,"account_id":owner.on_behalf_of.id,"binding":chat_approval._scope(owner,owner.external_id),
         "version":1,"content_hash":jobs._hash("a"*32,1,"outbound",baseline,content),"agent_slug":"outbound",
         "baseline":baseline,"content":content.model_dump(),"created":int(time.time()),"expires":int(time.time())+1800,
         "state":"draft","saved_prompt":1}
    monkeypatch.setattr(jobs,"get",lambda ident:deepcopy(job) if ident==job["job_id"] else None)
    monkeypatch.setattr(jobs,"agent_row",lambda slug:deepcopy(agent))
    from services import chat_call_web
    monkeypatch.setattr(chat_call_web,"origin",lambda actor,job,db:(owner,owner.external_id))
    return store,owner,other,job,agent


def test_web_review_contains_entire_frozen_text_and_author(draft):
    _,owner,_,job,_=draft
    document=view.read(owner.on_behalf_of,job["job_id"])
    assert document["prompt"]=="p"*9000
    assert document["number"]==job["content"]["number"]
    assert document["version"]==job["version"] and document["content_hash"]==job["content_hash"]
    assert document["authored_by"]["id"]==owner.on_behalf_of.id
    assert document["tools"]==sorted(TOOLS)


def test_peer_revoked_and_unlinked_are_indistinguishable_unavailable(draft,monkeypatch):
    store,owner,other,job,_=draft
    with pytest.raises(view.Unavailable):
        view.read(other.on_behalf_of,job["job_id"])
    store.update(owner.on_behalf_of.id,extra_capabilities=())
    with pytest.raises(view.Unavailable):
        view.read(owner.on_behalf_of,job["job_id"])


def test_expired_tampered_changed_agent_or_lost_origin_refuse(draft,monkeypatch):
    _,owner,_,job,agent=draft
    job["content"]["message"]="Tampered"
    with pytest.raises(view.Unavailable):
        view.read(owner.on_behalf_of,job["job_id"])
    job["content"]["message"]="Exact message"
    agent["is_active"]=0
    with pytest.raises(view.Unavailable):
        view.read(owner.on_behalf_of,job["job_id"])
    agent["is_active"]=1
    job["expires"]=int(time.time())
    with pytest.raises(view.Unavailable):
        view.read(owner.on_behalf_of,job["job_id"])
    job["expires"]+=1800
    from services import chat_call_web
    monkeypatch.setattr(chat_call_web,"origin",lambda *args:None)
    with pytest.raises(view.Unavailable):
        view.read(owner.on_behalf_of,job["job_id"])


def test_http_get_is_private_no_store_and_has_no_approval_side_effect(draft):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.chat_calling import router
    from services.principal import get_principal
    store,owner,other,job,_=draft
    app=FastAPI();app.include_router(router,prefix="/api/chat")
    app.dependency_overrides[get_principal]=lambda:owner.on_behalf_of
    client=TestClient(app)
    response=client.get("/api/chat/calling/drafts/"+job["job_id"])
    assert response.status_code==200 and response.headers["cache-control"]=="no-store"
    assert response.json()["prompt"]=="p"*9000
    assert job["state"]=="draft"
    app.dependency_overrides[get_principal]=lambda:other.on_behalf_of
    response=client.get("/api/chat/calling/drafts/"+job["job_id"])
    assert response.status_code==404 and "Exact message" not in response.text


def test_full_web_review_exposes_extra_and_actual_selected_tools_and_rejects_old_replacement(draft):
    _,owner,_,job,agent=draft
    content=CallContent.model_validate(job["content"]).model_copy(update={"extra_instruction":"Also mention 9 AM."})
    job["content"]=content.model_dump()
    job["content_hash"]=jobs._hash(job["job_id"],job["version"],job["agent_slug"],job["baseline"],content)
    assert view.read(owner.on_behalf_of,job["job_id"])["extra_instruction"]=="Also mention 9 AM."
    job["saved_prompt"]=0
    with pytest.raises(view.Unavailable):
        view.read(owner.on_behalf_of,job["job_id"])
