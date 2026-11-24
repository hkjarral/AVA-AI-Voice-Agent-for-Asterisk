"""Private recovery state for a backup import spanning YAML and dotenv.

The revision database contains only the grouped audit. This short-lived,
mode-0600 SQLite file owns the original bytes until the operation is resolved.
"""
from contextlib import closing, contextmanager
import errno
import fcntl
import hashlib
import hmac
import logging
import re
import os
from pathlib import Path
import sqlite3
import stat
import uuid

from services.config_state import file_hash

_checked = {}


class AccountCommitPending(OSError):
    """Keep pending revision rows until the separate account database is readable."""


class BackupImportError(OSError):
    def __init__(self, target, states):
        self.backup_states = states
        detail = ", ".join(f"{key} {status}" for key, status in states.items())
        super().__init__(f"Backup import failed for {target}. File states: {detail}.")


def _target(key):
    from services.config_writers import _file_path
    if key not in ("yaml", "env"):
        raise ValueError("Invalid recovery target")
    return Path(_file_path(key))


def _locations(history):
    history = Path(history).resolve()
    name = ".backup-import-" + hashlib.sha256(os.fsencode(history)).hexdigest()[:20] + ".db"
    return list(dict.fromkeys(directory / name for directory in
                              (history.parent, _target("yaml").parent, _target("env").parent)))


def _sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _content(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _digest(key, data):
    return None if data is None else hmac.digest(key, data, "sha256").hex()


def _key_path(path, group):
    if not re.fullmatch("[0-9a-f]{32}", group):
        raise ValueError("Invalid recovery operation")
    return path.with_suffix(f".{group}.key")


def _new_key(path, group):
    key_path = _key_path(path, group)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    key = os.urandom(32)
    with os.fdopen(fd, "wb") as stream:
        stream.write(key)
        stream.flush()
        os.fsync(stream.fileno())
    _sync_directory(path.parent)
    return key


def _read_key(path, group, expected):
    try:
        fd = os.open(_key_path(path, group), os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, "rb") as stream:
            key = stream.read(33)
        if len(key) == 32 and hmac.compare_digest(_digest(key, group.encode()), expected):
            return key
    except OSError:
        pass
    return None


@contextmanager
def _database(path):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA secure_delete=ON")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS operations(id TEXT PRIMARY KEY, phase TEXT NOT NULL, key_check TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS acceptances(
                op TEXT PRIMARY KEY, actor TEXT NOT NULL)""")
            if 'actor_principal_id' not in {row[1] for row in db.execute('PRAGMA table_info(acceptances)')}:
                db.execute('ALTER TABLE acceptances ADD COLUMN actor_principal_id TEXT')
            db.execute("""CREATE TABLE IF NOT EXISTS targets(
                op TEXT NOT NULL, key TEXT NOT NULL, path_hash TEXT NOT NULL, previous BLOB,
                before_hash TEXT, desired_hash TEXT NOT NULL, mode INTEGER NOT NULL,
                started INTEGER NOT NULL DEFAULT 0, status TEXT,
                PRIMARY KEY(op,key))""")
        yield db


def _create_file(history, *, private_only=False):
    for path in _locations(history):
        if private_only and path.parent != Path(history).resolve().parent:
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    raise OSError
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
            _sync_directory(path.parent)
            return path
        except OSError:
            continue
    raise OSError("Could not prepare private backup recovery") from None


def _address(path):
    return file_hash(os.fsencode(path.absolute()))


def prepare(history, originals, texts, *, private_only=False):
    group = uuid.uuid4().hex
    path = _create_file(history, private_only=private_only)
    try:
        with _database(path) as db, db:
            signing_key = _new_key(path, group)
            db.execute("INSERT INTO operations VALUES(?, 'applying', ?)", (group, _digest(signing_key, group.encode())))
            for key, before in originals.items():
                target = _target(key)
                if _content(target) != before:
                    raise OSError
                mode = stat.S_IMODE(target.stat().st_mode) if before is not None else 0o600
                db.execute("""INSERT INTO targets(op,key,path_hash,previous,before_hash,desired_hash,mode)
                              VALUES(?,?,?,?,?,?,?)""",
                           (group, key, _address(target), before, _digest(signing_key, before), _digest(signing_key, texts[key].encode()), mode))
    except Exception:
        _key_path(path, group).unlink(missing_ok=True)
        raise OSError("Could not prepare private backup recovery") from None
    return path, group


def _released_path(target, group):
    return target.with_name(f".{target.name}.import-{group}.held")


def _restore_stage(target, group):
    return target.with_name(f".{target.name}.import-{group}.preimage")


def _publish_if_absent(target, data, mode, stage):
    if data is None:
        return
    fd = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            # A writer that creates the destination while we restore wins.
            os.link(stage, target)
            os.fchmod(stream.fileno(), mode)
            os.fsync(stream.fileno())
    finally:
        stage.unlink(missing_ok=True)


def _restore(row, signing_key):
    key, group = row["key"], row["op"]
    target = _target(key)
    if _address(target) != row["path_hash"]:
        return "external change"
    if _digest(signing_key, row["previous"]) != row["before_hash"]:
        return "recovery evidence unavailable"
    held = _released_path(target, group)
    stage = _restore_stage(target, group)
    # An interrupted restore may have died immediately before or after link().
    # The destination inode is independent of this reserved staging name.
    stage.unlink(missing_ok=True)
    before, desired = row["before_hash"], row["desired_hash"]
    current = _digest(signing_key, _content(target))
    if current == before and not held.exists():
        return "restored" if row["status"] in ("verified", "restore failed") else "unchanged"
    if not row["started"]:
        return "external change"
    if not held.exists():
        if current != desired:
            return "external change"
        try:
            # Inspect the actual displaced inode after the rename. A replacement
            # between the hash check and rename is put back, never overwritten.
            os.rename(target, held)
            _sync_directory(target.parent)
        except OSError as exc:
            if exc.errno != errno.EBUSY or before is None:
                raise
            # Single-file bind mounts require a verified in-place restoration.
            with target.open("r+b") as stream:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                if _digest(signing_key, stream.read()) != desired:
                    return "external change"
                stream.seek(0)
                stream.write(row["previous"])
                stream.truncate()
                stream.flush()
                os.fsync(stream.fileno())
            return "restored" if _digest(signing_key, _content(target)) == before else "restore failed"
    displaced = _digest(signing_key, _content(held))
    if displaced != desired:
        try:
            os.link(held, target)
        except FileExistsError:
            return "external change"
        held.unlink()
        _sync_directory(target.parent)
        return "external change"
    current = _digest(signing_key, _content(target))
    if current is None:
        try:
            _publish_if_absent(target, row["previous"], row["mode"], stage)
        except FileExistsError:
            pass
    state = "restored" if _digest(signing_key, _content(target)) == before else "external change"
    held.unlink()
    _sync_directory(target.parent)
    return state


def _rollback(db, group, signing_key, *, retry=False):
    states = {}
    rows = db.execute("SELECT * FROM targets WHERE op=? ORDER BY rowid DESC", (group,)).fetchall()
    for row in rows:
        try:
            if retry and row["status"] != "restore failed":
                state = row["status"]
            elif signing_key is None:
                state = "recovery evidence unavailable"
            else:
                state = _restore(row, signing_key)
        except Exception:
            state = "restore failed"
        states[row["key"]] = state
    with db:
        db.executemany("UPDATE targets SET status=? WHERE op=? AND key=?",
                       [(state, group, key) for key, state in states.items()])
        phase = "repair" if "restore failed" in states.values() else ("recovered" if retry else "failed")
        db.execute("UPDATE operations SET phase=? WHERE id=?", (phase, group))
    return states


def apply(path, group, originals, texts, *, accounts=None, actor=None):
    from services import config_writers, env_writes
    import settings
    with _database(path) as db:
        try:
            for key, before in originals.items():
                target = _target(key)
                if _content(target) != before:
                    raise OSError
                with db:
                    db.execute("UPDATE targets SET started=1 WHERE op=? AND key=?", (group, key))
                if key == "env":
                    env_writes._persist_env(target, texts[key], True)
                else:
                    config_writers._persist_yaml(str(target), settings.CONFIG_PATH, texts[key])
                desired = texts[key].encode()
                with target.open("rb") as stream:
                    if stream.read() != desired:
                        raise OSError
                    os.fsync(stream.fileno())
                _sync_directory(target.parent)
                with db:
                    db.execute("UPDATE targets SET status='verified' WHERE op=? AND key=?", (group, key))
            # Check each target again before declaring both files durable.
            for key in originals:
                if _content(_target(key)) != texts[key].encode():
                    raise OSError
            if accounts is not None:
                from services import account_backup
                # Every file is durable. The account transaction and its receipt
                # decide the whole group. A process exit on either side of that
                # commit is distinguishable without storing another password hash.
                with db:
                    db.execute("UPDATE operations SET phase='account_commit' WHERE id=?", (group,))
                try:
                    account_backup.restore(accounts, group, actor)
                except Exception:
                    try:
                        applied = account_backup.committed(group)
                    except Exception:
                        raise AccountCommitPending("Operator state needs recovery.") from None
                    if not applied:
                        key = "accounts"
                        raise
                return  # finish/restart provisions fresh service identities.
            with db:
                db.execute("UPDATE operations SET phase='applied' WHERE id=?", (group,))
        except AccountCommitPending:
            raise
        except Exception:
            check = db.execute("SELECT key_check FROM operations WHERE id=?", (group,)).fetchone()[0]
            raise BackupImportError(key, _rollback(db, group, _read_key(path, group, check))) from None


def _exists(path):
    try:
        return path.is_file()
    except OSError:
        # Other authorized saves still work when the journal volume is offline.
        return False


def _current_states(db, path, op):
    signing_key = _read_key(path, op["id"], op["key_check"])
    states = {}
    for row in db.execute("SELECT * FROM targets WHERE op=? ORDER BY key", (op["id"],)):
        target = _target(row["key"])
        try:
            current = _content(target)
            if current is None:
                state = "missing"
            elif signing_key is None or _address(target) != row["path_hash"]:
                state = "unverified contents"
            else:
                digest = _digest(signing_key, current)
                if digest == row["before_hash"]:
                    state = "original contents"
                elif digest == row["desired_hash"]:
                    state = "imported contents"
                else:
                    state = "changed outside import"
        except OSError:
            state = "unreadable"
        states[row["key"]] = state
    return states


def unresolved_imports(history):
    from services.config_writers import writer_lock
    incidents = []
    with writer_lock(history, retry_import=False):
        for path in _locations(history):
            if not _exists(path) or path.is_symlink():
                continue
            with _database(path) as db:
                for op in db.execute("SELECT * FROM operations WHERE phase IN ('repair','accepting')"):
                    incidents.append({"group_id": op["id"], "files": _current_states(db, path, op)})
    return incidents


class ResolvedImportError(Exception):
    """The requested group no longer has a failed restore to accept."""


def accept_current_files(store, group, actor):
    from services.config_writers import writer_lock
    with writer_lock(store, retry_import=False):
        for path in _locations(store.path):
            if not _exists(path) or path.is_symlink():
                continue
            with _database(path) as db:
                op = db.execute("SELECT * FROM operations WHERE id=?", (group,)).fetchone()
                if not op or op["phase"] not in ("repair", "accepting"):
                    continue
                if op["phase"] == "repair":
                    # Commit the decision before attempting the journal. A crash
                    # can only resume acceptance, never restart a declined restore.
                    with db:
                        db.execute("INSERT INTO acceptances VALUES (?,?,?)", (group, actor.id, actor.principal_id))
                        db.execute("UPDATE operations SET phase='accepting' WHERE id=?", (group,))
            recover(store.path, retry_restores=False)
            break
        receipt = store.import_resolution(group)
        if receipt and receipt.actor_type == "user":
            return receipt.rev
        raise ResolvedImportError()


def _discard_accepted_staging(db, path, group, check):
    """Unlink only our reserved temporary files when their contents still match."""
    signing_key = _read_key(path, group, check)
    if signing_key is None:
        return
    for row in db.execute("SELECT * FROM targets WHERE op=?", (group,)):
        target = _target(row["key"])
        if _address(target) != row["path_hash"]:
            continue
        for scratch, expected in ((_released_path(target, group), row["desired_hash"]),
                                  (_restore_stage(target, group), row["before_hash"])):
            if expected and _digest(signing_key, _content(scratch)) == expected:
                scratch.unlink(missing_ok=True)
                _sync_directory(target.parent)


def recover(history, *, sweep_orphans=False, retry_restores=True):
    from services.config_writers import _history_gap
    from services.revisions import Actor, RevisionStore
    from services.config_actor import SYSTEM

    history = Path(history)
    store = None
    seen = set()
    for path in _locations(history):
        if not _exists(path):
            continue
        try:
            if path.is_symlink():
                raise OSError
            with _database(path) as db:
                for op in db.execute("SELECT * FROM operations").fetchall():
                    group, phase, check = op
                    if not re.fullmatch("[0-9a-f]{32}", group) or phase not in (
                            "applying", "applied", "account_commit", "repair", "retained", "failed", "recovered", "accepting", "accepted"):
                        raise ValueError
                    seen.add(group)
                    if phase == "account_commit":
                        from services import account_backup
                        if account_backup.committed(group):
                            # Both old service hashes were revoked in the account
                            # transaction. Publication safely resumes for either file.
                            account_backup.ensure_services()
                            from services.account_audit import deliver_after_write
                            from services.accounts import AccountStore
                            deliver_after_write(AccountStore())
                            phase = "applied"
                        else:
                            phase = "applying"
                        with db:
                            db.execute("UPDATE operations SET phase=? WHERE id=?", (phase, group))
                    if phase == "retained":
                        continue
                    if phase == "accepting":
                        decision = db.execute("SELECT actor,actor_principal_id FROM acceptances WHERE op=?", (group,)).fetchone()
                        store = store or RevisionStore(history)
                        initial = dict(db.execute("SELECT key,status FROM targets WHERE op=?", (group,)))
                        store.finish_import_group(group, initial)
                        # Do not erase the recovery record or unblock writers until
                        # the exact operator decision and its observations are durable.
                        store.append_import_resolution(group, _current_states(db, path, op),
                                                       Actor(decision["actor"], "user", decision["actor_principal_id"]), accepted=True)
                        with db:
                            db.execute("UPDATE operations SET phase='accepted' WHERE id=?", (group,))
                            db.execute("UPDATE targets SET previous=NULL WHERE op=?", (group,))
                        phase = "accepted"
                    if phase == "accepted":
                        try:
                            _discard_accepted_staging(db, path, group, check)
                            _key_path(path, group).unlink(missing_ok=True)
                            _sync_directory(path.parent)
                        except OSError:
                            # The durable audit has released configuration saves.
                            # Clean reserved temporary names once their mount permits it.
                            continue
                        with db:
                            db.execute("DELETE FROM targets WHERE op=?", (group,))
                            db.execute("DELETE FROM acceptances WHERE op=?", (group,))
                            db.execute("DELETE FROM operations WHERE id=?", (group,))
                        continue
                    if phase == "applying" or (phase == "repair" and retry_restores):
                        states = _rollback(db, group, _read_key(path, group, check), retry=(phase == "repair"))
                        if any(s in ("restore failed", "external change", "recovery evidence unavailable") for s in states.values()):
                            logging.getLogger(__name__).warning("%s", BackupImportError("recovery", states))
                    else:
                        states = (None if phase == "applied" else dict(db.execute(
                            "SELECT key,status FROM targets WHERE op=?", (group,))))
                    # Once the files are settled their secrets are no longer
                    # needed, even if the audit volume stays offline for days.
                    with db:
                        db.execute("""UPDATE targets SET previous=NULL WHERE op=? AND
                            (status IS NULL OR status NOT IN ('restore failed','external change','recovery evidence unavailable'))""", (group,))
                    if not states or "restore failed" not in states.values():
                        _key_path(path, group).unlink(missing_ok=True)
                        _sync_directory(path.parent)
                    try:
                        store = store or RevisionStore(history)
                        store.finish_import_group(group, states)
                        if phase == "recovered" or (phase == "repair" and states and "restore failed" not in states.values()):
                            store.append_import_resolution(group, states, SYSTEM, accepted=False)
                    except Exception as exc:
                        _history_gap(history, exc)
                    else:
                        with db:
                            if states and "restore failed" in states.values():
                                pass  # Retry the remaining owned file on the next outer lock.
                            elif states and any(s in ("external change", "recovery evidence unavailable") for s in states.values()):
                                db.execute("UPDATE operations SET phase='retained' WHERE id=?", (group,))
                            else:
                                db.execute("DELETE FROM targets WHERE op=?", (group,))
                                db.execute("DELETE FROM operations WHERE id=?", (group,))
                    if states and "restore failed" in states.values() and retry_restores:
                        raise BackupImportError("recovery", states)
                # A sudden exit during preparation can leave a key with no
                # committed operation. No target write precedes that commit.
                live_groups = {row[0] for row in db.execute("SELECT id FROM operations")}
                for key_file in path.parent.glob(f"{path.stem}.*.key"):
                    orphan = key_file.name[len(path.stem) + 1:-4]
                    if re.fullmatch("[0-9a-f]{32}", orphan) and orphan not in live_groups:
                        _key_path(path, orphan).unlink(missing_ok=True)
                empty = not db.execute("SELECT 1 FROM operations LIMIT 1").fetchone()
            if empty:
                path.unlink()
                _sync_directory(path.parent)
        except BackupImportError:
            raise
        except Exception:
            raise OSError("Could not recover interrupted backup import. Check the private recovery file.") from None

    # Each process checks an existing journal on first use, including before a
    # write arriving earlier than the startup observation. Manifest-backed groups
    # can be reconciled subsequently without rereading the journal on every edit.
    try:
        info = history.stat()
        identity = (info.st_dev, info.st_ino)
        if not sweep_orphans and _checked.get(history) == identity:
            return
        store = store or RevisionStore(history)
        for group in store.pending_import_groups():
            if group not in seen:
                store.finish_import_group(group, {})
        if len(_checked) >= 128:
            _checked.clear()
        _checked[history] = identity
    except FileNotFoundError:
        return
    except Exception as exc:
        _history_gap(history, exc)


def finish(path, history):
    if _exists(path):
        recover(history, retry_restores=False)
