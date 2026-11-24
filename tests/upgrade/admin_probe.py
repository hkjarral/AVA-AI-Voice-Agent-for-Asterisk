"""Runs inside the isolated Admin container against its own loopback HTTP API."""
import json
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def request(path, *, method="GET", data=None, token=None, form=False):
    body = None
    headers = {}
    if data is not None:
        body = urlencode(data).encode() if form else json.dumps(data).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    try:
        with urlopen(Request("http://127.0.0.1:3003/api/" + path, body, headers, method=method),
                     timeout=10) as response:
            result = response.read()
            return json.loads(result) if result else None
    except HTTPError as error:
        raise RuntimeError(f"{method} {path} returned {error.code}") from None


def journal_proof(token, canary):
    from services.admin_state_migration import journal_path

    path = journal_path()
    if not path.is_file():
        raise ValueError("Missing candidate Change History database")
    changes = request("changes?limit=500", token=token)
    if changes["history_incomplete"] or changes["next_before"] is not None:
        raise ValueError("Incomplete or unexpectedly large fixture history")
    shown = {row["rev"] for row in changes["revisions"]
             if row["summary"].startswith("8.0 upgrade:") and row["actor_type"] == "migration"}
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        groups = [dict(row) for row in con.execute(
            "SELECT rev,target,group_id,state FROM config_revisions "
            "WHERE actor_type='migration' AND summary LIKE '8.0 upgrade:%' ORDER BY rev")]
        external = [dict(row) for row in con.execute(
            "SELECT rev,target,state FROM config_revisions WHERE actor_type='external' ORDER BY rev")]
    visible_external = {row["rev"] for row in changes["revisions"] if row["actor_type"] == "external"}
    if visible_external != {row["rev"] for row in external}:
        raise ValueError("External changes are missing from authenticated Change History")
    if shown != {row["rev"] for row in groups}:
        raise ValueError("Change History response differs from durable migration revisions")
    scanned = []
    for suffix in ("", "-wal", "-shm", "-journal"):
        physical = Path(str(path) + suffix)
        if physical.exists():
            if canary.encode() in physical.read_bytes():
                raise ValueError("Synthetic canary present in journal or SQLite sidecar")
            scanned.append(physical.name)
    return {"migration":groups, "external":external, "clean_journal_files":scanned}


def field_states():
    with sqlite3.connect(Path(os.environ["AGENTS_DB_PATH"]).as_uri() + "?mode=ro", uri=True) as con:
        con.row_factory = sqlite3.Row
        result = {}
        for row in con.execute("SELECT * FROM agents ORDER BY slug"):
            fields = {}
            for field in ("greeting","prompt"):
                marker = field + "_owned_at"
                if marker in row.keys() and row[marker]:
                    fields[field] = "materialized"
                elif row[field]:
                    fields[field] = "explicit"
                else:
                    fields[field] = "inheriting"
            result[row["slug"]] = fields
        return result


def greeting_markers():
    with sqlite3.connect(Path(os.environ["AGENTS_DB_PATH"]).as_uri() + "?mode=ro", uri=True) as db:
        result = {}
        for slug, greeting, stamp, digest in db.execute(
                "SELECT slug,greeting,greeting_owned_at,greeting_owned_hash FROM agents"):
            result[slug] = {"present":bool(stamp), "empty":not greeting,
                            "matches":bool(stamp) and digest == hashlib.sha256((greeting or "").encode()).hexdigest()}
        return result


def main():
    task = json.load(sys.stdin)
    private = Path("/app/project/config")
    saved = Path("/e1-recovery/password")
    initial = private / ".first-run-password"
    for _ in range(120):
        if saved.exists() or initial.exists():
            password = (saved if saved.exists() else initial).read_text().splitlines()[0]
            try:
                login = request("auth/login", method="POST", data={"username": "admin", "password": password}, form=True)
                break
            except (URLError, ConnectionError):
                pass
        time.sleep(1)
    else:
        raise RuntimeError("Admin HTTP startup exceeded 120 seconds")
    token = login["access_token"]
    if not saved.exists():
        new = secrets.token_urlsafe(36)
        request("auth/change-password", method="POST", token=token,
                data={"old_password": password, "new_password": new})
        with os.fdopen(os.open(saved, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write(new)
        token = request("auth/login", method="POST", data={"username": "admin", "password": new}, form=True)["access_token"]
    assert request("auth/me", token=token)["username"] == "admin"
    for row in task.get("create", []):
        slug = row["slug"]
        create = {k:v for k,v in row.items() if k not in ("is_active", "is_default")}
        request("agents", method="POST", data=create, token=token)
        if not row["is_active"]:
            request("agents/" + slug, method="PATCH", data={"is_active": False}, token=token)
        if row["is_default"]:
            request("agents/" + slug + "/default", method="POST", token=token)
    for slug in task.get("delete", []):
        request("agents", method="POST", token=token,
                data={"slug":slug,"display_name":slug,"provider":"desk_voice","prompt":""})
        request("agents/" + slug, method="DELETE", token=token)
    if task.get("clear_test_greeting"):
        cleared = request("agents/visitor_desk", method="PATCH", token=token, data={"greeting":""})
        if cleared.get("greeting"):
            raise ValueError("Legacy Admin did not persist the explicit clear")
    roster = request("agents", token=token)
    proof = {"recovery_login": True, "agents": sorted(r["slug"] for r in roster)}
    if task.get("check_blank_agent"):
        with sqlite3.connect(Path(os.environ["AGENTS_DB_PATH"]).as_uri() + "?mode=ro", uri=True) as db:
            values = db.execute("""SELECT greeting,prompt,greeting_owned_at,prompt_owned_at,greeting_owned_hash,prompt_owned_hash
                                   FROM agents WHERE slug='created_blank'""").fetchone()
        if values is None or any(values[:2]) or values[2:] != (None, None, None, None):
            raise ValueError("The new agent's raw text and ownership markers must stay blank on both images")
        proof["created_blank_unmarked"] = True
    if task.get("check_markers"):
        proof["markers"] = greeting_markers()
    if task.get("observe"):
        proof["fields"] = field_states()
    if task.get("canary"):
        proof.update(journal_proof(token, task["canary"]))
    print("E1_RESULT=" + json.dumps(proof))


if __name__ == "__main__":
    main()
