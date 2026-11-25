"""Persist real run_update failures using synthetic CLI output, never Git/Docker."""

import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
WARNING = (
    "WARN: stash pop failed; preserving local code changes in git stash and "
    "recovering operator config from update backup: git stash pop failed (possible conflicts).\n"
)
RESTORED = (
    WARNING + "Restored .env\nRestored config/ai-agent.local.yaml\n"
    "Local code changes remain in git stash; inspect with `git stash list`\n"
    "==> Applying Docker changes\n"
)
OLD_BUILD = "docker compose up --build failed: exit status 1\n"
BUILD_REASON = "An image build failed. Open the update log for the build error."
COMPILER_REASON = (
    "An image build failed because the compiler was killed. "
    "Check available memory and swap before retrying."
)
PENDING_BUILD = (
    "compose build failed; pending Docker actions retained for retry: exit status 1\n"
)
UNRESOLVED_ERROR = (
    "stash pop failed and automatic recovery failed; local changes are preserved "
    "in git stash and require manual resolution: synthetic restore error"
)
UNRESOLVED = (
    "\n==> Update failed\n  Error: " + UNRESOLVED_ERROR + "\n"
    "Recovery (git stash):\n  git stash list\n  git stash pop   # may conflict; resolve if needed\n"
    + UNRESOLVED_ERROR
    + "\n"
)


def function(runner, name, following):
    start = runner.index(name + "() {\n")
    end = runner.index("\n}\n\n" + following + "() {", start) + 3
    return runner[start:end]


@pytest.mark.parametrize("runtime_state", ["uncertain", "started_unhealthy"])
@pytest.mark.parametrize("bundled", [True, False])
@pytest.mark.parametrize(
    "output,exit_code,status,stage,reason",
    [
        (
            RESTORED
            + "c++: fatal error: Killed signal terminated program cc1plus\n"
            + OLD_BUILD,
            7,
            "failed",
            "docker_failure",
            COMPILER_REASON,
        ),
        (
            RESTORED + PENDING_BUILD,
            7,
            "failed",
            "docker_failure",
            BUILD_REASON,
        ),
        (
            PENDING_BUILD,
            7,
            "failed",
            "docker_failure",
            BUILD_REASON,
        ),
        (
            RESTORED + "docker compose up after build failed: exit status 1\n",
            7,
            "failed",
            "runtime_uncertain",
            "AVA could not verify whether the replacement services started successfully. Inspect the update log and host before choosing recovery.",
        ),
        (
            WARNING + UNRESOLVED,
            7,
            "failed",
            "stash_conflict",
            "local changes require manual stash conflict resolution",
        ),
        (
            WARNING + "Restored .env\n" + UNRESOLVED,
            7,
            "failed",
            "stash_conflict",
            "local changes require manual stash conflict resolution",
        ),
        (
            RESTORED + "Check: FAIL\n",
            7,
            "validation_failed",
            "runtime_uncertain",
            "AVA could not verify whether the replacement services started successfully. Inspect the update log and host before choosing recovery.",
        ),
        (
            RESTORED + "c++: fatal error: Killed signal terminated program cc1plus\n",
            7,
            "failed",
            "update",
            "update command failed",
        ),
        (
            RESTORED + "synthetic unknown failure\n",
            7,
            "failed",
            "update",
            "update command failed",
        ),
        ("synthetic unknown failure\n", 7, "failed", "update", "update command failed"),
        (
            "Update resource check refused before checkout: available 1 GiB; required 8 GiB\n",
            2,
            "failed",
            "resource_preflight",
            "available 1 GiB; required 8 GiB",
        ),
        (RESTORED + "Check: OK\n", 0, "success", None, None),
    ],
)
def test_recorded_failure_tracks_terminal_error_not_recovered_warning(
    tmp_path, bundled, output, exit_code, status, stage, reason, runtime_state
):
    if not shutil.which("bash") or not shutil.which("jq"):
        pytest.skip("runner classification fixture requires Bash and jq")
    runner = (ROOT / "updater/run.sh").read_text()
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    log = tmp_path / "synthetic.log"
    log.write_text(output)
    agent = tmp_path / "synthetic-agent"
    agent.write_text("""#!/bin/sh
for value in "$@"; do
  if [ "$value" = --plan ]; then printf '{}\\n'; exit 0; fi
done
cat "$SYNTHETIC_LOG"
exit "$SYNTHETIC_EXIT"
""")
    agent.chmod(0o755)
    # Execute the unchanged normal update/persistence functions. All potentially
    # destructive collaborators are inert: Git metadata is invented; the CLI
    # only emits this fixture log; no Docker or real Git executable is invoked.
    script = """set -euo pipefail
acquire_job_control() { :; }
read_update_runtime_snapshot() {
  if [ "$1" = before ]; then echo '{}'; elif [ "$1" = post-start ]; then cat >/dev/null; printf '{"state":"%s"}\\n' "$SYNTHETIC_RUNTIME_STATE"; else cat >/dev/null; echo '{"settings_match":false}'; fi
}
now_iso() { printf '2026-01-01T00:00:00Z'; }
git() {
  case "$*" in
    *'rev-parse --abbrev-ref HEAD') printf 'fixture-main\\n';;
    *'rev-parse HEAD') printf '%040d\\n' 1;;
    *'branch -f '*) :;;
    *) printf 'unexpected Git call\\n' >&2; return 99;;
  esac
}
compose_running_services() { printf 'ai_engine\\n'; }
install_agent_if_needed() { :; }
sync_agent_cli() { :; }
prune_job_logs() { :; }
"""
    script += function(runner, "write_job_state", "run_plan") + "\n"
    script += function(runner, "run_update", "run_rollback") + "\nrun_update\n"
    env = dict(
        os.environ,
        JOB_ID="fixture-job",
        JOBS_DIR=str(jobs),
        PROJECT_ROOT=str(tmp_path),
        REMOTE="fixture-origin",
        REF="fixture-release",
        CHECKOUT="false",
        LOCAL_CHANGES="retain",
        BACKUP_DIR_REL=".agent/update-backups/fixture-job",
        INCLUDE_UI="true",
        BUILTIN_AGENT=str(agent if bundled else tmp_path / "missing"),
        AGENT_BIN=str(agent),
        SYNTHETIC_LOG=str(log),
        SYNTHETIC_EXIT=str(exit_code),
        SYNTHETIC_RUNTIME_STATE=runtime_state,
    )
    result = subprocess.run(
        ["bash", "-c", script], env=env, text=True, capture_output=True, timeout=15
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    saved = json.loads((jobs / "fixture-job.json").read_text())
    assert saved["status"] == status and saved["exit_code"] == exit_code
    if stage == "runtime_uncertain" and runtime_state == "started_unhealthy":
        stage = "started_unhealthy"
        reason = "New containers and images were observed, but a service was unhealthy. This is not a failed-build Retry."
    assert saved.get("failed_stage") == stage
    assert saved.get("failure_reason") == reason
    if reason in (BUILD_REASON, COMPILER_REASON):
        assert saved["build_failure"] == {"settings_match": False}
    else:
        assert "build_failure" not in saved
    assert saved["pre_update_branch"] == "aava-pre-update-fixture-job"
    assert saved["backup_dir_rel"] == ".agent/update-backups/fixture-job"
    assert (jobs / "fixture-job.log").read_text() == output
