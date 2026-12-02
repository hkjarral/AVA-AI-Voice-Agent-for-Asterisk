"""Private one-shot jobs shared by Admin and the engine through the outbound store."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from . import oneshot_controls as controls
from .oneshot_content import CallContent, agent_hash, canonical, effective_prompt

_clock = time.time
DRAFT_TTL = 1800
CLAIM_TTL = 30
PRIVATE_TTL = 7 * 86400


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_oneshot_jobs(
        job_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, binding TEXT NOT NULL,
        version INTEGER NOT NULL, content_hash TEXT NOT NULL, agent_slug TEXT NOT NULL, baseline TEXT NOT NULL,
        content TEXT, effective_prompt TEXT, state TEXT NOT NULL, attempt_id TEXT UNIQUE,
        created INTEGER NOT NULL, expires INTEGER NOT NULL, approved INTEGER, claimed INTEGER,
        answered INTEGER, finished INTEGER, ring_timeout_seconds INTEGER, max_duration_seconds INTEGER,
        refreshes INTEGER NOT NULL DEFAULT 0, outcome TEXT NOT NULL DEFAULT '')""")
    columns = {row[1] for row in db.execute("PRAGMA table_info(chat_oneshot_jobs)")}
    if "saved_prompt" not in columns:
        db.execute(
            "ALTER TABLE chat_oneshot_jobs ADD COLUMN saved_prompt INTEGER NOT NULL DEFAULT 0"
        )
    if "boot_epoch" not in columns:
        db.execute(
            "ALTER TABLE chat_oneshot_jobs ADD COLUMN boot_epoch INTEGER NOT NULL DEFAULT 0"
        )
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_oneshot_epochs(binding TEXT PRIMARY KEY,epoch INTEGER NOT NULL)"
    )
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS chat_oneshot_single_dispatch
               ON chat_oneshot_jobs(state) WHERE state='dispatching'""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS chat_oneshot_state ON chat_oneshot_jobs(state,claimed,approved)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS chat_oneshot_expiry ON chat_oneshot_jobs(created) WHERE content IS NOT NULL"
    )


def _path():
    return Path(
        os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db")
    ).absolute()


@contextmanager
def _database(*, write=False):
    if os.getenv("CALL_HISTORY_ENABLED", "true").lower() in {"0", "false", "no"}:
        raise ValueError("Enable Call History before setting up calls from chat.")
    with closing(
        sqlite3.connect(
            _path().as_uri() + ("?mode=rw" if write else "?mode=ro"),
            uri=True,
            timeout=2,
        )
    ) as db:
        db.row_factory = sqlite3.Row
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db


def agent_row(slug):
    from .agent_store import DB_DEFAULT

    path = Path(os.getenv("AGENTS_DB_PATH", DB_DEFAULT)).absolute()
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)
    ) as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM agents WHERE slug=?", (slug,)).fetchone()
        return dict(row) if row else None


def _hash(job, version, slug, baseline, content):
    return hashlib.sha256(
        canonical([job, version, slug, baseline, content.model_dump()]).encode()
    ).hexdigest()


def _record(row):
    if row is None:
        return None
    row = dict(row)
    row["content"] = json.loads(row["content"]) if row["content"] else None
    return row


def get(job_id):
    with _database() as db:
        return _record(
            db.execute(
                "SELECT * FROM chat_oneshot_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
        )


def create_draft(account_id, binding, agent_slug, content):
    if not isinstance(content, CallContent):
        raise ValueError("Invalid call draft.")
    agent = agent_row(agent_slug)
    baseline = agent_hash(agent)
    job = secrets.token_hex(16)
    now = int(_clock())
    with _database(write=True) as db:
        if (
            db.execute(
                "SELECT count(*) FROM chat_oneshot_jobs WHERE account_id=? AND state='draft' AND expires>?",
                (account_id, now),
            ).fetchone()[0]
            >= 32
        ):
            raise ValueError(
                "There are too many pending call drafts. Cancel an older draft or wait for it to expire."
            )
        db.execute(
            """INSERT INTO chat_oneshot_jobs(job_id,account_id,binding,version,content_hash,agent_slug,
            baseline,content,state,created,expires,saved_prompt) VALUES(?,?,?,1,?,?,?,?,'draft',?,?,?)""",
            (
                job,
                account_id,
                binding,
                _hash(job, 1, agent_slug, baseline, content),
                agent_slug,
                baseline,
                canonical(content.model_dump()),
                now,
                now + DRAFT_TTL,
                int(content.prompt == agent.get("prompt")),
            ),
        )
        return _record(
            db.execute(
                "SELECT * FROM chat_oneshot_jobs WHERE job_id=?", (job,)
            ).fetchone()
        )


def _bound(db, job, account, binding, version, digest):
    row = db.execute(
        """SELECT * FROM chat_oneshot_jobs WHERE job_id=? AND account_id=? AND binding=?
                     AND version=? AND content_hash=?""",
        (job, account, binding, version, digest),
    ).fetchone()
    if (
        not row
        or not row["content"]
        or (row["state"] == "draft" and int(_clock()) >= row["expires"])
    ):
        raise ValueError("This call draft changed or expired. Request a fresh review.")
    return row


def edit(job, account, binding, version, digest, changes):
    if not changes or set(changes) - {"message", "greeting", "prompt", "recipient"}:
        raise ValueError("Only call wording can be edited.")
    with _database(write=True) as db:
        row = _bound(db, job, account, binding, version, digest)
        if row["state"] != "draft":
            raise ValueError("Only a pending draft can be edited.")
        content = CallContent.model_validate({**json.loads(row["content"]), **changes})
        db.execute(
            """UPDATE chat_oneshot_jobs SET version=version+1,content=?,content_hash=?,saved_prompt=?
                   WHERE job_id=?""",
            (
                canonical(content.model_dump()),
                _hash(job, version + 1, row["agent_slug"], row["baseline"], content),
                row["saved_prompt"] if "prompt" not in changes else 0,
                job,
            ),
        )
        return _record(
            db.execute(
                "SELECT * FROM chat_oneshot_jobs WHERE job_id=?", (job,)
            ).fetchone()
        )


def cancel(job, account, binding, version, digest):
    with _database(write=True) as db:
        row = _bound(db, job, account, binding, version, digest)
        if row["state"] != "draft":
            raise ValueError("Only a pending draft can be cancelled.")
        db.execute(
            "UPDATE chat_oneshot_jobs SET state='cancelled',finished=? WHERE job_id=?",
            (int(_clock()), job),
        )


def refresh(job, account, binding, version, digest):
    with _database(write=True) as db:
        row = _bound(db, job, account, binding, version, digest)
        if row["state"] != "draft" or row["refreshes"] >= 2:
            raise ValueError(
                "This draft has no remaining confirmation refreshes. Make a fresh request."
            )
        db.execute(
            "UPDATE chat_oneshot_jobs SET refreshes=refreshes+1 WHERE job_id=?", (job,)
        )
        return _record(row)


def authorize(job, account, binding, version, digest):
    """Called by the bound, current administrator's dispatch. It never originates."""
    with _database(write=True) as db:
        row = _bound(db, job, account, binding, version, digest)
        if row["attempt_id"]:
            return _record(row)
        if (
            row["state"] != "draft"
            or agent_hash(agent_row(row["agent_slug"])) != row["baseline"]
        ):
            raise ValueError("The call or its agent changed. Review a fresh draft.")
        if db.execute(
            "SELECT 1 FROM chat_oneshot_jobs WHERE state='dispatching'"
        ).fetchone():
            raise ValueError(
                "Another call is being dispatched. Request a fresh review when it finishes."
            )
        now = int(_clock())
        # Inspect all current controls at approval; the single engine claim consumes
        # the actual cap immediately before originate.
        db.execute("SAVEPOINT approval_checks")
        controls.check_in(
            db,
            account,
            json.loads(row["content"])["number"],
            datetime.fromtimestamp(now, timezone.utc),
            expected_agent_slug=row["agent_slug"],
        )
        db.execute("ROLLBACK TO approval_checks")
        db.execute("RELEASE approval_checks")
        db.execute(
            """UPDATE chat_oneshot_jobs SET state='dispatching',attempt_id=?,approved=?,
                   boot_epoch=coalesce((SELECT epoch FROM chat_oneshot_epochs WHERE binding=chat_oneshot_jobs.binding),0)
                   WHERE job_id=?""",
            (secrets.token_hex(16), now, job),
        )
        return _record(
            db.execute(
                "SELECT * FROM chat_oneshot_jobs WHERE job_id=?", (job,)
            ).fetchone()
        )


def reset_unclaimed(binding):
    """Fence the previous bot boot. An already claimed attempt never re-enters the queue."""
    now = int(_clock())
    with _database(write=True) as db:
        db.execute(
            """INSERT INTO chat_oneshot_epochs VALUES(?,1) ON CONFLICT(binding)
                   DO UPDATE SET epoch=epoch+1""",
            (binding,),
        )
        rows = db.execute(
            """SELECT * FROM chat_oneshot_jobs WHERE binding=? AND claimed IS NULL
                         AND state IN ('draft','approved','dispatching')""",
            (binding,),
        ).fetchall()
        for row in rows:
            if row["expires"] <= now or not row["content"]:
                db.execute(
                    "UPDATE chat_oneshot_jobs SET state='expired' WHERE job_id=?",
                    (row["job_id"],),
                )
                continue
            content = CallContent.model_validate_json(row["content"])
            version = row["version"] + 1
            proof = _hash(
                row["job_id"], version, row["agent_slug"], row["baseline"], content
            )
            db.execute(
                """UPDATE chat_oneshot_jobs SET state='draft',version=?,content_hash=?,
                       attempt_id=NULL,approved=NULL WHERE job_id=?""",
                (version, proof, row["job_id"]),
            )


def reset_drafts(binding, job_ids):
    """Retire only attributed unapproved drafts; preserve approved/claimed attempts."""
    now=int(_clock())
    with _database(write=True) as db:
        for ident in set(job_ids):
            row=db.execute("SELECT * FROM chat_oneshot_jobs WHERE job_id=? AND binding=? AND state='draft' AND claimed IS NULL",
                           (ident,binding)).fetchone()
            if not row:
                continue
            if row['expires']<=now or not row['content']:
                db.execute("UPDATE chat_oneshot_jobs SET state='expired' WHERE job_id=?",(ident,))
                continue
            content=CallContent.model_validate_json(row['content'])
            version=row['version']+1
            digest=_hash(row['job_id'],version,row['agent_slug'],row['baseline'],content)
            db.execute("UPDATE chat_oneshot_jobs SET version=?,content_hash=? WHERE job_id=? AND state='draft'",
                       (version,digest,ident))


def can_originate(attempt_id):
    """The sole claimed sender checks the bot incarnation once more at the network boundary."""
    with _database() as db:
        row = db.execute(
            """SELECT state,claimed,approved,boot_epoch,
                         coalesce((SELECT epoch FROM chat_oneshot_epochs WHERE binding=j.binding),0) current_epoch
                         FROM chat_oneshot_jobs j WHERE attempt_id=?""",
            (attempt_id,),
        ).fetchone()
        return bool(
            row
            and row["state"] == "dispatching"
            and row["claimed"] is not None
            and _clock() < row["approved"] + CLAIM_TTL
            and row["current_epoch"] == row["boot_epoch"]
        )


def pending_dispatches(limit=8):
    if not _path().is_file():
        return []
    try:
        with _database() as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT attempt_id FROM chat_oneshot_jobs
                       WHERE state='dispatching' AND claimed IS NULL LIMIT ?""",
                    (min(max(limit, 1), 32),),
                )
            ]
    except (ValueError, sqlite3.OperationalError):
        return []


def _attempt(row):
    content = CallContent.model_validate_json(row["content"])
    return {
        "attempt_id": row["attempt_id"],
        "job_id": row["job_id"],
        "agent_slug": row["agent_slug"],
        "canonical_number": content.number,
        "greeting": content.greeting,
        "prompt": row["effective_prompt"],
        "effective_prompt": row["effective_prompt"],
        "accountcode": row["job_id"],
        "baseline": row["baseline"],
        "ring_timeout_seconds": row["ring_timeout_seconds"],
        "max_duration_seconds": row["max_duration_seconds"],
        "custom_vars_json": canonical(
            {
                "job_id": row["job_id"],
                "notification_message": content.message,
                "recipient_name": content.recipient,
            }
        ),
    }


def claim_dispatch(attempt_id):
    with _database(write=True) as db:
        row = db.execute(
            """SELECT * FROM chat_oneshot_jobs WHERE attempt_id=?
                         AND state='dispatching' AND claimed IS NULL""",
            (attempt_id,),
        ).fetchone()
        if not row:
            return None
        now = int(_clock())
        try:
            content = CallContent.model_validate_json(row["content"])
            if (
                now >= row["approved"] + CLAIM_TTL
                or now >= row["expires"]
                or _hash(
                    row["job_id"],
                    row["version"],
                    row["agent_slug"],
                    row["baseline"],
                    content,
                )
                != row["content_hash"]
                or agent_hash(agent_row(row["agent_slug"])) != row["baseline"]
            ):
                raise ValueError("The approved request changed or expired.")
            limits = controls.check_in(
                db,
                row["account_id"],
                content.number,
                datetime.fromtimestamp(now, timezone.utc),
                expected_agent_slug=row["agent_slug"],
            )
        except (ValueError, sqlite3.Error):
            db.execute(
                "UPDATE chat_oneshot_jobs SET state='failed',outcome='admission_refused',finished=? WHERE attempt_id=?",
                (now, attempt_id),
            )
            return None
        db.execute(
            """UPDATE chat_oneshot_jobs SET claimed=?,ring_timeout_seconds=?,max_duration_seconds=?,
                   effective_prompt=? WHERE attempt_id=?""",
            (
                now,
                limits["ring_timeout_seconds"],
                limits["connected_cap_seconds"],
                effective_prompt(content),
                attempt_id,
            ),
        )
        return _attempt(
            db.execute(
                "SELECT * FROM chat_oneshot_jobs WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
        )


def admit(attempt_id, channel_id, variables):
    if attempt_id != channel_id:
        return None
    with _database(write=True) as db:
        row = db.execute(
            """SELECT * FROM chat_oneshot_jobs WHERE attempt_id=? AND claimed IS NOT NULL AND answered IS NULL
                    AND state IN ('dispatching','running','dispatch_unknown')""",
            (attempt_id,),
        ).fetchone()
        if (
            not row
            or not row["content"]
            or _clock() > row["claimed"] + row["ring_timeout_seconds"] + 10
        ):
            return None
        call = _attempt(row)
        expected = {
            "AAVA_ONESHOT": "1",
            "AAVA_OUTBOUND": "1",
            "AI_AGENT": call["agent_slug"],
            "AAVA_LEAD_ID": call["job_id"],
            "AAVA_ATTEMPT_ID": attempt_id,
            "AAVA_OUTBOUND_PHONE": call["canonical_number"],
            "AAVA_CUSTOM_VARS_JSON": call["custom_vars_json"],
            "CHANNEL(accountcode)": call["job_id"],
        }
        if (
            variables != expected
            or agent_hash(agent_row(row["agent_slug"])) != row["baseline"]
        ):
            return None
        db.execute(
            "UPDATE chat_oneshot_jobs SET answered=?,state='running' WHERE attempt_id=?",
            (int(_clock()), attempt_id),
        )
        return call


def mark_running(attempt_id):
    with _database(write=True) as db:
        db.execute(
            "UPDATE chat_oneshot_jobs SET state='running' WHERE attempt_id=? AND claimed IS NOT NULL AND state='dispatching'",
            (attempt_id,),
        )


def recovery_attempts(limit=32):
    """Return a bounded, rotating selection for read-only ARI/history reconciliation."""
    if not _path().is_file():
        return []
    try:
        with _database() as db:
            criteria = """FROM chat_oneshot_jobs WHERE claimed IS NOT NULL AND content IS NOT NULL
                          AND state IN ('running','dispatching','dispatch_unknown')"""
            size = max(1, min(limit, 32))
            count = db.execute("SELECT count(*) " + criteria).fetchone()[0]
            if not count:
                return []
            page_count = (count + size - 1) // size
            offset = (int(_clock()) // 30 % page_count) * size
            rows = db.execute(
                """SELECT attempt_id,job_id,agent_slug,claimed,answered,ring_timeout_seconds,
                              max_duration_seconds,state,content """
                + criteria
                + " ORDER BY claimed,attempt_id LIMIT ? OFFSET ?",
                (size, offset),
            )
            results = []
            for row in rows:
                item = dict(row)
                item["canonical_number"] = json.loads(item.pop("content"))["number"]
                results.append(item)
            return results
    except (ValueError, sqlite3.OperationalError):
        return []


def mark_unknown(attempt_id, *, after_deadline=False):
    with _database(write=True) as db:
        if after_deadline:
            db.execute(
                """UPDATE chat_oneshot_jobs SET state='dispatch_unknown' WHERE attempt_id=?
                       AND state IN ('running','dispatching') AND claimed IS NOT NULL
                       AND coalesce(answered + max_duration_seconds, claimed + ring_timeout_seconds)+10<=?""",
                (attempt_id, int(_clock())),
            )
        else:
            db.execute(
                """UPDATE chat_oneshot_jobs SET state='dispatch_unknown' WHERE attempt_id=?
                       AND claimed IS NOT NULL AND answered IS NULL AND state='dispatching'""",
                (attempt_id,),
            )


def finish(attempt_id, outcome, channel_id=None):
    if channel_id not in (None, attempt_id):
        return
    if outcome not in {
        "completed",
        "failed",
        "busy",
        "no_answer",
        "cancelled",
        "hangup",
        "no_route",
        "timeout",
    }:
        outcome = "unknown"
    with _database(write=True) as db:
        db.execute(
            """UPDATE chat_oneshot_jobs SET state=?,outcome=?,finished=? WHERE attempt_id=? AND claimed IS NOT NULL
                   AND state IN ('running','dispatching','dispatch_unknown')""",
            (
                "dispatch_unknown" if outcome == "unknown" else "finished",
                outcome,
                int(_clock()),
                attempt_id,
            ),
        )


def reconcile():
    if os.getenv("CALL_HISTORY_ENABLED", "true").lower() in {"0", "false", "no"} or not _path().is_file():
        return
    now = int(_clock())
    try:
        # An idle chat installation must not take the call-history write lock on
        # every engine poll. The updates below recheck the same predicates.
        with _database() as reader:
            due = reader.execute("""SELECT 1 FROM chat_oneshot_jobs WHERE
                (state='draft' AND expires<=?) OR (state='dispatching' AND claimed IS NULL AND approved<=?)
                OR (state='dispatching' AND claimed IS NOT NULL AND claimed+ring_timeout_seconds+10<=?)
                OR (content IS NOT NULL AND created<=?) LIMIT 1""",
                (now, now-CLAIM_TTL, now, now-PRIVATE_TTL)).fetchone()
        if not due:
            return
        with _database(write=True) as db:
            db.execute(
                "UPDATE chat_oneshot_jobs SET state='expired' WHERE state='draft' AND expires<=?",
                (now,),
            )
            db.execute(
                """UPDATE chat_oneshot_jobs SET state='expired' WHERE state='dispatching'
                       AND claimed IS NULL AND approved<=?""",
                (now - CLAIM_TTL,),
            )
            db.execute(
                """UPDATE chat_oneshot_jobs SET state='dispatch_unknown' WHERE state='dispatching'
                       AND claimed IS NOT NULL AND claimed+ring_timeout_seconds+10<=?""",
                (now,),
            )
            db.execute(
                "UPDATE chat_oneshot_jobs SET content=NULL,effective_prompt=NULL WHERE content IS NOT NULL AND created<=?",
                (now - PRIVATE_TTL,),
            )
    except sqlite3.OperationalError as exc:
        if "no such table" not in str(exc):
            raise
