"""The model can create reviewed drafts. No callable tool can approve one."""

import sys
from types import ModuleType
from unittest.mock import Mock
from uuid import uuid4

import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.registry import tool_schemas
from services.principal import Principal

ADMIN = Principal(
    "user",
    "test-admin",
    "admin",
    frozenset({"calls.read", "config.read", "config.approve"}),
    True,
)
VIEWER = Principal("user", "viewer", "viewer", frozenset({"config.read"}), False)
HASH = "abcdef" + "1234567" + "f" * 51
TOOLS = {
    "propose_agent_create": {
        "draft": {"display_name": "Gallery", "engine": "studio", "greeting": "Welcome"},
        "reasons": {
            "display_name": "Name the desk.",
            "engine": "Use the chosen voice service.",
            "greeting": "Welcome visitors.",
        },
    },
    "propose_agent_update": {
        "slug": "gallery",
        "changes": {"greeting": "Hello"},
        "reasons": {"greeting": "Shorten the greeting."},
    },
    "propose_setting_change": {
        "section": "barge_in",
        "changes": {"enabled": False},
        "reason": "Allow an uninterrupted greeting.",
    },
}


@pytest.fixture
def proposals_site(tmp_path, monkeypatch):
    from assistant import gate
    import assistant.settings

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(
        assistant.settings,
        "settings",
        lambda **kwargs: {"enabled": True, "provider": "studio", "model": "qualified", "qualification": "c" * 64},
    )
    monkeypatch.setattr(
        gate,
        "is_open",
        lambda provider, model, qualification: qualification == "c" * 64 and (provider, model) == ("studio", "qualified"),
    )
    apply = ModuleType("assistant.proposal_apply")
    store = ModuleType("assistant.proposals")

    def prepare(kind, target, requested, *, validate_only):
        assert validate_only is True
        if kind == "setting_change":
            return [{"path": "barge_in.enabled", "before": True, "after": False}]
        if requested.get("engine", "studio") != "studio" or "missing" in requested.get(
            "tools", []
        ):
            raise ValueError("not_proposable")
        return [
            {
                "path": ("provider" if k == "engine" else k),
                "before": {"missing": True},
                "after": v,
            }
            for k, v in requested.items()
        ]

    def create(kind, target, changes, reasons, summary, *, requested_by, requested_via):
        return {
            "id": str(uuid4()),
            "version": 1,
            "content_hash": HASH,
            "state": "pending",
            "summary": summary,
            "changes": changes,
            "reasons": reasons,
        }

    apply.prepare = Mock(side_effect=prepare)
    store.create = Mock(side_effect=create)
    monkeypatch.setitem(sys.modules, "assistant.proposal_apply", apply)
    monkeypatch.setitem(sys.modules, "assistant.proposals", store)
    import services.agent_writes, services.config_writers

    for mod, name in (
        (services.agent_writes, "write_agent"),
        (services.config_writers, "record_file_text"),
    ):
        monkeypatch.setattr(
            mod, name, Mock(side_effect=AssertionError("live writer called"))
        )
    return apply.prepare, store.create


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(TOOLS))
async def test_tools_only_validate_and_create_pending_proposals(proposals_site, name):
    prepare, create = proposals_site
    result = await call_tool(ADMIN, name, TOOLS[name])
    assert (
        result["proposal_id"]
        and result["content_hash"] == HASH
        and result["version"] == 1
    )
    assert result["reasons"] and set(result["reasons"]) == {
        row["path"] for row in result["changes"]
    }
    assert prepare.call_count == create.call_count == 1
    assert create.call_args.kwargs == {"requested_by": ADMIN, "requested_via": "web"}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", list(TOOLS))
async def test_unqualified_model_cannot_store_drafts(proposals_site, monkeypatch, name):
    from assistant import gate

    monkeypatch.setattr(gate, "is_open", lambda *_: False)
    with pytest.raises(ToolError, match="proposals_disabled"):
        await call_tool(ADMIN, name, TOOLS[name])
    assert not any(mock.called for mock in proposals_site)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "principal",
    [
        VIEWER,
        Principal("user", "u", "limited", frozenset({"config.read"}), True),
        Principal(
            "service",
            "gateway",
            "gateway",
            ADMIN.capabilities,
            False,
            on_behalf_of=ADMIN,
        ),
    ],
)
async def test_unauthorized_principal_never_sees_or_creates_draft(
    proposals_site, principal
):
    assert not set(TOOLS) & {
        entry["function"]["name"] for entry in tool_schemas(principal)
    }
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(
            principal, "propose_agent_update", TOOLS["propose_agent_update"]
        )
    assert not any(mock.called for mock in proposals_site)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "changes, reasons",
    [
        ({"greeting": "Hello"}, {}),
        ({"prompt": "Test"}, {"prompt": "  "}),
        ({"tools": ["missing"]}, {"tools": "Add lookup."}),
        ({"engine": "missing"}, {"engine": "Use the chosen provider."}),
        ({"api_key": "test"}, {"api_key": "Change."}),
        (
            {"advanced": {"transfer_destination": "example"}},
            {"advanced.transfer_destination": "Change."},
        ),
        ({"unknown": "example"}, {"unknown": "Change."}),
    ],
)
async def test_bad_changes_and_missing_reason_leave_no_proposal(
    proposals_site, changes, reasons
):
    with pytest.raises(ToolError) as error:
        await call_tool(
            ADMIN,
            "propose_agent_update",
            {"slug": "gallery", "changes": changes, "reasons": reasons},
        )
    assert error.value.code in {
        "bad_args",
        "not_proposable",
        "missing_reason",
        "secret_in_proposal",
    }
    assert not proposals_site[1].called
