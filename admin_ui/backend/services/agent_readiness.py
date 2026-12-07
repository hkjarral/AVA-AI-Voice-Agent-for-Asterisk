"""Read-only readiness probe for scripts/optional-agent.sh, run inside admin_ui.

Core observes the agent through its own bootstrap: every accepted bootstrap moves
``agent_install.generation`` on and records the health. The install script reads the
generation before starting the container, then waits for a newer, compatible bootstrap.

    python3 -m services.agent_readiness --generation   prints the current generation
    python3 -m services.agent_readiness --after N      0 ready, 3 not yet, 4 incompatible
"""
from contextlib import closing
import sqlite3
import time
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


def harness_enabled(intent):
    """Captured installed intent and effective Compose flag, never the Tools switch.

    Invalid/missing intent needs installer discovery; it is not evidence that the
    harness was deliberately disabled. No pairing or entitlement state is changed.
    """
    agent = intent.get('agent') if isinstance(intent, dict) else None
    if not isinstance(agent, dict) or type(agent.get('installed')) is not bool:
        raise ValueError('captured agent installation intent is required')
    enabled = intent.get('AVA_AGENT_ENABLED')
    if enabled is None:
        enabled = True  # The effective Compose setting's existing default.
    elif isinstance(enabled, str):
        value = enabled.strip().lower()
        if value not in ('true', '1', 'on', 'yes', 'false', '0', 'off', 'no'):
            raise ValueError('invalid captured agent environment')
        enabled = value in ('true', '1', 'on', 'yes')
    elif type(enabled) is not bool:
        raise ValueError('invalid captured agent environment')
    return agent['installed'] and enabled


def _fresh(seen, seconds, now):
    return type(seen) in (int, float) and 0 <= now - seen <= seconds


def harness_fresh(agent, *, now=None):
    now = time.time() if now is None else now
    return bool(agent is not None and agent['health'] == 'bootstrapped'
                and agent['api_version'] == AGENT_API_VERSION
                and _fresh(agent['last_seen_at'], 30, now))


def package_state(intent, *, channels_seen, agent, after_generation, started_at, now=None):
    """Prove channel startup and (when enabled) a new compatible harness bootstrap.

    Pure snapshot evaluator shared by the installer probe and retry selection.
    Integration supplies Core observations; container liveness is not substituted
    for a harness-originated heartbeat or a channel control exchange.
    """
    enabled = harness_enabled(intent)
    now = time.time() if now is None else now
    if not intent.get('bot',{}).get('disabled') and (not _fresh(channels_seen, 60, now) or channels_seen < started_at):
        return WAITING
    if not enabled:
        return READY
    if agent is None or agent['generation'] <= after_generation:
        return WAITING
    if agent['api_version'] != AGENT_API_VERSION:
        return INCOMPATIBLE
    return READY if harness_fresh(agent, now=now) else WAITING


def retry_action(intent, *, channels_seen, agent, now=None):
    """Choose a single package action; disabled harnesses are never repaired."""
    enabled = harness_enabled(intent)
    now = time.time() if now is None else now
    if not intent.get('bot',{}).get('disabled') and not _fresh(channels_seen, 60, now):
        return 'start'
    if enabled and not harness_fresh(agent, now=now):
        return 'repair'
    return 'running'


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
