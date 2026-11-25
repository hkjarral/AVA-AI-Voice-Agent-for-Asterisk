"""Actual rollback function, local Git refs, inert service/build boundaries.

macOS Bash lacks mapfile: the harness supplies only that builtin and omits
nounset (Bash 3 treats empty arrays differently). No Docker/VM is contacted.
"""

import json
import os
from pathlib import Path
import shlex
import subprocess
import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def scenario(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Synthetic")
    git("config", "user.email", "fixture@example.invalid")
    (tmp_path / ".gitignore").write_text(".agent/\n.env\ncommands\n")
    (tmp_path / "payload").write_text("before")
    git("add", ".")
    git("commit", "-m", "before")
    before = git("rev-parse", "HEAD")
    git("branch", "old-anchor")
    (tmp_path / "payload").write_text("after")
    git("commit", "-am", "after")
    after = git("rev-parse", "HEAD")
    jobs = tmp_path / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    backup = tmp_path / ".agent/update-backups/fixture"
    backup.mkdir(parents=True)
    (backup / ".env").write_text("SYNTHETIC=before\n")
    (tmp_path / ".env").write_text("SYNTHETIC=current\n")
    job = {
        "pre_update_branch": "old-anchor",
        "pre_update_sha": before,
        "backup_dir_rel": ".agent/update-backups/fixture",
        "include_ui": False,
        "pre_update_running_services": ["ai_engine"],
        "plan": {
            "services_rebuild": ["ai_engine"],
            "services_restart": [],
            "compose_changed": False,
        },
    }

    def invoke(data=None, race=False, wrong_checkout=False, build_drift=False):
        (jobs / "source.json").write_text(json.dumps(job if data is None else data))
        source = (ROOT / "updater/run.sh").read_text()
        body = source[source.index("run_rollback() {") : source.index("\nmain() {")]
        helper = ""
        if "verify_rollback_source() {" in source:
            start = source.index("verify_rollback_source() {")
            helper = source[start : source.index("\n}\n", start) + 3]
        helper = helper.replace(
            "/usr/local/lib/aava-rollback-guidance.py",
            str(ROOT / "admin_ui/backend/services/rollback_guidance.py"),
        )
        # Production guard is unchanged; the read-only packaged message helper
        # maps to its identical source file for this no-image host fixture.

        body = body.replace("set -euo pipefail", "set -eo pipefail")
        prologue = r"""
set -eo pipefail
acquire_job_control() { :; }
preflight_fixture() { [ "$1" = update-preflight ] && [ "$2" = --services ]; }
BUILTIN_AGENT=preflight_fixture
now_iso() { echo '2026-11-25T00:00:00Z'; }
acquire_update_lock() { :; }
prune_job_logs() { :; }
write_job_state() { printf '%s\n' "$1" >> "$PROJECT_ROOT/.agent/states"; }
sync_agent_cli() { :; }
compose_existing_services() { echo ai_engine; }
compose_running_services() { echo ai_engine; }
guard_rollback_active_calls() {
  if [ "$RACE" = true ]; then command git branch -f old-anchor main; fi
}
mapfile() {
  local name="$2" line quoted
  eval "$name=()"
  while IFS= read -r line; do
    printf -v quoted '%q' "$line"
    eval "$name+=( $quoted )"
  done
}
is_truthy() { [ "$1" = true ]; }
docker() { printf '%s\n' "$*" >> "$PROJECT_ROOT/commands"; }
git() {
  case " $* " in
    *' checkout '*)
      if [ "$WRONG_CHECKOUT" = true ]; then command git checkout main; return; fi ;;
  esac
  command git "$@"
}
"""
        build = tmp_path / ".agent/build"
        build.write_text(
            '#!/bin/sh\nprintf "build\\n" >> "$PROJECT_ROOT/commands"\nif [ "$BUILD_DRIFT" = true ]; then git checkout main; fi\n'
        )
        build.chmod(0o755)
        variables = {
            "PROJECT_ROOT": str(tmp_path),
            "JOBS_DIR": str(jobs),
            "UPDATES_DIR": str(jobs.parent),
            "JOB_ID": "rollback",
            "ROLLBACK_FROM_JOB": "source",
            "INCLUDE_UI": "false",
            "COMPOSE_BUILD_HELPER": str(build),
            "RACE": str(race).lower(),
            "WRONG_CHECKOUT": str(wrong_checkout).lower(),
            "BUILD_DRIFT": str(build_drift).lower(),
        }
        script = (
            "\n".join(f"export {k}={shlex.quote(v)}" for k, v in variables.items())
            + "\n"
            + prologue
            + helper
            + "\n"
            + body
            + "\nrun_rollback\n"
        )
        return subprocess.run(
            ["/bin/bash", "-c", script],
            cwd=tmp_path,
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=15,
        )

    return tmp_path, git, before, after, job, invoke


def test_actual_runner_rollback_reupgrade_original_refused_newest_works(scenario):
    root, git, before, after, job, invoke = scenario
    first = invoke()
    assert first.returncode == 0, first.stdout + first.stderr
    assert git("rev-parse", "HEAD") == before
    git("branch", "new-anchor")
    git("merge", "--ff-only", "main")
    assert git("rev-parse", "HEAD") == after
    (root / ".env").write_text("SYNTHETIC=reupgraded\n")
    (root / "commands").unlink()
    old = invoke()
    assert old.returncode != 0, old.stdout + old.stderr
    assert "contact support" in (old.stdout + old.stderr).lower()
    assert (root / ".env").read_text() == "SYNTHETIC=reupgraded\n"
    assert not (root / "commands").exists()
    newest = invoke({**job, "pre_update_branch": "new-anchor"})
    assert newest.returncode == 0, newest.stdout + newest.stderr
    assert git("rev-parse", "HEAD") == before
    assert (root / ".env").read_text() == "SYNTHETIC=before\n"


@pytest.mark.parametrize("sha", [None, "", "abc", "z" * 40])
def test_runner_missing_or_malformed_provenance_never_mutates(scenario, sha):
    root, git, _, after, job, invoke = scenario
    result = invoke({**job, "pre_update_sha": sha})
    assert result.returncode != 0
    assert "contact support" in (result.stdout + result.stderr).lower()
    assert "moved" not in (result.stdout + result.stderr).lower()
    assert git("rev-parse", "HEAD") == after
    assert (root / ".env").read_text() == "SYNTHETIC=current\n"
    assert not (root / "commands").exists()


@pytest.mark.parametrize("mode", ["race", "wrong_checkout", "build_drift"])
def test_runner_rechecks_at_point_of_use_and_before_success(scenario, mode):
    root, _, _, _, _, invoke = scenario
    result = invoke(**{mode: True})
    assert result.returncode != 0, result.stdout + result.stderr
    assert "contact support" in (result.stdout + result.stderr).lower()
    if mode != "build_drift":
        assert (root / ".env").read_text() == "SYNTHETIC=current\n"
        assert not (root / "commands").exists()
    else:
        assert "compose up" not in (root / "commands").read_text()
    assert "success" not in (root / ".agent/states").read_text().splitlines()
