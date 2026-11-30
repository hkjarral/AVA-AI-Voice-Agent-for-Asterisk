"""Core's licence state for the optional AVA agent, from the one install-wide trial.

The evaluator is shared with AVA Bot: ``ava_bot/license.py`` is the only bot module Core
may import (scripts/check_bot_boundary.py), and the Admin image carries a copy of that
file as ``ava_license``. Core reads the trial start the bot connection recorded and the
saved key; nothing here starts a trial or changes it, and voice never depends on it.
"""
from contextlib import closing
import time

UNKNOWN = {"state": "unknown", "days_left": None, "expiring": False}
# Same public names as the AVA Bot summary.
STATES = {"idle": "awaiting", "trial": "trial", "licensed": "licensed", "grace": "grace", "lapsed": "expired"}


def evaluator():
    try:
        import ava_license as module  # Packaged Admin image.
    except ModuleNotFoundError:
        import ava_bot.license as module  # Source checkout: the same file.
    return module


def entitlement(now=None):
    """{state, days_left, expiring} for the agent lane; unknown when it cannot be read."""
    from services import chat_links
    try:
        module = evaluator()
        with closing(chat_links._store()._connect()) as db:
            row = db.execute("SELECT install_id,first_connected_at,license_key FROM bot_install WHERE id=1").fetchone()
        if row is None:
            return dict(UNKNOWN)
        key = None
        if row["license_key"]:
            try:
                key = module.verify_key(row["license_key"], install_id=row["install_id"])
            except module.InvalidLicense:
                key = None
        status = module.license_status(first_connected_at=row["first_connected_at"],
                                       now=int(time.time() if now is None else now), key=key)
    except Exception:
        return dict(UNKNOWN)
    return {"state": STATES[status.state], "days_left": status.days_remaining,
            "expiring": bool(status.warn and status.state in ("trial", "licensed", "grace"))}
