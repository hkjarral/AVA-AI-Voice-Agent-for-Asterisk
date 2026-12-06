"""Record environment edits in the configuration journal before persisting them."""
import io
import os
import stat
from dataclasses import dataclass, field
from pathlib import Path
from datetime import datetime
import tempfile

import settings
from services.apply_advice import env_steps
from services.config_actor import current_actor
from services.config_state import file_hash, read_file
from services.config_writers import configuration_lock, record_file_text
from services.fs import EnvUpdateResult, STANDALONE_ENV, atomic_write_text, edit_env_text


def _persist_env(path, text, backup):
    if text is None:
        path.unlink(missing_ok=True)
        return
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


@dataclass(frozen=True)
class EnvSaveResult(EnvUpdateResult):
    apply_steps: list[dict] = field(default_factory=list)


def patch_env(updates, *, actor, summary, approved_by=None, undo_of=None, path=None, header=None, backup=False,
              prequoted=True, credential_names=None):
    """Return the committed change keys and the service advice recorded with them."""
    path = Path(path or settings.ENV_PATH)
    with configuration_lock:
        original = read_file(path).decode()
        text, result = edit_env_text(original, updates, header=header, prequoted=prequoted)
        steps = env_steps(result.changed_keys, credential_names) if credential_names is not None else None
        revision = record_file_text("env", text, path=path, persist=lambda: _persist_env(path, text, backup),
                                    actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of,
                                    apply_steps=steps)
        if steps is None:
            return revision, result
        return revision, EnvSaveResult(result.updated_keys, result.added_keys, result.removed_keys, steps)


def write_env(updates, *, actor, summary, approved_by=None, undo_of=None):
    revision, _ = patch_env(updates, actor=actor, summary=summary, approved_by=approved_by, undo_of=undo_of, prequoted=False)
    return revision


def upsert_env_vars(env_path, updates, *, header=None, summary=None, backup=False):
    """Preserve existing integration return types and project-specific paths."""
    _, result = patch_env(updates, path=env_path, header=header, backup=backup, actor=current_actor(),
                          summary=summary or header or "Environment updated")
    return result


def snapshot_env_bindings(text, keys):
    from dotenv import dotenv_values

    values = dotenv_values(stream=io.StringIO(text), interpolate=False)
    return {key: STANDALONE_ENV if key in values and values[key] is None else values.get(key) for key in keys}


def restore_env_values(path, previous, applied, *, actor, summary):
    """Restore this operation's keys only while their written values remain current."""
    from dotenv import dotenv_values

    with configuration_lock:
        live = dotenv_values(path, interpolate=False)
        changes = {key: previous.get(key) for key, value in applied.items() if live.get(key) == value}
        return patch_env(changes, path=path, actor=actor, summary=summary, prequoted=False)[0]


def rollback_env_file(path, original, written_hash, applied, *, actor, summary):
    """Recover exact text and file absence while preserving newer independent edits."""

    path = Path(path)
    with configuration_lock:
        if file_hash(read_file(path)) == written_hash:
            if original is None:
                return record_file_text("env", "", path=path, persist=lambda: path.unlink(missing_ok=True),
                                        actor=actor, summary=summary)
            return write_env_text(original, path=path, actor=actor, summary=summary)
        previous = snapshot_env_bindings(original or "", applied)
        return restore_env_values(path, previous, applied, actor=actor, summary=summary)


class EnvRestoreError(ValueError):
    """Safe public error when a historical environment binding cannot be replayed."""

    def __init__(self):
        super().__init__("This environment binding cannot be restored exactly. Edit it manually.")


def restore_env_fields(document, inverse, *, actor, summary, undo_of, expected_hash=None):
    """Replay only reversible dotenv field changes and verify their encoded values."""
    from dotenv import dotenv_values
    from services.config_diff import MISSING, apply_changes, parse_path

    path = Path(settings.ENV_PATH)
    with configuration_lock:
        raw = read_file(path)
        live = dict(dotenv_values(stream=io.StringIO(raw.decode()), interpolate=False))
        if live != document:
            raise ValueError("Environment changed during undo.")
        try:
            desired = apply_changes(document, inverse)
            updates = {}
            for change in inverse:
                parts = parse_path(change["path"])
                if len(parts) != 1 or not isinstance(parts[0], str):
                    raise EnvRestoreError()
                value = change["after"]
                if value == MISSING:
                    value = None
                elif value is None:
                    value = STANDALONE_ENV
                updates[parts[0]] = value
            text, _ = edit_env_text(raw.decode(), updates, prequoted=False)
            if dict(dotenv_values(stream=io.StringIO(text), interpolate=False)) != desired:
                raise EnvRestoreError()
        except (TypeError, ValueError):
            raise EnvRestoreError() from None
        return record_file_text("env", text, path=path, persist=lambda: _persist_env(path, text, False),
                                actor=actor, summary=summary, undo_of=undo_of,
                                expected_hash=expected_hash if expected_hash is not None else file_hash(raw))

_PBX_ENV_LIMIT = 2 * 1024 * 1024


def read_setup_env():
    """Read the mounted dotenv without following a link or blocking on a special file."""
    try:
        fd = os.open(settings.ENV_PATH, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as document:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > _PBX_ENV_LIMIT:
                raise ValueError("Environment file unavailable.")
            value = document.read(_PBX_ENV_LIMIT + 1)
            if len(value) > _PBX_ENV_LIMIT:
                raise ValueError("Environment file unavailable.")
            return value
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("Environment file unavailable.") from None


def replace_setup_env(before, after, actor):
    """Commit a captured PBX dotenv edit or restoration through the configuration journal."""
    if after is not None and (type(after) is not bytes or len(after) > _PBX_ENV_LIMIT):
        raise ValueError("Invalid environment document.")
    text = None if after is None else after.decode()
    path = Path(settings.ENV_PATH)

    def check_current():
        if read_setup_env() != before:
            raise ValueError("Environment changed during setup.")

    def persist():
        check_current()
        _persist_env(path, text, False)

    with configuration_lock:
        check_current()
        if before != after:
            record_file_text("env", text or "", path=path, persist=persist, actor=actor,
                             summary="Asterisk setup updated the environment",
                             expected_hash=file_hash(before or b""), require_history=True,
                             record_unchanged=(before or b"") == (after or b""))
