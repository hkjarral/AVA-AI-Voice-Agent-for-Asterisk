"""The optional harness cancellation read has an explicit model-schema allowlist."""
from src.core.assistant_model import READ_TOOLS, _validate
from src.core import assistant_model


def test_cancel_pending_is_a_read_safe_model_schema():
    assert "cancel_pending" in READ_TOOLS
    assert "self_description" in READ_TOOLS
    _validate({"messages":[{"role":"user","content":"Please decline that request."}],"tools":[{
        "type":"function","function":{"name":"cancel_pending","parameters":{
            "type":"object","properties":{"card":{"type":"string"},"declared_intent":{"type":"string","enum":["read"]}},
            "required":["card","declared_intent"]}}}]})


def test_engine_three_preserves_the_previous_core_minimum():
    # Previous Core tests >=2, rather than equality, before offering agent reads.
    assert assistant_model.ASSISTANT_TOOLS_VERSION >= 2


def test_old_engine_accepts_the_new_core_legacy_ask_schema(monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"admin_ui"/"backend"))
    from assistant.registry import tool_schemas
    from assistant.testing import FakePrincipal
    old=assistant_model._MODEL_TOOLS-{"cancel_pending","self_description"}
    monkeypatch.setattr(assistant_model,"_MODEL_TOOLS",old)
    schemas=tool_schemas(FakePrincipal("calls.read","calls.content","config.read","logs.read"),frogman_available=set())
    assert not {"self_description","cancel_pending"}&{t["function"]["name"] for t in schemas}
    _validate({"messages":[{"role":"user","content":"Read my recent calls."}],"tools":schemas})


def test_new_core_agent_gate_refuses_engine_two_and_accepts_engine_three(monkeypatch):
    import sys,time
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"admin_ui"/"backend"))
    from services import agent_client,agent_routing,agent_store,assistant_models
    monkeypatch.setattr(agent_client,"configured",lambda:True)
    monkeypatch.setattr(assistant_models,"agent_enabled",lambda:True)
    monkeypatch.setattr(agent_store,"read",lambda *args:[{"health":"bootstrapped","api_version":1,"last_seen_at":time.time()}])
    monkeypatch.setattr(agent_routing,"engine_version",lambda:2)
    assert agent_routing.available() is False
    monkeypatch.setattr(agent_routing,"engine_version",lambda:3)
    assert agent_routing.available() is True


def test_fallback_intent_parameter_schemas_remain_engine_two_compatible(monkeypatch):
    import json,sys
    from pathlib import Path
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'admin_ui'/'backend'))
    from assistant.registry import tool_schemas
    from assistant.request_intent import RequestIntent,prose_messages
    from assistant.tools import actions,text_rewrite
    from services.chat_actions import ACTIONS
    from services.principal import Principal
    actor=Principal('user','fixture','admin',frozenset({'calls.read','calls.content','config.read','config.approve','logs.read'}),True)
    schemas=tool_schemas(actor,frogman_available=set())
    schemas.extend([actions.schema([ACTIONS['service.restart']]),text_rewrite.schema()])
    state=RequestIntent(schemas)
    wire={'messages':prose_messages('Core rules','Please restart Admin.',[]),'tools':state.schemas(schemas)}
    assert not {'cancel_pending','self_description'}&{t['function']['name'] for t in wire['tools']}
    monkeypatch.setattr(assistant_model,'_MODEL_TOOLS',assistant_model._MODEL_TOOLS-{'cancel_pending','self_description'})
    _validate(wire)
    assert len(json.dumps(wire,ensure_ascii=False).encode())<128*1024
