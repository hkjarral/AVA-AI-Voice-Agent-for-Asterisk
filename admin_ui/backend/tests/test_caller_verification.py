import pytest
from fastapi import HTTPException

from api.config import _validate_ai_agent_config


@pytest.mark.parametrize("invalid", ["{enabled: 1}", "{tools: {end_call: pin}}", "null",
                                    "{ttl_seconds: 3601}", "{pin: PRIVATE}", "{tools: {PRIVATE: off}}"])
def test_admin_rejects_invalid_policy_without_echo(invalid):
    with pytest.raises(HTTPException) as error:
        _validate_ai_agent_config(f"caller_verification: {invalid}")
    assert error.value.status_code == 400
    assert "caller verification" in error.value.detail
    assert "PRIVATE" not in error.value.detail


def test_admin_accepts_operator_policy():
    _validate_ai_agent_config("""
providers: {openai_realtime: {enabled: true}}
caller_verification:
  enabled: true
  default: none
  agents: {desk: either}
  tools: {lamp: pin}
  ttl_seconds: 60
  challenge_seconds: 10
  allow_preference_enrollment: false
""")


@pytest.mark.parametrize("current,requested,base", [
    ({"tools": {"lamp": "pin"}}, {}, None),
    ({"default": "external"}, {"default": "pin"}, {"default": "either"}),
    ({}, {"enabled": True}, None),
])
def test_stale_form_cannot_overwrite_policy(monkeypatch, current, requested, base):
    import yaml
    from api import config
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"caller_verification": current})
    monkeypatch.setattr(config, "persist_config_content", lambda _: pytest.fail("stale save"))
    with pytest.raises(HTTPException) as error:
        config._save_editor_config(yaml.safe_dump({"caller_verification": requested}),
                                   form_save=True, caller_policy_base=base)
    assert error.value.status_code == 409


@pytest.mark.asyncio
async def test_tools_can_save_matching_policy_revision(monkeypatch):
    import yaml
    from api import config
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {})
    writes = []
    monkeypatch.setattr(config, "persist_config_content", lambda content: writes.append(yaml.safe_load(content)) or {})
    await config.update_yaml_config(config.ConfigUpdate(
        content="caller_verification: {tools: {lamp: pin}}", form_save=True, caller_policy_base={},
    ))
    assert writes == [{"caller_verification": {"tools": {"lamp": "pin"}}}]


@pytest.mark.parametrize("form_save", [True, False])
def test_method_named_like_secret_round_trips_without_exposing_unknown_values(monkeypatch, form_save):
    import yaml
    from api import config
    from services.yaml_secrets import mask_config
    policy = {"agents": {"password": "either"}, "tools": {"token": "pin"}}
    original = {"caller_verification": policy}
    assert mask_config(original, raw=True) == original
    invalid = {"caller_verification": {"tools": {"token": "PRIVATE"}}}
    assert "PRIVATE" not in str(mask_config(invalid, raw=True))
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: original)
    writes = []
    monkeypatch.setattr(config, "persist_config_content", lambda content: writes.append(yaml.safe_load(content)))
    edited = {"caller_verification": {**policy, "ttl_seconds": 60}}
    config._save_editor_config(yaml.safe_dump(edited), form_save=form_save, caller_policy_base=policy)
    assert writes == [edited]
    with pytest.raises(HTTPException) as error:
        config._save_editor_config("tools: {}", form_save=form_save)
    assert error.value.status_code == 409
    assert writes == [edited]


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["legacy", "wrong", "current"])
async def test_reload_and_status_require_exact_policy_receipt(monkeypatch, version):
    from unittest.mock import AsyncMock, MagicMock
    import httpx
    from api import system
    from src.config.caller_verification import CallerVerificationConfig

    saved = {"tools": {"lamp": "pin"}}
    monkeypatch.setattr(system, "_read_merged_config_dict_for_system", lambda: {"caller_verification": saved})
    monkeypatch.setattr(system, "_get_health_api_token", lambda: None)
    data = {"disk_config_valid": True, "tool_generation": 2, "apply_required": False, "restart_required": False}
    if version != "legacy":
        active = saved if version == "current" else {}
        data["caller_policy_revision"] = CallerVerificationConfig.model_validate(active).revision()
    response = MagicMock(status_code=200)
    response.json.side_effect = lambda: data.copy()
    client = MagicMock()
    client.post = client.get = AsyncMock(return_value=response)
    client.__aenter__.return_value = client
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: client)
    state = await system.get_config_state()
    if version == "current":
        assert (await system.reload_ai_engine())["status"] == "success"
        assert state["apply_required"] is False
    else:
        with pytest.raises(HTTPException) as error:
            await system.reload_ai_engine()
        assert error.value.status_code == 409
        assert state["apply_required"] and state["caller_policy_confirmed"] is False
