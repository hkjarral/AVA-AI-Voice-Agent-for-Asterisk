"""Journal operator configuration changes around their durable resource write."""

from contextlib import contextmanager
from pathlib import Path
import logging
import fcntl
import os
import threading
import uuid

from services import history_gaps
from services.config_state import file_hash, file_state, observe, read_file, snapshot
from services.save_receipt import report_committed, report_unavailable
from services.revisions import RevisionStore
from services.revision_privacy import list_digest, outer_list_paths
from services.config_diff import has_secret_change, invert, revision_changes


_locks = threading.local()
_process_lock = threading.RLock()


# Memory covers the interval when both independent volumes refuse marker writes.
_gap_paths = {}
_gap_markers = history_gaps.marker_paths


def _history_path():
    from services.admin_state_migration import journal_path
    return journal_path()


def _remember_gap(path, targets=()):
    path = Path(path).resolve()
    _locks.gap_generation = getattr(_locks, "gap_generation", 0) + 1
    events = [*_gap_paths.pop(path, []), history_gaps.event(targets)]
    for marker in _gap_markers(path):
        try:
            history_gaps.append_gap_events(marker, events)
            return
        except OSError:
            continue
    _gap_paths[path] = events


def _history_gap(path, exc):
    logging.getLogger(__name__).error("Change history is incomplete (%s)", type(exc).__name__)
    _remember_gap(path)


def _confirmed_unrecorded(path, targets):
    if targets:
        report_unavailable()
        _remember_gap(path, targets)


def history_incomplete(path=None):
    path = Path(path or _history_path()).resolve()
    if path in _gap_paths:
        return True
    for marker in _gap_markers(path):
        try:
            if marker.is_file():
                return True
        except OSError:
            return True
    return False


def _settle_gap(store):
    path = store.path.resolve()
    sources = {marker: history_gaps.read(marker) for marker in _gap_markers(path)}
    events = [(str(index), entries) for index, entries in enumerate(sources.values()) if entries]
    if memory := _gap_paths.get(path):
        events.append(("memory", memory))
    if events and store.record_recovered_gap(events):
        for marker, entries in sources.items():
            if entries:
                history_gaps.remove_gap_marker(marker)
        _gap_paths.pop(path, None)


@contextmanager
def _resource_lock():
    # All file writers share this anchor, including while the history volume
    # disappears or comes back. Nested Agent and file operations reuse it.
    import settings
    if getattr(_locks, "resource_held", False):
        yield True
        return
    try:
        fd = os.open(Path(settings.LOCAL_CONFIG_PATH).parent, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        yield False
        return
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        _locks.resource_held = True
        try:
            yield True
        finally:
            _locks.resource_held = False
    finally:
        os.close(fd)


@contextmanager
def writer_lock(store, *, retry_import=True):
    """Serialize read/modification/recovery across Admin UI processes and threads."""
    history_path = Path(getattr(store, "path", store)).resolve()
    path = history_path.with_suffix(".writer.lock")
    with _process_lock, _resource_lock() as resource_locked:
        held = getattr(_locks, "held", ())
        if path in held:
            yield
            return
        fd = None
        try:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
                fcntl.flock(fd, fcntl.LOCK_EX)
            except OSError as exc:
                if not resource_locked:
                    raise
                _history_gap(history_path, exc)
            _locks.held = (*held, path)
            try:
                from services.backup_import import recover
                if retry_import:
                    recover(history_path)
                yield
            finally:
                _locks.held = held
        finally:
            if fd is not None:
                os.close(fd)


class ResourceWritePending(OSError):
    """Publication occurred but its durable outcome must be reconciled on observation."""


def record_writes(*, store, entries, persist, actor, summary, approved_by=None, undo_of=None, group_id=None, require_history=False):
    """Journal one atomic resource operation, including its dependent targets."""
    with writer_lock(store):
        revisions = {}
        pending = []
        group_id = group_id or (uuid.uuid4().hex if len(entries) > 1 else None)
        try:
            for entry in entries:
                target = entry["target"]
                names = entry.get("secret_names", ())
                changes = revision_changes(entry["before"], entry["after"], target=target, secret_names=names)
                if not changes and entry["base_hash"] == entry["new_hash"] and not entry.get("record_unchanged"):
                    previous = store.last_committed(target)
                    revisions[target] = previous.rev if previous else 0
                    continue
                after = entry.get("state_after", entry["after"])
                checkpoint = snapshot(store, target, after, names)
                guards = {path: list_digest(store, target, after, path) for path in outer_list_paths(changes)}
                rev = store.begin(target=target, actor=actor, summary=summary(target) if callable(summary) else summary,
                                  changes=changes, inverse=invert(changes), base_hash=entry["base_hash"],
                                  new_hash=entry["new_hash"], has_secret_change=has_secret_change(changes),
                                  group_id=group_id, apply_plan=entry.get("apply_plan"), approved_by=approved_by, undo_of=undo_of, secret_names=names, checkpoint=checkpoint, list_guards=guards)
                revisions[target] = rev
                pending.append(rev)
        except Exception as exc:
            _history_gap(store.path, exc)
            try:
                store.finish_many(pending, failed=True)
            except Exception as final_error:
                _history_gap(store.path, final_error)
            if require_history or undo_of is not None:
                raise
            persist()
            _confirmed_unrecorded(store.path, [e["target"] for e in entries if e["base_hash"] != e["new_hash"]])
            return {e["target"]: 0 for e in entries}
        if pending:
            try:
                persist()
            except Exception as failure:
                from services.backup_import import BackupImportError, AccountCommitPending
                if isinstance(failure, (AccountCommitPending, ResourceWritePending)):
                    # Reconcile from the authoritative resource after its outcome is visible.
                    raise
                try:
                    if isinstance(failure, BackupImportError) and group_id:
                        store.finish_import_group(group_id, failure.backup_states)
                    else:
                        store.finish_many(pending, failed=True)
                except Exception as exc:
                    _history_gap(store.path, exc)
                raise
            try:
                store.finish_many(pending)
            except Exception as exc:
                # Reconcile durable resource writes on the next observation.
                _history_gap(store.path, exc)
                if require_history:
                    raise
                report_unavailable()
            else:
                report_committed(revisions, entries, pending, group_id)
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
        context = writer_lock(_history_path())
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
    if target == "yaml:base":
        return settings.CONFIG_PATH
    raise ValueError("Unknown file target")


def detect_external(target):
    store = RevisionStore()
    with writer_lock(store):
        raw = read_file(_file_path(target))
        doc, names = file_state(target, raw.decode(), require_known_aliases=True)
        return observe(store, target, doc, file_hash(raw), names)


def record_file_text(target, text, *, path, persist, actor, summary, approved_by=None, undo_of=None, expected_hash=None, apply_steps=None, group_id=None, require_history=False, record_unchanged=False):
    with writer_lock(_history_path()):
        raw = read_file(path)
        # Use the bytes captured under the lock for the final compare, even
        # when the optional audit database or its HMAC key is unavailable.
        def persist_if_current():
            if read_file(path) != raw:
                raise ValueError("Configuration changed during the edit")
            persist()

        try:
            store = RevisionStore()
            before, old_names = file_state(target, raw.decode())
            after, new_names = file_state(target, text)
            names = set(old_names) | set(new_names)
            base_hash = file_hash(raw)
            new_hash = file_hash(text.encode())
            observe(store, target, before, base_hash, names)
            entry = dict(target=target, before=before, after=after, base_hash=base_hash,
                         new_hash=new_hash, secret_names=names, record_unchanged=record_unchanged,
                         apply_plan={"steps": apply_steps} if apply_steps is not None else _file_apply_plan(target, before, after, names))
        except Exception as exc:
            _history_gap(_history_path(), exc)
            if undo_of is not None or expected_hash is not None or require_history:
                raise
            if raw != text.encode():
                persist_if_current()
                _confirmed_unrecorded(_history_path(), [target])
            return 0
        if expected_hash is not None and base_hash != expected_hash:
            raise ValueError("Configuration changed during the edit")
        return record_writes(store=store, entries=[entry], persist=persist_if_current, actor=actor,
                             summary=summary, approved_by=approved_by, undo_of=undo_of,
                             group_id=group_id, require_history=require_history)[target]


def _file_apply_plan(target, before, after, names):
    from api import config
    if target == "yaml":
        base = config._read_base_config_dict()
        old = config._deep_merge_dicts(base, before)
        new = config._deep_merge_dicts(base, after)
        return {"steps": config.classify_config_change(old, new).apply_plan()}
    from services.apply_advice import env_steps
    missing = object()
    keys = {key for key in before.keys() | after.keys() if before.get(key, missing) != after.get(key, missing)}
    return {"steps": env_steps(keys, names)}


def write_yaml(new_text, *, actor, summary, approved_by=None, undo_of=None, keep_comments=True, path=None, expected_hash=None, apply_steps=None, group_id=None, require_history=False):
    import settings
    from api.config import _keep_local_comments

    path = path or settings.LOCAL_CONFIG_PATH
    with configuration_lock:
        previous = read_file(path)
        if keep_comments and previous:
            new_text = _keep_local_comments(previous, new_text)
        return record_file_text("yaml", new_text, path=path,
                                persist=lambda: _persist_yaml(path, settings.CONFIG_PATH, new_text), expected_hash=expected_hash,
                                actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of, apply_steps=apply_steps,
                                group_id=group_id, require_history=require_history)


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
            with os.fdopen(os.open(backup_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as dst:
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


def import_backup(yaml_text, env_text, *, actor, accounts=None):
    from services import backup_import

    with configuration_lock:
        texts = {key: text for key, text in (("yaml", yaml_text), ("env", env_text)) if text is not None}
        if not texts and accounts is None:
            return
        if accounts is not None:
            from services.accounts import AccountStore
            AccountStore()  # Ensure the commit-receipt table exists before changing any file.
        history = _history_path()
        try:
            originals = {key: backup_import._content(Path(_file_path(key))) for key in texts}
            path, group = backup_import.prepare(history, originals, texts, private_only=accounts is not None)
        except Exception:
            raise backup_import.BackupImportError("preparation", dict.fromkeys(texts, "unchanged")) from None

        def persist():
            if accounts is None:
                backup_import.apply(path, group, originals, texts)
            else:
                backup_import.apply(path, group, originals, texts, accounts=accounts, actor=actor)

        if not texts:
            try:
                persist()
            finally:
                backup_import.finish(path, history)
            return

        try:
            store = RevisionStore()
            entries = []
            for key in texts:
                raw = originals[key] or b""
                before, old_names = file_state(key, raw.decode())
                after, new_names = file_state(key, texts[key])
                names = set(old_names) | set(new_names)
                base_hash = file_hash(raw)
                observe(store, key, before, base_hash, names)
                entries.append(dict(target=key, before=before, after=after, secret_names=names,
                                    base_hash=base_hash, new_hash=file_hash(texts[key].encode()),
                                    record_unchanged=True, apply_plan=_file_apply_plan(key, before, after, names)))
        except Exception as exc:
            _history_gap(_history_path(), exc)
            try:
                persist()
                _confirmed_unrecorded(history, [key for key, text in texts.items() if originals[key] != text.encode()])
            finally:
                backup_import.finish(path, history)
            return
        try:
            record_writes(store=store, entries=entries, persist=persist, actor=actor, summary="Backup imported",
                          group_id=group)
        finally:
            backup_import.finish(path, history)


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
    generation = getattr(_locks, "gap_generation", 0)
    try:
        with writer_lock(_history_path()):
            store = RevisionStore()
            from services.backup_import import recover
            recover(store.path, sweep_orphans=True)
            from services.account_audit import flush_pending
            flush_pending(history=store)
            for target in ("yaml:base", "yaml", "env", "agents"):
                try:
                    if target == "agents":
                        observe_agents(store)
                    else:
                        detect_external(target)
                except Exception:
                    unavailable.append(target)
            if not unavailable and generation == getattr(_locks, "gap_generation", 0):
                _settle_gap(store)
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
