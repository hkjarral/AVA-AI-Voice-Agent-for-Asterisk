"""Record environment edits in the configuration journal before persisting them."""
import io
from pathlib import Path
from datetime import datetime
import tempfile

import settings
from services.config_actor import current_actor
from services.config_state import file_hash, read_file
from services.config_writers import configuration_lock, record_file_text
from services.fs import atomic_write_text, edit_env_text


def _persist_env(path, text, backup):
    if backup and path.exists():
        from api.config import _rotate_backups
        with tempfile.NamedTemporaryFile(
            "wb", dir=path.parent, prefix=f"{path.name}.bak.{datetime.now():%Y%m%d_%H%M%S}.", delete=False,
        ) as backup_file:
            backup_file.write(read_file(path))
        _rotate_backups(str(path))
    atomic_write_text(path, text)


def write_env_text(text, *, actor, summary, approved_by=None, undo_of=None, path=None):
    path = Path(path or settings.ENV_PATH)
    return record_file_text("env", text, path=path, persist=lambda: _persist_env(path, text, True),
                            actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of)


def patch_env(updates, *, actor, summary, approved_by=None, undo_of=None, path=None, header=None, backup=False):
    """Return the revision and changed keys for handlers that build restart plans."""
    path = Path(path or settings.ENV_PATH)
    with configuration_lock:
        original = read_file(path).decode()
        text, result = edit_env_text(original, updates, header=header)
        revision = record_file_text("env", text, path=path, persist=lambda: _persist_env(path, text, backup),
                                    actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of)
        return revision, result


def write_env(updates, *, actor, summary, approved_by=None, undo_of=None):
    revision, _ = patch_env(updates, actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of)
    return revision


def upsert_env_vars(env_path, updates, *, header=None, summary=None, backup=False):
    """Preserve existing integration return types and project-specific paths."""
    _, result = patch_env(updates, path=env_path, header=header, backup=backup, actor=current_actor(),
                          summary=summary or header or "Environment updated")
    return result

def restore_env_values(path, previous, applied, *, actor, summary):
    """Restore this operation's keys only while their written values remain current."""
    from dotenv import dotenv_values

    with configuration_lock:
        live = dotenv_values(path, interpolate=False)
        changes = {key: previous.get(key) for key, value in applied.items() if live.get(key) == value}
        return patch_env(changes, path=path, actor=actor, summary=summary)[0]


def rollback_env_file(path, original, written_hash, applied, *, actor, summary):
    """Recover exact text/absence when possible; preserve newer independent edits."""
    from dotenv import dotenv_values

    path = Path(path)
    with configuration_lock:
        if file_hash(read_file(path)) == written_hash:
            if original is None:
                return record_file_text("env", "", path=path, persist=lambda: path.unlink(missing_ok=True),
                                        actor=actor, summary=summary)
            return write_env_text(original, path=path, actor=actor, summary=summary)
        previous = dotenv_values(stream=io.StringIO(original or ""), interpolate=False)
        return restore_env_values(path, previous, applied, actor=actor, summary=summary)
