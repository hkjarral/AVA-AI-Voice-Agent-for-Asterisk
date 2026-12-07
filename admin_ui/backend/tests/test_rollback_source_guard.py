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
    assert old["available"] is False and "no longer matches" in old["reason"].lower()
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
    assert "contact support" in result["reason"].lower()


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
    assert "no longer matches" in exc.value.detail.lower()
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
    assert "contact support" in result["reason"].lower()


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
        lambda **kwargs: SimpleNamespace(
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


def test_plain_displaced_backup_has_measured_newest_date_and_both_ids(checkout):
    root, git, _, after, job = checkout
    job.update(started_at="2026-11-25T07:00:00Z", type="update")
    newest = {**job, "job_id": "f" * 32, "started_at": "2026-11-25T08:00:00Z"}
    jobs = root / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    (jobs / (newest["job_id"] + ".json")).write_text(json.dumps(newest))
    git("branch", "-f", "old-anchor", after)
    result = system._rollback_source_status(job)
    assert "This backup is from before a later update" in result["reason"]
    assert "2026-11-25" in result["reason"] and newest["job_id"] in result["reason"]
    assert job["job_id"] in result["reason"] and "1." in result["reason"]
    assert "offline" not in result["reason"].lower()


def test_missing_metadata_does_not_claim_a_later_update_or_moved_source(checkout):
    *_, job = checkout
    result = system._rollback_source_status({**job, "pre_update_sha": None})
    assert "cannot verify" in result["reason"].lower()
    assert "moved" not in result["reason"].lower()
    assert "before a later update" not in result["reason"]
    assert "contact support" in result["reason"].lower()


@pytest.mark.asyncio
async def test_read_cache_is_per_request_and_write_check_is_never_cached(
    checkout, monkeypatch
):
    root, git, _, after, job = checkout
    jobs = root / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    for n in range(2):
        item = {
            **job,
            "job_id": str(n + 1) * 32,
            "started_at": f"2026-11-25T0{n+7}:00:00Z",
            "type": "update",
        }
        (jobs / (item["job_id"] + ".json")).write_text(json.dumps(item))
    real = system.subprocess.run
    calls = []

    def counted(args, **kwargs):
        if "show-ref" in args or "rev-parse" in args or "check-ref-format" in args:
            calls.append(args)
        return real(args, **kwargs)

    monkeypatch.setattr(system.subprocess, "run", counted)
    first = await system.updates_history()
    assert all(j["rollback_source"]["available"] for j in first.jobs)
    assert len(calls) == 1
    git("branch", "-f", "old-anchor", after)
    assert system._rollback_source_status(job)["available"] is False
    assert len(calls) == 2
    second = await system.updates_history()
    assert all(not j["rollback_source"]["available"] for j in second.jobs)
    assert len(calls) == 3


def test_read_cache_binds_expected_sha_and_formats_each_job_id(checkout):
    _, _, before, after, job = checkout
    cache = {}
    good = system._rollback_source_for_read(job, cache, None)
    other = {**job, "job_id": "f" * 32, "pre_update_sha": after}
    refused = system._rollback_source_for_read(other, cache, None)
    assert good["available"] is True and refused["available"] is False
    assert len(cache) == 2
    assert "f" * 32 in refused["reason"]
    assert job["job_id"] not in refused["reason"]


def test_packaged_guidance_reports_only_verified_dated_job_metadata(tmp_path):
    from pathlib import Path
    import sys
    from services.rollback_guidance import newest_update

    source = {
        "job_id": "a" * 32,
        "type": "update",
        "started_at": "2026-11-25T07:00:00Z",
    }
    newest = {
        "job_id": "b" * 32,
        "type": "update",
        "started_at": "2026-11-25T08:00:00Z",
    }
    jobs = tmp_path / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    for row in [source, newest]:
        (jobs / (row["job_id"] + ".json")).write_text(json.dumps(row))
    script = Path(__file__).resolve().parents[1] / "services/rollback_guidance.py"
    output = subprocess.check_output(
        [sys.executable, str(script), str(tmp_path), source["job_id"], "mismatch"],
        text=True,
    )
    assert "This backup is from before a later update" in output
    assert "2026-11-25 08:00 UTC" in output and newest["job_id"] in output
    assert "offline" not in output
    (jobs / (newest["job_id"] + ".json")).write_text(
        json.dumps({**newest, "started_at": "unknown"})
    )
    assert newest_update(str(tmp_path)) is None
    dockerfile = (
        Path(__file__).resolve().parents[3] / "updater/Dockerfile"
    ).read_text()
    assert (
        "COPY admin_ui/backend/services/rollback_guidance.py /usr/local/lib/aava-rollback-guidance.py"
        in dockerfile
    )


def test_non_commit_branch_target_is_never_verification(checkout):
    root, git, _, _, job = checkout
    blob = git("hash-object", "-w", "payload")
    (root / ".git/refs/heads/old-anchor").write_text(blob + "\n")
    result = system._rollback_source_status({**job, "pre_update_sha": blob})
    assert result["available"] is False


@pytest.mark.asyncio
async def test_valid_job_poll_does_not_rescan_history_and_next_poll_is_fresh(
    checkout, monkeypatch
):
    from services import rollback_guidance

    root, git, _, after, job = checkout
    jobs = root / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    (jobs / (job["job_id"] + ".json")).write_text(json.dumps(job))
    original = rollback_guidance.newest_update
    monkeypatch.setattr(
        rollback_guidance,
        "newest_update",
        lambda *a, **kw: pytest.fail("valid poll must not scan history"),
    )
    result = await system.updates_job(job["job_id"])
    assert result.job["rollback_source"]["available"] is True
    monkeypatch.setattr(rollback_guidance, "newest_update", original)
    git("branch", "-f", "old-anchor", after)
    result = await system.updates_job(job["job_id"])
    assert result.job["rollback_source"]["available"] is False


def test_native_refusal_uses_packaged_message_and_current_newest_metadata(checkout):
    from pathlib import Path
    import os, shlex

    root, git, before, after, job = checkout
    job.update(type="update", started_at="2026-11-25T07:00:00Z")
    newer = {**job, "job_id": "e" * 32, "started_at": "2026-11-25T08:00:00Z"}
    jobs = root / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    for row in [job, newer]:
        (jobs / (row["job_id"] + ".json")).write_text(json.dumps(row))
    git("branch", "-f", "old-anchor", after)
    repo = Path(__file__).resolve().parents[3]
    source = (repo / "updater/run.sh").read_text()
    start = source.index("verify_rollback_source() {")
    function = source[start : source.index("\n}\n", start) + 3]
    function = function.replace(
        "/usr/local/lib/aava-rollback-guidance.py",
        str(repo / "admin_ui/backend/services/rollback_guidance.py"),
    )
    result = subprocess.run(
        [
            "bash",
            "-c",
            function + "\nverify_rollback_source old-anchor " + shlex.quote(before),
        ],
        env={
            **os.environ,
            "PROJECT_ROOT": str(root),
            "ROLLBACK_FROM_JOB": job["job_id"],
        },
        capture_output=True,
        text=True,
        timeout=5,
    )
    assert result.returncode == 2
    assert "2026-11-25 08:00 UTC" in result.stderr and newer["job_id"] in result.stderr
    assert "This backup is from before a later update" in result.stderr
    assert git("rev-parse", "HEAD") == after
