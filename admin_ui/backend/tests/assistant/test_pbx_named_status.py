"""Current scoped names select only the explicitly configured/native identity."""

from unittest.mock import AsyncMock
import json, time
import pytest
from services import chat_phone_lines as lines
from assistant.dispatcher import call_tool
from services.pbx_state import PBXState, PBXStateClient
from services.principal import Principal


def assert_extension_hidden(result, extension):
    """Check every returned text field, keeping numeric observation times out of the search."""
    if isinstance(result, dict):
        for key, value in result.items():
            assert_extension_hidden(key, extension)
            assert_extension_hidden(value, extension)
    elif isinstance(result, list):
        for value in result:
            assert_extension_hidden(value, extension)
    elif isinstance(result, str):
        assert extension not in result


@pytest.fixture
def named(tmp_path, monkeypatch):
    import auth
    from services.accounts import AccountStore

    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    person = store.create("operator", "fictional-sample-password", "admin")
    actor = Principal("user", person.id, person.username, person.capabilities, True)
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    from agents_store import AgentsStore

    with AgentsStore() as db:
        db.create(
            slug="front_desk",
            display_name="Front desk",
            provider="local",
            prompt="Help",
            greeting="Hi",
            tools_json='["attended_transfer"]',
        )
    from services import chat_alert_sources

    monkeypatch.setattr(
        chat_alert_sources,
        "_config",
        lambda: {
            "tools": {
                "transfer": {
                    "technology": "PJSIP",
                    "destinations": {
                        "maria": {
                            "type": "extension",
                            "target": "201",
                            "description": "Maria's phone",
                        }
                    },
                }
            }
        },
    )
    sample = PBXState(
        observed_at=time.time(),
        coverage={"state": "known", "since": time.time()},
        live_channels=0,
        queued_callers=0,
        endpoints=[
            {
                "technology": "PJSIP",
                "resource": "201",
                "state": "online",
                "since": time.time(),
            },
            {
                "technology": "SIP",
                "resource": "201",
                "state": "offline",
                "since": time.time(),
            },
            {
                "technology": "PJSIP",
                "resource": "202",
                "state": "offline",
                "since": time.time(),
            },
        ],
        queues=[],
    )
    monkeypatch.setattr(PBXStateClient, "read", AsyncMock(return_value=sample))
    return actor


@pytest.mark.asyncio
async def test_extension_name_and_agent_scope_resolve_actual_native_target(named):
    result = await call_tool(
        named, "pbx_extension_status", {"name": "Maria's phone", "agent": "Front desk"}
    )
    assert result["state"] == "healthy" and [
        e["resource"] for e in result["endpoints"]
    ] == ["201"]
    unknown = await call_tool(
        named, "pbx_extension_status", {"name": "Invented person"}
    )
    assert (
        unknown["state"] == "unknown"
        and unknown["endpoints"] == []
        and "?" in unknown["clarification"]
    )
    assert_extension_hidden(unknown, "202")
    assert (
        PBXStateClient.read.await_count == 1
    ), "unknown names must not fall back to an aggregate/native guessed target"


@pytest.mark.asyncio
async def test_single_line_generic_alias_and_multiple_lines_question(
    named, monkeypatch
):
    from services import pbx_commands

    rows = [
        {
            "registration_id": "a" * 24,
            "status": "registered",
            "default_name": "Callcentric out",
        }
    ]

    async def sample(_):
        return pbx_commands.RegistrationDirectory(
            observed_at=time.time(), coverage="known", registrations=rows.copy()
        )

    monkeypatch.setattr(lines, "_sample", sample)
    single = await call_tool(named, "pbx_trunk_status", {"name": "the main line"})
    assert single["state"] == "healthy" and single["registration"] == "registered"
    rows.append(
        {
            "registration_id": "b" * 24,
            "status": "unregistered",
            "default_name": "Second carrier",
        }
    )
    multiple = await call_tool(named, "pbx_trunk_status", {"name": "the main line"})
    assert multiple["state"] == "unknown" and "?" in multiple["clarification"]
    assert set(multiple["choices"]) == {"Callcentric out", "Second carrier"}
    exact = await call_tool(named, "pbx_trunk_status", {"name": "Second carrier"})
    assert exact["registration"] == "unregistered" and exact["state"] == "not_healthy"
    assert "a" * 24 not in json.dumps(multiple) and "b" * 24 not in json.dumps(exact)


@pytest.mark.asyncio
async def test_ambiguous_destinations_and_actual_agent_subset_never_guess(
    named, monkeypatch
):
    from services import chat_alert_sources

    cfg = {
        "tools": {
            "transfer": {
                "technology": "PJSIP",
                "destinations": {
                    "office": {
                        "type": "extension",
                        "target": "201",
                        "description": "Maria's phone",
                    },
                    "remote": {
                        "type": "extension",
                        "target": "202",
                        "description": "Maria's phone",
                    },
                },
            }
        }
    }
    monkeypatch.setattr(chat_alert_sources, "_config", lambda: cfg)
    result = await call_tool(
        named, "pbx_extension_status", {"name": "Maria's phone", "agent": "Front desk"}
    )
    assert (
        result["state"] == "unknown"
        and result["endpoints"] == []
        and "?" in result["clarification"]
    )
    from agents_store import AgentsStore

    with AgentsStore() as db:
        db.update(
            "front_desk",
            tool_configs_json=json.dumps(
                {
                    "transfer": {
                        "destination_policy": "selected",
                        "destination_keys": ["office"],
                    }
                }
            ),
        )
    scoped = await call_tool(
        named, "pbx_extension_status", {"name": "Maria's phone", "agent": "Front desk"}
    )
    assert scoped["state"] == "healthy" and [
        e["resource"] for e in scoped["endpoints"]
    ] == ["201"]
    assert_extension_hidden(scoped, "202")


@pytest.mark.asyncio
async def test_counts_group_names_never_load_identity_authority_or_helper(
    named, monkeypatch
):
    from services.chat_authority import ChatPrincipal
    import services.chat_authority as authority

    group = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        frozenset({"config.read"}),
        False,
        audience="counts",
    )
    monkeypatch.setattr(authority, "current", lambda _: True)
    no_read = AsyncMock(side_effect=AssertionError("no identity read for groups"))
    monkeypatch.setattr(lines, "_sample", no_read)
    assert await call_tool(group, "pbx_trunk_status", {"name": "the main line"}) == {
        "state": "unknown"
    }
    assert await call_tool(
        group, "pbx_extension_status", {"name": "Maria's phone"}
    ) == {"state": "unknown"}
    no_read.assert_not_awaited()
    assert PBXStateClient.read.await_count == 0
