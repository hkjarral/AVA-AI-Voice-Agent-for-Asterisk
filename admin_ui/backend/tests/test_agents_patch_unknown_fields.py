"""PATCH /api/agents/{slug} rejects body fields the schema does not define.

Pydantic ignores unknown keys by default, so a client that sent an unsupported
field such as `system_prompt` used to get HTTP 200 while that field was dropped.
The endpoint now answers 422, names the field, and writes nothing.
"""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from api import agents as agents_api
from agents_store import AgentsStore


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Return a test client for the agents router backed by a temporary database."""
    db = str(tmp_path / "agents.db")
    monkeypatch.setattr(agents_api, "_store", lambda: AgentsStore(db_path=db))
    monkeypatch.setattr(agents_api, "_yaml_path", lambda: str(tmp_path / "ai-agent.yaml"))
    monkeypatch.setattr(agents_api, "_contexts_dir", lambda: str(tmp_path / "contexts"))
    app = FastAPI()
    from admin_session_fixture import authorize_admin
    authorize_admin(app)
    app.include_router(agents_api.router, prefix="/api")
    return TestClient(app)


@pytest.fixture
def agent(client):
    """Create the agent that the PATCH tests modify and return its stored row."""
    r = client.post("/api/agents", json={
        "display_name": "Sales", "provider": "openai_realtime", "prompt": "original prompt",
        "greeting": "hello", "notes": "keep me"})
    assert r.status_code == 201, r.text
    return r.json()


def _unknown_fields(response):
    """Return the field names that a 422 body reports as forbidden extra keys."""
    return [
        err["loc"][-1] for err in response.json()["detail"]
        if err.get("type") == "extra_forbidden"
    ]


def test_unknown_field_is_rejected_with_422_naming_it(client, agent):
    """An undeclared key returns 422 and the key is named in the error."""
    r = client.patch("/api/agents/sales", json={"system_prompt": "new prompt"})
    assert r.status_code == 422, r.text
    assert _unknown_fields(r) == ["system_prompt"]


def test_unknown_field_rejects_the_whole_request_and_writes_nothing(client, agent):
    """A valid field sent with an undeclared key is rejected and no column changes."""
    # A declared field sent next to an unknown one is not applied either.
    r = client.patch("/api/agents/sales", json={
        "greeting": "changed", "system_prompt": "new prompt"})
    assert r.status_code == 422, r.text
    assert client.get("/api/agents/sales").json() == agent


@pytest.mark.parametrize("field", [
    "id", "slug", "created_at", "updated_at", "is_default",
    "is_operator_managed", "source_file",
])
def test_read_only_columns_are_rejected(client, agent, field):
    """Each column that GET returns and PATCH does not declare returns 422."""
    r = client.patch("/api/agents/sales", json={field: agent[field]})
    assert r.status_code == 422, r.text
    assert _unknown_fields(r) == [field]


def test_every_unknown_field_is_named(client, agent):
    """A body with several undeclared keys reports every one of them."""
    r = client.patch("/api/agents/sales", json={"system_prompt": "a", "tone": "b"})
    assert r.status_code == 422, r.text
    assert sorted(_unknown_fields(r)) == ["system_prompt", "tone"]


def test_valid_patch_still_returns_200_with_the_updated_row(client, agent):
    """A declared field still updates the agent and returns the new row."""
    r = client.patch("/api/agents/sales", json={"prompt": "new prompt"})
    assert r.status_code == 200, r.text
    assert r.json()["prompt"] == "new prompt"


def test_partial_patch_of_one_field_leaves_the_others_alone(client, agent):
    """Patching one field leaves the agent's other fields unchanged."""
    r = client.patch("/api/agents/sales", json={"greeting": "changed"})
    assert r.status_code == 200, r.text
    got = client.get("/api/agents/sales").json()
    assert got["greeting"] == "changed"
    assert got["prompt"] == "original prompt"
    assert got["notes"] == "keep me"


def test_empty_patch_body_is_still_accepted(client, agent):
    """An empty JSON object remains a valid PATCH body."""
    r = client.patch("/api/agents/sales", json={})
    assert r.status_code == 200, r.text


def test_admin_form_payload_shape_is_still_accepted(client, agent):
    """The widest body the Admin UI form can send is accepted."""
    # The keys the form sends as of this change: every key that
    # AgentForm.buildPayload() can include for an existing agent
    # (admin_ui/frontend/src/components/agents/AgentForm.tsx). The form sends
    # only the keys whose value changed, so this is the widest body it produces.
    payload = {
        "display_name": "Sales Desk",
        "provider": "openai_realtime",
        "voice": None,
        "avatar_preset": "female",
        "avatar_image": None,
        "audio_profile": None,
        "extension": "6789",
        "role_label": "Sales",
        "greeting": "Thanks for calling",
        "prompt": "Updated instructions",
        "notes": None,
        "tools_json": None,
        "mcp_json": None,
        "extra_json": None,
        "tool_configs_json": None,
        "hangup_policy_json": None,
        "email_recipient": "ops@example.com",
        "email_from": None,
        "email_enabled": None,
        "is_active": 1,
    }
    r = client.patch("/api/agents/sales", json=payload)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["display_name"] == "Sales Desk"
    assert got["prompt"] == "Updated instructions"
    assert got["email_recipient"] == "ops@example.com"
    assert got["avatar_preset"] == "female"


def test_rejected_value_is_not_echoed_in_the_response(client, agent):
    """The 422 keeps the field location and type but omits the submitted value."""
    r = client.patch("/api/agents/sales", json={"system_prompt": "do-not-echo-1234"})
    assert r.status_code == 422, r.text
    assert "do-not-echo-1234" not in r.text
    (error,) = r.json()["detail"]
    assert error["loc"] == ["body", "system_prompt"]
    assert error["type"] == "extra_forbidden"
    assert "input" not in error


def test_declared_field_validation_error_is_422_with_its_location(client, agent):
    """A failed validator on a declared field returns 422 with its location, without the value."""
    r = client.patch("/api/agents/sales", json={"email_recipient": "not-an-address"})
    assert r.status_code == 422, r.text
    (error,) = r.json()["detail"]
    assert error["loc"] == ["body", "email_recipient"]
    assert "not-an-address" not in r.text
    assert client.get("/api/agents/sales").json() == agent
