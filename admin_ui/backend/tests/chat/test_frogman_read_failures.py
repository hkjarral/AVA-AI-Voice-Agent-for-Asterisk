"""Actual signed private chat preserves connector recovery notices."""

import json
import httpx
import pytest
from .test_apply import people, signed, wire, acknowledge


@pytest.mark.parametrize("reason", ["version", "token", "certificate"])
def test_signed_native_chat_keeps_specific_connector_failure(
    people, signed, monkeypatch, tmp_path, reason
):
    from assistant import runtime
    from assistant.limits import AskLimits
    from services import (
        frogman,
        frogman_settings as connection,
        frogman_groups as groups,
    )
    from src.core.assistant_model import _validate

    _, (person, _, _) = people
    actor = person.on_behalf_of
    monkeypatch.setattr(
        connection.account_audit, "deliver_after_write", lambda store: None
    )
    connection.configure(
        connection.Update(
            expected=1,
            enabled=True,
            origin="https://fixture.invalid",
            token="SYNTHETIC_READ_TOKEN",
        ),
        actor=actor,
    )
    current = groups.public()
    groups.save(
        groups.Update(
            expected=current["version"],
            connection_version=current["connection_version"],
            enabled={g["id"]: True for g in current["groups"]},
        ),
        actor=actor,
    )
    actual = frogman.passive_read

    def native(data):
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=httpx.ByteStream(json.dumps(data).encode()),
        )

    def handler(request):
        if reason == "version":
            return native(
                {"status": "success", "module": "frogman", "version": "2.9.3"}
            )
        if reason == "token":
            return httpx.Response(
                401, stream=httpx.ByteStream(b"PRIVATE_UPSTREAM_BODY")
            )
        import ssl

        try:
            raise ssl.SSLCertVerificationError("PRIVATE_UPSTREAM_BODY")
        except ssl.SSLCertVerificationError as exc:
            raise httpx.ConnectError("PRIVATE_UPSTREAM_BODY", request=request) from exc

    async def transport(config, name, params, *, recheck, transport=None):
        return await actual(
            config,
            name,
            params,
            recheck=recheck,
            transport=httpx.MockTransport(handler),
        )

    monkeypatch.setattr(frogman, "passive_read", transport)
    monkeypatch.setattr(
        runtime, "settings", lambda: {"enabled": True, "provider": "fixture_llm"}
    )
    monkeypatch.setattr(
        runtime,
        "AskLimits",
        lambda: AskLimits(tmp_path / "signed-failure-asks.db", per_user=100),
    )
    completions = []

    async def complete(body):
        _validate(body)
        completions.append(body)
        assert len(completions) == 1
        return {
            "provider": "fixture_llm",
            "model": "fixture-text",
            "model_binding": "1" * 64,
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": "read", "name": "fm_count_extensions", "arguments": {}}
                ],
            },
        }

    monkeypatch.setattr(runtime, "_complete", complete)
    request = {
        **wire(person),
        "text": "Count configured extensions using Frogman.",
        "want_receipt": True,
    }
    response = signed("/internal/chat/message", request)
    assert response.status_code == 200
    value = response.json()
    if not completions:
        acknowledge(signed, wire(person), value)
        response = signed("/internal/chat/message", request)
        assert response.status_code == 200
        value = response.json()
    assert len(completions) == 1
    expected = {
        "version": "2.9.3",
        "token": "rejected AVA's access token",
        "certificate": "certificate is not trusted",
    }[reason]
    assert expected in value["text"] and "AVA Bot" in value["text"]
    assert "PRIVATE_UPSTREAM_BODY" not in json.dumps(value)
    assert not value.get("card") or value["card"].get("kind") not in (
        "action_review",
        "change_applied",
    )
    acknowledge(signed, wire(person), value)
