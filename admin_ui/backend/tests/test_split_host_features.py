"""Split-host feature availability and least-authority startup recovery."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.mark.asyncio
async def test_remote_model_features_are_explained_without_contact_or_host_disclosure(monkeypatch):
    from api import agent_test, assistant
    from services import engine_pairing, pairing_checks
    from src.core.agent_test_schema import TurnError

    monkeypatch.setenv("AI_ENGINE_HEALTH_URL", "https://engine.example.invalid:18888")
    monkeypatch.setattr(assistant, "settings", lambda: {"enabled": True, "provider":"local", "providers":["local"]})
    monkeypatch.setattr(pairing_checks, "observe_mounts", lambda: "verified")
    monkeypatch.setattr(engine_pairing, "pairing_status", lambda: "paired")
    sign = Mock(side_effect=AssertionError("a split-host request was signed"))
    monkeypatch.setattr(engine_pairing, "signed_json_request", sign)
    viewer = SimpleNamespace(kind="user", is_admin=False)
    assert await assistant.assistant_status(viewer) == {"enabled": True, "model_unavailable": "loopback_required"}
    row = pairing_checks.connection_check()
    assert row["status"] == "warning" and "loopback" in row["message"] and "engine.example" not in row["message"]
    with pytest.raises(TurnError) as error:
        await agent_test.forward_turn({"messages":[]})
    assert error.value.code == "loopback_required" and error.value.status == 503
    sign.assert_not_called()
    monkeypatch.setenv("AI_ENGINE_HEALTH_URL", "http://[::1]:15000")
    assert await assistant.assistant_status(viewer) == {"enabled": True}
    assert pairing_checks.connection_check()["status"] == "ok"


def test_empty_replacement_public_volume_recovers_same_identity_on_start(tmp_path, monkeypatch):
    from services import engine_pairing as pairing
    private, public = tmp_path / "private", tmp_path / "public"
    private.mkdir(mode=0o700)
    public.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(pairing, "PUBLIC_KEY", public / "admin.pub")
    assert pairing.ensure_pairing() == "paired"
    private_before = (private / "admin-engine.key").read_bytes()
    public_before = pairing.PUBLIC_KEY.read_bytes()
    public.rename(tmp_path / "lost")
    public.mkdir(mode=0o755)
    sentinel = public / "other"
    sentinel.touch()
    assert pairing.ensure_pairing() != "paired"
    assert not pairing.PUBLIC_KEY.exists()
    sentinel.unlink()
    assert pairing.ensure_pairing() == "paired"
    assert pairing.ensure_pairing() == "paired"
    assert pairing.PUBLIC_KEY.read_bytes() == public_before
    assert pairing.PUBLIC_KEY.stat().st_mode & 0o777 == 0o644
    assert (private / "admin-engine.key").read_bytes() == private_before
