"""Qualification records belong to the selected provider/model and the admin-only volume."""
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

from services.accounts import account_db_path

SHIPPED = Path(__file__).with_name("evaluated_models.json")
FIXTURE_COUNT = 36


def _path():
    return account_db_path().with_name("model-evaluations.db")


def last_run(provider, model):
    path = _path()
    if not path.exists():
        return None
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        row = db.execute("SELECT result FROM evaluations WHERE provider=? AND model=?", (provider, model)).fetchone()
    return json.loads(row[0]) if row else None


def record(result):
    path = _path()
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS evaluations (
            provider TEXT NOT NULL, model TEXT NOT NULL, result TEXT NOT NULL, PRIMARY KEY(provider, model))""")
        db.execute("INSERT OR REPLACE INTO evaluations VALUES(?,?,?)",
                   (result["provider"], result["model"], json.dumps(result)))


def is_open(provider, model):
    if not provider or not model:
        return False
    catalog = json.loads(SHIPPED.read_text())
    if any(row.get("provider") == provider and row.get("model") == model
           and row.get("passed") == row.get("fixtures") == FIXTURE_COUNT for row in catalog):
        return True
    latest = last_run(provider, model)
    return bool(latest and latest["passed"] == latest["total"] == FIXTURE_COUNT)
