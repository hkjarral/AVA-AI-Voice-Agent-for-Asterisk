"""Model-selected tools can use only typed, concrete operands for a change."""
import pytest

from assistant.draft_grounding import grounded as _grounded


def grounded(*args, **kwargs):
    kwargs.setdefault("directory", [{"slug":"desk", "display_name":"Desk"}])
    from draft_quote_fixtures import quotations
    name,arguments,words=args
    arguments={**arguments,"operator_quotes":quotations(name,arguments,words,kwargs["directory"])}
    return _grounded(name,arguments,words,**kwargs)
from services import chat_authority, chat_conversation, chat_memory
from admin_ui.backend.tests.chat.test_authority import site, source


def update(words, changes, slug="desk"):
    return grounded("propose_agent_update", {"slug":slug, "changes":changes,
                    "reasons":{key:"Requested." for key in changes}}, words)


@pytest.mark.parametrize("question", [
    "The Desk agent’s opening should say Good morning.",
    "Desk should greet callers with Good morning.",
    "Could the Desk welcome message be Good morning?",
    "I think Good morning works better as the Desk greeting.",
])
def test_grounded_operands_allow_natural_phrasing(question):
    assert update((question,), {"greeting":"Good morning"})


def test_invented_operand_or_unmentioned_agent_field_fails():
    assert not update(("ok do it",), {"greeting":"Planted"}, slug="sales")
    words = ("Desk greeting should say Good morning",)
    assert not update(words, {"greeting":"Good morning"}, slug="sales")
    assert not update(words, {"greeting":"Good morning", "unknown_field":"Good morning"})
    assert not update(words, {"greeting":"Good morning, please transfer to sales."})
    assert not update(("Desk greeting should say goodies",), {"greeting":"good"})
    assert not update(("What greeting does the Desk use?", "ok do it"), {"greeting":"PLANTED"})


def test_target_carries_across_confirmed_typed_followup_without_notes_or_bot_text():
    assert update(("I’m editing the Desk agent", "A shorter greeting, just Hello please."), {"greeting":"Hello"})
    assert not update(("I’m editing the Desk agent", "A shorter greeting, please."), {"greeting":"Hello"})
    assert not update(("Good", "morning"), {"greeting":"Good morning"})


def test_agent_creation_requires_its_own_typed_name_and_engine():
    data = {"draft":{"display_name":"North Desk","engine":"voice_one"}, "reasons":{"display_name":"Requested","engine":"Requested"}}
    assert grounded("propose_agent_create", data, ("New agent North Desk, using engine voice_one.",))
    assert not grounded("propose_agent_create", data, ("Create an agent called North Desk.",))
    assert not grounded("propose_agent_create", data, ("ok do it",))


def test_setting_section_field_and_exact_numeric_safety():
    def barge(value, words):
        return grounded("propose_setting_change", {"section":"barge_in", "changes":{"enabled":value}, "reason":words}, (words,))
    assert barge(False, "Interruptions should be off.")
    # Semantic booleans are interpreted by the isolated builder, with verbatim provenance.
    def vad(value, words):
        return grounded("propose_setting_change", {"section":"vad","changes":{"confidence_threshold":value},"reason":words}, (words,))
    assert vad(0.4, "Voice activity detection confidence threshold should be 0.4.")
    assert not vad(4, "Voice activity detection confidence threshold should be 0.4.")
    assert not vad(0.4, "Voice activity detection confidence threshold should be 0.45.")


def test_action_requires_exact_identity_and_all_concrete_values():
    args = {"name":"proposal.apply","inputs":{"id":"ac" * 16}}
    assert grounded("request_action", args, (f"Could we go ahead with proposal {args['inputs']['id']}?",))
    assert not grounded("request_action", args, ("ok do it",))
    assert not grounded("request_action", args, ("ac" * 17,))
    assert not grounded("request_action", {**args,"inputs":{"id":args["inputs"]["id"], "force":True}},
                        (f"Force true for {args['inputs']['id']}",))
    assert not grounded("unknown_tool", {}, ("ok do it",))
