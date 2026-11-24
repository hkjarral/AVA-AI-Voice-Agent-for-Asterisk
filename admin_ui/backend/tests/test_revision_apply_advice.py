import asyncio
import json
from unittest.mock import AsyncMock, Mock

import pytest

from api import changes, config
from services.revisions import RevisionStore


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for key, filename in (("CONFIG_PATH", "base.yaml"), ("LOCAL_CONFIG_PATH", "local.yaml"), ("ENV_PATH", ".env")):
        path = tmp_path / filename
        path.write_text("")
        monkeypatch.setattr(config.settings, key, str(path))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setattr(config, "_credential_env_references", lambda: {"ALIAS"})


@pytest.mark.parametrize("running,expected", [
    ({"ai_engine"}, [("ai_engine", "recreate")]),
    ({"local_ai_server", "admin_ui"}, [("local_ai_server", "recreate"), ("admin_ui", "restart")]),
    (set(), []),
])
def test_env_plan_matches_writer_and_history_for_running_services(isolated, monkeypatch, running, expected):
    containers = Mock(return_value=running)
    monkeypatch.setattr(config, "_running_container_names", containers)
    result = asyncio.run(config.update_env({"HEALTH_API_TOKEN": "fixture-private-value", "ALIAS": "fixture-alias-value"}))
    row, = RevisionStore().list()
    detail = changes.change_detail(row.rev)
    assert row.apply_plan == {"steps": result["apply_plan"]}
    assert detail["apply_steps"] == result["apply_plan"]
    assert [(step["service"], step["method"]) for step in detail["apply_steps"]] == expected
    assert "fixture-" not in json.dumps(detail)
    containers.assert_called_once_with()
    unchanged = asyncio.run(config.update_env({"HEALTH_API_TOKEN": {"set": True}}))
    assert unchanged["apply_plan"] == []
    containers.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [True, False])
async def test_yaml_plan_handles_existing_restart_and_uses_single_save_decision(isolated, monkeypatch, pending):
    monkeypatch.setattr(config, "_validate_ai_agent_config", lambda *_args, **_kwargs: {"warnings": []})
    classify = Mock(wraps=config.classify_config_change)
    monkeypatch.setattr(config, "classify_config_change", classify)
    state = AsyncMock(return_value={"restart_required": pending})
    monkeypatch.setattr(config, "_fetch_engine_config_state", state)
    result = await config.update_yaml_config(config.ConfigUpdate(content="barge_in:\n  enabled: true\n"))
    row, = RevisionStore().list()
    assert result.get("runtime_restart_pending", False) is pending
    if pending:
        assert result["apply_plan"][0]["method"] == "restart"
    saved_plan = result["save_apply_plan"] if pending else result["apply_plan"]
    assert saved_plan[0]["method"] == "hot_reload"
    assert saved_plan == row.apply_plan["steps"] == changes.change_detail(row.rev)["apply_steps"]
    assert classify.call_count == 1
    state.assert_awaited_once_with()


def test_inspector_limits_legacy_private_apply_metadata(isolated):
    from services.config_actor import SYSTEM
    store = RevisionStore()
    rev = store.begin(target="yaml", actor=SYSTEM, summary="Test", changes=[], inverse=[],
                      has_secret_change=False, base_hash="fixture-old", new_hash="fixture-new", apply_plan={
                          "steps": [{"service":"ai_engine", "method":"hot_reload", "endpoint":"/fixture-private"},
                                    {"service":"fixture-private", "method":"fixture-private"},
                                    {"service":["fixture-private"], "method":"restart"}],
                          "private": "fixture-private"})
    store.commit(rev)
    assert "fixture-private" not in json.dumps(store.get(rev).apply_plan)
    with store._connect() as db:
        db.execute("UPDATE config_revisions SET apply_plan=? WHERE rev=?",
                   (json.dumps({"steps":[{"service":"ai_engine", "method":"hot_reload", "endpoint":"/fixture-private"},
                                         {"service":"fixture-private", "method":"fixture-private"}]}), rev))
    detail = changes.change_detail(rev)
    assert "fixture-private" not in json.dumps(detail)
    assert detail["apply_steps"] == [{"service":"ai_engine", "method":"hot_reload",
                                      "endpoint":"/api/system/containers/ai_engine/reload"}]
