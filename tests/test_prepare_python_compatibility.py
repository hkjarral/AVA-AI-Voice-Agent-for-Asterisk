"""Run the same behavioural rig used for older supported host interpreters."""
from pathlib import Path
import subprocess
import sys


def test_embedded_prepare_host_compatibility_rig():
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "-B", str(root / "tests/rigs/prepare_python_compatibility.py")],
                   cwd=root, check=True, timeout=30)
