import json

import pytest

from src.core import oneshot_content as content


def agent():
    return dict(
        id="internal",
        slug="updates",
        is_active=1,
        is_default=0,
        email_enabled=0,
        provider="local",
        prompt="Help.",
        greeting="Hello.",
        tools_json=json.dumps(sorted(content.TOOLS)),
        tool_configs_json=json.dumps(
            {
                "transfer": {
                    "destination_policy": "selected",
                    "destination_keys": ["desk"],
                },
                "microsoft_calendar": {
                    "account_policy": "selected",
                    "account_keys": ["desk"],
                },
            }
        ),
    )


@pytest.mark.parametrize(
    "text,expected",
    [
        ("202-555-0123", "12025550123"),
        ("+1 (202) 555-0123", "12025550123"),
        ("+44 7700 900123", "+447700900123"),
        ("7", "7"),
        ("<tel:+12025550123|(202) 555-0123>", "12025550123"),
    ],
)
def test_normalization_and_matching_tel_label(text, expected):
    assert content.normalize_number(text) == expected


@pytest.mark.parametrize(
    "text", ["<tel:7|8>", "7@desk", "SIP/7", "٧", "123456789012345678901", "1+2"]
)
def test_rejects_non_destinations(text):
    with pytest.raises(ValueError):
        content.normalize_number(text)


def test_validated_agent_hash_changes_with_resource_scope_and_data_is_separate():
    row = agent()
    content.validate_agent(row)
    original = content.agent_hash(row)
    row["updated_at"] = "later"
    assert content.agent_hash(row) == original
    row["tool_configs_json"] = row["tool_configs_json"].replace("desk", "sales")
    assert content.agent_hash(row) != original
    draft = content.CallContent(
        number="7",
        recipient="A",
        message='Say "hello".',
        greeting="Hi.",
        prompt="Help.",
    )
    prompt = content.effective_prompt(draft)
    assert json.loads(prompt.split("APPROVED CALL DATA\n", 1)[1]) == {
        "notification_message": draft.message,
        "recipient_name": "A",
    }
    assert "hangup_call" in prompt


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"is_active": 0}, "Agent is not active."),
        ({"tools_json": "[]"}, "Agent has no hang-up tool."),
        ({"tools_json": None}, "Agent has no hang-up tool."),
        ({"tools_json": '{"hangup_call": false}'}, "Agent has no hang-up tool."),
        ({"tools_json": "not json"}, "Agent has no hang-up tool."),
    ],
)
def test_ineligible_agent_reasons(overrides, reason):
    with pytest.raises(ValueError, match=f"^{reason}$"):
        content.validate_agent({**agent(), **overrides})


def test_missing_agent_reason():
    with pytest.raises(ValueError, match="^Agent not found.$"):
        content.validate_agent(None)


@pytest.mark.parametrize(
    "overrides",
    [
        {"is_default": 1},
        {"email_enabled": 1},
        {"tools_json": '["hangup_call"]', "tool_configs_json": None},
        {"tools_json": '["hangup_call", "send_email_summary", "google_calendar"]'},
        {"tools_json": '{"hangup_call": {}, "blind_transfer": true}'},
        {"tool_configs_json": "{}"},
        {"extra_json": '{"pre_call_tools":["example"]}'},
    ],
)
def test_any_active_agent_with_hangup_is_eligible(overrides):
    row = {**agent(), **overrides}
    content.validate_agent(row)
    assert content.agent_hash(row)


def test_agent_hash_refuses_ineligible_agent():
    with pytest.raises(ValueError):
        content.agent_hash({**agent(), "is_active": 0})


@pytest.mark.parametrize(
    "field,size",
    [("recipient", 101), ("message", 401), ("greeting", 601), ("prompt", 9001)],
)
def test_overlength_never_truncated(field, size):
    data = dict(number="7", recipient="A", message="M", greeting="Hi", prompt="Help")
    with pytest.raises(ValueError):
        content.CallContent(**{**data, field: "x" * size})


def test_destination_keys_with_spaces_follow_the_tools_page_rule():
    from src.tools.runtime_config import normalize_agent_tool_configs

    scope = {"transfer": {"destination_policy": "selected", "destination_keys": ["front desk"]}}
    row = {**agent(), "tool_configs_json": json.dumps(scope)}
    content.validate_agent(row)
    assert content.agent_hash(row)
    assert normalize_agent_tool_configs(scope)["transfer"]["destination_keys"] == ["front desk"]


@pytest.mark.parametrize('raw,dial,key', [
    ('202-555-0123', '2025550123', '12025550123'),
    ('+1 (202) 555-0123', '+12025550123', '12025550123'),
    ('00 44 7700 900123', '00447700900123', '00447700900123'),
    ('90123456789012345678', '90123456789012345678', '90123456789012345678'),
])
def test_approved_dial_is_literal_while_matching_remains_canonical(raw, dial, key):
    draft = content.CallContent(number=raw, recipient='', message='Update', greeting='Hi', prompt='Help')
    assert draft.number == content.normalize_dial_number(raw) == dial
    assert draft.match_key == key


@pytest.mark.parametrize('raw', ['123456789012345678901', '7@desk', '1+2', '<tel:+12025550123|2025550123>'])
def test_literal_dial_rejects_unsafe_or_ambiguous_values(raw):
    with pytest.raises(ValueError):
        content.normalize_dial_number(raw)


def test_delivery_mode_survives_json_and_legacy_content_defaults_to_natural():
    data = dict(number='7', recipient='', message='Exact words', greeting='Hi', prompt='Inbound receptionist background')
    natural = content.CallContent(**data)
    assert natural.verbatim is False
    exact = content.CallContent(**data, verbatim=True)
    assert content.CallContent.model_validate_json(exact.model_dump_json()).verbatim is True
    prompt = content.effective_prompt(exact)
    assert 'word for word' in prompt
    assert 'proactively' in prompt
    assert 'inbound greeting' in prompt
    assert 'calendar account' not in content.BOUNDARY
    assert 'confirm the precise slot and attendee before writing' in content.BOUNDARY


def test_dnc_key_preserves_existing_format_equivalence():
    from src.core.oneshot_controls import number_key
    assert {number_key(value) for value in ['2025550123', '+1 (202) 555-0123', '12025550123']} == {'12025550123'}
    assert content.CallContent(number='+1 (202) 555-0123', recipient='', message='M', greeting='Hi', prompt='Help').number == '+12025550123'


def test_extra_instruction_preserves_saved_background_and_is_bounded():
    draft=content.CallContent(number="007",recipient="",message="The update.",greeting="Hello.",prompt="Saved background.",extra_instruction="Also mention 9 AM.")
    prompt=content.effective_prompt(draft)
    assert prompt.startswith("Saved background.")
    assert prompt.count("Also mention 9 AM.")==1
    with pytest.raises(ValueError):
        content.CallContent.model_validate(draft.model_dump()|{"extra_instruction":"x"*601})
    with pytest.raises(ValueError,match="Redaction"):
        content.CallContent.model_validate(draft.model_dump()|{"extra_instruction":"Use [IDENTITY_REDACTED]"})


@pytest.mark.parametrize("verbatim", [False, True])
def test_outbound_purpose_excludes_unsolicited_service_intake(verbatim):
    draft = content.CallContent(
        number="7",
        recipient="A",
        message="Your delivery arrives Tuesday. Does that work for you?",
        greeting="Hello A.",
        prompt="Saved receptionist background and tool instructions.",
        extra_instruction="If asked, explain the delivery window is 9 AM to noon.",
        verbatim=verbatim,
    )
    prompt = content.effective_prompt(draft)
    assert "Do not offer unsolicited help or start general service intake" in prompt
    assert '"How can I help you today?"' in prompt
    assert "Allow the recipient to respond and answer questions relevant to the approved message" in prompt
    assert "Ask follow-up questions only when needed for the approved purpose" in prompt
    assert "When the message conversation is complete, end respectfully" in prompt
    assert "before asking general questions" not in prompt
    assert prompt.startswith(draft.prompt)
    assert prompt.count(draft.extra_instruction) == 1
    assert content.BOUNDARY in prompt
    assert json.loads(prompt.split("APPROVED CALL DATA\n", 1)[1])["notification_message"] == draft.message
    assert ("word for word" in prompt) is verbatim
