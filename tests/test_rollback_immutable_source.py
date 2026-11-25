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

    def invoke(data=None, race=False, wrong_checkout=False, build_drift=False, calls='0', late_calls=None, selection_drift=False):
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
        helper += source[source.index("bind_compose_selection()"):source.index("ensure_dirs()")]
        helper += source[source.index("query_ai_engine_active_calls()"):source.index("install_agent_if_needed()")]
        # Production guard is unchanged; the read-only packaged message helper
        # maps to its identical source file for this no-image host fixture.

        body = body.replace("set -euo pipefail", "set -eo pipefail")
        prologue = r"""
set -eo pipefail
acquire_job_control() { :; }
preflight_fixture() {
  case "$1" in
    update-preflight) [ "$2" = --services ] ;;
    update-compose-args)
      [ "$2" = --project-root ] && [ "$3" = "$PROJECT_ROOT" ] || return 2
      if [ "$SELECTION_DRIFT" = true ] && [ -f "$PROJECT_ROOT/commands" ]; then
        printf '%s' "$OTHER_SELECTORS"
      else printf '%s' "$SELECTORS"; fi ;;
    *) return 2 ;;
  esac
}
BUILTIN_AGENT=preflight_fixture
now_iso() { echo '2026-11-25T00:00:00Z'; }
acquire_update_lock() { :; }
prune_job_logs() { :; }
write_job_state() { printf '%s\n' "$1" >> "$PROJECT_ROOT/.agent/states"; }
sync_agent_cli() { :; }
mapfile() {
  local name="$2" line quoted
  eval "$name=()"
  while IFS= read -r line; do
    printf -v quoted '%q' "$line"
    eval "$name+=( $quoted )"
  done
}
is_truthy() { [ "$1" = true ]; }
docker() {
  case "$1" in
    compose)
      [ "$2" = --project-directory ] && [ "$3" = "$PROJECT_ROOT" ] &&
        [ "$4" = -p ] && [ "$5" = desk ] && [ "$6" = -f ] &&
        [ "$7" = "$PROJECT_ROOT/desk file.yml" ] && [ "$8" = --env-file ] &&
        [ "$9" = "$PROJECT_ROOT/desk.env" ] || return 8
      shift 9
      case "$*" in
        'ps --services --all'|'ps --services --status running') echo ai_engine ;;
        'ps --all -q ai_engine') [ "$CALLS" = missing ] || echo "$CID" ;;
        'up -d --no-build --pull never ai_engine') echo "compose up" >> "$PROJECT_ROOT/commands" ;;
        *) return 9 ;;
      esac ;;
    inspect) [ "${!#}" = "$CID" ] && echo 'desk ai_engine running true false false 27' ;;
    exec)
      [ "$2" = -i ] && [ "$3" = "$CID" ] || return 10
      if [ "$RACE" = true ]; then command git branch -f old-anchor main; fi
      if [ -f "$PROJECT_ROOT/commands" ]; then echo "$LATE_CALLS"; else echo "$CALLS"; fi ;;
    *) return 11 ;;
  esac
}
git() {
  case " $* " in
    *' checkout '*)
      if [ "$WRONG_CHECKOUT" = true ]; then command git checkout main; return; fi ;;
  esac
  command git "$@"
}
"""
        build = tmp_path / ".agent/build"
        build.write_text("""#!/bin/sh
[ "$1" = --project-directory ] && [ "$2" = "$PROJECT_ROOT" ] &&
[ "$3" = -p ] && [ "$4" = desk ] && [ "$5" = -f ] &&
[ "$6" = "$PROJECT_ROOT/desk file.yml" ] && [ "$7" = --env-file ] &&
[ "$8" = "$PROJECT_ROOT/desk.env" ] && [ "$9" = ai_engine ] || exit 8
echo build >> "$PROJECT_ROOT/commands"
if [ "$BUILD_DRIFT" = true ]; then git checkout main; fi
""")
        build.chmod(0o755)
        selected = ["compose", "--project-directory", str(tmp_path), "-p", "desk",
                    "-f", str(tmp_path / "desk file.yml"), "--env-file", str(tmp_path / "desk.env")]
        variables = {
            "SELECTORS": json.dumps(selected),
            "OTHER_SELECTORS": json.dumps(selected[:4] + ["another"] + selected[5:]),
            "SELECTION_DRIFT": str(selection_drift).lower(),
            "FORCE_ACTIVE_CALLS": "false",
            "CALLS": calls,
            "LATE_CALLS": late_calls or calls,
            "CID": "3" * 64,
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


@pytest.mark.parametrize("calls", ["2", "missing", "unavailable"])
def test_busy_or_unidentified_custom_engine_stops_before_checkout(scenario, calls):
    root, git, _, after, _, invoke = scenario
    result = invoke(calls=calls)
    assert result.returncode != 0
    assert git("rev-parse", "HEAD") == after
    assert (root / ".env").read_text() == "SYNTHETIC=current\n"
    assert not (root / "commands").exists()


@pytest.mark.parametrize("late", [{"late_calls": "1"}, {"selection_drift": True}])
def test_late_call_or_selection_drift_stops_before_recreate(scenario, late):
    root, _, _, _, _, invoke = scenario
    result = invoke(**late)
    assert result.returncode != 0
    assert (root / "commands").read_text().splitlines() == ["build"]


def test_source_job_from_a_different_compose_selection_refuses_before_checkout(scenario):
    root, git, _, after, job, invoke = scenario
    result = invoke({**job, "pre_update_compose_sha256": "0" * 64})
    assert result.returncode != 0
    assert git("rev-parse", "HEAD") == after
    assert (root / ".env").read_text() == "SYNTHETIC=current\n"
    assert not (root / "commands").exists()
