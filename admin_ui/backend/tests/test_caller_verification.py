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
