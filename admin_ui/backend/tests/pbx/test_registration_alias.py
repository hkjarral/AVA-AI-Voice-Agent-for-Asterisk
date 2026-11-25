"""Exact ordinary display alias reuses the existing bounded registration reader."""

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI
from assistant.dispatcher import call_tool, ToolError
from services import pbx_catalog, pbx_commands, chat_authority
from services.principal import Principal, get_principal
from services.chat_authority import ChatPrincipal
from pbx_helper import catalog

PERSON = Principal("user", "fixture", "Operator", frozenset({"config.read"}), False)
DATA = {
    "observed_registrations": 4,
    "registered_registrations": 1,
    "unregistered_registrations": 1,
    "rejected_registrations": 1,
    "stopped_registrations": 1,
}


def sample():
    return pbx_commands.RegistrationObservation(
        observed_at=time.time(),
        coverage="known",
        registrations=[
            {"registration_id": f"{index:024x}", "status": status}
            for index, status in enumerate(
                ["registered", "unregistered", "rejected", "stopped"]
            )
        ],
    )


@pytest.fixture
def reader(monkeypatch):
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)
    observe = AsyncMock(return_value=sample())
    monkeypatch.setattr(pbx_commands, "_observe", observe)
    monkeypatch.setattr(
        pbx_catalog,
        "_observe",
        lambda *a, **k: pytest.fail("must not use generic helper catalog"),
    )
    return observe


@pytest.mark.asyncio
async def test_exact_request_ordinary_direct_chat_and_browser_api(reader, monkeypatch):
    from api.pbx_catalog import router

    assert catalog.resolve_request("pjsip show registrations") == (
        "registrations",
        None,
    )
    actor = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        PERSON.capabilities,
        False,
        PERSON,
        audience="direct",
    )
    monkeypatch.setattr(chat_authority, "current", lambda _: True)
    result = await call_tool(
        actor, "pbx_curated_read", {"command": "pjsip show registrations"}
    )
    assert result["data"] == DATA and "registration_id" not in json.dumps(result)
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: PERSON
    import services.principal as authority

    monkeypatch.setattr(
        authority,
        "_resolve_session",
        lambda _: (PERSON, Obj(must_change_password=False), None),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://local",
        headers={"Authorization": "Bearer synthetic"},
    ) as client:
        response = await client.post(
            "/api/pbx/catalog/read", json={"command": "pjsip show registrations"}
        )
    assert response.status_code == 200 and response.json()["data"] == DATA
    assert response.headers["cache-control"] == "no-store"
    assert reader.await_count == 2


@pytest.mark.asyncio
async def test_disabled_and_nonhuman_or_group_never_probe(reader, monkeypatch):
    actor = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        PERSON.capabilities,
        False,
        PERSON,
        audience="counts",
    )
    for who in [
        actor,
        Principal("service", "assistant", "assistant", PERSON.capabilities, False),
        Principal("token", "fixture", "fixture", PERSON.capabilities, False),
        replace(PERSON, capabilities=frozenset()),
    ]:
        with pytest.raises(ToolError):
            await call_tool(
                who, "pbx_curated_read", {"command": "pjsip show registrations"}
            )
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: False)
    assert (
        await call_tool(
            PERSON, "pbx_curated_read", {"command": "pjsip show registrations"}
        )
    )["reason"] == "disabled"
    reader.assert_not_awaited()


@pytest.mark.asyncio
async def test_revoked_direct_scope_is_rechecked_after_read(reader, monkeypatch):
    actor = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        PERSON.capabilities,
        False,
        PERSON,
        audience="direct",
    )
    states = iter([True, False])
    monkeypatch.setattr(chat_authority, "current", lambda _: next(states))
    with pytest.raises(ToolError):
        await call_tool(
            actor, "pbx_curated_read", {"command": "pjsip show registrations"}
        )


@pytest.mark.asyncio
async def test_alias_shares_existing_pending_reader_without_extra_polling(monkeypatch):
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def observe(**kwargs):
        calls.append(kwargs)
        started.set()
        await release.wait()
        return sample()

    monkeypatch.setattr(pbx_commands, "_observe", observe)
    original = asyncio.create_task(pbx_commands.read_registrations(PERSON))
    await started.wait()
    try:
        assert (
            await call_tool(
                PERSON, "pbx_curated_read", {"command": "pjsip show registrations"}
            )
        )["reason"] == "busy"
    finally:
        release.set()
        await original
    assert len(calls) == 1


@pytest.mark.parametrize(
    "command",
    [
        "pjsip show registrations extra",
        "pjsip show registration",
        "pjsip show registrations;quit",
        "pjsip show registrations ../x",
        "pjsip show registrations\n",
    ],
)
def test_alias_never_adds_command_grammar(command):
    with pytest.raises(catalog.Refused):
        catalog.resolve_request(command)


@pytest.fixture(autouse=True)
def opted_in_fixture(monkeypatch, tmp_path):
    from assistant import runtime
    from assistant.limits import AskLimits

    monkeypatch.setattr(
        runtime, "settings", lambda: {"enabled": True, "provider": "fixture_llm"}
    )
    monkeypatch.setattr(
        runtime, "AskLimits", lambda: AskLimits(tmp_path / "asks.db", per_user=100)
    )


@pytest.mark.asyncio
async def test_normal_assistant_literal_runs_actual_tool_under_existing_limits(
    reader, monkeypatch
):
    from assistant import runtime

    def reply(text=None, calls=()):
        return {
            "provider": "fixture_llm",
            "model": "fixture-text",
            "model_binding": "1" * 64,
            "message": {
                "role": "assistant",
                "content": text,
                "tool_calls": list(calls),
            },
        }

    def invoke(name, arguments, identifier):
        return {"id": identifier, "name": name, "arguments": arguments}

    requests = []

    class Script:
        def __init__(self, *turns):
            self.turns = iter(turns)
            self.requests = requests

        async def __call__(self, body):
            self.requests.append(body)
            return next(self.turns)

    person = replace(PERSON, capabilities=PERSON.capabilities | {"calls.read"})
    actor = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        person.capabilities,
        False,
        person,
        audience="direct",
    )
    monkeypatch.setattr(chat_authority, "current", lambda _: True)
    script = Script(
        reply(
            calls=[
                invoke(
                    "pbx_curated_read",
                    {"command": "pjsip show registrations"},
                    "registration-read",
                )
            ]
        ),
        reply("One registration is registered."),
    )
    monkeypatch.setattr(runtime, "_complete", script)
    answer = await runtime.ask(actor, "pjsip show registrations")
    assert answer.text == "One registration is registered."
    assert [(row.name, row.ok) for row in answer.tool_trace] == [
        ("pbx_curated_read", True)
    ]
    assert "000000000000000000000000" not in json.dumps(script.requests)
    assert reader.await_count == 1


@pytest.mark.asyncio
async def test_browser_session_scope_change_during_read_refuses(reader, monkeypatch):
    from api.pbx_catalog import router
    import services.principal as authority

    monkeypatch.setattr(
        authority,
        "_resolve_session",
        lambda _: (
            replace(PERSON, capabilities=frozenset()),
            Obj(must_change_password=False),
            None,
        ),
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: PERSON
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://local",
        headers={"Authorization": "Bearer synthetic"},
    ) as client:
        response = await client.post(
            "/api/pbx/catalog/read", json={"command": "pjsip show registrations"}
        )
    assert response.status_code == 403 and "observed_registrations" not in response.text


@pytest.mark.asyncio
async def test_disable_during_read_and_stale_observation_never_return_counts(
    reader, monkeypatch
):
    enabled = True
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: enabled)

    async def observed(**kwargs):
        nonlocal enabled
        enabled = False
        return sample()

    reader.side_effect = observed
    assert (
        await call_tool(
            PERSON, "pbx_curated_read", {"command": "pjsip show registrations"}
        )
    )["reason"] == "disabled"
    enabled = True
    reader.side_effect = None
    reader.return_value = sample().model_copy(update={"observed_at": time.time() - 16})
    assert (
        await call_tool(
            PERSON, "pbx_curated_read", {"command": "pjsip show registrations"}
        )
    )["reason"] == "invalid_evidence"
