"""scripts/agent-evals-live.sh: a dry run checks the stack and calls no model; a live run uses the container venv."""

import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "agent-evals-live.sh"

STUB = """#!/usr/bin/env bash
echo "$*" >> "$AVA_STUB_LOG"
if [[ "$1" == ps ]]; then echo "${AVA_STUB_SERVICES:-admin_ui}"; exit 0; fi
case "$*" in
  *"run --check"*) echo "check ok: scenarios 43, provider openai"; exit "${AVA_STUB_CHECK:-0}" ;;
  *sha256sum*) echo 0123456789abcdef ;;
  *"test -f data/agent-evals/venv/.requirements-"*) exit 1 ;;
esac
exit 0
"""


def _run(tmp_path, *args, **env):
    stub = tmp_path / "compose"
    stub.write_text(STUB)
    stub.chmod(0o755)
    log = tmp_path / "calls.log"
    log.write_text("")
    result = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, cwd=ROOT,
                            env={**os.environ, "AAVA_COMPOSE_BIN": str(stub), "AVA_STUB_LOG": str(log), **env})
    return result, log.read_text().splitlines()


def test_a_dry_run_validates_the_environment_without_a_model_call(tmp_path):
    result, calls = _run(tmp_path, "--dry-run")
    assert result.returncode == 0, result.stderr
    assert "Dry run ok: a live run would call the model with k=1" in result.stdout
    assert any("exec -T --user 1000:1000 -w /app/project admin_ui env PYTHONPATH=/app/project:/app python3 -m tests.agent_evals.run "
               "--check" in c for c in calls)
    assert not any("--live" in c or "pip install" in c or "-m venv" in c for c in calls)


def test_a_dry_run_stops_when_admin_is_not_running_or_the_check_fails(tmp_path):
    result, calls = _run(tmp_path, "--dry-run", AVA_STUB_SERVICES="ai_engine")
    assert result.returncode == 1 and "admin_ui container is not running" in result.stderr
    result, _ = _run(tmp_path, "--dry-run", AVA_STUB_CHECK="1")
    assert result.returncode == 1 and "would not work yet" in result.stderr


def test_a_live_run_installs_into_the_data_venv_and_writes_a_timestamped_report(tmp_path):
    result, calls = _run(tmp_path, "--k", "2", "--ids", "more", "short-status")
    assert result.returncode == 0, result.stderr
    assert any("python3 -m venv --system-site-packages data/agent-evals/venv" in c for c in calls)
    assert any("data/agent-evals/venv/bin/python -m pip install" in c for c in calls)
    live = [c for c in calls if "--live" in c]
    assert len(live) == 1 and "AVA_EVAL_LIVE=1" in live[0] and "--k 2" in live[0]
    assert "--out data/agent-evals/live-" in live[0] and live[0].endswith("--ids more short-status")
    # Nothing in the script touches a key or the engine's trust material.
    text = SCRIPT.read_text()
    assert "key" not in text.replace("never reads or writes a key", "").replace("holds the provider's", "").lower()


def test_bad_options_are_refused(tmp_path):
    for args in (["--k", "0"], ["--ids", "x;rm"], ["--model", "x"]):
        result, calls = _run(tmp_path, *args)
        assert result.returncode == 2 and calls == [], args


def test_the_check_reports_what_is_missing_outside_the_container():
    result = subprocess.run([sys.executable, "-m", "tests.agent_evals.run", "--check", "--ids", "more"],
                            capture_output=True, text=True, cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert result.returncode == 1
    assert "the Admin backend could not be imported" in result.stdout and "scenarios 1" in result.stdout


def test_the_venv_and_reports_are_ignored_by_git():
    assert "data/agent-evals/" in (ROOT / ".gitignore").read_text().splitlines()
