"""Opt-in offline Linux-root proof of the shipped host recovery functions."""
import base64
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[3]


def test_shipped_recovery_git_ownership_linux_root():
    image = os.environ.get("U1_REPAIR_PYTHON_IMAGE")
    if not image:
        pytest.skip("requires retained offline Linux Python updater image")
    paths = {"recovery": ROOT / "scripts/update-recover.sh",
             "runner": ROOT / "updater/run.sh",
             "suite": Path(__file__).with_name("fixtures") / "update_recover_ownership_linux.py"}
    payload = {name: base64.b64encode(path.read_bytes()).decode() for name, path in paths.items()}
    bootstrap = (
        "import base64,json,pathlib,tempfile,runpy,sys; "
        "p=json.load(sys.stdin); d=pathlib.Path(tempfile.mkdtemp()); "
        "[(d/name).write_bytes(base64.b64decode(value)) for name,value in p.items()]; "
        "sys.argv=[str(d/'suite'),str(d)]; runpy.run_path(str(d/'suite'),run_name='__main__')"
    )
    platform = os.environ.get("U1_REPAIR_DOCKER_PLATFORM")
    result = subprocess.run(
        ["docker", "--context", os.environ.get("U1_REPAIR_DOCKER_CONTEXT", "default"),
         "run", "--rm", "-i", "--pull=never",
         *(["--platform", platform] if platform else []), "--network", "none",
         "--tmpfs", "/tmp:rw,nosuid,nodev,size=32m", "--user", "0",
         "--entrypoint", "python3", image, "-c", bootstrap],
        input=json.dumps(payload), capture_output=True, text=True, timeout=120,
    )
    print(result.stdout, end="")
    print(result.stderr, end="")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK" in result.stderr
    assert '"guard_before_refused": true' in result.stdout
    assert '"guard_after_owner_uid": 1000' in result.stdout
