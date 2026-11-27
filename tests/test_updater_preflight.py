"""Late resource changes still leave an already reserved job terminal."""

import json
from pathlib import Path
import shlex
import subprocess

import pytest


@pytest.mark.parametrize("previous", ["starting", "cancelled"])
def test_late_preflight_refusal_marks_only_reserved_job_failed(tmp_path, previous):
    root = Path(__file__).resolve().parents[1]
    source = (root / "updater/run.sh").read_text()
    main = source[source.index("record_preflight_refusal() {") : source.rindex('\nmain "$@"')]
    agent = tmp_path / "agent"
    agent.write_text('#!/bin/sh\necho "available 1 GiB; required 2 GiB"\nexit 2\n')
    agent.chmod(0o700)
    job_id = "a" * 32
    state = tmp_path / f"{job_id}.json"
    state.write_text(
        json.dumps({"status": previous, "job_id": job_id, "started_at": "synthetic"})
    )
    script = f"""set -eu
PROJECT_ROOT={shlex.quote(str(tmp_path))}
JOBS_DIR="$PROJECT_ROOT"
BUILTIN_AGENT={shlex.quote(str(agent))}
JOB_ID={job_id}
MODE=run
now_iso() {{ echo synthetic-finish; }}
acquire_job_control() {{ [ "{previous}" != cancelled ]; }}
ensure_dirs() {{ echo UNEXPECTED_SETUP; exit 99; }}
{main}
main
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=3
    )
    saved = json.loads(state.read_text())
    assert result.returncode != 0
    if previous == "cancelled":
        assert saved["status"] == previous
        assert "failed_stage" not in saved
        return
    assert saved["status"] == "failed"
    assert saved["failed_stage"] == "resource_preflight"
    assert "available 1 GiB" in saved["failure_reason"]
    assert "UNEXPECTED_SETUP" not in result.stdout + result.stderr
