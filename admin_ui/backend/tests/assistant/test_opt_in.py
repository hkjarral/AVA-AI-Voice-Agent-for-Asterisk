from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from assistant.testing import FakePrincipal


@pytest.mark.asyncio
async def test_absent_or_disabled_setting_never_sends_questions_to_a_model(monkeypatch, tmp_path):
    from api import config
    from assistant import runtime
    from assistant.limits import AskLimits
    monkeypatch.setattr(runtime, "AskLimits", lambda: AskLimits(tmp_path / "quota.db"))
    complete = AsyncMock()
    monkeypatch.setattr(runtime, "_complete", complete)
    for section in ({}, {"operator_assistant":{"enabled": False, "provider":"local_llm"}},
                    {"operator_assistant":{"enabled": True, "provider":"missing_llm"}}):
        monkeypatch.setattr(config, "_read_merged_config_dict", lambda: section)
        answer = await runtime.ask(FakePrincipal("calls.read"), "Hello")
        assert "Providers" in answer.text and answer.model is None
        complete.assert_not_awaited()


def test_quota_is_shared_across_instances_and_releases_slots(tmp_path):
    from assistant.limits import AskLimits, Limited
    clock = [1000.0]
    path = tmp_path / "ask.db"
    a, b = [AskLimits(path, clock=lambda: clock[0], per_user=2, in_flight=2, user_in_flight=1) for _ in range(2)]
    first = a.acquire("user-a")
    with pytest.raises(Limited): b.acquire("user-a")
    other = b.acquire("user-b")
    with pytest.raises(Limited): a.acquire("user-c")
    a.release(first)
    again = b.acquire("user-a")
    b.release(again)
    with pytest.raises(Limited): a.acquire("user-a")
    clock[0] += 601
    assert a.acquire("user-a")
    b.release(other)


def test_status_exposes_only_admin_choices_and_never_provider_credentials(monkeypatch):
    from api import assistant, config
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from services.principal import get_principal
    conf = {"providers":{"openai_llm":{"type":"openai","model":"fixture","api_key":"synthetic-sensitive"}}}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: conf)
    app = FastAPI()
    app.include_router(assistant.ask_router)
    user = SimpleNamespace(kind="user", is_admin=False)
    app.dependency_overrides[get_principal] = lambda: user
    with TestClient(app) as client:
        status = client.get("/api/assistant/status")
        assert status.status_code == 200 and status.json()["enabled"] is False
        assert "providers" not in status.json() and "synthetic-sensitive" not in status.text
        user.is_admin = True
        assert client.get("/api/assistant/status").json()["providers"] == ["openai_llm"]


def test_quota_file_is_private(tmp_path):
    import stat
    from assistant.limits import AskLimits
    path = tmp_path / "ask.db"
    AskLimits(path).acquire("user-a")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
