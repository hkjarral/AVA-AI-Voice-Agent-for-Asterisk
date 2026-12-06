"""Rollback definitions are captured before source moves and use immutable images."""
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def helper():
    spec = importlib.util.spec_from_file_location("optional_rollback", ROOT / "scripts/optional_rollback.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def previous():
    return {"services": {"ava_agent": {"build": {"context": "./ava_agent"}, "environment": {"KEEP": "exact"},
            "volumes": [{"type": "volume", "source": "agent_private", "target": "/var/lib/ava-agent"}],
            "networks": {"bot_bridge": {"ipv4_address": "172.31.248.3"}}},
            "ava_bot": {"image": "old:mutable", "volumes": ["bot_private:/var/lib/ava-bot:rw"]}},
            "volumes": {"agent_private": {"name": "test_agent_private"}, "bot_private": {}},
            "networks": {"bot_bridge": {"name": "test_bridge"}}}


def test_capture_and_materialize_exact_previous_definition(tmp_path):
    module = helper()
    before = previous()
    images = {name: "sha256:" + digit * 64 for name, digit in (("ava_agent", "a"), ("ava_bot", "b"))}
    manifest = module.capture(before, images)
    path = tmp_path / ".ava-rollback-ag2.json"
    module.write_manifest(path, manifest)
    loaded = module.read_manifest(path)
    result = module.materialize(loaded, legacy_volume="test_agent_private_r2")
    service = result["services"]["ava_agent"]
    assert service["environment"] == before["services"]["ava_agent"]["environment"]
    assert service["networks"] == before["services"]["ava_agent"]["networks"]
    assert service["image"] == images["ava_agent"] and "build" not in service
    assert service["volumes"][0]["source"] == "agent_private_rollback"
    assert result["volumes"]["agent_private_rollback"] == {"external": True, "name": "test_agent_private_r2"}
    assert module.materialize(loaded)["services"]["ava_agent"]["volumes"] == before["services"]["ava_agent"]["volumes"]
    assert before["services"]["ava_agent"]["build"] == {"context": "./ava_agent"}
    assert path.stat().st_mode & 0o777 == 0o600


def test_reject_mutable_image_missing_agent_and_overwrite(tmp_path):
    module = helper()
    with pytest.raises(ValueError):
        module.capture(previous(), {"ava_agent": "old:latest", "ava_bot": "old:latest"})
    with pytest.raises(ValueError):
        module.capture({"services": {}}, {})
    manifest = module.capture(previous(), {name: "sha256:" + "a" * 64 for name in ("ava_agent", "ava_bot")})
    path = tmp_path / "manifest.json"
    module.write_manifest(path, manifest)
    with pytest.raises(FileExistsError):
        module.write_manifest(path, manifest)
