"""Q11/Q12: quotes carry ordinary-language meaning without an intent vocabulary."""
import pytest

from agents_store import AgentsStore
from assistant import proposals,runtime
from assistant.draft_grounding import grounded,verified_quotes
from test_propose_injection import ADMIN,site,script,call
from test_text_rewrite import rewrite


@pytest.mark.parametrize("words",[
    "callers shouldn't be able to talk over the agent",
    "no more interruptions please",
    "Los clientes no deberían poder interrumpir al agente",
    "Permite que los clientes interrumpan al agente",
])
@pytest.mark.asyncio
async def test_semantic_boolean_ordinary_language_keeps_its_verified_source(site,monkeypatch,words):
    enabled=words.startswith("Permite")
    if enabled:
        import settings
        from pathlib import Path
        path=Path(settings.CONFIG_PATH)
        path.write_text(path.read_text().replace("barge_in:\n  enabled: true","barge_in:\n  enabled: false"))
    args={"section":"barge_in","changes":{"enabled":enabled},"reason":words,
          "operator_quotes":{"section":words,"changes.enabled":words}}
    assert verified_quotes("propose_setting_change",args,(words,)) == args["operator_quotes"]
    script(monkeypatch,[[call("propose_setting_change",args,"recognize")],
                        [call("propose_setting_change",args,"preview")],
                        [call("propose_setting_change",args,"draft")],"Ready."])
    result=await runtime.ask(ADMIN,words)
    assert result.proposals
    assert proposals.list()[0]["changes"][0]["after"] is enabled


@pytest.mark.parametrize("words",["Desk shouldn't have a custom voice anymore",
    "go back to the default voice for Desk", "Quita la voz personalizada de Desk"])
@pytest.mark.asyncio
async def test_semantic_clearing_has_no_english_verb_requirement(site,monkeypatch,words):
    args={"slug":"desk","changes":{"voice":None},"reasons":{"voice":words},
          "operator_quotes":{"slug":"Desk","changes.voice":words}}
    script(monkeypatch,[[call("propose_agent_update",args,"recognize")],
                        [call("propose_agent_update",args,"preview")],
                        [call("propose_agent_update",args,"draft")],"Ready."])
    with AgentsStore() as db:
        db.update("desk",voice="custom_voice")
    result=await runtime.ask(ADMIN,words)
    assert result.proposals and proposals.list()[0]["changes"][0]["after"] is None


@pytest.mark.asyncio
async def test_literal_value_span_exclusion_needs_no_to_as_with_keyword(site,monkeypatch):
    with AgentsStore() as db:
        db.create(display_name="Sales",slug="sales",provider="local",prompt="Help",greeting="Hello")
    words="Desk should say Thanks for calling Sales"
    args={"slug":"desk","changes":{"greeting":"Thanks for calling Sales"},"reasons":{"greeting":words},
          "operator_quotes":{"slug":"Desk","changes.greeting":"Thanks for calling Sales"}}
    script(monkeypatch,[[call("propose_agent_update",args,"recognize")],
                        [call("propose_agent_update",args,"preview")],
                        [call("propose_agent_update",args,"draft")],"Ready."])
    result=await runtime.ask(ADMIN,words)
    assert result.proposals and proposals.list()[0]["target"] == "agent:desk"


@pytest.mark.asyncio
async def test_wrong_model_target_asks_which_agent_with_both_names(site,monkeypatch):
    with AgentsStore() as db:
        db.create(display_name="Sales",slug="sales",provider="local",prompt="Help",greeting="Hello")
    words="Shorten the Sales greeting"
    script(monkeypatch,[[rewrite(words,slug="desk")],[rewrite(words,slug="desk")]])
    answer=await runtime.ask(ADMIN,words)
    assert not answer.proposals and answer.text.startswith("Which agent")
    assert "Sales" in answer.text and "Desk" in answer.text and answer.text.count("?")==1


@pytest.mark.parametrize("quotes",[
    {},{"section":"interruptions"},
    {"section":"interruptions","changes.enabled":"ok do it"},
    {"section":"interruptions","changes.enabled":"Turn off interruptions"},
    {"section":"interruptions","changes.enabled":"no more interruptions please","extra":"please"},
])
def test_missing_fabricated_acknowledgment_and_extra_quotes_fail(quotes):
    words=("no more interruptions please","ok do it")
    args={"section":"barge_in","changes":{"enabled":False},"reason":words[0],"operator_quotes":quotes}
    assert not grounded("propose_setting_change",args,words,directory=[])


def test_case_whitespace_normalization_preserves_literal_boundaries():
    words=("Desk should say GOOD   MORNING",)
    args={"slug":"desk","changes":{"greeting":"Good morning"},"reasons":{"greeting":"Requested"},
          "operator_quotes":{"slug":"desk","changes.greeting":"good morning"}}
    assert grounded("propose_agent_update",args,words,directory=[{"slug":"desk","display_name":"Desk"}])


@pytest.mark.parametrize("fragment",["it","do","ok do it"])
def test_acknowledgment_substrings_do_not_become_substantive_evidence(fragment):
    args={"section":"barge_in","changes":{"enabled":False},"reason":"ok do it",
          "operator_quotes":{"section":fragment,"changes.enabled":fragment}}
    assert not grounded("propose_setting_change",args,("ok do it",),directory=[])
