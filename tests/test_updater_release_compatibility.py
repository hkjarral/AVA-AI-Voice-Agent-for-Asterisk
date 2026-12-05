"""The packaged updater includes its complete, version-bound runtime."""
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("command", ["update-compose-args", "update-preflight", "update-retry-check"])
def test_updater_internal_commands_exist_without_running_a_probe(command):
    result = subprocess.run(
        ["go", "run", "./cmd/agent", command, "--help"], cwd=ROOT / "cli",
        env={**os.environ, "GOPROXY": "off", "GOSUMDB": "off", "GOFLAGS": "-mod=readonly"},
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stderr
    assert "unknown command" not in result.stdout + result.stderr
    assert command in result.stdout


@pytest.mark.parametrize("source,destination", [
    ("updater/runtime_evidence.py", "/usr/local/lib/aava-update-runtime-evidence.py"),
    ("admin_ui/backend/services/rollback_guidance.py", "/usr/local/lib/aava-rollback-guidance.py"),
])
def test_updater_evidence_modules_are_packaged_independently_of_checkout(source, destination):
    assert (ROOT / source).is_file()
    assert f"COPY {source} {destination}" in (ROOT / "updater/Dockerfile").read_text()


@pytest.mark.parametrize("script", ["ava-upgrade-backup.sh", "ava-restore-7x.sh"])
def test_host_recovery_commands_have_a_nonmutating_help_path(script):
    result = subprocess.run(["bash", str(ROOT / "scripts" / script), "--help"],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert "usage" in result.stdout.lower()
