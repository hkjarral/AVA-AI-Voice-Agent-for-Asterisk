"""Check the packaged document worker's real confinement, without supplying any document."""
import subprocess
import sys
import threading
import time
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "knowledge_convert_worker.py"
WORKER_ENV = {"PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"}

READY = "Document import is ready."
UNAVAILABLE = (
    "This server cannot safely open uploaded files. Choose New note to type or paste the text and save it. "
    "For file import, ask your system administrator to run AVA Admin on Linux 5.13 or later with "
    "Landlock enabled and the packaged container security settings."
)
UNKNOWN = (
    "AVA could not check whether this server can safely open files. Choose New note to type or paste the text. "
    "Check that the Admin service is running and try again."
)


def check() -> dict[str, str]:
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(WORKER), "--check"], stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd="/", env=WORKER_ENV, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {"status": "unknown", "message": UNKNOWN}
    if result.returncode == 0:
        return {"status": "ready", "message": READY}
    if result.returncode == 2 and WORKER.is_file():
        return {"status": "unavailable", "message": UNAVAILABLE}
    return {"status": "unknown", "message": UNKNOWN}


_lock = threading.Lock()
_expires = 0.0
_cached = None


def readiness() -> dict[str, str]:
    # Concurrent page visits and uploads share one bounded child process.
    global _cached, _expires
    with _lock:
        if _cached is None or time.monotonic() >= _expires:
            _cached = check()
            _expires = time.monotonic() + (30 if _cached["status"] == "ready" else 2)
        return _cached.copy()


if __name__ == "__main__":
    verdict = check()
    print(verdict["message"])
    sys.exit(0 if verdict["status"] == "ready" else 2)
