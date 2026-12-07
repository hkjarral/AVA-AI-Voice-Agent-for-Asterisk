"""Relocate legacy operator state before Admin opens its stores or serves requests."""
from contextlib import ExitStack, closing, contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile

from assistant.limits import CREATE_ASKS, CREATE_CHECKS, USAGE_DB
from services import backup_import, history_gaps


def journal_path(agents_db=None):
    import agents_store
    from services.admin_state import state_path
    legacy = Path(agents_db or os.getenv("AGENTS_DB_PATH") or agents_store.DB_DEFAULT).with_name("config_revisions.db")
    return state_path(legacy.name, legacy=legacy)


def _regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError("Admin state migration requires regular files; inspect the legacy state directory.")
    return True


def _sync(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def _reader(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RuntimeError("Admin state migration requires regular files.")
        yield stream


def _identity(path):
    with _reader(path) as stream:
        info = os.fstat(stream.fileno())
        return info.st_dev, info.st_ino, hashlib.file_digest(stream, "sha256").digest()


def _publish(source, destination):
    """Publish a verified private copy without overwriting a different prior state."""
    identity = _identity(source)
    if _regular(destination):
        if identity[2] != _identity(destination)[2]:
            raise RuntimeError("Legacy and private state differ. Resolve the conflicting files before restarting Admin.")
        os.chmod(destination, 0o600)
        return identity
    with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".admin-state-copy-") as staged:
        with _reader(source) as reader:
            shutil.copyfileobj(reader, staged)
        staged.flush()
        os.fsync(staged.fileno())
        if identity[2] != _identity(Path(staged.name))[2]:
            raise RuntimeError("Legacy state changed during migration. Stop the previous Admin and retry.")
        os.link(staged.name, destination)
    _sync(destination.parent)
    return identity


def _retire(source, identity):
    if _identity(source) != identity:
        raise RuntimeError("Legacy state changed during migration. Both copies are preserved for inspection.")
    source.unlink()
    _sync(source.parent)


def _locked_database(stack, path):
    # An exclusive SQLite lock rejects live readers/writers instead of dropping
    # their committed WAL frames. Retain it until every copy is durable.
    for suffix in ("-journal", "-wal", "-shm"):
        _regular(Path(str(path) + suffix))
    db = stack.enter_context(closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True, timeout=1)))
    db.execute("PRAGMA locking_mode=EXCLUSIVE")
    db.execute("BEGIN EXCLUSIVE")
    db.commit()
    if db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
        raise RuntimeError("Legacy state is busy. Stop the previous Admin and retry.")
    if db.execute("PRAGMA quick_check").fetchone() != ("ok",):
        raise RuntimeError("Legacy state failed SQLite verification. Restore a verified backup before retrying.")
    return db


def _merge_ask_slots(source, db):
    # An interrupted initial acquire can leave a valid, empty SQLite database.
    if not source.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='asks'").fetchone():
        return
    db.execute(CREATE_ASKS)
    for row in source.execute("SELECT slot,account,started,active FROM asks"):
        merged = db.execute("""INSERT INTO asks(slot,account,started,active) VALUES(?,?,?,?)
            ON CONFLICT(slot) DO UPDATE SET active=MIN(asks.active, excluded.active)
            WHERE asks.account=excluded.account AND asks.started=excluded.started""", row)
        if not merged.rowcount:
            raise RuntimeError("Conflicting assistant quota slots. Both databases are preserved.")

    if not source.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='model_checks'").fetchone():
        return
    db.execute(CREATE_CHECKS)
    for row in source.execute("SELECT slot,account,started,heartbeat,active FROM model_checks"):
        merged = db.execute("""INSERT INTO model_checks VALUES(?,?,?,?,?)
            ON CONFLICT(slot) DO UPDATE SET active=MIN(model_checks.active, excluded.active),
                heartbeat=MAX(model_checks.heartbeat, excluded.heartbeat)
            WHERE model_checks.account=excluded.account AND model_checks.started=excluded.started""", row)
        if not merged.rowcount:
            raise RuntimeError("Conflicting model check reservations. Both databases are preserved.")


def _merge_recreated_database(source, destination):
    # Returning to direct installation can recreate either operational cache.
    # Retain the latest login or the union of distinct quota slots. Release is
    # final for a slot that appears in both locations.
    for suffix in ("-journal", "-wal", "-shm"):
        _regular(Path(str(destination) + suffix))
    with closing(sqlite3.connect(destination.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if destination.name == USAGE_DB:
            _merge_ask_slots(source, db)
        else:
            db.executemany("""INSERT INTO login_origins(origin,last_login) VALUES (?,?)
                ON CONFLICT(origin) DO UPDATE SET last_login=MAX(last_login, excluded.last_login)""",
                source.execute("SELECT origin,last_login FROM login_origins"))
    os.chmod(destination, 0o600)
    _sync(destination.parent)


def _credential_directory(root, service, *, create=False):
    directory = root
    for component in ("service-credentials", service):
        directory = directory / component
        if create:
            try:
                directory.mkdir(mode=0o700)
            except FileExistsError:
                pass
            else:
                _sync(directory.parent)
        try:
            info = directory.lstat()
        except FileNotFoundError:
            return None
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            raise RuntimeError("Service credential migration requires an owned directory for each service.")
    return directory


def _migrate(directory):
    import agents_store
    import auth
    old = Path(os.getenv("AGENTS_DB_PATH") or agents_store.DB_DEFAULT).absolute().with_name("config_revisions.db")
    journal = directory / old.name
    origins = Path(auth.USERS_PATH).absolute().with_name("login_origins.db")
    pairs = [(old, journal), (old.with_name("revision-state.key"), directory / "revision-state.key"),
             (origins, directory / origins.name)]
    legacy_config = origins.parent
    usage = legacy_config / USAGE_DB
    pairs.extend((legacy_config / name, directory / name) for name in ("accounts.db", "alerts.db", "model-evaluations.db", USAGE_DB))
    if legacy_config != directory:
        for service in ("assistant", "gateway"):
            legacy = _credential_directory(legacy_config, service)
            if legacy is None:
                continue
            for name in ("credential.token", "credential.next"):
                if _regular(legacy / name):
                    destination = _credential_directory(directory, service, create=True)
                    pairs.append((legacy / name, destination / name))
    pairs.extend(zip(history_gaps.marker_paths(old), history_gaps.marker_paths(journal)))
    ledgers = []
    new_name = backup_import._locations(journal)[0].name
    for source in backup_import._locations(old):
        destination = (directory if source.parent == old.parent else source.parent) / new_name
        if source != destination and _regular(source):
            ledgers.append(source)
            pairs.append((source, destination))
            for key in source.parent.glob(source.stem + ".*.key"):
                group = key.name[len(source.stem) + 1:-4]
                if re.fullmatch(r"[0-9a-f]{32}", group):
                    pairs.append((key, destination.with_suffix("." + group + ".key")))
    selected = [(source, dest) for source, dest in pairs if source != dest and _regular(source)]
    databases = {}
    copied = {}
    with ExitStack() as stack:
        for source, _ in selected:
            if source.suffix == ".db":
                db = _locked_database(stack, source)
                databases[source] = db
                if source in ledgers and db.execute("SELECT 1 FROM operations LIMIT 1").fetchone():
                    raise RuntimeError("There is an unfinished backup import. Resolve it in the previous Admin before upgrading.")
        for source, dest in selected:
            if source in (origins, usage) and _regular(dest):
                copied[source] = _identity(source)
                _merge_recreated_database(databases[source], dest)
            else:
                copied[source] = _publish(source, dest)
    # Only retire originals after the entire set has been verified and synced.
    for source, _ in selected:
        _retire(source, copied[source])
    from services.journal_rekey import recover_journal_key
    recover_journal_key(journal)


def migrate_admin_state(directory):
    directory = Path(directory).resolve()
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _migrate(directory)
    finally:
        os.close(fd)
