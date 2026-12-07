"""Concrete operand checks without English intent passwords."""
from types import SimpleNamespace

import pytest
from pydantic import BaseModel, ConfigDict

from assistant.draft_grounding import grounded as _grounded


def grounded(*args, **kwargs):
    kwargs.setdefault("directory", [{"slug":"desk", "display_name":"Desk"}])
    from draft_quote_fixtures import quotations
    name,arguments,words=args
    arguments={**arguments,"operator_quotes":quotations(name,arguments,words,kwargs["directory"])}
    return _grounded(name,arguments,words,**kwargs)


def test_field_target_and_value_can_come_from_own_separate_turns():
    args = {"slug":"desk", "changes":{"greeting":"Good morning"}, "reasons":{"greeting":"Requested"}}
    assert grounded("propose_agent_update", args, ("Desk's greeting is too long.", "Good morning would work."))
    assert grounded("propose_agent_update", args, ("Desk greeting should be Good morning.", "Yes please."))
    assert not grounded("propose_agent_update", args, ("Desk greeting is too long.", "Yes please."))


def test_model_can_interpret_a_field_without_a_required_english_label():
    args = {"slug":"desk", "changes":{"greeting":"Good morning"}, "reasons":{"greeting":"Requested"}}
    assert grounded("propose_agent_update", args, ("Have Desk answer the phone with Good morning.",))
    assert not grounded("propose_agent_update", args, ("Have Desk answer the phone more briefly.",))


def test_acknowledgment_word_can_be_a_value_when_explicitly_typed_as_one():
    args = {"slug":"desk", "changes":{"greeting":"Yes"}, "reasons":{"greeting":"Requested"}}
    assert grounded("propose_agent_update", args, ("Desk greeting should say Yes.",))


def test_reverse_action_uses_natural_words_and_exact_proposal_identity():
    proposal = "ab" * 16
    args = {"name":"proposal.undo", "inputs":{"id":proposal}}
    assert grounded("request_action", args, (f"Put proposal {proposal} back the way it was.",))
    assert not grounded("request_action", args, ("Put that back the way it was.",))


def test_registered_boolean_action_requires_quoted_typed_operands(monkeypatch):
    from services import chat_actions

    class Inputs(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")
        enabled: bool

    monkeypatch.setitem(chat_actions.ACTIONS, "fixture.toggle", SimpleNamespace(inputs=Inputs))
    # A future action must define its operand meaning before typed interruption
    # intent can ground its arbitrary `enabled` parameter.
    assert grounded("request_action", {"name":"fixture.toggle", "inputs":{"enabled":False}, "operator_evidence":"Interruptions should be off."},
                    ("Interruptions should be off.",))
    assert not _grounded("request_action", {"name":"fixture.toggle", "inputs":{"enabled":True}},
                        ("Interruptions should be off.",))


def test_operand_free_action_requires_clarification(monkeypatch):
    from services import chat_actions

    class Inputs(BaseModel):
        model_config = ConfigDict(strict=True, extra="forbid")

    monkeypatch.setitem(chat_actions.ACTIONS, "fixture.empty", SimpleNamespace(inputs=Inputs))
    assert not grounded("request_action", {"name":"fixture.empty", "inputs":{}}, ("Yes please.",))


@pytest.mark.parametrize("message", ["remember Desk greeting should be Canary", "/note Desk greeting should be Canary",
                                     "Desk greeting should be Canary; password is secret-value"])
def test_even_direct_grounding_calls_reject_command_and_sensitive_payloads(message):
    args = {"slug":"desk", "changes":{"greeting":"Canary"}, "reasons":{"greeting":"Requested"}}
    assert not grounded("propose_agent_update", args, (message,))


def test_engine_identifier_cannot_be_rewritten_from_punctuation_variant():
    args = {"slug":"desk", "changes":{"engine":"voice_one"}, "reasons":{"engine":"Requested"}}
    assert not grounded("propose_agent_update", args, ("Desk engine voice-one please.",))
    assert grounded("propose_agent_update", args, ("Desk engine voice_one please.",))


@pytest.mark.parametrize("name", ["desk-backup", "desk_backup", "other.desk"])
def test_agent_target_cannot_be_truncated_from_a_different_identifier(name):
    args = {"slug":"desk", "changes":{"greeting":"Hello"}, "reasons":{"greeting":"Requested"}}
    assert not grounded("propose_agent_update", args, (f"{name} greeting should say Hello.",))
