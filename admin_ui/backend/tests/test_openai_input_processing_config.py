"""OpenAI VAD/noise controls survive Admin save/reopen and stay provider-local."""
from copy import deepcopy
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from api import config
from src.config import OpenAIRealtimeProviderConfig


def configure_files(tmp_path, monkeypatch):
    original = yaml.safe_load(Path(config.settings.CONFIG_PATH).read_text())
    base = tmp_path / "ai-agent.yaml"
    local = tmp_path / "ai-agent.local.yaml"
    env = tmp_path / ".env"
    base.write_text(yaml.safe_dump(original))
    env.write_text("ASTERISK_ARI_USERNAME=test\nASTERISK_ARI_PASSWORD=test\n")
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(base))
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(local))
    monkeypatch.setattr(config.settings, "ENV_PATH", str(env))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "absent-agents.db"))
    return original, base


@pytest.mark.parametrize("key", ["openai_realtime", "sales"])
@pytest.mark.parametrize("noise", [None, {"type": "near_field", "strength": 0}, {"type": "far_field"}])
def test_save_reopen_and_disable_require_restart_without_mutating_other_providers(tmp_path, monkeypatch, key, noise):
    original, base = configure_files(tmp_path, monkeypatch)
    desired = deepcopy(original)
    desired["providers"][key] = {
        "type": "openai_realtime", "enabled": True,
        "turn_detection": {"type": "semantic_vad", "eagerness": "low", "threshold": 0.7, "silence_duration_ms": 900, "prefix_padding_ms": 0},
        "noise_reduction": noise,
    }
    result = config.persist_config_content(yaml.safe_dump(desired))
    assert result["restart_required"] is True
    assert result["recommended_apply_method"] == "restart"
    reopened = config._read_merged_config_dict()
    cfg = OpenAIRealtimeProviderConfig(**reopened["providers"][key])
    assert cfg.turn_detection.eagerness == "low"
    assert (cfg.noise_reduction.model_dump(exclude_none=True) if cfg.noise_reduction else None) == noise
    for name in original["providers"]:
        if name != key:
            assert reopened["providers"][name] == original["providers"][name]
    assert yaml.safe_load(base.read_text()) == original
    reopened["providers"][key]["noise_reduction"] = None
    reopened["providers"][key]["turn_detection"]["type"] = "server_vad"
    config.persist_config_content(yaml.safe_dump(reopened))
    restored = OpenAIRealtimeProviderConfig(**config._read_merged_config_dict()["providers"][key])
    assert restored.noise_reduction is None
    assert restored.turn_detection.threshold == 0.7
    assert restored.turn_detection.prefix_padding_ms == 0


@pytest.mark.parametrize("patch", [
    {"turn_detection": {"type": "none"}},
    {"turn_detection": {"type": "semantic_vad", "eagerness": "invalid"}},
    {"turn_detection": {"threshold": 1.1}},
    {"noise_reduction": {"type": "invalid"}},
    {"noise_reduction": {"type": "near_field", "strength": 1.1}},
    {"api_version": "beta", "turn_detection": {"type": "semantic_vad"}},
])
def test_invalid_openai_settings_fail_before_persistence(tmp_path, monkeypatch, patch):
    original, _ = configure_files(tmp_path, monkeypatch)
    desired = deepcopy(original)
    desired["providers"]["sales"] = {"type": "openai_realtime", "enabled": True, "api_key": "PRIVATE", **patch}
    with pytest.raises(HTTPException) as exc:
        config.persist_config_content(yaml.safe_dump(desired))
    assert exc.value.status_code == 400
    assert "PRIVATE" not in str(exc.value.detail)
    assert not Path(config.settings.LOCAL_CONFIG_PATH).exists()
