"""GET /api/providers/cost-estimate (B5): no dated rate table yet, so every provider is no_rate."""
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import calls, config  # noqa: E402
from services.principal import Principal, get_principal  # noqa: E402

PROVIDERS = {
    "deepgram": {"enabled": True},
    "local": {"enabled": True, "type": "full"},
    "deepgram_stt": {"enabled": True},
    "openai_llm": {"enabled": True},
    "elevenlabs_tts": {"enabled": True},
    "off_tts": {"enabled": False},
}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"providers": PROVIDERS})
    app = FastAPI()
    app.include_router(calls.router, prefix="/api")
    admin = Principal("user", "synthetic-admin", "operator", frozenset({"config.read"}), True)
    app.dependency_overrides[get_principal] = lambda: admin
    return TestClient(app)


def test_full_tab_lists_full_agents_as_no_rate(client):
    body = client.get("/api/providers/cost-estimate", params={"period": "7d", "tab": "full"}).json()
    assert body["rate_table_date"] is None and body["currency"] == "USD" and body["total_estimate"] is None
    assert body["providers"] == [
        {"provider": "deepgram", "unit": "minute", "rate": None, "rate_source": None, "total": None, "status": "no_rate"},
        {"provider": "local", "unit": "minute", "rate": None, "rate_source": None, "total": None, "status": "no_rate"},
    ]


def test_modular_tab_units_follow_role(client):
    body = client.get("/api/providers/cost-estimate", params={"tab": "modular"}).json()
    units = {row["provider"]: row["unit"] for row in body["providers"]}
    assert units == {"deepgram_stt": "minute", "openai_llm": "token", "elevenlabs_tts": "character"}
    assert {row["status"] for row in body["providers"]} == {"no_rate"}


def test_invalid_query_is_422(client):
    assert client.get("/api/providers/cost-estimate", params={"period": "year"}).status_code == 422
    assert client.get("/api/providers/cost-estimate", params={"tab": "both"}).status_code == 422


def test_unreadable_config_returns_empty_provider_list(client, monkeypatch):
    def broken():
        raise OSError("config unavailable")
    monkeypatch.setattr(config, "_read_merged_config_dict", broken)
    response = client.get("/api/providers/cost-estimate")
    assert response.status_code == 200 and response.json()["providers"] is None
