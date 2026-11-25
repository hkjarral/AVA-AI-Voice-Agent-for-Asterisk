"""One cross-worker admission budget and bounded metadata audit for token tool reads."""
import asyncio
from contextlib import asynccontextmanager, closing
import logging
import sqlite3
from time import monotonic, time as _clock

from fastapi import HTTPException

from assistant.dispatcher import ToolError
from services.accounts import AccountStore, account_db_path


PER_TOKEN = 120
GLOBAL = 1200
MAX_OUTCOMES = 10_000
RETENTION = 7 * 86400
# Recognize known, always-refused proposal names in audits without saving arbitrary client text.
_DENIED_TOOL_LABELS = frozenset({"propose_agent_create", "propose_agent_update", "propose_setting_change"})


def create_read_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS token_read_windows(
        bucket INTEGER NOT NULL, who TEXT NOT NULL, used INTEGER NOT NULL,
        PRIMARY KEY(bucket,who))""")
    db.execute("""CREATE TABLE IF NOT EXISTS token_read_outcomes(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, token_id TEXT NOT NULL,
        tool TEXT NOT NULL, outcome TEXT NOT NULL, duration_ms INTEGER NOT NULL)""")
    db.execute("CREATE INDEX IF NOT EXISTS token_read_time ON token_read_outcomes(ts)")


def _connect():
    path = account_db_path()
    if path.is_symlink():
        raise sqlite3.OperationalError("Invalid access store")
    return sqlite3.connect(path.absolute().as_uri()+"?mode=rw", uri=True, timeout=2)


def _prune_expired():
    if not account_db_path().is_file():
        return
    with closing(_connect()) as db, db:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version >= 34:
            from services import chat_memory
            chat_memory.sweep(db, chat_memory._now())
        if version >= 9:
            db.execute("DELETE FROM token_read_outcomes WHERE ts<?", (int(_clock()) - RETENTION,))


@asynccontextmanager
async def retention(*, interval=3600):
    stop = asyncio.Event()

    async def maintain():
        while not stop.is_set():
            try:
                await asyncio.to_thread(_prune_expired)
            except (OSError, sqlite3.Error):
                logging.getLogger(__name__).warning("Token audit retention will retry.")
            try:
                await asyncio.wait_for(stop.wait(), interval)
            except asyncio.TimeoutError:
                pass

    task = asyncio.create_task(maintain())
    try:
        yield
    finally:
        stop.set()
        await task


def _begin(ident, tool, *, allow_upgrade=True):
    now = int(_clock())
    bucket = now // 60
    with closing(_connect()) as db, db:
        if db.execute("PRAGMA user_version").fetchone()[0] < 9:
            # Only a verified token may upgrade a legacy store on demand.
            if not allow_upgrade:
                raise sqlite3.OperationalError("Token read audit unavailable")
            AccountStore()
        marker = (bucket, "limited:" + ident)
        seen = "SELECT 1 FROM token_read_windows WHERE bucket=? AND who=?"
        # A committed marker lets all workers refuse a burst without taking a write lock.
        if db.execute(seen, marker).fetchone():
            return None, 60 - now % 60
        db.execute("BEGIN IMMEDIATE")
        if db.execute(seen, marker).fetchone():
            return None, 60 - now % 60
        db.execute("DELETE FROM token_read_windows WHERE bucket<?", (bucket,))
        used = dict(db.execute("SELECT who,used FROM token_read_windows WHERE bucket=? AND who IN (?, '')",
                               (bucket, ident)))
        limited = used.get(ident, 0) >= PER_TOKEN or used.get("", 0) >= GLOBAL
        if limited:
            db.execute("INSERT INTO token_read_windows VALUES (?,?,0)", marker)
        else:
            db.executemany("""INSERT INTO token_read_windows VALUES (?,?,1)
                ON CONFLICT(bucket,who) DO UPDATE SET used=used+1""", ((bucket, ident), (bucket, "")))
        row = db.execute("""INSERT INTO token_read_outcomes(ts,token_id,tool,outcome,duration_ms)
                           VALUES (?,?,?,?,0)""", (now, ident, tool, "rate_limited" if limited else "interrupted"))
        db.execute("DELETE FROM token_read_outcomes WHERE ts<?", (now - RETENTION,))
        db.execute("""DELETE FROM token_read_outcomes WHERE id <= (
            SELECT id FROM token_read_outcomes ORDER BY id DESC LIMIT 1 OFFSET ?)""", (MAX_OUTCOMES,))
        return row.lastrowid, 60 - now % 60 if limited else 0


def _finish(ident, outcome, elapsed):
    with closing(_connect()) as db, db:
        db.execute("UPDATE token_read_outcomes SET outcome=?,duration_ms=? WHERE id=?",
                   (outcome, int(elapsed * 1000), ident))


async def mcp_auth_failure(label, token_id=None):
    # A fixed anonymous bucket prevents random or absent credentials creating
    # unbounded identities. Only a verified API token may supply a token ID.
    def record():
        row, retry = _begin(token_id or "mcp:anonymous", label, allow_upgrade=False)
        if not retry:
            _finish(row, "forbidden", 0)
        return retry

    try:
        retry = await asyncio.to_thread(record)
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "Token read audit unavailable") from None
    if retry:
        raise HTTPException(429, "Token read limit reached", headers={"Retry-After": str(retry)})


async def invoke(principal, name, args, dispatcher, *, allowed=True, invalid=False):
    if principal.kind != "token":
        return await dispatcher(principal, name, args)

    # The route supplies a reviewed tool name, or this fixed label for an unlisted tool.
    label = name if allowed or isinstance(name, str) and name in _DENIED_TOOL_LABELS else "unlisted"
    try:
        ident, retry = await asyncio.to_thread(_begin, principal.id, label)
    except sqlite3.Error:
        raise HTTPException(503, "Token read audit unavailable") from None
    if retry:
        raise HTTPException(429, "Token read limit reached", headers={"Retry-After":str(retry)})

    start = monotonic()
    outcome = "interrupted"
    try:
        if invalid:
            raise ToolError("bad_args")
        if not allowed:
            raise ToolError("forbidden")
        result = await dispatcher(principal, name, args)
        outcome = "ok"
        return result
    except ToolError as error:
        outcome = error.code if error.code in {"forbidden", "unknown_tool", "bad_args", "too_large"} else "failed"
        raise
    finally:
        try:
            await asyncio.to_thread(_finish, ident, outcome, monotonic() - start)
        except sqlite3.Error:
            raise HTTPException(503, "Token read audit unavailable") from None


async def refuse_token_route(principal, request, *, code="forbidden"):
    """Record v1 policy and validation refusals that never reached a tool handler."""
    name = request.scope["endpoint"].__name__
    async def refuse(*args):
        raise ToolError(code)
    try:
        await invoke(principal, name, {}, refuse)
    except ToolError:
        pass
