"""Exercise the packaged runner's actual rollback guard with isolated Docker responses."""

import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
CID = "a" * 64


@pytest.mark.parametrize(
    ("containers", "state", "count", "allowed"),
    [
        (CID, "running true false false 42", "0", True),
        (CID, "running true false false 42", "2", False),
        (CID, "running true false false 42", "unknown", False),
        ("", "", "", False),
        (CID + "\n" + "b" * 64, "", "", False),
        (CID, "paused true true false 42", "", False),
        (CID, "restarting true false true 42", "", False),
        (CID, "exited false false false 0", "", True),
        (CID, "exited false false false 42", "", False),
    ],
)
def test_rollback_gate_observes_bound_engine(tmp_path, containers, state, count, allowed):
    source = (ROOT / "updater/run.sh").read_text()
    helpers = source[source.index("bind_compose_selection()"):source.index("ensure_dirs()")]
    guard = source[source.index("query_ai_engine_active_calls()"):source.index("install_agent_if_needed()")]
    args = ["compose", "--project-directory", str(tmp_path), "-p", "desk", "-f", str(tmp_path / "desk file.yml")]
    shell = """
set -eo pipefail
FORCE_ACTIVE_CALLS=false
is_truthy() { [ "$1" = true ]; }
BUILTIN_AGENT=selection
selection() { printf '%s' "$SELECTORS"; }
docker() {
  if [ "$1" = compose ]; then
    [ "$4" = -p ] && [ "$5" = desk ] && [ "$6" = -f ] && [ "$7" = "$PROJECT_ROOT/desk file.yml" ] || return 2
    shift 7
    [ "$*" = 'ps --all -q ai_engine' ] || return 3
    printf '%s' "$CONTAINERS"
  elif [ "$1" = inspect ]; then
    [ "${!#}" = "$CID" ] || return 4
    printf '%s' "desk ai_engine $STATE"
  elif [ "$1" = exec ]; then
    [ "$2" = -i ] && [ "$3" = "$CID" ] || return 5
    printf '%s\n' "$COUNT"
  else return 6; fi
}
"""
    run = subprocess.run(
        ["bash", "-c", shell + helpers + guard + "\nbind_compose_selection && guard_rollback_active_calls false"],
        env={**os.environ, "PROJECT_ROOT": str(tmp_path), "CONTAINERS": containers, "STATE": state,
             "COUNT": count, "CID": CID, "SELECTORS": json.dumps(args)},
        capture_output=True, text=True,
    )
    assert (run.returncode == 0) == allowed, run.stderr
