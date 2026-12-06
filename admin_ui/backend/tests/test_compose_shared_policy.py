"""Shared Go/Admin contract with real local binding; no Docker daemon."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi import HTTPException
from api import system
from test_compose_binding import stack

_TABLE = json.loads(
    (Path(__file__).resolve().parents[3] / "tests/fixtures/compose_environment_binding.json").read_text()
)
assert _TABLE["schema_version"] == 1 and len(_TABLE["cases"]) == 8


@pytest.mark.parametrize("case", _TABLE["cases"], ids=lambda case: case["id"])
def test_shared_environment_table_through_real_admin_group_binding(stack, case):
    project, rows, _ = stack
    if case["dotenv"]:
        (project / ".env").write_text("INVENTED_ONLY=yes\n")
    for name, label in zip(("ai_engine", "admin_ui"), case["labels"]):
        labels = rows[name].attrs["Config"]["Labels"]
        key = "com.docker.compose.project.environment_file"
        if label is None:
            labels.pop(key, None)
        else:
            labels[key] = str(project / label)
    if not case["accepted"]:
        with pytest.raises(HTTPException):
            system._compose_operation_binding()
        return
    binding = system._compose_operation_binding()
    system._verify_compose_operation_binding(binding)
    assert binding["environment"] == "--env-file " + case["selected"]


@pytest.mark.parametrize("filename", ["docker-compose.yml", "operator.env"])
@pytest.mark.parametrize("timing", ["already-writable", "after-open", "after-read"])
def test_actual_fd_refuses_world_writable_compose_and_environment(
    stack, monkeypatch, filename, timing
):
    project, _, _ = stack
    path = project / filename
    path.chmod(0o600)
    if timing != "already-writable":
        original = os.open
        original_fstat = os.fstat
        observed = {}

        def open_then_change(name, *args, **kwargs):
            fd = original(name, *args, **kwargs)
            if Path(name) == path:
                observed[fd] = 0
                if timing == "after-open":
                    os.fchmod(fd, 0o666)
            return fd

        def fstat_then_change(fd):
            if fd in observed:
                observed[fd] += 1
                if timing == "after-read" and observed[fd] == 2:
                    os.fchmod(fd, 0o666)
            return original_fstat(fd)

        monkeypatch.setattr(os, "open", open_then_change)
        monkeypatch.setattr(os, "fstat", fstat_then_change)
    else:
        path.chmod(0o666)
    with pytest.raises(HTTPException) as refusal:
        system._compose_operation_binding()
    assert refusal.value.status_code == 409
    assert "synthetic-canary" not in str(refusal.value.detail)


@pytest.mark.parametrize("filename", ["docker-compose.yml", "operator.env"])
def test_runner_recheck_refuses_world_writable_file_even_with_unchanged_bytes(stack, filename):
    project, _, _ = stack
    path = project / filename
    expected = hashlib.sha256(path.read_bytes()).hexdigest()
    path.chmod(0o666)
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", system._COMPOSE_RECHECK_CODE,
         str(project), json.dumps([[filename, expected]])],
        cwd=project, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode != 0
    assert "no Compose command was dispatched" in result.stderr
    assert "synthetic-canary" not in result.stdout + result.stderr
