"""GET /api/system/updates/rollback-point and /updates/impact (B3). Fixture job records only."""
import asyncio
import json
import sys
import threading
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import system  # noqa: E402

SHA_OLD = "a" * 40
SHA_NEW = "b" * 40


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_release_tag_for_sha", lambda sha: "v7.7.5" if sha == SHA_OLD else None)
    system._update_previews.clear()
    yield tmp_path
    system._update_previews.clear()


def job(root, job_id, *, status="success", started="2026-11-20T10:00:00Z", finished="2026-11-20T10:05:00Z",
        backup=True, **extra):
    jobs = root / ".agent" / "updates" / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    rel = f".agent/update-backups/{job_id}"
    if backup:
        (root / rel).mkdir(parents=True, exist_ok=True)
    record = {
        "job_id": job_id, "type": "update", "status": status, "started_at": started, "finished_at": finished,
        "backup_dir_rel": rel, "pre_update_branch": "main", "pre_update_sha": SHA_OLD,
        "repo_root": "/srv/private-install", "log_path": "/srv/private-install/x.log", **extra,
    }
    (jobs / f"{job_id}.json").write_text(json.dumps(record))
    return record


def rollback_point():
    return asyncio.run(system.updates_rollback_point())


def test_routes_registered_as_get():
    paths = {r.path: r.methods for r in system.router.routes if hasattr(r, "methods")}
    assert "GET" in paths["/updates/rollback-point"]
    assert "GET" in paths["/updates/impact"]


def test_rollback_point_absent_without_jobs(root):
    result = rollback_point()
    assert result == {"available": False, "job_id": None, "restores_version": None, "restores_ref": None,
                      "taken_at": None, "covers": None, "excludes_note": None}


def test_rollback_point_absent_from_failed_only_history(root):
    job(root, "1" * 32, status="failed")
    job(root, "2" * 32, status="validation_failed")
    assert rollback_point()["available"] is False


def test_rollback_point_picks_success_over_newer_failure(root):
    job(root, "1" * 32, started="2026-11-20T10:00:00Z", finished="2026-11-20T10:05:00Z")
    job(root, "2" * 32, status="failed", started="2026-11-21T10:00:00Z", finished="2026-11-21T10:05:00Z",
        pre_update_sha=SHA_NEW)
    result = rollback_point()
    assert result["available"] is True
    assert result["job_id"] == "1" * 32
    assert result["restores_version"] == "7.7.5"
    assert result["restores_ref"] == "main"
    assert result["taken_at"] == "2026-11-20T10:00:00Z"
    assert result["covers"] == ["config", "compose"]
    assert result["excludes_note"] == "Call history and recordings are not touched."
    body = json.dumps(result)
    assert "/srv/private-install" not in body and "update-backups" not in body


def test_rollback_point_skips_missing_backup_and_rollback_jobs(root):
    job(root, "1" * 32, started="2026-11-19T10:00:00Z", finished="2026-11-19T10:05:00Z")
    job(root, "2" * 32, started="2026-11-20T10:00:00Z", finished="2026-11-20T10:05:00Z", backup=False)
    job(root, "3" * 32, started="2026-11-21T10:00:00Z", finished="2026-11-21T10:05:00Z", type="rollback")
    assert rollback_point()["job_id"] == "1" * 32


def test_rollback_point_unreadable_state_is_503(root, monkeypatch):
    job(root, "1" * 32)

    def refuse(_path):
        raise PermissionError("denied")

    monkeypatch.setattr(system, "_list_update_job_ids", refuse)
    with pytest.raises(HTTPException) as exc:
        rollback_point()
    assert exc.value.status_code == 503
    assert exc.value.detail == "Update status is not available"


@pytest.fixture
def impact_env(root, monkeypatch):
    state = {"calls": {"active_calls": 2, "reachable": True}, "threads": []}

    async def active_calls():
        return state["calls"]

    def head_sha():
        state["threads"].append(threading.get_ident())
        return "05cf7d6" + "0" * 33

    monkeypatch.setattr(system, "_check_active_calls", active_calls)
    monkeypatch.setattr(system, "_current_project_head_sha", head_sha)
    monkeypatch.setattr(system, "_detect_project_version", lambda _root: {"version": "v8.0.0", "source": "git"})
    return state


def impact(**kwargs):
    async def go():
        return threading.get_ident(), await system.updates_impact(**kwargs)
    return asyncio.run(go())


def test_impact_without_preview_uses_default_downtime(impact_env):
    loop_id, result = impact(target="main")
    assert result["preview_available"] is False
    assert result["containers_restarting"] == []
    assert result["expected_downtime_seconds"] == 120
    assert result["calls_in_progress"] == 2 and result["calls_in_progress_known"] is True
    assert result["target_source"] == "main" and result["target_ref"] == "main"
    assert result["target_version"] is None
    assert result["from_version"] == "8.0.0" and result["from_commit"] == "05cf7d6"
    assert result["rollback_point_taken_first"] is True
    assert result["optional_services"] == system.OPTIONAL_SERVICES_RULE
    assert "never installs optional services" in result["optional_services"]
    assert "Installed AVA Bot is rebuilt last" in result["optional_services"]
    assert "AVA agent" not in result["optional_services"]
    assert impact_env["threads"] and all(t != loop_id for t in impact_env["threads"])


def test_impact_uses_matching_preview_containers(impact_env):
    system._remember_update_preview("v8.0.1", True, {
        "services_rebuild": ["ai_engine", "admin_ui"], "services_restart": ["ai_engine", "local_ai_server"],
        "current_branch": "main", "repo_root": "/srv/private-install",
    })
    _, result = impact(target="stable", ref="v8.0.1", include_ui=True)
    assert result["preview_available"] is True
    assert result["containers_restarting"] == ["ai_engine", "admin_ui", "local_ai_server"]
    assert result["target_version"] == "8.0.1" and result["target_ref"] == "v8.0.1"
    assert result["from_ref"] == "main"
    assert "/srv/private-install" not in json.dumps(result)
    # A preview of other components does not describe this selection.
    _, other = impact(target="stable", ref="v8.0.1", include_ui=False)
    assert other["preview_available"] is False and other["containers_restarting"] == []


def test_updates_plan_records_preview_for_impact(impact_env, monkeypatch, tmp_path):
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: SHA_NEW)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *args: b'app=FastAPI(version="8.0.1")')
    monkeypatch.setattr(upgrade_prep_gate, 'source_version', lambda *args: '8.0.0')
    monkeypatch.setattr("services.update_preflight.preview", lambda *_a, **_k: {})
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *_a, **_k: (0, json.dumps(
        {"services_rebuild": ["ai_engine"], "services_restart": [], "current_branch": "main"})))
    asyncio.run(system.updates_plan(ref="feature/x", include_ui=False, checkout=True))
    _, result = impact(target="custom", ref="feature/x")
    assert result["preview_available"] is True and result["containers_restarting"] == ["ai_engine"]


def test_impact_calls_unknown_when_engine_unreachable(impact_env):
    impact_env["calls"] = {"active_calls": 0, "reachable": False}
    _, result = impact(target="main")
    assert result["calls_in_progress"] is None and result["calls_in_progress_known"] is False


def test_impact_downtime_from_last_measured_job(root, impact_env):
    job(root, "1" * 32, started="2026-11-19T10:00:00Z", finished="2026-11-19T10:05:00Z", engine_restart_seconds=200)
    job(root, "2" * 32, started="2026-11-20T10:00:00Z", finished="2026-11-20T10:05:00Z", engine_restart_seconds=41.5)
    job(root, "3" * 32, status="failed", started="2026-11-21T10:00:00Z", finished="2026-11-21T10:05:00Z",
        engine_restart_seconds=500)
    _, result = impact(target="main")
    assert result["expected_downtime_seconds"] == 60


def test_impact_rejects_invalid_target_and_missing_custom_ref(impact_env):
    app = FastAPI()
    app.include_router(system.router, prefix="/api/system")
    client = TestClient(app)
    assert client.get("/api/system/updates/impact", params={"target": "nightly"}).status_code == 422
    assert client.get("/api/system/updates/impact", params={"target": "custom"}).status_code == 422
    assert client.get("/api/system/updates/impact", params={"target": "stable", "ref": "main"}).status_code == 422
    ok = client.get("/api/system/updates/impact", params={"target": "main", "include_cli": "true"})
    assert ok.status_code == 200 and ok.json()["target_ref"] == "main"
