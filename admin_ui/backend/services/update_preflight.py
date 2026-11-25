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
                value.get("detail")
                or "Update preflight could not verify host resources; use the normal Docker-host CLI update.",
            )
        return value["measured"]
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise HTTPException(
            409,
            "Update preflight unavailable. On the installation host, run the normal agent update with Python 3 available; no update or build was started.",
        ) from e
