"""Read-only readiness probe for scripts/optional-agent.sh, run inside admin_ui.

Core observes the agent through its own bootstrap: every accepted bootstrap moves
``agent_install.generation`` on and records the health. The install script reads the
generation before starting the container, then waits for a newer, compatible bootstrap.

    python3 -m services.agent_readiness --generation   prints the current generation
    python3 -m services.agent_readiness --after N      0 ready, 3 not yet, 4 incompatible
"""
from contextlib import closing
import sqlite3
import sys

from services.admin_state import AdminStateError, configured_state_dir

AGENT_API_VERSION = 1
READY, WAITING, INCOMPATIBLE = 0, 3, 4


def _row():
    directory = configured_state_dir()
    if directory is None:
        return None
    path = directory / "accounts.db"
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_install'").fetchone():
            return None
        return db.execute("SELECT generation,health,api_version FROM agent_install WHERE id=1").fetchone()


def generation():
    row = _row()
    return int(row[0]) if row else 0


def state_after(before):
    row = _row()
    if not row or int(row[0]) <= before:
        return WAITING
    if row[1] == "bootstrapped" and row[2] == AGENT_API_VERSION:
        return READY
    return INCOMPATIBLE


def main(argv):
    try:
        if argv == ["--generation"]:
            print(generation())
            return 0
        if len(argv) == 2 and argv[0] == "--after" and argv[1].isdigit():
            return state_after(int(argv[1]))
    except (AdminStateError, OSError, sqlite3.Error, ValueError, TypeError):
        return WAITING
    print("usage: python3 -m services.agent_readiness --generation | --after N", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
