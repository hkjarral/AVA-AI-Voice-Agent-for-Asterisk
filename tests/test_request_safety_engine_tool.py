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
