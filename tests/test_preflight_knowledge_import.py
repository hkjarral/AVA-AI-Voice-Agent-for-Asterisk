import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize(("mode","expected"), [
    ("ready", "ok:ready"), ("unsupported", "warn:Use New note"),
    ("older", "8.0 Admin"), ("fresh", "Landlock"),
])
def test_setup_probes_the_actual_optional_admin_worker(tmp_path, mode, expected):
    root = Path(__file__).resolve().parents[1]
    preflight = (root/"preflight.sh").read_text()
    assert "check_knowledge_import\n" in preflight.split("main()")[-1]
    function = preflight.split("check_knowledge_import() {", 1)[1].split("\n}", 1)[0]
    stub = tmp_path/"docker"
    stub.write_text("""#!/bin/sh
case "$1" in
  inspect) [ "$MODE" != fresh ] || exit 1; echo true ;;
  exec) [ "$*" = 'exec -u appuser admin_ui python -m services.knowledge_import_check' ] || exit 99
        case "$MODE" in ready) echo ready ;; unsupported) echo 'Use New note'; exit 2 ;;
        older) echo 'No module named services.knowledge_import_check'; exit 1 ;; esac ;;
esac
""")
    stub.chmod(0o700)
    code = 'log_ok() { echo "ok:$*"; }; log_info() { echo "info:$*"; }; log_warn() { echo "warn:$*"; }; check() {' + function + '\n}; check'
    result = subprocess.run(["bash", "-c", code], check=True, text=True, capture_output=True,
                            env={**os.environ, "PATH": str(tmp_path)+":"+os.environ["PATH"], "MODE":mode})
    assert expected in result.stdout
