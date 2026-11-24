import pytest

from assistant.dispatcher import ToolError, call_tool
from assistant.registry import tool_schemas
from services import knowledge_writes as writes
from services.principal import Principal
from services.revisions import Actor
from src.knowledge import vault


def reader(*caps, kind="user", acting_for=None):
    return Principal(kind, "fixture", "fixture", frozenset(caps), False, acting_for)


@pytest.fixture
def accepted(tmp_path, monkeypatch):
    state = tmp_path / "private"
    state.mkdir(mode=0o700)
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    writes.ensure_layout()
    writes.create_folder("Desk", actor=Actor("operator", "user", "fixture"))
    writes.create_note(
        "Desk/Hours.md",
        "# Orchid\nOrchid counter hours start at noon.",
        actor=Actor("operator", "user", "fixture"),
    )
    writes.create_note(
        "Herb.md",
        "# Thyme\nThyme counter hours start at dusk.",
        actor=Actor("operator", "user", "fixture"),
    )
    return writes._layout()


@pytest.mark.asyncio
async def test_all_accepted_folders_use_typed_passages_for_authorized_readers(accepted):
    direct = reader("config.read")
    delegated = reader("config.read", kind="service", acting_for=direct)
    for principal, question, path in (
        (direct, "Thyme counter hours", "Herb.md"),
        (delegated, "Orchid counter hours", "Desk/Hours.md"),
    ):
        names = [entry["function"]["name"] for entry in tool_schemas(principal)]
        assert "search_knowledge" in names
        result = await call_tool(principal, "search_knowledge", {"query": question})
        assert result["status"] == "ok"
        passage = result["passages"][0]
        assert passage["note"] == path and question in passage["text"]
        assert (
            {"text", "source", "note", "section", "effective"}
            <= set(passage)
            <= {"text", "source", "note", "section", "effective", "linked_from"}
        )
    empty = await call_tool(
        direct, "search_knowledge", {"query": "undiscoverablelevitation"}
    )
    assert empty == {"status": "no_match", "passages": []}
    accepted.vault.rename(accepted.vault.with_name("offline-vault"))
    unavailable = await call_tool(
        direct, "search_knowledge", {"query": "Thyme counter hours"}
    )
    assert unavailable == {"status": "unavailable", "passages": []}


@pytest.mark.asyncio
async def test_rejects_non_granted_or_invalid_arguments_before_access():
    for principal in (
        reader("calls.read"),
        reader("config.read", kind="service", acting_for=reader("calls.read")),
        reader("calls.read", kind="service", acting_for=reader("config.read")),
    ):
        assert "search_knowledge" not in [
            obj["function"]["name"] for obj in tool_schemas(principal)
        ]
        with pytest.raises(ToolError, match="forbidden"):
            await call_tool(principal, "search_knowledge", {"folders": ["General"]})
    for args in (
        {},
        {"query": " "},
        {"query": "x" * 4001},
        {"query": "hours", "folders": ["General"]},
    ):
        with pytest.raises(ToolError, match="bad_args"):
            await call_tool(reader("config.read"), "search_knowledge", args)


def test_real_gateway_delegation_and_assistant_service_read_only_accepted_prose(
    accepted,
):
    import secrets
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api.assistant import create_tool_router
    from services.accounts import AccountStore
    from services.principal import get_principal
    from services.route_policy import enforce
    from services.service_identities import issue_service_token

    account = AccountStore().create(
        "knowledge-reader", secrets.token_urlsafe(32), "viewer"
    )
    gateway = issue_service_token("gateway")
    assistant = issue_service_token("assistant")
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(create_tool_router(get_principal))
    path = "/api/assistant/tools/search_knowledge"
    token = "synthetic-secret-orchid-token"
    digits = "+1 (202) 555-0149"
    writes.create_note(
        "Desk/Almond.md",
        f"# Almond {digits}\nAlmond admission includes pistachios. Bearer {token}",
        actor=Actor("operator", "user", "fixture"),
    )
    with TestClient(app) as client:
        for bearer, other in (
            (assistant, {}),
            (gateway, {"X-AVA-On-Behalf-Of": account.id}),
        ):
            headers = {"Authorization": "Bearer " + bearer, **other}
            result = client.post(
                path,
                json={"query": "Almond admission includes pistachios"},
                headers=headers,
            )
            assert result.status_code == 200
            text = result.text
            assert (
                "Almond admission includes pistachios" in text
                and token not in text
                and digits not in text
            )
            assert result.json()["passages"][0]["section"].startswith("Almond")
        assert (
            client.post(
                path, json={}, headers={"Authorization": "Bearer " + gateway}
            ).status_code
            == 400
        )
        assert (
            client.post(
                path,
                json={},
                headers={
                    "Authorization": "Bearer " + assistant,
                    "X-AVA-On-Behalf-Of": account.id,
                },
            ).status_code
            == 403
        )
        assert client.post(path, json={}).status_code == 401
