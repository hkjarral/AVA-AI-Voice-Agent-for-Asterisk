"""Immutable rollback source checks with ordinary, isolated Git refs."""

import json
import subprocess
import uuid
import pytest
from fastapi import HTTPException
from api import system


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "fixture@example.invalid")
    (tmp_path / "payload").write_text("before")
    git("add", "payload")
    git("commit", "-m", "before")
    before = git("rev-parse", "HEAD")
    git("branch", "old-anchor")
    (tmp_path / "payload").write_text("after")
    git("commit", "-am", "after")
    after = git("rev-parse", "HEAD")
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    from services import update_preflight
    monkeypatch.setattr(update_preflight, "check", lambda *args: None)
    job = {
        "plan": {"services_rebuild": ["ai_engine"]},
        "job_id": uuid.uuid4().hex,
        "status": "failed",
        "pre_update_branch": "old-anchor",
        "pre_update_sha": before,
        "backup_dir_rel": ".agent/update-backups/fixture",
    }
    return tmp_path, git, before, after, job


def test_rollback_reupgrade_old_anchor_refused_newest_still_verified(checkout):
    _, git, before, after, job = checkout
    assert system._rollback_source_status(job)["available"] is True
    git("checkout", "old-anchor")
    git("branch", "new-anchor")
    git("merge", "--ff-only", "main")
    assert git("rev-parse", "HEAD") == after
    old = system._rollback_source_status(job)
    assert old["available"] is False and "moved" in old["reason"].lower()
    assert old["expected_sha"] == before and old["actual_sha"] == after
    assert (
        system._rollback_source_status({**job, "pre_update_branch": "new-anchor"})[
            "available"
        ]
        is True
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("pre_update_sha", None),
        ("pre_update_sha", ""),
        ("pre_update_sha", "abc123"),
        ("pre_update_sha", "z" * 40),
        ("pre_update_sha", "a" * 40),
        ("pre_update_branch", None),
        ("pre_update_branch", 7),
        ("pre_update_branch", "--help"),
        ("pre_update_branch", "../outside"),
        ("pre_update_branch", "missing"),
    ],
)
def test_missing_malformed_unavailable_source_is_explained_not_hidden(
    checkout, field, value
):
    *_, job = checkout
    result = system._rollback_source_status({**job, field: value})
    assert result["available"] is False
    assert "manual" in result["reason"].lower()


@pytest.mark.asyncio
async def test_web_refuses_before_reservation_or_runner_preparation(
    checkout, monkeypatch
):
    root, git, _, after, job = checkout
    git("branch", "-f", "old-anchor", after)
    jobs = root / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    path = jobs / f"{job['job_id']}.json"
    path.write_text(json.dumps(job))
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(root)
    )
    monkeypatch.setattr(
        system,
        "_docker_sock_host_path_from_admin_ui_container",
        lambda: "/synthetic/no-socket",
    )

    def forbidden(*args, **kwargs):
        pytest.fail("refused rollback must not reserve or prepare a runner")

    monkeypatch.setattr(system, "_write_update_job_marker", forbidden)
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", forbidden)
    with pytest.raises(HTTPException) as exc:
        await system.updates_rollback(
            system.UpdateRollbackRequest(from_job_id=job["job_id"])
        )
    assert exc.value.status_code == 409
    assert "moved" in exc.value.detail.lower()
    assert list(jobs.iterdir()) == [path]
    history = await system.updates_history()
    assert history.jobs[0]["rollback_source"]["available"] is False
    detail = await system.updates_job(job["job_id"])
    assert detail.job["rollback_source"]["available"] is False


def test_unavailable_git_never_claims_verification(checkout, monkeypatch):
    *_, job = checkout

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("synthetic missing git")

    monkeypatch.setattr(system.subprocess, "run", unavailable)
    result = system._rollback_source_status(job)
    assert result["available"] is False
    assert "manual" in result["reason"].lower()


@pytest.mark.asyncio
async def test_newest_anchor_schedules_after_reupgrade_with_real_job_marker(
    checkout, monkeypatch
):
    from types import SimpleNamespace

    root, git, before, _, job = checkout
    git("checkout", "old-anchor")
    git("branch", "new-anchor")
    git("merge", "--ff-only", "main")
    job = {**job, "pre_update_branch": "new-anchor"}
    jobs = root / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    (jobs / f"{job['job_id']}.json").write_text(json.dumps(job))
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(root)
    )
    monkeypatch.setattr(
        system,
        "_docker_sock_host_path_from_admin_ui_container",
        lambda: "/synthetic/no-socket",
    )
    monkeypatch.setattr(
        system,
        "_ensure_updater_image_for_ref",
        lambda *args, **kwargs: "synthetic-updater",
    )
    launches = []
    monkeypatch.setattr(
        system.docker,
        "from_env",
        lambda: SimpleNamespace(
            info=lambda: {"ID": "synthetic-daemon"},
            containers=SimpleNamespace(
                run=lambda *args, **kwargs: launches.append(kwargs)
            )
        ),
    )
    result = await system.updates_rollback(
        system.UpdateRollbackRequest(from_job_id=job["job_id"])
    )
    assert len(launches) == 1
    assert launches[0]["environment"]["AAVA_UPDATE_ROLLBACK_FROM_JOB"] == job["job_id"]
    marker = json.loads((jobs / f"{result.job_id}.json").read_text())
    assert marker["pre_update_sha"] == before
    assert marker["pre_update_branch"] == "new-anchor"
