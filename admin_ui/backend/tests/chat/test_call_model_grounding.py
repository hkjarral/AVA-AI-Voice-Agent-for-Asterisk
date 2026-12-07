"""Normalised destinations and exact source excerpts survive the model path."""

from datetime import datetime, timedelta, timezone
import json

import pytest

from .test_apply import people, signed, wire, acknowledge
from .test_actions_model import model
from .installations import source


@pytest.fixture
def caller(people, tmp_path, monkeypatch):
    from agents_store import AgentsStore
    from services import (
        chat_authority,
        chat_action_settings,
        chat_call_flow,
        oneshot_controls,
    )
    from src.core.call_history import CallHistoryStore
    from src.core.oneshot_content import TOOLS
    import settings

    store, (old, _, _) = people
    store.update(old.on_behalf_of.id, extra_capabilities=("outbound.call",))
    person = chat_authority.resolve("telegram", old.external_id, **source())
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setenv("CALL_HISTORY_DB_PATH", str(tmp_path / "history.db"))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))
    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    (tmp_path / "base.yaml").write_text(
        "default_provider: local\nproviders:\n  local:\n    type: local\n    enabled: true\n"
    )
    (tmp_path / "local.yaml").write_text("{}\n")
    (tmp_path / ".env").write_text("")
    with AgentsStore() as db:
        db.create(
            display_name="Inbound",
            slug="inbound",
            provider="local",
            prompt="Help",
            greeting="Hi",
        )
        db.create(
            display_name="Outbound",
            slug="outbound",
            provider="local",
            prompt="Give the approved update.",
            greeting="Hello.",
            tools_json=json.dumps(sorted(TOOLS)),
            tool_configs_json=json.dumps(
                {
                    "transfer": {
                        "destination_policy": "selected",
                        "destination_keys": ["desk"],
                    },
                    "microsoft_calendar": {
                        "account_policy": "selected",
                        "account_keys": ["main"],
                    },
                }
            ),
            email_enabled=False,
        )
    CallHistoryStore()
    before = oneshot_controls.view()["settings"]
    now = datetime.now(timezone.utc)
    values = {key: before[key] for key in oneshot_controls.SETTING_FIELDS}
    values.update(
        timezone="UTC",
        window_start=(now - timedelta(hours=1)).strftime("%H:%M"),
        window_end=(now + timedelta(hours=1)).strftime("%H:%M"),
        outbound_agent_slug="outbound",
    )
    oneshot_controls.configure(
        values, {}, expected=before["version"], actor=person.on_behalf_of
    )
    chat_action_settings.configure_action(
        "call.place", True, expected=1, actor=person.on_behalf_of
    )
    with store.transaction() as db:
        chat_call_flow.observe_boot_in(
            db,
            person.channel,
            person.generation,
            person.installation_binding,
            "d" * 32,
            int(now.timestamp()),
            True,
        )
    return store, person


@pytest.mark.parametrize(
    "words,recipient,message",
    [
        (
            "Give Maria a ring on 415-555-0123, her order is ready",
            "Maria",
            "her order is ready",
        ),
        (
            "Llama a María al 415-555-0123 y dile que su pedido está listo",
            "María",
            "su pedido está listo",
        ),
    ],
)
def test_model_path_normalises_typed_phone_without_requiring_english_grammar(
    caller, signed, monkeypatch, words, recipient, message
):
    from services.chat_call_request import parse_request
    from src.core import oneshot_jobs as jobs

    store, person = caller
    from services import business_profile
    monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile(bot_name="Ava", business_name="Example"))
    assert parse_request(words) is None
    args = {
        "name": "call.place",
        "inputs": {"number": "4155550123", "recipient": recipient, "message": message},
        "operator_quotes": {
            "name": words,
            "inputs.number": "415-555-0123",
            "inputs.recipient": recipient,
            "inputs.message": message,
        },
    }
    wires = model(monkeypatch, args)
    identity = wire(person)
    request = {**identity, "text": words, "want_receipt": True}
    response = signed("/internal/chat/message", request).json()
    if response.get("kind") == "text" and "stored" in response.get("text", ""):
        acknowledge(signed, identity, response)
        response = signed("/internal/chat/message", request).json()
    assert response.get("card", {}).get("kind") == "action_review", response
    assert len(wires) >= 2 and all(
        "operator_messages" in json.dumps(body) for body in wires[1::2]
    )
    fields = dict(response["card"]["fields"])
    assert fields["Number"] == "4155550123"
    assert fields["Greeting"] == "Hi, I am Ava, calling from Example, and I have a message for you."
    with store.transaction() as db:
        intent = db.execute(
            "SELECT payload FROM chat_action_intents WHERE name='call.place'"
        ).fetchone()
        assert (
            db.execute(
                "SELECT count(*) FROM chat_action_usage WHERE name='call.place'"
            ).fetchone()[0]
            == 0
        )
    from services.chat_actions import ACTIONS
    from services.chat_action_dispatch import _stored_inputs

    document = json.loads(intent["payload"])
    assert document["operator_quotes"]["inputs.number"] == "415-555-0123"
    job = jobs.get(_stored_inputs(ACTIONS["call.place"], intent["payload"]).job_id)
    assert job["content"]["number"] == "4155550123"
    assert job["state"] == "draft" and job["attempt_id"] is None


def test_native_card_displays_exact_builder_citation_present_in_typed_words(
    caller, signed, monkeypatch
):
    from agents_store import AgentsStore
    from services import chat_action_settings

    _, person = caller
    chat_action_settings.configure_action(
        "agent.set_enabled", True, expected=1, actor=person.on_behalf_of
    )
    words = "Please take Outbound offline while I finish this audit."
    citation = "offline"
    args = {
        "name": "agent.set_enabled",
        "inputs": {"slug": "outbound", "enabled": False},
        "operator_quotes": {
            "name": "take Outbound offline",
            "inputs.slug": "Outbound",
            "inputs.enabled": citation,
        },
    }
    model(monkeypatch, args)
    identity = wire(person)
    request = {**identity, "text": words, "want_receipt": True}
    response = signed("/internal/chat/message", request).json()
    if response.get("kind") == "text" and "stored" in response.get("text", ""):
        acknowledge(signed, identity, response)
        response = signed("/internal/chat/message", request).json()
    assert response.get("card", {}).get("kind") == "action_review", response
    assert dict(response["card"]["fields"])["You said (inputs.enabled)"] == citation
    assert citation in words
    with AgentsStore() as db:
        assert db.get_by_slug("outbound")["is_active"]


@pytest.mark.parametrize(
    "quote,value,accepted",
    [
        ("(415) 555-0123", "4155550123", True),
        ("415.555.0123", "14155550123", False),
        ("+1 (415) 555-0123", "14155550123", False),
        ("+1 (415) 555-0123", "+14155550123", True),
        ("+44 (20) 7946-0123", "+442079460123", True),
        ("44 (20) 7946-0123", "+442079460123", False),
        ("+44 (20) 7946-0123", "442079460123", False),
        ("515-555-0123", "4155550123", False),
        ("order1415555012345", "14155550123", False),
        ("1415555012345", "14155550123", False),
        ("415 555 order 0123", "4155550123", False),
    ],
)
def test_phone_quote_equivalence_preserves_destination_and_numeric_boundaries(
    quote, value, accepted
):
    from services.chat_call_request import quoted_number

    assert quoted_number(quote, value) is accepted


@pytest.mark.parametrize(
    "words,phone_quote,model_number",
    [
        (
            "Give Maria a ring on 415-555-0123, her order is ready",
            "415-555-0123",
            "4155559999",
        ),
        (
            "Give Maria a ring on 415-555-01239, her order is ready",
            "415-555-0123",
            "4155550123",
        ),
        (
            "Llama a Maria al +44 (20) 7946-0123; her order is ready",
            "+44 (20) 7946-0123",
            "442079460123",
        ),
    ],
)
def test_model_cannot_substitute_digits_or_drop_international_plus(
    caller, signed, monkeypatch, words, phone_quote, model_number
):
    store, person = caller
    model(
        monkeypatch,
        {
            "name": "call.place",
            "inputs": {
                "number": model_number,
                "recipient": "Maria",
                "message": "her order is ready",
            },
            "operator_quotes": {
                "name": words,
                "inputs.number": phone_quote,
                "inputs.recipient": "Maria",
                "inputs.message": "her order is ready",
            },
        },
    )
    identity = wire(person)
    request = {**identity, "text": words, "want_receipt": True}
    response = signed("/internal/chat/message", request).json()
    if response.get("kind") == "text" and "stored" in response.get("text", ""):
        acknowledge(signed, identity, response)
        response = signed("/internal/chat/message", request).json()
    assert response.get("card", {}).get("kind") != "action_review", response
    from src.core import oneshot_jobs as jobs

    with jobs._database() as db:
        assert db.execute("SELECT count(*) FROM chat_oneshot_jobs").fetchone()[0] == 0
