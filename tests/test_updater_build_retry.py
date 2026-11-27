"""Real shell refusal path with a synthetic reserved job; no daemon."""

import json
from pathlib import Path
import shlex
import subprocess


def test_retry_fence_precedes_branches_and_leaves_existing_job_terminal(tmp_path):
    source = (Path(__file__).resolve().parents[1] / "updater/run.sh").read_text()

    def function(name):
        start = source.index(name + "() {")
        return source[start : source.index("\n}\n", start) + 3]

    jobs = tmp_path / "jobs"
    jobs.mkdir()
    job_id = "a" * 32
    state = jobs / (job_id + ".json")
    state.write_text(
        json.dumps({"job_id": job_id, "status": "starting", "started_at": "synthetic"})
    )
    agent = tmp_path / "agent"
    agent.write_text('#!/bin/sh\necho "retry refused: ref moved"\nexit 2\n')
    agent.chmod(0o700)
    script = f"""set -eu
PROJECT_ROOT={shlex.quote(str(tmp_path))}
JOBS_DIR={shlex.quote(str(jobs))}
JOB_ID={job_id}
BUILTIN_AGENT={shlex.quote(str(agent))}
AAVA_UPDATE_RETRY_BINDING='{{}}'
INCLUDE_UI=false
now_iso() {{ echo synthetic-finish; }}
acquire_job_control() {{ return 0; }}
git() {{ echo UNEXPECTED_GIT >&2; return 98; }}
{function('write_job_state')}
{function('run_update')}
run_update
"""
    result = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, timeout=5
    )
    assert result.returncode == 2
    job = json.loads(state.read_text())
    assert job["status"] == "failed" and job["failed_stage"] == "retry_precheck"
    assert "ref moved" in job["failure_reason"]
    assert "UNEXPECTED_GIT" not in result.stdout + result.stderr
