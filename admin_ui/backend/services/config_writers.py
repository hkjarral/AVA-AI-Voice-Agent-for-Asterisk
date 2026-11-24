"""Journal operator configuration changes around their durable resource write."""

from contextlib import contextmanager
import fcntl
import os
import threading
import uuid

from services.config_state import file_hash, file_state, observe, read_file, snapshot
from services.revisions import RevisionStore
from services.config_diff import has_secret_change, invert, revision_changes


_locks = threading.local()
_process_lock = threading.RLock()


@contextmanager
def writer_lock(store):
    """Serialize read/modification/recovery across Admin UI processes and threads."""
    path = store.path.resolve().with_suffix(".writer.lock")
    with _process_lock:
        held = getattr(_locks, "held", ())
        if path in held:
            yield
            return
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _locks.held = (*held, path)
            try:
                yield
            finally:
                _locks.held = held
        finally:
            os.close(fd)


def record_writes(*, store, entries, persist, actor, summary, approved_by=None, undo_of=None):
    """Journal one atomic resource operation, including its dependent targets."""
    with writer_lock(store):
        revisions = {}
        pending = []
        group = {"group_id": uuid.uuid4().hex} if len(entries) > 1 else None
        try:
            for entry in entries:
                target = entry["target"]
                names = entry.get("secret_names", ())
                changes = revision_changes(entry["before"], entry["after"], target=target, secret_names=names)
                if not changes and entry["base_hash"] == entry["new_hash"]:
                    previous = store.last_committed(target)
                    revisions[target] = previous.rev if previous else 0
                    continue
                checkpoint = snapshot(store, target, entry.get("state_after", entry["after"]), names)
                rev = store.begin(target=target, actor=actor, summary=summary,
                                  changes=changes, inverse=invert(changes), base_hash=entry["base_hash"],
                                  new_hash=entry["new_hash"], has_secret_change=has_secret_change(changes),
                                  apply_plan=group, approved_by=approved_by, undo_of=undo_of, secret_names=names, checkpoint=checkpoint)
                revisions[target] = rev
                pending.append(rev)
            if pending:
                persist()
        except Exception:
            store.finish_many(pending, failed=True)
            raise
        # If journaling fails here, leave pending rows for restart reconciliation.
        store.finish_many(pending)
        return revisions


def record_write(*, store, target, before, after, base_hash, new_hash, persist, actor, summary,
                 approved_by=None, undo_of=None, secret_names=()):
    entry = dict(target=target, before=before, after=after, base_hash=base_hash, new_hash=new_hash,
                 secret_names=secret_names)
    return record_writes(store=store, entries=[entry], persist=persist, actor=actor, summary=summary,
                         approved_by=approved_by, undo_of=undo_of)[target]


class _ConfigurationLock:
    """Context manager used by existing read/modify/write entry points."""
    def __enter__(self):
        context = writer_lock(RevisionStore())
        context.__enter__()
        _locks.contexts = (*getattr(_locks, "contexts", ()), context)
        return self

    def __exit__(self, *exc):
        *remaining, context = _locks.contexts
        _locks.contexts = remaining
        return context.__exit__(*exc)


configuration_lock = _ConfigurationLock()


def _file_path(target):
    import settings
    if target == "env":
        return settings.ENV_PATH
    if target == "yaml":
        return settings.LOCAL_CONFIG_PATH
    raise ValueError("Unknown file target")


def detect_external(target):
    store = RevisionStore()
    with writer_lock(store):
        raw = read_file(_file_path(target))
        doc, names = file_state(target, raw.decode())
        return observe(store, target, doc, file_hash(raw), names)


def record_file_text(target, text, *, path, persist, actor, summary, approved_by=None, undo_of=None, expected_hash=None):
    store = RevisionStore()
    with writer_lock(store):
        raw = read_file(path)
        before, old_names = file_state(target, raw.decode())
        after, new_names = file_state(target, text)
        names = set(old_names) | set(new_names)
        base_hash = file_hash(raw)
        observe(store, target, before, base_hash, names)
        if expected_hash is not None and base_hash != expected_hash:
            raise ValueError("Configuration changed during the edit")

        def persist_if_current():
            if file_hash(read_file(path)) != base_hash:
                raise ValueError("Configuration changed during the edit")
            persist()

        return record_write(store=store, target=target, before=before, after=after, base_hash=base_hash,
                            new_hash=file_hash(text.encode()), persist=persist_if_current, actor=actor,
                            summary=summary, approved_by=approved_by, undo_of=undo_of, secret_names=names)


def write_yaml(new_text, *, actor, summary, approved_by=None, undo_of=None, keep_comments=True, path=None, expected_hash=None):
    import settings
    from api.config import _keep_local_comments

    path = path or settings.LOCAL_CONFIG_PATH
    with configuration_lock:
        previous = read_file(path)
        if keep_comments and previous:
            new_text = _keep_local_comments(previous, new_text)
        return record_file_text("yaml", new_text, path=path,
                                persist=lambda: _persist_yaml(path, settings.CONFIG_PATH, new_text), expected_hash=expected_hash,
                                actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of)


def _persist_yaml(path, base_path, content):
    """Atomically replace an override, with verified rollback for single-file bind mounts."""
    import datetime
    import errno
    import logging
    import stat
    import tempfile
    from api.config import _rotate_backups

    logger = logging.getLogger(__name__)
    dir_path = os.path.dirname(path)
    if dir_path:
        os.makedirs(dir_path, exist_ok=True)

    # Backup existing local file
    previous_bytes: bytes | None = None
    backup_path: str | None = None
    if os.path.exists(path):
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        backup_path = f"{path}.bak.{timestamp}"
        with open(path, "rb") as src:
            previous_bytes = src.read()
            with open(backup_path, "wb") as dst:
                dst.write(previous_bytes)
                dst.flush()
                os.fsync(dst.fileno())
        _rotate_backups(path)

    # Preserve permissions from existing local or base file
    original_mode = None
    for candidate in (path, base_path):
        if os.path.exists(candidate):
            original_mode = os.stat(candidate).st_mode
            break

    desired_bytes = content.encode("utf-8")
    with tempfile.NamedTemporaryFile("wb", dir=dir_path, delete=False, suffix=".tmp") as f:
        f.write(desired_bytes)
        f.flush()
        os.fsync(f.fileno())
        temp_path = f.name

    if original_mode is not None:
        os.chmod(temp_path, original_mode)

    try:
        os.replace(temp_path, path)
        temp_path = ""
    except OSError as exc:
        if exc.errno != errno.EBUSY:
            raise

        # A file mounted directly into a container is a mount point and cannot
        # be replaced, even when the mount is writable. The desired content has
        # already passed schema validation and is staged in the adjacent temp
        # file. Rewrite the mounted inode, fsync it, and restore the pre-write
        # snapshot if any part of the fallback fails.
        try:
            target_stat = os.stat(path)
        except OSError as stat_exc:
            raise OSError(
                errno.EBUSY,
                "Refusing bind-mount fallback because the local config target "
                "cannot be inspected",
                path,
            ) from stat_exc
        if previous_bytes is None or not stat.S_ISREG(target_stat.st_mode):
            raise OSError(
                errno.EBUSY,
                "Refusing bind-mount fallback without an existing regular "
                "local config file",
                path,
            ) from exc

        logger.warning(
            "Atomic config replace unavailable for bind-mounted file; "
            "using fsynced in-place rewrite",
            extra={"path": path},
        )
        try:
            with open(path, "r+b") as dst:
                dst.seek(0)
                dst.write(desired_bytes)
                dst.truncate()
                dst.flush()
                os.fsync(dst.fileno())
            with open(path, "rb") as current:
                if current.read() != desired_bytes:
                    raise OSError(
                        errno.EIO,
                        "Bind-mounted local config verification failed",
                    )
        except Exception as write_exc:
            try:
                with open(path, "r+b") as dst:
                    dst.seek(0)
                    dst.write(previous_bytes)
                    dst.truncate()
                    dst.flush()
                    os.fsync(dst.fileno())
                with open(path, "rb") as restored:
                    if restored.read() != previous_bytes:
                        raise OSError(
                            errno.EIO,
                            "Bind-mounted local config rollback verification failed",
                        )
            except Exception as rollback_exc:
                recovery_path = backup_path or "unavailable"
                raise OSError(
                    errno.EIO,
                    "Bind-mounted local config write failed and automatic "
                    f"recovery failed; restore backup {recovery_path}",
                    path,
                ) from rollback_exc
            raise write_exc
    finally:
        if temp_path:
            try:
                os.unlink(temp_path)
            except OSError:
                logger.warning(
                    "Failed to remove staged local config temp file",
                    extra={"path": temp_path},
                    exc_info=True,
                )


def record_export(actor):
    store = RevisionStore()
    with writer_lock(store):
        digest = file_hash(read_file(_file_path("yaml")))
        rev = store.begin(target="yaml", actor=actor, summary="Backup exported", changes=[], inverse=[],
                          base_hash=digest, new_hash=digest, has_secret_change=False)
        store.commit(rev)


def import_backup(yaml_text, env_text, *, actor):
    with configuration_lock:
        if yaml_text is not None:
            write_yaml(yaml_text, keep_comments=False, actor=actor, summary="Backup imported")
        if env_text is not None:
            from services.env_writes import write_env_text
            write_env_text(env_text, actor=actor, summary="Backup imported")


def write_env(updates, **options):
    from services.env_writes import write_env as write
    return write(updates, **options)


def write_agent(op, slug, fields, **options):
    from services.agent_writes import write_agent as write
    return write(op, slug, fields, **options)


def refresh_history(*, startup=False):
    import logging
    from fastapi import HTTPException
    from services.agent_writes import observe_agents

    # A damaged override must leave the repair editor accessible. Never
    # initialize a public environment baseline with unknown credential aliases.
    unavailable = []
    try:
        store = RevisionStore()
        with writer_lock(store):
            for target in ("yaml", "env", "agents"):
                try:
                    if target == "agents":
                        observe_agents(store)
                    else:
                        detect_external(target)
                except Exception:
                    unavailable.append(target)
    except Exception:
        unavailable = ["revision store"]
    if unavailable:
        if not startup:
            raise HTTPException(503, "Change History could not read " + ", ".join(unavailable))
        logging.getLogger(__name__).warning("Change History could not read %s during startup", ", ".join(unavailable))
    return unavailable


def current_rev(target):
    store = RevisionStore()
    with writer_lock(store):
        if target.startswith("agent:"):
            from services.agent_writes import observe_agents
            observe_agents(store)
        else:
            detect_external(target)
        latest = store.last_committed(target)
        return latest.rev if latest else 0


def undo(rev, *, actor):
    from services.config_undo import undo_revision
    return undo_revision(rev, actor)
