"""Regression checks for #1043. No updater, daemon or credentials required."""
import json
import subprocess
from unittest.mock import MagicMock

import pytest

from api import system
from services import upgrade_prep_gate


@pytest.fixture
def checkout(monkeypatch, tmp_path):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setattr(system, "_UPDATES_STATUS_CACHE", {})
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(upgrade_prep_gate, "tool_identity", lambda: {"release": "v8.0.1", "commit": "a"*40})

    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], text=True).strip()

    git("init", "-q")
    git("config", "user.email", "synthetic@example.invalid")
    git("config", "user.name", "Synthetic")
    git("commit", "--allow-empty", "-qm", "fixture")
    git("tag", "-a", "v8.0.2", "-m", "release")
    return git


@pytest.mark.asyncio
async def test_ready_image_failed_start_keeps_separate_identities(checkout, monkeypatch):
    client = MagicMock()
    client.containers.run.side_effect = system.docker.errors.APIError(
        "adding interface to bridge docker0 failed: Device does not exist PRIVATE_CANARY")
    image = MagicMock(return_value="synthetic:ready")
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", image)
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/unused")
    monkeypatch.setattr(system.docker, "from_env", lambda: client)
    initial = await system.updates_status()
    assert initial.error == "Not checked" and not initial.local_status_available
    image.assert_not_called()
    result = await system.updates_status(check_remote=True, build_updater=True, force=True)
    image.assert_called_once()
    client.containers.run.assert_called_once()
    assert "Docker bridge" in result.error and "PRIVATE_CANARY" not in result.error
    assert result.running == {"version": "v8.0.1", "head_sha": "a"*40}
    assert result.local == initial.local
    assert result.local["head_sha"] == checkout("rev-parse", "HEAD")
    assert result.local["deployed_tag"] == "v8.0.2"
    assert not result.local_status_available and result.update_available is None and not result.remote


@pytest.mark.asyncio
async def test_missing_build_and_untagged_checkout_do_not_inherit_version(checkout, monkeypatch):
    monkeypatch.setattr(upgrade_prep_gate, "tool_identity", lambda: None)
    checkout("commit", "--allow-empty", "-qm", "after tag")
    result = await system.updates_status()
    assert result.running is None
    assert result.local["describe"] == checkout("rev-parse", "HEAD")[:12]
    assert "deployed_tag" not in result.local


@pytest.mark.asyncio
async def test_remote_failure_does_not_erase_git_status_or_expose_errors(checkout, monkeypatch):
    head = checkout("rev-parse", "HEAD")
    replies = iter([(0, f"main\n{head}\nv8.0.2\nv8.0.2\n"), (1, "could not resolve PRIVATE_CANARY")])
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **kw: next(replies, (1, "")))
    result = await system.updates_status(check_remote=True)
    assert result.remote_diagnostic == "resolver_unavailable" and "PRIVATE_CANARY" not in result.error
    assert result.local_status_available and result.local["head_sha"] == head
    assert result.update_available is None and result.remote is None
    checkout("commit", "--allow-empty", "-qm", "changed")
    failed = await system.updates_status(check_remote=True)
    assert failed.local["head_sha"] != head and not failed.local_status_available


@pytest.mark.asyncio
async def test_cli_receipts_are_history_only(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    directory = tmp_path / ".ava-update-history"
    directory.mkdir(parents=True)
    cli = dict(job_id="cli-"+"a"*32, origin="cli", type="update", status="failed", ref="v8.0.2",
               from_sha="b"*40, to_sha="c"*40, private_backup=True,
               started_at="2026-12-16T10:00:00Z", finished_at="2026-12-16T10:01:00Z")
    path = directory / (cli["job_id"] + ".json")
    path.write_text(json.dumps(dict(cli, backup_dir_rel="must-not-leak", rollback_source={"available": True})))
    (directory / ("cli-"+"d"*32+".json")).symlink_to(path)
    (directory / ("cli-"+"e"*32+".json")).write_text("invalid")
    response = await system.updates_history()
    assert response.jobs == [] and response.cli_receipts == [cli]
    jobs = tmp_path / ".agent" / "updates" / "jobs"
    jobs.mkdir(parents=True)
    for key, origin in (("f", "host_cli"), ("b", "web")):
        job = dict(job_id=key*32, origin=origin, status="success", ref="v8.0.0-rc4",
                   started_at="2026-12-07T10:00:00Z", finished_at="2026-12-07T10:01:00Z")
        (jobs / (job["job_id"]+".json")).write_text(json.dumps(job))
    # Receipts cannot consume a slot needed to find a recovery or retry job.
    for n in range(12):
        receipt = dict(cli, job_id=f"cli-{n:032x}", finished_at=f"2026-12-16T10:02:{n:02d}Z")
        (directory / (receipt["job_id"] + ".json")).write_text(json.dumps(receipt))
    latest = await system.updates_history(limit=1)
    assert len(latest.jobs) == 1 and latest.cli_receipts == [receipt]
    history = await system.updates_history()
    assert len(history.cli_receipts) == 10
    assert {item["origin"] for item in history.jobs} == {"web", "cli"}
    assert not system._rollback_point()["available"]
    assert not system._find_active_update_job()


@pytest.mark.asyncio
async def test_optional_cli_directory_failure_preserves_web_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    jobs = tmp_path / ".agent" / "updates" / "jobs"
    jobs.mkdir(parents=True)
    job_id = "e"*32
    (jobs / f"{job_id}.json").write_text(json.dumps({"job_id": job_id, "status": "running"}))

    def unreadable(*args):
        raise OSError("fixture directory unavailable")

    monkeypatch.setattr(system.update_observations, "cli_history", unreadable)
    response = await system.updates_history()
    assert response.cli_receipts == []
    assert response.jobs[0]["job_id"] == job_id and response.jobs[0]["recorded_status"] == "running"


@pytest.mark.asyncio
async def test_diverged_comparison_is_distinct_from_remote_failure(checkout, monkeypatch):
    head = checkout("rev-parse", "HEAD")
    replies = iter([(0, f"main\n{head}\nv8.0.2\nv8.0.2\n"),
                    (0, "b"*40+"\trefs/tags/v8.0.3\n"), (0, "diverged"), (0, "")])
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *a, **kw: next(replies, (1, "")))
    result = await system.updates_status(check_remote=True, force=True)
    assert result.local_status_available and result.stable_diverged
    assert result.remote["latest_tag"] == "v8.0.3" and result.update_available is None
