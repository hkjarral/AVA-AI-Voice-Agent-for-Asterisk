"""Qualification records belong to the selected provider/model and the admin-only volume."""
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from assistant.settings import settings
from services.accounts import account_db_path
from services.sqlite_files import ensure_private_database
from src.core.assistant_providers import qualification_id

SHIPPED = Path(__file__).with_name("evaluated_models.json")
FIXTURE_COUNT = 36
PROFILE_STEPS = (
    "This model needs a new check after the assistant update. "
    "1. Finish updating Admin UI and AI Engine. "
    "2. Open Providers → Ask AVA and keep your selected model. "
    "3. Click Check this model. Configuration proposals stay off until it passes; read-only answers remain available."
)


def _profile(provider, model):
    saved = settings(include_model=True)
    if (saved.get("provider"), saved.get("model")) == (provider, model):
        return saved.get("operator_profile"), saved.get("qualification")
    return None, None


def profile_check_required(provider, model, qualification):
    profile, current = _profile(provider, model)
    if profile is None:
        return False
    latest = last_run(provider, model, qualification) if qualification == current else None
    return latest is None or latest.get("operator_profile") != profile


def _path():
    return account_db_path().with_name("model-evaluations.db")


def _selected_id(provider, model, qualification):
    if qualification is None:
        saved = settings(include_model=True)
        if not saved.get("enabled") or (saved.get("provider"), saved.get("model")) != (provider, model):
            return None
        qualification = saved.get("qualification")
    return qualification if isinstance(qualification, str) and re.fullmatch("[0-9a-f]{64}", qualification) else None


def last_run(provider, model, qualification=None):
    scope = _selected_id(provider, model, qualification)
    path = _path()
    if not scope or not path.exists():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        # A pre-qualification database cannot identify which endpoint answered.
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='qualified_evaluations'").fetchone():
            return None
        row = db.execute("SELECT result FROM qualified_evaluations WHERE provider=? AND model=? AND qualification=?",
                         (provider, model, scope)).fetchone()
    return json.loads(row[0]) if row else None


def record(result, qualification):
    path = _path()
    if not isinstance(qualification, str) or not re.fullmatch("[0-9a-f]{64}", qualification):
        raise ValueError("Missing model qualification identity")
    profile, current = _profile(result["provider"], result["model"])
    if profile is not None and (qualification != current or result.get("operator_profile") != profile):
        raise ValueError("Operator profile was not attested by the model check")
    ensure_private_database(path, tighten_existing=False)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS qualified_evaluations (
            provider TEXT NOT NULL, model TEXT NOT NULL, qualification TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY(provider, model, qualification))""")
        db.execute("INSERT OR REPLACE INTO qualified_evaluations VALUES(?,?,?,?)",
                   (result["provider"], result["model"], qualification, json.dumps(result)))


def is_open(provider, model, qualification=None):
    scope = _selected_id(provider, model, qualification)
    if not scope or not provider or not model:
        return False
    profile, current = _profile(provider, model)
    if profile is not None and scope != current:
        return False
    catalog = json.loads(SHIPPED.read_text())
    if any(row.get("provider") == provider and row.get("model") == model
           and qualification_id(row.get("kind"), row.get("endpoint"), provider, model) == scope
           and (profile is None or row.get("operator_profile") == profile)
           and row.get("passed") == row.get("fixtures") == FIXTURE_COUNT for row in catalog):
        return True
    latest = last_run(provider, model, scope)
    return bool(latest and (profile is None or latest.get("operator_profile") == profile)
                and latest["passed"] == latest["total"] == FIXTURE_COUNT)
