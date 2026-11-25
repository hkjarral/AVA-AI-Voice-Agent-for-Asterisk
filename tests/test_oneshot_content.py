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
    "text", ["<tel:7|8>", "7@desk", "SIP/7", "٧", "1234567890123456", "1+2"]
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
    "overrides",
    [
        {"is_default": 1},
        {"is_active": 0},
        {"email_enabled": 1},
        {"tools_json": "[]"},
        {"tool_configs_json": "{}"},
        {"extra_json": '{"pre_call_tools":["example"]}'},
    ],
)
def test_agent_requires_fixed_scope(overrides):
    with pytest.raises(ValueError):
        content.validate_agent({**agent(), **overrides})


@pytest.mark.parametrize(
    "field,size",
    [("recipient", 101), ("message", 401), ("greeting", 601), ("prompt", 9001)],
)
def test_overlength_never_truncated(field, size):
    data = dict(number="7", recipient="A", message="M", greeting="Hi", prompt="Help")
    with pytest.raises(ValueError):
        content.CallContent(**{**data, field: "x" * size})
