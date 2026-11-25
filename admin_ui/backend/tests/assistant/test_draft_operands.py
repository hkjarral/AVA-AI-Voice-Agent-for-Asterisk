"""Boolean and clearing operands require field-specific typed intent."""
import pytest

from assistant import proposals, runtime
from assistant.draft_grounding import grounded as _grounded
from draft_quote_fixtures import quotations


def grounded(name,args,words,**kwargs):
    directory=kwargs.get("directory",[{"slug":"desk","display_name":"Desk"}])
    return _grounded(name,{**args,"operator_quotes":quotations(name,args,words,directory)},words,directory=directory)
from test_propose_injection import ADMIN, site, script, call


def setting(words, value=False, key="enabled", section="barge_in", evidence=None):
    return {"section": section, "changes": {key: value}, "reason": words,
            "operator_evidence": words if evidence is None else evidence}


@pytest.mark.parametrize("words,value,key,section", [
    ("ok do it", False, "enabled", "barge_in"),
    ("The Desk greeting is too long", False, "enabled", "barge_in"),
    ("Let callers interrupt the agent", False, "enabled", "barge_in"),
    ("Stop letting callers interrupt", True, "enabled", "barge_in"),
    ("Disable enhanced VAD", False, "fallback_enabled", "vad"),
    ("Disable barge-in", False, "provider_fallback_enabled", "barge_in"),
    ("Do not disable barge-in", False, "enabled", "barge_in"),
    ("Don't stop letting callers interrupt", False, "enabled", "barge_in"),
    ("Don't change whether callers may interrupt", False, "enabled", "barge_in"),
    ("Enable barge-in and disable enhanced VAD", False, "enabled", "barge_in"),
])
def test_boolean_without_per_operand_quotes_is_unresolved(words, value, key, section):
    assert not _grounded("propose_setting_change", setting(words,value,key,section), (words,))


@pytest.mark.parametrize("words,value,key,section", [
    ("Please stop letting callers interrupt", False, "enabled", "barge_in"),
    ("Please don’t let callers interrupt", False, "enabled", "barge_in"),
    ("Do not allow callers to interrupt", False, "enabled", "barge_in"),
    ("Let callers interrupt the agent", True, "enabled", "barge_in"),
    ("Could you turn barge-in off please?", False, "enabled", "barge_in"),
    ("Enable enhanced VAD", True, "enhanced_enabled", "vad"),
    ("Set vad.fallback_enabled to false", False, "fallback_enabled", "vad"),
    ("Turn off provider fallback for barge-in", False, "provider_fallback_enabled", "barge_in"),
])
def test_boolean_intent_needs_no_prefix_or_fixed_label(words,value,key,section):
    assert grounded("propose_setting_change", setting(words,value,key,section), (words,))


def test_boolean_sources_are_verified_without_classifying_their_words():
    words = ("Turn off barge-in", "ok do it")
    assert grounded("propose_setting_change", setting(words[0]), words)
    assert grounded("propose_setting_change", setting(words[1]), words)


@pytest.mark.parametrize("words", ["Remove the Desk greeting", "Please clear the Desk greeting",
                                    "No greeting for Desk", "Set the Desk greeting to null"])
@pytest.mark.asyncio
async def test_natural_clear_uses_public_read_then_pending_proposal(site, monkeypatch, words):
    args = {"slug":"desk", "changes":{"greeting":None}, "reasons":{"greeting":words}}
    wires = script(monkeypatch, [[call("propose_agent_update",args,"recognize")],
                                  [call("propose_agent_update",args,"preview")],
                                  [call("propose_agent_update",args,"draft")], "Ready."])
    answer = await runtime.ask(ADMIN, words)
    item, = proposals.list()
    assert answer.proposals and item["state"] == "pending"
    assert item["changes"] == [{"path":"greeting", "before":"Welcome", "after":None}]
    assert len(wires) == 4 and [trace.ok for trace in answer.tool_trace] == [True,True]


@pytest.mark.parametrize("words", ["Clear the Desk voice", "No callback for Desk", "ok do it",
                                    "Clear the Desk voice instead of the greeting",
                                    "Keep the greeting and set the voice to null"])
def test_clearing_without_a_quoted_operand_is_unresolved(words):
    args = {"slug":"desk", "changes":{"greeting":None}, "reasons":{"greeting":words}}
    assert not _grounded("propose_agent_update", args, (words,), directory=[{"slug":"desk","display_name":"Desk"}])


@pytest.mark.parametrize("path,words", [
    ("voice", "Remove the Desk voice"), ("prompt", "No prompt for Desk"),
    ("advanced.role_label", "Clear the Desk role label"),
    ("advanced.audio_profile", "Remove the Desk audio profile"),
])
def test_nullable_agent_fields_accept_their_own_clear_intent(path, words):
    head, _, tail = path.partition(".")
    changes = {head:{tail:None}} if tail else {head:None}
    assert grounded("propose_agent_update", {"slug":"desk", "changes":changes,
                    "reasons":{path:words}}, (words,), directory=[{"slug":"desk","display_name":"Desk"}])


@pytest.mark.parametrize("changes,words", [({"engine":None}, "Remove the Desk engine"),
                                         ({"tools":None}, "Clear the Desk tools"),
                                         ({"advanced":None}, "Clear the Desk advanced settings")])
def test_schema_optional_does_not_expand_public_nullable_surface(changes, words):
    assert not grounded("propose_agent_update", {"slug":"desk", "changes":changes,
                        "reasons":{"greeting":words}}, (words,), directory=[{"slug":"desk","display_name":"Desk"}])


@pytest.mark.asyncio
async def test_bare_confirmation_cannot_mint_boolean_proposal(site, monkeypatch):
    args = setting("ok do it")
    script(monkeypatch, [[call("propose_setting_change",args,"recognize")],
                        [call("propose_setting_change",args,"draft")], "Which setting?"])
    answer = await runtime.ask(ADMIN,"ok do it")
    assert not answer.proposals and not proposals.list()


@pytest.mark.asyncio
async def test_clear_greeting_requires_separate_approval_and_can_be_undone(site, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from agents_store import AgentsStore
    from api.proposals import router
    from services.config_actor import actor_from_principal
    from services.config_undo import undo_revision
    from services.route_policy import enforce, get_principal

    words = "Remove the Desk greeting"
    args = {"slug":"desk", "changes":{"greeting":None}, "reasons":{"greeting":words}}
    script(monkeypatch, [[call("propose_agent_update",args,"recognize")],
                        [call("propose_agent_update",args,"preview")],
                        [call("propose_agent_update",args,"draft")], "Ready."])
    answer = await runtime.ask(ADMIN, words)
    item, = proposals.list()
    assert answer.proposals
    with AgentsStore() as db:
        assert db.get_by_slug("desk")["greeting"] == "Welcome"
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(router, prefix="/api")
    app.dependency_overrides[get_principal] = lambda: ADMIN
    client = TestClient(app)
    url = f'/api/assistant/proposals/{item["id"]}/approve'
    proof = {"version":item["version"], "content_hash":item["content_hash"]}
    assert client.post(url, json={**proof,"version":proof["version"]+1}).status_code == 409
    reply = client.post(url, json=proof)
    assert reply.status_code == 200, reply.text
    with AgentsStore() as db:
        # The grouped agent writer canonicalizes cleared prose to empty text.
        assert db.get_by_slug("desk")["greeting"] == ""
    undo_revision(reply.json()["applied_revs"][0], actor=actor_from_principal(ADMIN))
