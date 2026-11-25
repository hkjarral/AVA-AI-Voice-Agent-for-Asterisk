"""Normal Web adapter for the shared, dependency-free update preflight."""

import json
import os
import subprocess
import sys
from pathlib import Path
from fastapi import HTTPException


def check(host_root: str, services=()):
    # Normal images retain this matching policy even after checkout/rollback.
    # A source-mounted historical image can instead use PROJECT_ROOT explicitly.
    script = Path("/usr/local/lib/aava-update-preflight.py")
    if not script.is_file():
        root = Path(
            os.environ.get("PROJECT_ROOT") or Path(__file__).resolve().parents[3]
        )
        script = root / "cli/internal/updatepreflight/probe.py"
    refused = "The update was refused before it started. Your code, configuration and running services stayed as they were. "
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "--project",
                host_root,
                "--services",
                ",".join(services),
            ],
            env={**os.environ, "AAVA_PREFLIGHT_WEB": "1"},
            capture_output=True,
            text=True,
            timeout=65,
        )
        value = json.loads(result.stdout)
        if result.returncode or value.get("ok") is not True:
            raise HTTPException(
                409,
                refused + (value.get("detail") or "Check host resources using the installation’s CLI."),
            )
        return value["measured"]
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise HTTPException(
            409,
            refused + "On the installation host, run the normal agent update with Python 3 available.",
        ) from e
