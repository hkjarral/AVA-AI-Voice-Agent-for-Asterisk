"""Persist real run_update failures using synthetic CLI output, never Git/Docker."""

import hashlib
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
[ "$1" = update ] || exit 99
touch "$SYNTHETIC_CLI_STARTED"
planned=false
for value in "$@"; do
  case "$value" in
    update|-v|--self-update=false|--plan-json|--remote=fixture-origin|--ref=fixture-release|--checkout=false|--include-ui=true|--local-changes=retain|--backup-id=fixture-job) ;;
    --plan) planned=true ;;
    *) printf 'unexpected synthetic CLI argument\\n' >&2; exit 99 ;;
  esac
done
if [ "$planned" = true ]; then printf '{}\\n'; exit 0; fi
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
# A fixed local selector stands in for Go's verified Docker-label discovery.
# Validate the exact normal envelope; never consult a daemon or an installation.
bind_compose_selection() {
  local selected arg
  selected="$(jq -nc --arg root "$PROJECT_ROOT" '["compose","--project-directory",$root,"-p","fixture-project","-f",($root + "/docker-compose.yml")]')"
  selected="$(jq -ce --arg root "$PROJECT_ROOT" '
    select(type == "array" and length == 7 and
      .[0:4] == ["compose","--project-directory",$root,"-p"] and
      .[4] == "fixture-project" and .[5] == "-f" and
      .[6] == ($root + "/docker-compose.yml") and
      all(.[]; type == "string" and length > 0 and (explode | all(. >= 32))))' <<<"$selected")" || return 99
  if [ -n "${compose_selection:-}" ] && [ "$compose_selection" != "$selected" ]; then
    return 99
  fi
  compose_selection="$selected"
  compose_args=()
  while IFS= read -r arg; do compose_args+=("$arg"); done < <(jq -r '.[]' <<<"$selected")
  printf '%s\\n' "$selected" >> "$SYNTHETIC_SELECTIONS"
}
docker() {
  local actual index=0
  local expected=(compose --project-directory "$PROJECT_ROOT" -p fixture-project
    -f "$PROJECT_ROOT/docker-compose.yml" ps --services --status running)
  [ "$#" -eq "${#expected[@]}" ] || return 99
  for actual in "$@"; do
    [ "$actual" = "${expected[$index]}" ] || return 99
    index=$((index + 1))
  done
  printf 'running-services\\n' >> "$SYNTHETIC_DISPATCHES"
  printf 'ai_engine\\n'
}
# The target-ref runner packages this helper. Classification tests replace only
# that exact collaborator, validate its bound selection, and prove it ran before
# either plan or update can invoke the synthetic CLI.
python3() {
  if [ "$1" != /usr/local/lib/optional_capture.py ]; then
    command python3 "$@"
    return $?
  fi
  [ "$#" -eq 5 ] && [ "$2" = --root ] && [ "$3" = "$PROJECT_ROOT" ] &&
    [ "$4" = --compose-args-json ] && [ "$5" = "$compose_selection" ] || return 99
  [ ! -e "$SYNTHETIC_CLI_STARTED" ] || return 99
  printf '%s\\n' "$5" > "$SYNTHETIC_CAPTURE"
}
install_agent_if_needed() { :; }
sync_agent_cli() { :; }
prune_job_logs() { :; }
"""
    script += function(runner, "compose_selection_sha", "bound_compose") + "\n"
    script += function(runner, "bound_compose", "bound_compose_build") + "\n"
    script += function(runner, "compose_running_services", "ensure_dirs") + "\n"
    script += function(runner, "read_update_interruption_facts", "write_job_state") + "\n"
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
        SYNTHETIC_SELECTIONS=str(tmp_path / "selections.jsonl"),
        SYNTHETIC_DISPATCHES=str(tmp_path / "dispatches.log"),
        SYNTHETIC_CAPTURE=str(tmp_path / "captured-selection.json"),
        SYNTHETIC_CLI_STARTED=str(tmp_path / "cli-started"),
    )
    result = subprocess.run(
        ["bash", "-c", script], env=env, text=True, capture_output=True, timeout=15
    )
    assert result.returncode == exit_code, result.stdout + result.stderr
    saved = json.loads((jobs / "fixture-job.json").read_text())
    selection = [
        "compose", "--project-directory", str(tmp_path), "-p",
        "fixture-project", "-f", str(tmp_path / "docker-compose.yml"),
    ]
    encoded_selection = json.dumps(
        selection, separators=(",", ":"), ensure_ascii=False
    )
    assert saved["pre_update_compose_sha256"] == hashlib.sha256(
        encoded_selection.encode("utf-8")
    ).hexdigest()
    assert saved["pre_update_running_services"] == ["ai_engine"]
    assert json.loads((tmp_path / "captured-selection.json").read_text()) == selection
    assert (tmp_path / "cli-started").exists()
    observed_selections = [
        json.loads(line)
        for line in (tmp_path / "selections.jsonl").read_text().splitlines()
    ]
    assert observed_selections == [selection, selection]
    assert (tmp_path / "dispatches.log").read_text().splitlines() == [
        "running-services"
    ]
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


def test_optional_capture_failure_stops_runner_before_cli_and_records_failure(tmp_path):
    runner=(ROOT/"updater/run.sh").read_text()
    start=runner.index('  # The target-ref runner retains the exact preceding optional definitions.')
    end=runner.index('  # Capture a plan snapshot for history/summary',start)
    block=runner[start:end]
    script="""set -euo pipefail
python3() {
  [ "$1" = /usr/local/lib/optional_capture.py ] && [ "$2" = --root ] &&
    [ "$3" = "$PROJECT_ROOT" ] && [ "$4" = --compose-args-json ] &&
    [ "$5" = "$compose_selection" ] || return 99
  printf capture > "$CAPTURE_CALLED"
  return 13
}
now_iso() { printf '2026-01-01T00:00:00Z'; }
write_job_state() { printf '%s %s' "$1" "$2" > "$JOB_RESULT"; }
prune_job_logs() { :; }
"""+block+'\nprintf cli > "$CLI_STARTED"\n'
    env={**os.environ,'PROJECT_ROOT':str(tmp_path),'compose_selection':'["compose","-p","synthetic"]',
         'CAPTURE_CALLED':str(tmp_path/'capture'),'JOB_RESULT':str(tmp_path/'result'),
         'CLI_STARTED':str(tmp_path/'cli')}
    result=subprocess.run(['bash','-c',script],env=env,text=True,capture_output=True,timeout=10)
    assert result.returncode==2
    assert (tmp_path/'capture').read_text()=='capture'
    assert (tmp_path/'result').read_text()=='failed 2'
    assert not (tmp_path/'cli').exists()
