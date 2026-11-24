"""Journal operator configuration changes around their durable resource write."""

from contextlib import contextmanager
import fcntl
import os
import threading
import uuid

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
                rev = store.begin(target=target, actor=actor, summary=summary,
                                  changes=changes, inverse=invert(changes), base_hash=entry["base_hash"],
                                  new_hash=entry["new_hash"], has_secret_change=has_secret_change(changes),
                                  apply_plan=group, approved_by=approved_by, undo_of=undo_of, secret_names=names)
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
