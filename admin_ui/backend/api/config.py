from services.save_receipt import attach_receipt, collect_receipt
from fastapi import Response
from services.route_policy import ADMIN, cap, policy
from fastapi import APIRouter, HTTPException, UploadFile, File, Depends, Request
from services.private_inputs import PrivateInputRoute
import yaml
from yaml.constructor import ConstructorError
from yaml.nodes import MappingNode, SequenceNode, ScalarNode
from services.yaml_syntax import (
    _RecursiveYamlAliasError, _NonFiniteYamlKeyError,
    _assert_no_duplicate_yaml_keys, _safe_load_no_duplicates,
)
import errno
import io
import os
import re
import asyncio
import glob
import sqlite3
import stat
import tempfile
import sys
import threading
import time
import logging
import math
import json
import ssl
import smtplib
from copy import deepcopy
from email.message import EmailMessage
from contextlib import contextmanager, closing, ExitStack
from urllib.parse import urlsplit
from pathlib import Path
from pydantic import BaseModel, StrictBool, SecretStr
from typing import Dict, Any, Optional, Union
import settings
import auth
PROJECT_SOURCE_ROOT = Path(settings.PROJECT_ROOT)
if str(PROJECT_SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_SOURCE_ROOT))

from services.secret_keys import is_secret_env_value, is_secret_key, redact_mapping
from services.yaml_secrets import (CredentialDestinationError, check_persisted_aliases, credential_references, has_markers, inherited_aliases, mask_config, mask_yaml_secrets, recover_flat_override,
                                   repair_revision, restore_config, restore_yaml_secrets)

try:
    # The production Admin image copies the shared module into /app.
    from config_apply import classify_config_change
except ModuleNotFoundError:
    # Source checkout/tests: import the same canonical module from root src/.
    from src.config_apply import classify_config_change

from src.fish_audio_url import (
    fish_audio_synthesis_test_url,
    fish_audio_verification_url,
)
from src.config.loaders import substitute_braced_env_vars
from src.config.provider_instances import PROVIDER_SECRETS_ROOT
from src.utils.voice_catalog import full_agent_kind, provider_voice_meta
from src.utils.provider_catalog import provider_catalog, provider_default, webhook_summary_model
from src.tools.execution_history import CALL_HISTORY_TOOL_REDACTION_MODES
from services.provider_validation import (
    MODULAR_HTTP_KINDS, test_modular_provider,
)

# A11: Maximum number of backups to keep
MAX_BACKUPS = 5

router = APIRouter(route_class=PrivateInputRoute)
logger = logging.getLogger(__name__)
# Transactions call _write_local_config(), which re-enters this lock while
# preserving the writer's direct-call safety for tests and synchronous helpers.
from services.config_writers import configuration_lock as _CONFIG_UPDATE_LOCK
from services.agent_references import AgentReferenceError, assert_removed_unreferenced, dangling_references


def _assert_in_use_audio_profiles_unchanged(
    old_config: Dict[str, Any],
    new_config: Dict[str, Any],
    *,
    trusted_profile_reset: Optional[tuple[str, Dict[str, Any]]] = None,
) -> None:
    """Fail closed before mutating a profile referenced by an Agent.

    Agent assignments live in a separate SQLite source of truth, so schema
    validation alone cannot detect this cross-store dependency. Read the
    existing database without creating or migrating it; a missing database is
    an empty first-run store, while an unreadable existing database makes a
    profile mutation unsafe.
    """
    old_profiles = old_config.get("profiles") or {}
    new_profiles = new_config.get("profiles") or {}
    if not isinstance(old_profiles, dict) or not isinstance(new_profiles, dict):
        return

    changed_profiles = {
        name
        for name in (set(old_profiles) | set(new_profiles)) - {"default"}
        if old_profiles.get(name) != new_profiles.get(name)
    }
    if trusted_profile_reset is not None:
        reset_name, expected_body = trusted_profile_reset
        # This exception is deliberately value-bound.  Callers cannot bypass
        # the Agent-reference guard merely by naming a profile: the resulting
        # body must be the exact backend-owned canonical reset value.
        if (
            reset_name != "default"
            and reset_name in changed_profiles
            and new_profiles.get(reset_name) == expected_body
        ):
            changed_profiles.remove(reset_name)
    configured_old_default = old_profiles.get("default")
    old_default_profile = (
        configured_old_default.strip()
        if isinstance(configured_old_default, str) and configured_old_default.strip()
        else "telephony_ulaw_8k"
    )
    configured_new_default = new_profiles.get("default")
    new_default_profile = (
        configured_new_default.strip()
        if isinstance(configured_new_default, str) and configured_new_default.strip()
        else "telephony_ulaw_8k"
    )
    default_changed = old_default_profile != new_default_profile
    if not changed_profiles and not default_changed:
        return

    inheritance_impacted = default_changed or old_default_profile in changed_profiles

    db_path = Path(
        os.getenv("AGENTS_DB_PATH", "/app/data/operator/agents.db")
    ).expanduser()
    if not db_path.exists():
        return

    try:
        db_uri = db_path.resolve().as_uri() + "?mode=ro"
        with sqlite3.connect(db_uri, uri=True) as conn:
            where_clauses = []
            query_params = []
            if changed_profiles:
                placeholders = ",".join("?" for _ in changed_profiles)
                where_clauses.append(f"audio_profile IN ({placeholders})")
                query_params.extend(sorted(changed_profiles))
            if inheritance_impacted:
                where_clauses.append(
                    "(audio_profile IS NULL OR TRIM(audio_profile) = '')"
                )
            rows = conn.execute(
                "SELECT slug, display_name, audio_profile FROM agents "
                f"WHERE {' OR '.join(where_clauses)}",
                tuple(query_params),
            ).fetchall()
    except (OSError, sqlite3.Error) as exc:
        logger.warning(
            "Cannot verify Agent audio-profile usage before config save",
            exc_info=True,
        )
        raise HTTPException(
            status_code=503,
            detail=(
                "Cannot safely change audio profiles because Agent usage "
                "could not be verified. Restore access to the Agent store and retry."
            ),
        ) from exc

    if rows:
        references: Dict[str, list[str]] = {}
        for slug, display_name, profile_name in rows:
            explicit_profile = (
                profile_name.strip() if isinstance(profile_name, str) else ""
            )
            if not explicit_profile and default_changed:
                reference_name = (
                    "profiles.default "
                    f"({old_default_profile} -> {new_default_profile})"
                )
                references.setdefault(reference_name, []).append(
                    str(display_name or slug)
                )
                continue
            effective_profile = explicit_profile or old_default_profile
            if effective_profile not in changed_profiles:
                continue
            references.setdefault(str(effective_profile), []).append(
                str(display_name or slug)
            )
        if not references:
            return
        detail = "; ".join(
            f"{profile}: {', '.join(sorted(names))}"
            for profile, names in sorted(references.items())
        )
        raise HTTPException(
            status_code=409,
            detail=(
                "Cannot change audio profile configuration used by an Agent. "
                f"Assign or migrate the Agent first ({detail})."
            ),
        )

def _is_prefix(key: str, prefixes: tuple[str, ...]) -> bool:
    return any(key.startswith(p) for p in prefixes)


_LIVE_STATUS_PUBLISHER_KEYS = {
    "LIVE_STATUS_ADMIN_URL",
    "LIVE_STATUS_PUSH_TOKEN",
    "LIVE_STATUS_PUSH_INTERVAL_SECONDS",
    "LIVE_STATUS_PUSH_TIMEOUT_SECONDS",
}


def _running_container_names() -> set:
    """Return a set of container names that are currently running."""
    try:
        import docker  # type: ignore
        client = docker.from_env()
        return {c.name for c in client.containers.list(filters={"status": "running"})}
    except Exception:
        return set()


def _upsert_env_key(key: str, value: str) -> None:
    """Insert or update a single key in the project .env file."""
    from services.config_actor import current_actor
    from services.env_writes import write_env
    write_env({key: value}, actor=current_actor(), summary="Credential file location updated")


def _ai_engine_env_key(key: str) -> bool:
    return (
        # Track .env-owned health settings that require ai_engine recreate when changed.
        # Keep HEALTH_BIND_HOST excluded because compose can inject it even when unset,
        # which otherwise causes perpetual drift in Env UI.
        _is_prefix(key, ("ASTERISK_", "LOG_", "DIAG_", "CALL_HISTORY_", "AAVA_EXPORT_", "HEALTH_CHECK_"))
        or key in ("HEALTH_API_TOKEN", "HEALTH_BIND_PORT")
        or key in (
            "OPENAI_API_KEY",
            "GROQ_API_KEY",
            "DEEPGRAM_API_KEY",
            "GOOGLE_API_KEY",
            "GOOGLE_CLOUD_PROJECT",  # Vertex AI
            "GOOGLE_CLOUD_LOCATION",  # Vertex AI
            "GOOGLE_APPLICATION_CREDENTIALS",  # Vertex AI service account
            "TELNYX_API_KEY",
            "RESEND_API_KEY",
            "ELEVENLABS_API_KEY",
            "ELEVENLABS_AGENT_ID",
            "XAI_API_KEY",  # xAI Grok Voice Agent (legacy single-instance fallback)
            "TZ",
            "STREAMING_LOG_LEVEL",
        )
        or _is_prefix(key, ("AUDIO_TRANSPORT", "DOWNSTREAM_MODE", "AUDIOSOCKET_", "EXTERNAL_MEDIA_", "BARGE_IN_", "VICIDIAL_"))
        or _is_prefix(key, ("SMTP_",))
        # Local provider runtime uses these env vars via ${LOCAL_WS_*} placeholders in ai-agent.yaml
        or _is_prefix(key, ("LOCAL_WS_",))
        or key in _LIVE_STATUS_PUBLISHER_KEYS
    )


def _local_ai_env_key(key: str) -> bool:
    return (
        _is_prefix(key, ("LOCAL_", "KROKO_", "FASTER_WHISPER_", "WHISPER_CPP_", "MELOTTS_", "KOKORO_"))
        or key in (
            "SHERPA_MODEL_PATH", "SHERPA_SENSE_VOICE_LANGUAGE", "SHERPA_SENSE_VOICE_USE_ITN",
            "HEALTH_API_TOKEN",
        )
        or key in _LIVE_STATUS_PUBLISHER_KEYS
    )


def _admin_ui_env_key(key: str) -> bool:
    # AAVA_HTTP_TOOL_TEST_* are read by the admin_ui's HTTP tool test endpoint
    # (admin_ui/backend/api/tools.py). They take effect live via the .env file
    # (no restart needed — see tools.py `_dotenv_value`), but recognizing them
    # here surfaces them in the Admin UI Environment-page apply/restart UX as
    # admin_ui-impacting keys, which is honest signaling: changes affect this
    # service's runtime behavior. Refs #370.
    return (
        key in ("JWT_SECRET", "DOCKER_SOCK", "DOCKER_GID", "TZ", "HEALTH_API_TOKEN", "LIVE_STATUS_PUSH_TOKEN")
        or _is_prefix(key, ("UVICORN_", "ADMIN_UI_", "AAVA_HTTP_TOOL_TEST_", "VICIDIAL_"))
        or key in ("LIVE_STATUS_POLL_INTERVAL_SECONDS", "LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS")
    )


class _RecursiveConfigAliasError(ValueError):
    """Raised when an in-memory configuration contains a recursive container."""

    def __init__(self, path: str):
        self.path = path or "<root>"
        super().__init__(self.path)


def _non_finite_number_paths(
    value: Any,
    path: str = "",
    visiting: Optional[set[int]] = None,
) -> list[str]:
    """Return config paths containing floats that cannot be represented in JSON."""
    if isinstance(value, float) and not math.isfinite(value):
        return [path or "<root>"]

    if not isinstance(value, (dict, list)):
        return []

    active = visiting if visiting is not None else set()
    value_id = id(value)
    if value_id in active:
        raise _RecursiveConfigAliasError(path)

    active.add(value_id)
    paths: list[str] = []
    try:
        if isinstance(value, dict):
            for key, child in value.items():
                key_text = str(key)
                if re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]*", key_text):
                    child_path = f"{path}.{key_text}" if path else key_text
                else:
                    child_path = f"{path}[{json.dumps(key_text)}]"
                paths.extend(_non_finite_number_paths(child, child_path, active))
        else:
            for index, child in enumerate(value):
                paths.extend(_non_finite_number_paths(child, f"{path}[{index}]", active))
        return paths
    finally:
        active.remove(value_id)


def _assert_finite_config_numbers(value: Any, *, status_code: int = 400) -> None:
    try:
        paths = _non_finite_number_paths(value)
    except _RecursiveConfigAliasError as exc:
        raise HTTPException(
            status_code=status_code,
            detail=(
                "Configuration contains a recursive YAML alias at "
                f"{exc.path}. Replace the alias with an ordinary mapping or list."
            ),
        ) from exc
    if not paths:
        return
    displayed = ", ".join(paths[:10])
    if len(paths) > 10:
        displayed += f", and {len(paths) - 10} more"
    raise HTTPException(
        status_code=status_code,
        detail=(
            "Configuration contains non-finite numeric values that are not JSON-compatible: "
            f"{displayed}. Replace .nan/.inf values in Advanced > Raw YAML with finite numbers."
        ),
    )


def _deep_merge_dicts(base: dict, override: dict) -> dict:
    """
    Recursively deep-merge *override* into a copy of *base*.

    Deletion semantics:
    - If the override explicitly sets a key to null/None, that key is removed from
      the merged output. This is important because our operator override file is
      merged on top of a git-tracked base file and needs a way to represent
      "delete this upstream default".
    """
    merged = dict(base)
    for key, override_val in override.items():
        if override_val is None:
            merged.pop(key, None)
            continue
        base_val = merged.get(key)
        if isinstance(base_val, dict) and isinstance(override_val, dict):
            merged[key] = _deep_merge_dicts(base_val, override_val)
        else:
            merged[key] = override_val
    return merged


def _read_base_config_dict() -> dict:
    """Read base config/ai-agent.yaml as a dict (no local overrides)."""
    if not os.path.exists(settings.CONFIG_PATH):
        return {}
    with open(settings.CONFIG_PATH, "r") as f:
        base = _safe_load_no_duplicates(f.read()) or {}
    return base if isinstance(base, dict) else {}


def _compute_local_override(base: dict, desired: dict) -> dict:
    """
    Compute a minimal operator-local override that, when merged over *base*,
    yields *desired* (including deletions via null tombstones).
    """
    if not isinstance(base, dict) or not isinstance(desired, dict):
        # Defensive: treat the desired value as a full replacement.
        return desired

    override: dict = {}

    # Include updates/additions.
    for key, desired_val in desired.items():
        if key not in base:
            override[key] = desired_val
            continue

        base_val = base.get(key)
        if isinstance(base_val, dict) and isinstance(desired_val, dict):
            child = _compute_local_override(base_val, desired_val)
            if child:
                override[key] = child
            continue

        if base_val != desired_val:
            override[key] = desired_val

    # Include deletions (tombstones).
    for key in base.keys():
        if key not in desired:
            override[key] = None

    return override


def _read_merged_config_dict() -> dict:
    """
    Read and return the merged config (base + local override) as a dict.

    Loads ``config/ai-agent.yaml`` (base), then deep-merges
    ``config/ai-agent.local.yaml`` (operator overrides) on top if it exists.
    """
    if not os.path.exists(settings.CONFIG_PATH):
        return {}
    with open(settings.CONFIG_PATH, "r") as f:
        base = _safe_load_no_duplicates(f.read())
    if base is None:
        base = {}
    if not isinstance(base, dict):
        raise HTTPException(400, "Invalid YAML. The base configuration must be a mapping.")

    if not os.path.exists(settings.LOCAL_CONFIG_PATH):
        return base

    try:
        with open(settings.LOCAL_CONFIG_PATH, "r") as f:
            local = _safe_load_no_duplicates(f.read())
    except FileNotFoundError:
        return base

    if local is None:
        return base
    if not isinstance(local, dict):
        raise HTTPException(400, "Invalid YAML. The local configuration must be a mapping.")

    return _deep_merge_dicts(base, local)


class _CommentsNotKept(Exception):
    """The local file's comments cannot be carried safely; write the plain dump."""


def _kind(value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if isinstance(value, dict):
        return "map"
    if isinstance(value, list):
        return "seq"
    if value is None:
        return "null"
    return type(value).__name__


def _same(a, b) -> bool:
    """Equality that also tells ``True`` from ``1`` and ``1`` from ``1.0``."""
    if _kind(a) != _kind(b):
        return False
    if isinstance(a, dict):
        if {(_kind(k), k) for k in a} != {(_kind(k), k) for k in b}:
            return False
        return all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _to_round_trip(value):
    """Convert plain data for the round-trip dumper, quoting strings such as
    ``on`` that a YAML 1.1 reader would not load as text."""
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    from ruamel.yaml.scalarstring import SingleQuotedScalarString

    if isinstance(value, dict):
        out = CommentedMap()
        for k, v in value.items():
            out[k] = _to_round_trip(v)
        return out
    if isinstance(value, list):
        return CommentedSeq(_to_round_trip(v) for v in value)
    if isinstance(value, str):
        tag = yaml.SafeLoader.resolve(yaml.SafeLoader, ScalarNode, value, (True, False))
        if tag != "tag:yaml.org,2002:str":
            return SingleQuotedScalarString(value)
    return value


# ruamel keeps the comment lines that follow an entry on the token that ends
# it: the end-of-line comment, then every full-line comment up to the next key.
# For a nested block value that token sits on its last leaf; a flow value keeps
# it on its own key. After a ``|`` or ``>`` block scalar there is no
# end-of-line part.

def _tail_slot(node, key):
    from ruamel.yaml.comments import CommentedMap, CommentedSeq
    from ruamel.yaml.scalarstring import FoldedScalarString, LiteralScalarString

    value = node[key]
    if isinstance(value, (CommentedMap, CommentedSeq)) and len(value) and not value.fa.flow_style():
        last = list(value)[-1] if isinstance(value, CommentedMap) else len(value) - 1
        return _tail_slot(value, last)
    block = isinstance(value, (LiteralScalarString, FoldedScalarString))
    return node, key, 0 if isinstance(node, CommentedSeq) else 2, block


def _split_eol(text: str, block: bool = False):
    if block:
        return "", text
    cut = text.find("\n") + 1
    return (text[:cut], text[cut:]) if cut else (text, "")


def _split_leading(text: str, column=None):
    """Split *text* into what stays and the comment block that ends it, which
    belongs to the key below at *column* (lines before a blank line, or at
    another indent, belong to no key)."""
    lines = text.splitlines(keepends=True)
    cut = len(lines)
    while cut:
        line = lines[cut - 1]
        body = line.lstrip(" ")
        if not body.startswith("#") or (column is not None and len(line) - len(body) != column):
            break
        cut -= 1
    return "".join(lines[:cut]), "".join(lines[cut:])


def _key_column(node, key):
    try:
        return node.lc.key(key)[1]
    except Exception:
        return None


def _take_tail(node, key) -> str:
    owner, slot, pos, block = _tail_slot(node, key)
    entry = owner.ca.items.get(slot)
    if not entry or entry[pos] is None:
        return ""
    eol, rest = _split_eol(entry[pos].value, block)
    # ruamel cannot emit an empty comment token, so drop it instead.
    entry[pos] = _set_token(entry[pos], eol)
    return rest


def _give_tail(node, key, text: str, leading_column=False) -> None:
    """Append *text* after the entry *key*. With *leading_column* set, first
    drop the comment block above the next key at that column."""
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken

    owner, slot, pos, block = _tail_slot(node, key)
    entry = owner.ca.items.setdefault(slot, [None, None, None, None])
    token = entry[pos]
    if token is None:
        if text:
            entry[pos] = CommentToken(("" if block else "\n") + text, CommentMark(0), None)
        return
    eol, rest = _split_eol(token.value, block)
    if leading_column is not False:
        rest = _split_leading(rest, leading_column)[0]
    entry[pos] = _set_token(token, eol + rest + text)


def _set_token(token, value: str):
    token.value = value
    return token if value else None


def _delete_commented(node, key) -> None:
    """Delete *key*, dropping its own comments and keeping the ones above the
    next key where they were."""
    from ruamel.yaml.error import CommentMark
    from ruamel.yaml.tokens import CommentToken

    keys = list(node)
    index = keys.index(key)
    column = _key_column(node, key)
    tail = _take_tail(node, key)
    if index:
        _give_tail(node, keys[index - 1], tail, leading_column=column)
    elif node.ca.comment and node.ca.comment[0] is not None:
        # The parent key has an end-of-line comment: ruamel keeps the comment
        # above this first key in that same token, shared with the parent.
        token = node.ca.comment[0]
        eol, rest = _split_eol(token.value)
        lines = (_split_leading(rest, column)[0] + tail).splitlines(keepends=True)
        pad = " " * (column or 0)
        token.value = eol + "".join(pad + line.lstrip(" ") if line.strip() else line for line in lines)
    else:
        tokens = node.ca.comment[1] if node.ca.comment and node.ca.comment[1] else []
        # These tokens hold their lines without the indent, so no column test.
        above = _split_leading("".join(t.value for t in tokens))[0]
        lines = (above + tail).splitlines(keepends=True)
        # Comments above a first key are printed at the key's column.
        fresh = [CommentToken(line.lstrip(" "), CommentMark(column or 0), None) for line in lines]
        for token in tokens:
            token.value = ""  # a parent entry may hold the same tokens
        if node.ca.comment and node.ca.comment[1] is not None:
            node.ca.comment[1][:] = fresh  # the parent entry shares this list
        elif node.ca.comment:
            node.ca.comment[1] = fresh
        elif fresh:
            node.ca.comment = [None, fresh]
    del node[key]
    if not len(node) and tail:
        raise _CommentsNotKept("mapping emptied")


def _sync_commented(target, desired: dict) -> None:
    """Make round-trip mapping *target* equal *desired*, keeping its comments."""
    for key in [k for k in target if k not in desired]:
        _delete_commented(target, key)
    added = [k for k in desired if k not in target]
    for key, value in desired.items():
        if key not in target:
            continue
        current = target[key]
        if isinstance(value, dict) and isinstance(current, dict):
            _sync_commented(current, value)
        elif not _same(current, value):
            tail = _take_tail(target, key)
            target[key] = _to_round_trip(value)
            _give_tail(target, key, tail)
    if added:
        tail = _take_tail(target, list(target)[-1]) if len(target) else ""
        for key in added:
            target[key] = _to_round_trip(desired[key])
        _give_tail(target, added[-1], tail)


def _guess_map_indent(text: str) -> int:
    """Indent of the first nested mapping, as the file already uses it."""
    parent = None
    for line in text.splitlines():
        body = line.strip()
        if not body or body.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip(" "))
        if parent is not None and indent > parent and not body.startswith("-"):
            return indent - parent
        parent = indent if body.endswith(":") else None
    return 2


_YAML_ENV_REFERENCE = re.compile(r"\$(?:\{|\w)")


def _keep_local_comments(previous: bytes, content: str) -> str:
    """
    Carry comments from the current local file into *content*.

    Callers build *content* with ``yaml.dump``, which drops every comment an
    operator wrote in the file. Load the old file round-trip, change only the
    keys that differ, and use the result if it loads to exactly the same data.
    Otherwise *content* is returned unchanged.
    """
    try:
        # The engine expands references in the YAML source before parsing.
        # Quotes, layout and even comments can change the expanded document.
        # Keep the plain dump when the file can depend on the engine's env.
        if b"#" not in previous or _YAML_ENV_REFERENCE.search(content):
            return content
        text = previous.decode("utf-8")
        if "\r" in text or _YAML_ENV_REFERENCE.search(text):
            return content
        desired = _safe_load_no_duplicates(content)
        if not isinstance(desired, dict):
            return content
        if all(not line.strip() or line.lstrip().startswith("#") for line in text.splitlines()):
            # Only comments so far, such as a starter template: keep them on top.
            kept = text if text.endswith("\n") else text + "\n"
            kept += content if desired else ""
            return kept if _same(_safe_load_no_duplicates(kept) or {}, desired) else content
        from ruamel.yaml import YAML
        from ruamel.yaml.util import load_yaml_guess_indent

        rt = YAML()
        rt.preserve_quotes = True
        # ruamel cannot keep how a long string was wrapped; writing it on one
        # line changes fewer lines than re-wrapping it at another width.
        rt.width = 4096
        target, seq_indent, offset = load_yaml_guess_indent(text, yaml=rt)
        if not isinstance(target, dict):
            return content
        map_indent = _guess_map_indent(text)
        rt.indent(mapping=map_indent, sequence=seq_indent or map_indent, offset=offset or 0)
        rt.representer.add_representer(
            type(None), lambda r, _d: r.represent_scalar("tag:yaml.org,2002:null", "null")
        )
        first = next((s for s in (l.strip() for l in text.splitlines()) if s and not s.startswith("#")), "")
        rt.explicit_start = first == "---"
        _sync_commented(target, desired)
        out = io.StringIO()
        rt.dump(target, out)
        kept = out.getvalue()
        if not _same(_safe_load_no_duplicates(kept), desired):
            return content
        return kept
    except Exception:
        logger.debug("Could not keep comments in local config")
        return content


def _write_local_config(content: str, *, keep_comments: bool = True, apply_steps=None) -> None:
    """
    Write *content* to the local override config file.

    Creates a backup of the existing local file (if any), validates permissions,
    and normally performs an atomic temp-file + rename write. Docker cannot
    replace a path that is itself a bind-mount target (``EBUSY``), so that
    topology falls back to a validated, fsynced in-place rewrite with automatic
    rollback to the backup if the rewrite fails. Comments in the existing
    file are kept unless *keep_comments* is false.
    """
    from services.config_actor import current_actor
    from services.config_writers import write_yaml

    write_yaml(content, actor=current_actor(), summary="Configuration saved", keep_comments=keep_comments, apply_steps=apply_steps)


# Regex to strip ANSI escape codes from logs
ANSI_ESCAPE = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')

def strip_ansi_codes(text: str) -> str:
    """Remove ANSI escape codes from text for clean log files."""
    return ANSI_ESCAPE.sub('', text)

def _parse_api_key_reference(value: str):
    """Parse one ${NAME}, ${NAME:-default} or ${NAME:=default} in linear time."""
    if not value.startswith("${") or not value.endswith("}"):
        return None
    body = value[2:-1]
    name, separator, default = body.partition(":")
    if separator:
        if not default.startswith(("-", "=")) or "}" in default:
            return None
        default = default[1:]
    if (
        not name or not name.isascii() or not (name[0].isalpha() or name[0] == "_")
        or not all(c.isalnum() or c == "_" for c in name)
    ):
        return None
    return name, default


def _modular_validation_key(provider_name: str, provider_config: Dict[str, Any], env_lookup=None) -> str:
    """Match provider-scoped runtime key precedence, using fresh Admin .env values."""
    if env_lookup is None:
        from dotenv import dotenv_values
        values = dotenv_values(settings.ENV_PATH) if os.path.exists(settings.ENV_PATH) else {}
        env_lookup = lambda name: values.get(name) or os.getenv(name, "")
    helpers = _provider_instances_module()
    file_value = helpers["resolve_secret_value"](
        {"api_key_file": provider_config.get("api_key_file")},
        file_field="api_key_file", env_field="api_key_env", inline_field="api_key",
    )
    if file_value:
        return file_value
    env_name = str(provider_config.get("api_key_env") or "").strip()
    if env_name:
        return str(env_lookup(env_name) or "").strip()
    inline = str(provider_config.get("api_key") or "").strip()
    if inline:
        reference = _parse_api_key_reference(inline)
        if reference:
            return str(env_lookup(reference[0]) or reference[1] or "").strip()
        return inline
    prefix = re.sub(r"_(stt|llm|tts)$", "", provider_name, flags=re.IGNORECASE).upper()
    kind = str(provider_config.get("type") or "").strip().lower()
    names = [f"{prefix}_API_KEY"]
    canonical = {"groq": "GROQ_API_KEY", "telnyx": "TELNYX_API_KEY", "telenyx": "TELNYX_API_KEY", "minimax": "MINIMAX_API_KEY"}.get(kind)
    if canonical:
        names.append(canonical)
    for name in names:
        value = str(env_lookup(name) or "").strip()
        if value:
            return value
    return ""


def _rotate_backups(base_path: str) -> None:
    """
    A11: Keep only the last MAX_BACKUPS backup files.
    Deletes oldest backups when limit is exceeded.
    """
    pattern = f"{base_path}.bak.*"
    backups = sorted(glob.glob(pattern), key=os.path.getmtime, reverse=True)
    
    # Delete oldest backups beyond MAX_BACKUPS
    for old_backup in backups[MAX_BACKUPS:]:
        try:
            os.remove(old_backup)
        except OSError:
            pass  # Ignore errors deleting old backups

class ConfigUpdate(BaseModel):
    content: str
    preserve_agent_text: bool = False
    form_save: bool = False
    caller_policy_base: Any = None  # Also accept broken scalar/list baselines for repair.
    mcp_servers_switched_on: list[str] = []
    mcp_switched_on: bool = False
    repair_revision: Optional[str] = None

@contextmanager
def _temporary_dotenv(path: str, defaults: Dict[str, str] | None = None):
    """
    Temporarily load KEY=VALUE pairs from a .env file into os.environ.

    This keeps config schema validation consistent with how ai-engine injects
    credentials/settings from environment variables at runtime.
    """
    env_pairs: Dict[str, str] = {}
    try:
        if path and os.path.exists(path):
            from dotenv import dotenv_values
            raw = dotenv_values(path)
            for key, value in (raw or {}).items():
                if key and value is not None:
                    env_pairs[str(key)] = str(value)
    except Exception:
        env_pairs = {}

    previous: Dict[str, Any] = {}
    for key, value in env_pairs.items():
        previous[key] = os.environ.get(key)
        os.environ[key] = value

    applied_defaults: Dict[str, str] = {}
    for key, value in (defaults or {}).items():
        if key not in os.environ or os.environ.get(key, "").strip() == "":
            previous[key] = os.environ.get(key)
            os.environ[key] = value
            applied_defaults[key] = value

    try:
        yield
    finally:
        for key, old_value in previous.items():
            if old_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = str(old_value)


def _resolve_json_schema_ref(schema_root: Dict[str, Any], ref: str) -> Dict[str, Any]:
    # Expected format: "#/$defs/SomeModel"
    if not ref.startswith("#/"):
        return {}
    node: Any = schema_root
    for part in ref.lstrip("#/").split("/"):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return {}
    return node if isinstance(node, dict) else {}


def _collect_unknown_keys(data: Any, schema_root: Dict[str, Any], schema_node: Dict[str, Any], prefix: str) -> list:
    """
    Best-effort unknown-key detection using Pydantic's JSON schema.

    We only warn when the schema node is a structured object with explicit
    properties and does NOT allow additionalProperties (dict-like blobs).
    """
    if not isinstance(schema_node, dict):
        return []

    if "$ref" in schema_node:
        resolved = _resolve_json_schema_ref(schema_root, schema_node["$ref"])
        if resolved:
            schema_node = resolved

    # Avoid false positives for union-ish nodes.
    for union_key in ("anyOf", "oneOf", "allOf"):
        if union_key in schema_node:
            return []

    if not isinstance(data, dict):
        return []

    properties = schema_node.get("properties")
    if not isinstance(properties, dict):
        return []

    additional = schema_node.get("additionalProperties")
    if additional not in (None, False):
        # This node is intentionally dict-like (e.g., providers, contexts).
        # Don't warn about unknown keys here.
        # Still descend into known properties when present.
        warnings: list = []
        for key, subschema in properties.items():
            if key in data:
                next_prefix = f"{prefix}.{key}" if prefix else key
                warnings.extend(_collect_unknown_keys(data[key], schema_root, subschema, next_prefix))
        return warnings

    warnings: list = []
    known_keys = set(properties.keys())
    for key in data.keys():
        if key not in known_keys:
            full = f"{prefix}.{key}" if prefix else str(key)
            warnings.append(f"Unknown config key: {full} (will be ignored)")

    for key, subschema in properties.items():
        if key in data:
            next_prefix = f"{prefix}.{key}" if prefix else key
            warnings.extend(_collect_unknown_keys(data[key], schema_root, subschema, next_prefix))

    return warnings


# MED-E1: email tool keys whose values must be valid addresses. Each has a
# *_by_context companion map (per-context overrides) whose values are validated too.
_EMAIL_TOOL_KEYS = ("admin_email", "from_email")


def _assert_tool_emails_valid(content: str) -> None:
    """Reject the tools-config save if any configured email address is malformed.

    Empty/None means "unset/inherit" and is allowed. ${ENV:-...} placeholders are
    resolved at load time, not literal addresses, so they are skipped. Raises
    HTTPException(422) naming the bad field/value on the first invalid address.
    """
    try:
        parsed = _safe_load_no_duplicates(content) or {}
    except yaml.YAMLError:
        return  # malformed YAML is caught by _validate_ai_agent_config (400)
    tools = parsed.get("tools") if isinstance(parsed, dict) else None
    if not isinstance(tools, dict):
        return

    project_root = getattr(settings, "PROJECT_ROOT", None)
    if project_root and project_root not in sys.path:
        sys.path.insert(0, project_root)
    from src.utils.email_validator import EmailValidator

    def _check(value: Any, field: str) -> None:
        if value is None:
            return
        s = str(value).strip()
        if not s or "${" in s:  # unset/inherit, or env placeholder
            return
        if not EmailValidator.validate_email(s):
            raise HTTPException(
                status_code=422,
                detail=f"Invalid email address in tools.{field}: {value!r}",
            )

    for tool_name, tool_cfg in tools.items():
        if not isinstance(tool_cfg, dict):
            continue
        for key in _EMAIL_TOOL_KEYS:
            _check(tool_cfg.get(key), f"{tool_name}.{key}")
            mapping = tool_cfg.get(f"{key}_by_context")
            if isinstance(mapping, dict):
                for ctx, v in mapping.items():
                    _check(v, f"{tool_name}.{key}_by_context.{ctx}")


def _affected_provider_settings(previous: Dict[str, Any], desired: Dict[str, Any], effective: Dict[str, Any]) -> set[str]:
    """Validate edited providers and routes' dependencies, leaving unused legacy entries alone."""
    providers = desired.get("providers") or {}
    old_providers = previous.get("providers") or {}
    if not isinstance(providers, dict) or not isinstance(old_providers, dict):
        return set()
    affected = {str(name) for name, value in providers.items() if value != old_providers.get(name)}
    pipelines = effective.get("pipelines") or {}

    def include_component(component: Any, role: str) -> None:
        if not isinstance(component, str):
            return
        component = component.strip()
        if component in providers:
            affected.add(component)
        elif component.endswith(f"_{role}"):
            # Legacy canonical roles can hydrate from a shared full
            # provider when no explicit role block exists.
            shared = component[:-(len(role) + 1)]
            if shared in providers:
                affected.add(shared)

    def include_route(target: Any) -> None:
        if not isinstance(target, str):
            return
        target = target.strip()
        if target in providers:
            affected.add(target)
        pipeline = pipelines.get(target) if isinstance(pipelines, dict) else None
        if isinstance(pipeline, dict):
            for role in ("stt", "llm", "tts"):
                include_component(pipeline.get(role), role)

    removed = set(old_providers) - set(providers)
    if removed and isinstance(pipelines, dict):
        for pipeline in pipelines.values():
            if not isinstance(pipeline, dict):
                continue
            for role in ("stt", "llm", "tts"):
                component = pipeline.get(role)
                if isinstance(component, str) and component.strip() in removed:
                    # Deleting a referenced override changes the effective
                    # dependency even if the pipeline itself is untouched.
                    include_component(component, role)

    for key in ("default_provider", "active_pipeline"):
        if previous.get(key) != desired.get(key):
            include_route(effective.get(key))
    for section in ("pipelines", "contexts"):
        old_entries, entries = previous.get(section) or {}, desired.get(section) or {}
        if not isinstance(old_entries, dict) or not isinstance(entries, dict):
            continue
        for name, body in entries.items():
            if body == old_entries.get(name):
                continue
            if section == "pipelines":
                include_route(name)
            if isinstance(body, dict):
                effective_entries = effective.get(section)
                effective_body = effective_entries.get(name) if isinstance(effective_entries, dict) else None
                if not isinstance(effective_body, dict):
                    effective_body = body
                for key in ("provider", "default_provider", "pipeline"):
                    include_route(effective_body.get(key))
    # The canonical OpenAI speech/LLM roles inherit the shared block.
    if "openai" in affected and providers.get("openai") != old_providers.get("openai"):
        affected.update(name for name in ("openai_stt", "openai_llm", "openai_tts") if name in providers)
    return affected


def _validate_ai_agent_config(content: str, *, provider_names: Optional[set[str]] = None, previous_config: Optional[dict] = None) -> Dict[str, Any]:
    """
    Validate ai-agent.yaml content against the canonical AppConfig schema.

    Returns:
      {"warnings": [...]} on success

    Raises:
      HTTPException(400) on validation errors
    """
    try:
        parsed = _safe_load_no_duplicates(content) or {}
    except yaml.YAMLError as exc:
        raise _yaml_input_error(exc) from None

    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="Invalid YAML: expected a mapping at the document root")

    # YAML permits .nan/.inf, but JSON and downstream numeric operations do not.
    # Reject these values before validation or persistence so a form edit cannot
    # poison the structured config endpoint or runtime behavior.
    _assert_finite_config_numbers(parsed)

    # Ensure project root is importable so we can reuse canonical Pydantic models.
    project_root = getattr(settings, "PROJECT_ROOT", None)
    if project_root and project_root not in sys.path:
        sys.path.insert(0, project_root)

    try:
        from pydantic import ValidationError
        from src.config import AppConfig, load_config, validate_provider_settings
        from src.config.provider_instances import validate_provider_instances
    except Exception as exc:
        raise HTTPException(
            status_code=500,
            detail=f"Server misconfiguration: cannot import config schema (src.config). Error: {exc}",
        )

    # Native tool config is also saved by the normal full-document Tools/YAML flow.
    # Reject invalid shapes without returning Pydantic input values (possible keys).
    from src.tools.business.calendly_client import validate_config as validate_calendly_config
    try:
        validate_calendly_config((parsed.get("tools") or {}).get("calendly_calendar"))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=400, detail="Invalid Calendly configuration. Save credentials through the connection panel.") from None
    from src.integrations.pushover import PushoverToolConfig
    for block in ("tools", "in_call_tools"):
        section = parsed.get(block)
        if not isinstance(section, dict):
            continue
        for name, doc in section.items():
            if isinstance(doc, dict) and doc.get("kind") == "pushover":
                try:
                    from .tools import _reserved_builtin_names, RESERVED_TOOL_NAMES
                    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", str(name)) or name in _reserved_builtin_names() or name in RESERVED_TOOL_NAMES or str(name).startswith("mcp_"):
                        raise ValueError()
                    native = PushoverToolConfig.model_validate(doc)
                    if (native.phase == "in_call") != (block == "in_call_tools"):
                        raise ValueError()
                except Exception:
                    raise HTTPException(400, "Invalid managed Pushover tool configuration") from None
            elif isinstance(doc, dict) and doc.get("kind") == "a2a_agent":
                from src.tools.a2a_config import parse_a2a_agent_config
                from src.tools.registry import ToolRegistry
                from .tools import RESERVED_TOOL_NAMES, _reserved_builtin_names

                if block != "in_call_tools":
                    raise HTTPException(400, "A2A tools belong under in_call_tools")
                if (
                    name in RESERVED_TOOL_NAMES
                    or name in _reserved_builtin_names()
                    or name in ToolRegistry.TOOL_ALIASES
                    or str(name).startswith("mcp_")
                    or name in (parsed.get("tools") or {})
                ):
                    raise HTTPException(400, "A2A tool name is reserved or already in use")
                try:
                    parse_a2a_agent_config(name, doc)
                    from services.a2a_tools import validate_document
                    previous_doc = previous_config if previous_config is not None else _read_merged_config_dict()
                    previous = ((previous_doc or {}).get("in_call_tools") or {}).get(name)
                    validate_document(name, doc, previous)
                except (TypeError, ValueError) as exc:
                    raise HTTPException(400, str(exc)) from None

    warnings: list[str] = []

    try:
        validate_provider_instances(parsed)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        from src.tools.handoff_config import validate_handoff_config
        validate_handoff_config(parsed.get("tools") or {})
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    # Warn if user put credentials in YAML (they will be ignored by design).
    try:
        asterisk_block = parsed.get("asterisk") if isinstance(parsed.get("asterisk"), dict) else {}
        if isinstance(asterisk_block, dict) and any(k in asterisk_block for k in ("username", "password")):
            warnings.append("Asterisk credentials in YAML are ignored; set ASTERISK_ARI_USERNAME/ASTERISK_ARI_PASSWORD in .env instead.")

        providers_block = parsed.get("providers") if isinstance(parsed.get("providers"), dict) else {}
        if isinstance(providers_block, dict):
            for provider_name, provider_cfg in providers_block.items():
                if isinstance(provider_cfg, dict) and "api_key" in provider_cfg:
                    warnings.append(f"providers.{provider_name}.api_key in YAML is ignored; set the provider API key in .env instead.")
    except Exception:
        pass

    # If ARI credentials are not present, validate with placeholders but warn the user.
    env_required_defaults: Dict[str, str] = {}
    try:
        from dotenv import dotenv_values
        dotenv_map = dotenv_values(settings.ENV_PATH) if os.path.exists(settings.ENV_PATH) else {}
        get_dotenv = lambda k: str(dotenv_map.get(k) or "").strip()

        ari_user_present = bool(get_dotenv("ASTERISK_ARI_USERNAME") or get_dotenv("ARI_USERNAME") or os.environ.get("ASTERISK_ARI_USERNAME") or os.environ.get("ARI_USERNAME"))
        ari_pass_present = bool(get_dotenv("ASTERISK_ARI_PASSWORD") or get_dotenv("ARI_PASSWORD") or os.environ.get("ASTERISK_ARI_PASSWORD") or os.environ.get("ARI_PASSWORD"))

        if not ari_user_present:
            warnings.append("Missing ARI username in .env (ASTERISK_ARI_USERNAME or ARI_USERNAME). Engine will not connect to Asterisk ARI until set.")
            env_required_defaults["ASTERISK_ARI_USERNAME"] = "__MISSING__"
        if not ari_pass_present:
            warnings.append("Missing ARI password in .env (ASTERISK_ARI_PASSWORD or ARI_PASSWORD). Engine will not connect to Asterisk ARI until set.")
            env_required_defaults["ASTERISK_ARI_PASSWORD"] = "__MISSING__"
    except Exception:
        pass

    # Validate using the same loader pipeline as ai-engine (env injection + defaults + normalization).
    # Validation is read-only and does not need to stage beside the live config.
    # Use the process temp directory so a read-only/project-owned checkout cannot
    # fail before the actual persistence path reports or repairs write access.
    with tempfile.NamedTemporaryFile("w", delete=False, suffix=".validate.yaml") as f:
        f.write(content)
        tmp_path = f.name

    try:
        with _temporary_dotenv(settings.ENV_PATH, defaults=env_required_defaults):
            if "caller_verification" in parsed:
                from src.config.caller_verification import CallerVerificationConfig
                from src.config.loaders import _expand_env_vars_with_defaults
                try:
                    effective = _safe_load_no_duplicates(_expand_env_vars_with_defaults(content))
                    CallerVerificationConfig.model_validate(effective["caller_verification"])
                except Exception:
                    raise HTTPException(400, "Invalid caller verification settings. Check methods, canonical names and time limits.") from None
            loaded = load_config(tmp_path)
            if provider_names is None:
                baseline = previous_config if previous_config is not None else _read_merged_config_dict()
                affected = _affected_provider_settings(baseline or {}, parsed, loaded.model_dump())
            else:
                affected = provider_names
            validate_provider_settings(loaded.providers, provider_names=affected)
    except HTTPException:
        raise
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False)
        if any(error["loc"][:1] == ("caller_verification",) for error in errors):
            raise HTTPException(400, "Invalid caller verification settings. Check methods, canonical names and time limits.") from None
        problems = []
        for error in errors:
            location = ".".join(map(str, error["loc"]))
            # Model-level validators include the setting path and recovery action
            # in their first line. Nested Pydantic errors can embed raw input on
            # subsequent lines, or after a "; got ..." suffix.
            message = error["msg"].splitlines()[0].split("; got ", 1)[0]
            problems.append(f"{location}: {message}" if location else message)
        raise HTTPException(400, "Config schema validation failed: " + "; ".join(problems)) from None
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Config validation failed: {exc}")
    finally:
        try:
            os.remove(tmp_path)
        except OSError:
            pass

    try:
        schema = AppConfig.model_json_schema()
        warnings.extend(_collect_unknown_keys(parsed, schema, schema, prefix=""))
    except Exception:
        pass

    result = {"warnings": warnings, "provider_settings_scope": sorted(affected)}
    if "caller_verification" in parsed:
        result["caller_policy_revision"] = loaded.caller_verification.revision()
    return result


def persist_config_content(
    content: str,
    *,
    trusted_profile_reset: Optional[tuple[str, Dict[str, Any]]] = None,
) -> dict:
    """
    Validate and persist a full merged ai-agent config (YAML string).

    Shared by the Raw YAML editor (``POST /yaml``) and the structured tools
    CRUD API (``api/tools.py``). Runs the same schema validation, inline-secret
    migration, and minimal-local-override computation, then writes the operator
    local override file. Returns the apply-plan payload describing whether a
    hot reload or restart is needed.

    Raises ``HTTPException`` on validation failure (propagated to the caller).
    """
    with _CONFIG_UPDATE_LOCK:
        return _persist_config_content_locked(
            content,
            trusted_profile_reset=trusted_profile_reset,
        )


def _persist_config_content_locked(
    content: str,
    *,
    recovery_baseline: Optional[dict] = None,
    trusted_profile_reset: Optional[tuple[str, Dict[str, Any]]] = None,
) -> dict:
    """Persist a complete config while the shared update lock is held."""
    # MED-E1: reject malformed tool email addresses (422) on EVERY persistence
    # path. Both the Raw YAML editor (POST /yaml) and the structured tools CRUD
    # API (api/tools.py -> _persist_cfg) funnel through here, so centralizing the
    # check guarantees no endpoint can persist an invalid address. Runs before the
    # schema validation, matching the order the YAML editor used previously.
    _assert_tool_emails_valid(content)

    # Validate YAML + schema before saving.
    validation_options = {"previous_config": recovery_baseline} if recovery_baseline is not None else {}
    validation = _validate_ai_agent_config(content, **validation_options)
    warnings = validation.get("warnings") or []
    provider_scope = validation.get("provider_settings_scope")

    def validate_migrated_content(migrated: str) -> Dict[str, Any]:
        # Automatic format/secret migrations do not expand the operator's edit
        # scope. Explicit credential changes were included by the initial pass.
        if provider_scope is None:
            return _validate_ai_agent_config(migrated, **validation_options)
        return _validate_ai_agent_config(migrated, provider_names=set(provider_scope), **validation_options)

    # Parse desired merged config content from UI.
    new_parsed = _safe_load_no_duplicates(content) or {}
    if not isinstance(new_parsed, dict):
        raise HTTPException(status_code=400, detail="Config YAML must be a mapping at the top level")

    # Persist the canonical replacement for the exact v7.5.2 OpenAI audio
    # typo. Runtime load performs the same migration so an existing local
    # override cannot prevent startup; rewriting on the next save removes the
    # stale pair from operator-owned YAML as well.
    from src.config.normalization import normalize_legacy_openai_audio

    if normalize_legacy_openai_audio(new_parsed):
        content = yaml.dump(new_parsed, default_flow_style=False, sort_keys=False)
        validation = validate_migrated_content(content)
        migrated_warnings = validation.get("warnings")
        warnings = warnings if migrated_warnings is None else migrated_warnings

    secret_writes = _migrate_inline_provider_secrets(new_parsed)
    if secret_writes:
        content = yaml.dump(new_parsed, default_flow_style=False, sort_keys=False)
        validation = validate_migrated_content(content)
        migrated_warnings = validation.get("warnings")
        warnings = warnings if migrated_warnings is None else migrated_warnings

    # Snapshot current merged config for hot-reload comparison
    old_merged = recovery_baseline if recovery_baseline is not None else _read_merged_config_dict()

    # Audio profiles are referenced from the independent Agent store. Guard
    # every persistence path (structured pages and Raw YAML), not only the
    # frontend button flow, before writing the local override.
    _assert_in_use_audio_profiles_unchanged(
        old_merged,
        new_parsed,
        trusted_profile_reset=trusted_profile_reset,
    )

    from services.a2a_tools import protect_assigned_tools
    protect_assigned_tools(old_merged, new_parsed)

    assert_removed_unreferenced(old_merged, new_parsed)

    # Convert desired merged config into a minimal local override (supports deletions).
    base = _read_base_config_dict()
    local_override = _compute_local_override(base, new_parsed)
    local_content = yaml.dump(local_override or {}, default_flow_style=False, sort_keys=False)

    aliases = inherited_aliases(old_merged)
    if aliases:
        # PyYAML normally expands scalar anchors. Reuse one scalar node per
        # previously protected value so an unrelated override edit keeps it private.
        anchor_values = {value: value for value, _ in aliases.values()}

        class AliasDumper(yaml.SafeDumper):
            def ignore_aliases(self, data):
                if isinstance(data, str) and data in anchor_values:
                    return False
                return super().ignore_aliases(data)

            def represent_data(self, data):
                if isinstance(data, str):
                    data = anchor_values.get(data, data)
                return super().represent_data(data)

        local_content = yaml.dump(local_override or {}, Dumper=AliasDumper, sort_keys=False)
        if not secret_writes and recovery_baseline is None and os.path.isfile(settings.LOCAL_CONFIG_PATH):
            with open(settings.LOCAL_CONFIG_PATH, "rb") as source:
                with_comments = _keep_local_comments(source.read(), local_content)
            if with_comments != local_content:
                try:
                    check_persisted_aliases(aliases, _deep_merge_dicts(base, yaml.safe_load(with_comments)))
                except ValueError:
                    pass  # Use the plain dump when the previous layout detaches an alias.
                else:
                    local_content = with_comments
        try:
            check_persisted_aliases(aliases, _deep_merge_dicts(base, yaml.safe_load(local_content)))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    decision = classify_config_change(old_merged, new_parsed)
    recommended_method = decision.recommended_apply_method
    apply_plan = decision.apply_plan()
    for provider_key, credential_name, contents in secret_writes or ():
        _write_provider_secret(provider_key, credential_name, contents)
    # Aliases must retain the exact serialized layout checked above.
    _write_local_config(local_content, keep_comments=not (secret_writes or recovery_baseline is not None or aliases),
                        apply_steps=apply_plan)

    return {
        "status": "success",
        "apply_required": decision.apply_required,
        **({"caller_policy_revision": validation["caller_policy_revision"]} if "caller_policy_revision" in validation else {}),
        "restart_required": decision.restart_required,
        "recommended_apply_method": recommended_method,
        "apply_plan": apply_plan,
        "message": (
            "Configuration saved. No runtime changes detected."
            if recommended_method == "none"
            else f"Configuration saved. {'Hot reload' if recommended_method == 'hot_reload' else 'Restart'} AI Engine to apply changes."
        ),
        "warnings": warnings,
    }


async def _fetch_engine_config_state() -> Optional[Dict[str, Any]]:
    """Read engine-owned apply state without making config saves depend on it."""
    import httpx

    engine_url = os.getenv("AI_ENGINE_HEALTH_URL", "http://localhost:15000")
    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            response = await client.get(engine_url.rstrip("/") + "/config/state")
        if response.status_code != 200:
            return None
        payload = response.json()
        return payload if isinstance(payload, dict) else None
    except Exception:
        logger.debug("Engine config state unavailable after config save", exc_info=True)
        return None


async def reconcile_apply_result_with_engine_state(result: dict) -> dict:
    """Overlay a pre-existing deferred restart onto save-time diff metadata."""
    state = await _fetch_engine_config_state()
    if not state or state.get("restart_required") is not True:
        return result

    reconciled = dict(result)
    reconciled["save_apply_plan"] = result.get("apply_plan", [])
    reconciled["runtime_restart_pending"] = True
    reconciled["restart_required"] = True
    reconciled["recommended_apply_method"] = "restart"
    reconciled["apply_plan"] = [{
        "service": "ai_engine",
        "method": "restart",
        "endpoint": "/api/system/containers/ai_engine/restart",
    }]
    reconciled["message"] = (
        "Configuration saved. Restart AI Engine to finish applying pending changes."
    )
    return reconciled


def _audio_baseline_helpers() -> dict[str, Any]:
    """Load canonical audio baseline helpers in source and image layouts."""
    project_root = getattr(settings, "PROJECT_ROOT", None)
    if project_root and project_root not in sys.path:
        sys.path.insert(0, project_root)
    from src.config.audio_baselines import (
        BUILTIN_PROFILE_BASELINES,
        PIPELINE_AUDIO_FIELDS,
        PROVIDER_AUDIO_BASELINES,
        profile_audio_baseline,
        provider_audio_baseline,
        provider_audio_fields,
    )

    return {
        "pipeline_fields": PIPELINE_AUDIO_FIELDS,
        "provider_baselines": PROVIDER_AUDIO_BASELINES,
        "profile_baselines": BUILTIN_PROFILE_BASELINES,
        "profile_baseline": profile_audio_baseline,
        "provider_baseline": provider_audio_baseline,
        "provider_fields": provider_audio_fields,
    }


def _get_resettable_provider_block(
    provider_key: str,
) -> tuple[Dict[str, Any], Dict[str, Any], str]:
    """Resolve a configured provider instance to its canonical audio kind."""
    instance_helpers = _provider_instances_module()
    try:
        instance_helpers["validate_provider_key"](provider_key)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    merged = _read_merged_config_dict()
    providers = merged.get("providers")
    if not isinstance(providers, dict):
        raise HTTPException(status_code=404, detail="No providers are configured")
    provider_cfg = providers.get(provider_key)
    if not isinstance(provider_cfg, dict):
        raise HTTPException(status_code=404, detail=f"Provider '{provider_key}' not found")

    baseline_helpers = _audio_baseline_helpers()
    known_kinds = baseline_helpers["provider_baselines"]
    full_agent_kind = instance_helpers["provider_kind"](provider_key, provider_cfg)
    candidates = [full_agent_kind, provider_key]

    capabilities = provider_cfg.get("capabilities") or []
    if isinstance(capabilities, str):
        capabilities = [capabilities]
    roles = [role for role in ("stt", "tts") if role in capabilities]
    raw_type = str(provider_cfg.get("type") or "").strip()
    if len(roles) == 1 and raw_type:
        candidates.append(f"{raw_type}_{roles[0]}")

    audio_kind = next(
        (str(candidate) for candidate in candidates if candidate in known_kinds),
        None,
    )
    if audio_kind is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Provider '{provider_key}' does not have a recognized audio "
                "baseline"
            ),
        )
    return merged, provider_cfg, audio_kind


async def _persist_audio_reset(
    merged: Dict[str, Any],
    *,
    trusted_profile_reset: Optional[tuple[str, Dict[str, Any]]] = None,
) -> dict:
    """Persist a reset without blocking the Admin UI event loop."""
    content = yaml.dump(merged, default_flow_style=False, sort_keys=False)
    result = await asyncio.to_thread(
        persist_config_content,
        content,
        trusted_profile_reset=trusted_profile_reset,
    )
    return await reconcile_apply_result_with_engine_state(result)


@router.post("/providers/{provider_key}/audio/reset")
async def reset_provider_audio(provider_key: str):
    """Restore a provider instance's managed audio fields to its baseline."""
    merged, provider_cfg, audio_kind = _get_resettable_provider_block(provider_key)
    helpers = _audio_baseline_helpers()
    baseline = helpers["provider_baseline"](audio_kind)
    if baseline is None:  # Defensive; resolver only returns registered kinds.
        raise HTTPException(status_code=400, detail="Provider audio baseline not found")

    updated_provider = deepcopy(provider_cfg)
    reset_fields = helpers["provider_fields"](audio_kind)
    for field in reset_fields:
        updated_provider.pop(field, None)
    updated_provider.update(baseline)
    merged["providers"][provider_key] = updated_provider

    result = await _persist_audio_reset(merged)
    return {
        **result,
        "provider_key": provider_key,
        "provider_kind": audio_kind,
        "audio_baseline": baseline,
    }


@router.get("/profiles/audio/baselines")
async def get_profile_audio_baselines():
    """List profile names backed by canonical shipped audio baselines."""
    helpers = _audio_baseline_helpers()
    return {"built_in_profiles": sorted(helpers["profile_baselines"])}


@router.post("/profiles/{profile_name}/audio/reset")
async def reset_profile_audio(profile_name: str):
    """Restore an existing profile to its built-in or telephony baseline."""
    if profile_name == "default":
        raise HTTPException(status_code=400, detail="profiles.default is a selector, not a profile")
    merged = _read_merged_config_dict()
    profiles = merged.get("profiles")
    if not isinstance(profiles, dict) or not isinstance(profiles.get(profile_name), dict):
        raise HTTPException(status_code=404, detail=f"Audio profile '{profile_name}' not found")

    helpers = _audio_baseline_helpers()
    built_in = profile_name in helpers.get("profile_baselines", {})
    # The helper deliberately maps custom profiles to the standard 8 kHz
    # telephony body while preserving the custom profile key.
    baseline = helpers["profile_baseline"](profile_name)
    profiles[profile_name] = baseline

    result = await _persist_audio_reset(
        merged,
        trusted_profile_reset=(profile_name, baseline),
    )
    return {
        **result,
        "profile_name": profile_name,
        "baseline_kind": "built_in" if built_in else "standard_telephony",
        "audio_baseline": baseline,
    }


@router.post("/pipelines/{pipeline_name}/audio/reset")
async def reset_pipeline_audio(pipeline_name: str):
    """Remove pipeline audio overrides so profile policy is inherited."""
    merged = _read_merged_config_dict()
    pipelines = merged.get("pipelines")
    if not isinstance(pipelines, dict) or pipeline_name not in pipelines:
        raise HTTPException(status_code=404, detail=f"Pipeline '{pipeline_name}' not found")
    before_pipelines = deepcopy(pipelines)
    pipeline = pipelines.get(pipeline_name)
    removed: Dict[str, Dict[str, Any]] = {}
    if isinstance(pipeline, dict):
        helpers = _audio_baseline_helpers()
        options = pipeline.get("options")
        if isinstance(options, dict):
            for role, fields in helpers["pipeline_fields"].items():
                role_options = options.get(role)
                if not isinstance(role_options, dict):
                    continue
                role_removed = {
                    field: role_options.pop(field)
                    for field in tuple(role_options)
                    if field in fields
                }
                if role_removed:
                    removed[role] = role_removed

    if not removed:
        # Legacy shorthand and dict pipelines without audio overrides already
        # inherit profile audio policy, so do not rotate a backup or rewrite
        # the local override file.
        return {
            "status": "success",
            "apply_required": False,
            "restart_required": False,
            "recommended_apply_method": "none",
            "apply_plan": [],
            "message": "Pipeline already inherits profile audio policy.",
            "warnings": [],
            "pipeline_name": pipeline_name,
            "removed_audio_overrides": {},
        }

    result = await _persist_audio_reset(merged)
    if isinstance(result, dict) and result.get("status") == "success":
        await asyncio.to_thread(record_pipeline_edits, before_pipelines, merged)
    return {
        **result,
        "pipeline_name": pipeline_name,
        "removed_audio_overrides": removed,
    }


@router.get("")
@router.get("/")
async def get_config():
    try:
        safe = public_config(_read_merged_config_dict())
    except _RecursiveYamlAliasError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                "Configuration contains a recursive YAML alias. Repair the local "
                "configuration file by replacing the alias with an ordinary mapping or list."
            ),
        ) from exc
    except _NonFiniteYamlKeyError as exc:
        raise HTTPException(
            status_code=422,
            detail=(
                "Configuration contains a non-finite numeric mapping key. Repair the local "
                "configuration file by replacing .nan/.inf keys with ordinary text keys."
            ),
        ) from exc
    except yaml.YAMLError as exc:
        raise _yaml_input_error(exc) from None
    # Existing operator overrides may predate write-time validation. Return a
    # controlled, actionable response while leaving /yaml available for repair.
    _assert_finite_config_numbers(safe, status_code=422)
    return safe


def public_config(config: Dict[str, Any], *, raw: bool = False) -> Dict[str, Any]:
    """Omit forbidden credential inputs and mask supported inline credentials."""
    safe = deepcopy(mask_config(config, raw=raw))
    if isinstance(safe.get("tools"), dict) and "calendly_calendar" in safe["tools"]:
        from src.tools.business.calendly_client import public_config
        safe["tools"]["calendly_calendar"] = public_config(safe["tools"]["calendly_calendar"])
    websocket_media = safe.get("websocket_media") if isinstance(safe, dict) else None
    auth = websocket_media.get("auth") if isinstance(websocket_media, dict) else None
    if isinstance(auth, dict):
        # `password_env` is an identifier, not a credential, and remains visible
        # so operators know exactly which ai_engine env var is required.
        for key in ("password", "secret", "token"):
            auth.pop(key, None)
    for block in ("tools", "in_call_tools"):
        section = safe.get(block)
        if not isinstance(section, dict):
            continue
        for doc in section.values():
            if isinstance(doc, dict) and doc.get("kind") == "a2a_agent":
                for secret in ("token", "bearer_token", "api_key"):
                    doc.pop(secret, None)
            if isinstance(doc, dict) and doc.get("kind") == "pushover":
                for secret in ("token", "application_token", "app_token", "user", "user_key", "group_key", "key", "recipient_key"):
                    doc.pop(secret, None)
    for block in ("tools", "in_call_tools"):
        section = safe.get(block)
        if not isinstance(section, dict): continue
        for doc in section.values():
            if not isinstance(doc, dict) or doc.get("kind") != "pushover": continue
            recipients = doc.get("recipients")
            if isinstance(recipients, dict):
                for entry in recipients.values():
                    if isinstance(entry, dict):
                        for key in ("key", "user", "user_key", "group_key", "recipient_key"):
                            entry.pop(key, None)
    pushover = safe.get("pushover") if isinstance(safe, dict) else None
    if isinstance(pushover, dict):
        for key in ("token", "application_token", "app_token"):
            pushover.pop(key, None)
        recipients = pushover.get("recipients")
        if isinstance(recipients, dict):
            for recipient in recipients.values():
                if isinstance(recipient, dict):
                    for key in ("key", "user", "user_key", "group_key"):
                        recipient.pop(key, None)
    return safe


@router.get("/websocket-media-status")
async def get_websocket_media_status():
    """Return safe WebSocket listener configuration and env-file secret state.

    The Admin UI does not infer secret availability from its own container
    environment.  ai_engine receives the project `.env` through Compose's
    `env_file`, so this endpoint checks that intended source only and never
    returns its value.
    """
    try:
        from dotenv import dotenv_values
        from src.config import WebSocketMediaConfig

        merged = _read_merged_config_dict()
        raw = merged.get("websocket_media") if isinstance(merged, dict) else None
        websocket_media = WebSocketMediaConfig.model_validate(raw or {})
        password_env = websocket_media.auth.password_env
        dotenv_map = dotenv_values(settings.ENV_PATH) if os.path.exists(settings.ENV_PATH) else {}
        secret_present = bool(str(dotenv_map.get(password_env) or "").strip())
        return {
            "config": websocket_media.model_dump(),
            "secret_reference": password_env,
            "secret_present": secret_present,
            "secret_source": "ai_engine env_file (.env)",
        }
    except Exception as exc:
        # Validation errors can include rejected raw input values (including an
        # accidentally hand-written auth.password), so never attach traceback
        # data to this operator-facing status failure.
        logger.warning("Unable to read WebSocket media status")
        raise HTTPException(
            status_code=400,
            detail="WebSocket media configuration is invalid; correct it in Audio Transport settings.",
        ) from exc


def _yaml_input_error(exc):
    # PyYAML's str(exc) includes source lines, including inline credentials.
    mark = getattr(exc, "problem_mark", None)
    location = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
    if isinstance(exc, _RecursiveYamlAliasError):
        return HTTPException(400, f"Configuration contains a recursive YAML alias{location}")
    return HTTPException(400, f"Invalid YAML{location}. Check the configuration file.")


def _override_repair_snapshot():
    """Inspect the broken operator-owned file. The shipped base stays read-only."""
    from src.config import AppConfig

    base_bytes = Path(settings.CONFIG_PATH).read_bytes()
    try:
        base = _safe_load_no_duplicates(base_bytes.decode())
        if base is None:
            base = {}
        if not isinstance(base, dict):
            raise ValueError()
    except (ValueError, yaml.YAMLError) as exc:
        mark = getattr(exc, "problem_mark", None)
        loc = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise HTTPException(400, f"Invalid YAML{loc}. Repair the shipped config/ai-agent.yaml on the server, then reload.") from None
    local_path = Path(settings.LOCAL_CONFIG_PATH)
    if not local_path.is_file():
        return None
    local_bytes = local_path.read_bytes()
    text = ""
    try:
        text = local_bytes.decode()
        local = _safe_load_no_duplicates(text)
        if local is None or isinstance(local, dict):
            return None
        raise ValueError()
    except (ValueError, yaml.YAMLError) as exc:
        mark = getattr(exc, "problem_mark", None)
        loc = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""

    def parse_line(line):
        try:
            return _safe_load_no_duplicates(line)
        except yaml.YAMLError:
            raise ValueError() from None

    allowed = set(AppConfig.model_fields) | {"password", "api_key", "token", "secret", "service_account_json", "log_level"}
    recovered = recover_flat_override(text, parse_line, allowed)
    original = yaml.safe_dump(recovered, sort_keys=False, allow_unicode=True)
    repair = {"revision": repair_revision(base_bytes, local_bytes), "partial": bool(recovered),
              "content": mask_yaml_secrets(original) if recovered else ""}
    return base, original, {"message": f"Invalid YAML{loc} in ai-agent.local.yaml.", "repair": repair}


def _repair_editor_override(content, revision):
    with _CONFIG_UPDATE_LOCK:
        snapshot = _override_repair_snapshot()
        if snapshot is None or revision != snapshot[2]["repair"]["revision"]:
            raise HTTPException(409, "Configuration changed. Reload before repairing.")
        base, original, _ = snapshot
        incoming = _safe_load_no_duplicates(content)
        if not isinstance(incoming, dict):
            raise HTTPException(400, "Enter a YAML mapping for the replacement override.")
        try:
            restored_text = restore_yaml_secrets(content, original)
        except ValueError:
            raise HTTPException(400, "Invalid repair placeholder. Reload before repairing.") from None
        local = _safe_load_no_duplicates(restored_text)
        desired = _deep_merge_dicts(base, local)
        baseline = _deep_merge_dicts(base, _safe_load_no_duplicates(original))
        return _persist_config_content_locked(yaml.safe_dump(desired, sort_keys=False),
                                              recovery_baseline=baseline)


def _preserve_form_persona(submitted, current):
    """Keep unsubmitted legacy fields on surviving sections; removal of a provider still deletes it."""
    def preserve(target, original, keys):
        if isinstance(target, dict) and isinstance(original, dict):
            for key in keys:
                if key in original:
                    target.setdefault(key, original[key])

    preserve(submitted.get("llm"), current.get("llm"), ("initial_greeting", "prompt"))
    for section in ("providers", "pipelines"):
        new, old = submitted.get(section), current.get(section)
        if not isinstance(new, dict) or not isinstance(old, dict):
            continue
        for name, target in new.items():
            original = old.get(name)
            if not isinstance(target, dict) or not isinstance(original, dict):
                continue
            if section == "providers":
                preserve(target, original, ("greeting", "instructions", "prompt"))
                continue
            options = original.get("options")
            llm = options.get("llm") if isinstance(options, dict) else None
            if isinstance(llm, dict) and "system_prompt" in llm:
                new_options = target.setdefault("options", {})
                if isinstance(new_options, dict):
                    preserve(new_options.setdefault("llm", {}), llm, ("system_prompt",))


def _drop_stale_mcp_settings(submitted, current, switched_on=(), mcp_switched_on=False):
    """A form carries ``send_call_context``, ``share_error_text`` and ``speak_field`` along but never sets them: keep
    each only where the saved server has it now. It turns on MCP (``mcp_switched_on``) or a server (``switched_on``)
    only if the operator switched it on there."""
    def servers(document):
        mcp = document.get("mcp")
        found = mcp.get("servers") if isinstance(mcp, dict) else None
        return found if isinstance(found, dict) else {}

    def launch(server):
        return (server.get("transport") or "stdio", server.get("command") or [], server.get("cwd"),
                server.get("env") or {}, server.get("url"))

    def value(server, key, default=None):  # the engine also accepts a quoted boolean
        text = str(server.get(key, default)).strip()
        return "true" if text.lower() in {"true", "1", "yes", "on", "t", "y"} else text

    def may_be_on(text):  # anything not plainly off may be on once the engine expands it, such as ${VAR:-true}
        return text.lower() not in {"none", "", "false", "0", "no", "off", "f", "n"}

    def keep_off(new, old, default):  # a new mapping with the saved value, if the form would turn it on
        enabled = value(new, "enabled", default)
        if may_be_on(enabled) and enabled != value(old, "enabled", default):
            return {**new, "enabled": old.get("enabled", default)}
        return new

    if isinstance(submitted.get("mcp"), dict) and not mcp_switched_on:
        saved_mcp = current.get("mcp")
        submitted["mcp"] = keep_off(submitted["mcp"], saved_mcp if isinstance(saved_mcp, dict) else {}, False)
    saved = servers(current)
    found = servers(submitted)
    for name, server in found.items():
        if not isinstance(server, dict):
            continue
        original = saved.get(name)
        same_launch = isinstance(original, dict) and launch(original) == launch(server)
        stale = {key for key in ("send_call_context", "share_error_text") if may_be_on(value(server, key))
                 and not (same_launch and value(original, key) == value(server, key))}
        if server.get("speak_field") and not (same_launch and original.get("speak_field") == server["speak_field"]):
            stale.add("speak_field")
        if stale:  # a new mapping: servers sharing a YAML anchor are the same object
            found[name] = {key: item for key, item in server.items() if key not in stale}
        if name not in switched_on:  # a server deleted since the form loaded comes back switched off
            found[name] = keep_off(found[name], original if isinstance(original, dict) else {"enabled": False}, True)


_POLICY_BASE_UNSET = object()


def _save_editor_config(content, *, preserve_agent_text=False, form_save=False, caller_policy_base=_POLICY_BASE_UNSET,
                        mcp_servers_switched_on=(), mcp_switched_on=False):
    # Resolve references under the writer lock so a concurrent password rotation
    # cannot be reverted by an older form's unchanged marker.
    with _CONFIG_UPDATE_LOCK:
        incoming = _safe_load_no_duplicates(content)
        if not isinstance(incoming, dict):
            raise HTTPException(400, "Config YAML must be a mapping at the top level")
        _assert_finite_config_numbers(incoming)
        current = _read_merged_config_dict()
        before_pipelines = deepcopy(current.get("pipelines"))
        if preserve_agent_text:
            _preserve_form_persona(incoming, current)
            content = yaml.safe_dump(incoming, sort_keys=False, allow_unicode=True)
        try:
            restored = restore_config(incoming, current)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        # Both Raw Configuration and structured forms write the whole document.
        # A stale draft must not remove a new restriction or resurrect a deleted one.
        saved = current.get("caller_verification", {})
        requested = restored.get("caller_verification", {})
        if not _same(saved, requested) and (
            caller_policy_base is _POLICY_BASE_UNSET or (
                not _same(saved, caller_policy_base)
                and not _same(mask_config(current, raw=True).get("caller_verification", {}), caller_policy_base)
            )
        ):
            raise HTTPException(409, "Caller verification changed. Reload settings before saving.")
        if form_save:
            restored = deepcopy(restored)
            _drop_stale_mcp_settings(restored, current, mcp_servers_switched_on, mcp_switched_on)
        if not _same(restored, incoming):
            if _same(restored, current):
                return {
                    "status": "success", "apply_required": False, "restart_required": False,
                    "recommended_apply_method": "none", "apply_plan": [], "warnings": [],
                    "message": "Configuration unchanged.",
                }
            content = yaml.safe_dump(restored, sort_keys=False, allow_unicode=True)
        result = persist_config_content(content)
        if isinstance(result, dict) and result.get("status") == "success":
            record_pipeline_edits(before_pipelines, content)
        return result


def record_pipeline_edits(before, saved):
    """Stamp pipeline edit times after a successful Admin write; ``saved`` is the saved document or its YAML."""
    from services import pipeline_edits
    try:
        if isinstance(saved, str):
            saved = yaml.safe_load(saved)
        if isinstance(saved, dict):
            pipeline_edits.record(before, saved.get("pipelines"))
    except Exception:
        # The edit time is display metadata; a saved configuration stays saved.
        logger.warning("Unable to record pipeline edit times")


@router.get("/pipelines")
async def list_pipeline_edits():
    """Configured pipelines with the UTC time each was last saved here; null when never saved through the Admin UI."""
    from services.config_actor import run_actor_io
    return await run_actor_io(_pipeline_edit_list)


def _pipeline_edit_list():
    from services import pipeline_edits
    pipelines = _read_merged_config_dict().get("pipelines")
    try:
        edits = pipeline_edits.read()
    except Exception:
        edits = {}
    return {"pipelines": [{"name": name, "updated_at": edits.get(name)}
                          for name in (pipelines if isinstance(pipelines, dict) else {})]}


@router.post("/yaml")
async def update_yaml_config(update: ConfigUpdate):
    try:
        with collect_receipt() as receipt:
            if update.repair_revision is None:
                options = {name: getattr(update, name) for name in
                           ("preserve_agent_text", "form_save", "mcp_servers_switched_on", "mcp_switched_on")
                           if getattr(update, name)}
                if "caller_policy_base" in update.model_fields_set:
                    options["caller_policy_base"] = update.caller_policy_base
                result = await asyncio.to_thread(_save_editor_config, update.content, **options)
            else:
                result = await asyncio.to_thread(_repair_editor_override, update.content, update.repair_revision)
            result = await reconcile_apply_result_with_engine_state(result)
        return attach_receipt(result, receipt)
    except AgentReferenceError as exc:
        return exc.response()
    except HTTPException:
        raise
    except yaml.YAMLError as exc:
        raise _yaml_input_error(exc) from None
    except Exception:
        logger.warning("Unable to save config YAML")
        raise HTTPException(500, "Unable to save configuration") from None


@router.get("/state")
async def agent_text_state(section: str):
    """Return persisted ownership for editable Admin forms, including pending engine changes."""
    if section != "deprecations":
        raise HTTPException(400, "Unknown configuration section.")
    from migrations.m4_agent_text import read_agent_text_state
    result = await asyncio.to_thread(read_agent_text_state)
    if result.get("status") == "unavailable":
        raise HTTPException(503, "Agent text usage is temporarily unavailable.")
    return result


@router.get("/yaml")
async def get_yaml_config():
    from services.config_actor import run_actor_io
    return await run_actor_io(_get_yaml_config)


def _get_yaml_config():
    if not os.path.exists(settings.CONFIG_PATH):
        raise HTTPException(404, "Config file not found")
    try:
        merged = _read_merged_config_dict()
        content = yaml.safe_dump(public_config(merged, raw=True), sort_keys=False, allow_unicode=True)
        return {"content": content}
    except (HTTPException, ValueError, yaml.YAMLError) as exc:
        with _CONFIG_UPDATE_LOCK:
            repair = _override_repair_snapshot()
        if repair:
            raise HTTPException(400, repair[2]) from None
        if isinstance(exc, HTTPException):
            raise
        raise _yaml_input_error(exc) from None
    except Exception:
        logger.warning("Unable to read config YAML")
        raise HTTPException(500, "Failed to read config YAML") from None


def _credential_env_references() -> set[str] | None:
    try:
        return _read_credential_env_references()
    except (HTTPException, OSError, ValueError, yaml.YAMLError, sqlite3.Error, RecursionError):
        # A damaged store can hide an arbitrarily named credential selector.
        return None


def _read_credential_env_references() -> set[str]:
    """Include operator-named credential sources as well as conventional env names."""
    document = _read_merged_config_dict()
    references = {name for sources in credential_references(document).values()
                  for kind, name in sources if kind == "env"}
    pending = [document]
    seen = set()
    while pending:
        item = pending.pop()
        if not isinstance(item, (dict, list)) or id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, list):
            pending.extend(item)
            continue
        for field, value in item.items():
            if isinstance(field, str) and isinstance(value, str) and is_secret_key(field):
                if field.endswith("_env"):
                    references.add(value)
                elif ref := _parse_api_key_reference(value):
                    references.add(ref[0])
            elif isinstance(value, (dict, list)):
                pending.append(value)

    # The optional VICIdial store owns operator-chosen password variable names.
    # A read must never create or initialize a database on a fresh install.
    db = Path(os.getenv("VICIDIAL_DB_PATH", "/app/data/operator/vicidial.db"))
    if db.is_file():
        from contextlib import closing
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            for (ref,) in conn.execute("SELECT password_env FROM vicidial_connections"):
                references.add(ref.removeprefix("${").removesuffix("}").split(":", 1)[0])
    return references


@router.get("/env")
async def get_env_config():
    from dotenv import dotenv_values

    try:
        # An alias in an ordinary setting may refer to a credential in .env or
        # the process environment. Operators edit its literal source text.
        values = dotenv_values(settings.ENV_PATH, interpolate=False)
        return redact_mapping({k: v for k, v in values.items() if v is not None}, _credential_env_references())
    except Exception:
        raise HTTPException(500, "Unable to read environment settings")


@router.post("/env")
async def update_env(env_data: Dict[str, Any]):
    """Patch supplied settings. An echoed presence marker always preserves its credential."""
    def save():
        with _CONFIG_UPDATE_LOCK:
            return _update_env_locked(env_data)
    with collect_receipt() as receipt:
        result = await asyncio.to_thread(save)
    return attach_receipt(result, receipt)


def _update_env_locked(env_data):
    from dotenv import dotenv_values

    try:
        references = _credential_env_references()
        path = Path(settings.ENV_PATH)
        existing_values = dotenv_values(path, interpolate=False)
        changes = {}
        for key, value in env_data.items():
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
                raise HTTPException(400, "Invalid environment variable name")
            private = is_secret_env_value(key, existing_values.get(key), references)
            if isinstance(value, dict) and private:
                if set(value) == {"set"} and type(value["set"]) is bool:
                    continue
            if value == "__DELETE__" and private:
                raise HTTPException(400, "Use JSON null to delete a credential")
            if value is not None and not isinstance(value, str):
                raise HTTPException(400, "Expected a string, null, or a secret presence marker")
            if value is not None and any(c in value for c in ("\n", "\r", "\0")):
                raise HTTPException(400, f"Control characters not allowed in value: {key}")
            changes[key] = value
        env_data = changes

        if any(key.startswith("AAVA_EXPORT_") for key in env_data):
            from src.core.call_export_worker import export_enabled, export_settings
            # Validate the effective file after all supplied edits, including
            # unchanged secret markers, replacements and explicit deletions.
            projected = {**dotenv_values(path), **{k: (None if v == "__DELETE__" else v) for k, v in env_data.items()}}
            try:
                export_settings(projected, require_url=export_enabled(projected))
            except ValueError:
                raise HTTPException(400, "Check the export database URL, table prefix and privacy settings") from None

        redaction_mode = env_data.get("CALL_HISTORY_TOOL_REDACTION_MODE")
        if redaction_mode not in (None, "__DELETE__"):
            normalized_mode = str(redaction_mode).strip().lower()
            if normalized_mode and normalized_mode not in CALL_HISTORY_TOOL_REDACTION_MODES:
                allowed = ", ".join(sorted(CALL_HISTORY_TOOL_REDACTION_MODES))
                raise HTTPException(
                    status_code=400,
                    detail=f"CALL_HISTORY_TOOL_REDACTION_MODE must be one of: {allowed}",
                )
            env_data["CALL_HISTORY_TOOL_REDACTION_MODE"] = normalized_mode

        # If file logging is enabled but no path is provided, default to the shared media volume.
        # This matches the UI recommendation and prevents "log to file" from silently falling back
        # to a non-writable working directory inside the container.
        try:
            log_to_file_raw = env_data.get("LOG_TO_FILE")
            log_to_file = str(log_to_file_raw or "").strip().lower()
            enabled = log_to_file in ("1", "true", "yes", "on")
            if enabled and not (str(env_data.get("LOG_FILE_PATH") or "").strip()):
                env_data["LOG_FILE_PATH"] = "/mnt/asterisk_media/ai-engine.log"
        except Exception:
            pass

        from services.config_actor import current_actor
        from services.env_writes import patch_env

        updates = {key: None if value == "__DELETE__" else value for key, value in env_data.items()}
        _, result = patch_env(updates, actor=current_actor(), summary="Environment settings updated",
                              backup=True, credential_names=updates.keys() if references is None else references)
        changed_keys = result.changed_keys
        apply_plan = result.apply_steps

        methods = {step["method"] for step in apply_plan}
        recommended_method = "recreate" if "recreate" in methods else "restart" if methods else "none"
        message = ("Environment saved. Restart impacted services to apply changes." if methods else
                   "Environment saved. No service action was recommended for this save.")
        if any(step["service"] == "admin_ui" for step in apply_plan):
            message += " (Restarting Admin UI will invalidate sessions if JWT_SECRET changed.)"

        return {
            "status": "success",
            "restart_required": bool(apply_plan),
            "recommended_apply_method": recommended_method,
            "apply_plan": apply_plan,
            "changed_keys": changed_keys,
            "message": message,
        }
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=500, detail="Unable to save environment settings")


@router.get("/env/status")
async def get_env_status():
    """
    Detect whether the running containers are out-of-sync with the project's `.env` file.

    This allows the UI to keep showing a correct "Apply Changes" plan even after a refresh,
    since `.env` edits persist but container environments only update on recreate/restart.
    """
    try:
        from dotenv import dotenv_values
    except Exception as e:
        raise HTTPException(status_code=500, detail="python-dotenv is required for env status") from e

    env_map = dotenv_values(settings.ENV_PATH) if os.path.exists(settings.ENV_PATH) else {}
    env_map = {k: str(v) for k, v in (env_map or {}).items() if k and v is not None}

    try:
        import docker  # type: ignore
        client = docker.from_env()
    except Exception as e:
        raise HTTPException(status_code=500, detail="Docker unavailable for env status")

    def _container_env(name: str) -> Dict[str, str]:
        try:
            c = client.containers.get(name)
            raw = (c.attrs.get("Config", {}) or {}).get("Env", []) or []
            out: Dict[str, str] = {}
            for item in raw:
                if not isinstance(item, str) or "=" not in item:
                    continue
                k, v = item.split("=", 1)
                out[str(k)] = str(v)
            return out
        except Exception:
            return {}

    def _diff_keys(*, desired: Dict[str, str], actual: Dict[str, str], key_pred) -> list[str]:
        keys = set()
        keys.update([k for k in desired.keys() if key_pred(k)])
        keys.update([k for k in actual.keys() if key_pred(k)])
        diffs = []
        for k in sorted(keys):
            want = str(desired.get(k, "") or "")
            got = str(actual.get(k, "") or "")
            if want != got:
                diffs.append(k)
        return diffs

    # Only compute drift for containers that are actually running.
    # Comparing .env against a non-existent container yields false drift for
    # every matching key (e.g. all LOCAL_* keys when local_ai_server is absent).
    running = _running_container_names()

    ai_env = _container_env("ai_engine") if "ai_engine" in running else {}
    local_env = _container_env("local_ai_server") if "local_ai_server" in running else {}
    admin_env = _container_env("admin_ui") if "admin_ui" in running else {}

    references = _credential_env_references()
    monitored = env_map.keys() if references is None else references
    drift_ai = _diff_keys(desired=env_map, actual=ai_env, key_pred=lambda key: key in monitored or _ai_engine_env_key(key)) if "ai_engine" in running else []
    drift_local = _diff_keys(desired=env_map, actual=local_env, key_pred=_local_ai_env_key) if "local_ai_server" in running else []
    drift_admin = _diff_keys(desired=env_map, actual=admin_env, key_pred=_admin_ui_env_key) if "admin_ui" in running else []

    apply_plan = []
    if drift_local:
        apply_plan.append({"service": "local_ai_server", "method": "recreate", "endpoint": "/api/system/containers/local_ai_server/restart"})
    if drift_ai:
        apply_plan.append({"service": "ai_engine", "method": "recreate", "endpoint": "/api/system/containers/ai_engine/restart"})
    if drift_admin:
        apply_plan.append({"service": "admin_ui", "method": "restart", "endpoint": "/api/system/containers/admin_ui/restart"})

    return {
        "pending_restart": bool(apply_plan),
        "apply_plan": apply_plan,
        "drift": {
            "ai_engine": drift_ai,
            "local_ai_server": drift_local,
            "admin_ui": drift_admin,
        },
    }


@router.get("/env/pending")
async def get_env_pending():
    """Name the saved .env variables each running container was not started with. Never returns values."""
    return await asyncio.to_thread(_env_pending)


def _env_pending():
    import hashlib
    from datetime import datetime, timezone
    from dotenv import dotenv_values
    from api.system import _find_compose_service_container

    try:
        raw = dotenv_values(settings.ENV_PATH, interpolate=False)
        saved = {k: str(v) for k, v in dotenv_values(settings.ENV_PATH).items() if k and v is not None}
    except Exception:
        raise HTTPException(503, "Saved environment could not be read")
    references = _credential_env_references()
    monitored = saved.keys() if references is None else references
    consumes = {
        "ai_engine": lambda key: key in monitored or _ai_engine_env_key(key),
        "local_ai_server": _local_ai_env_key,
        "admin_ui": _admin_ui_env_key,
    }
    digest = lambda value: hashlib.sha256(value.encode()).digest()
    found, unknown, restart = {}, [], []
    try:
        import docker  # type: ignore
        client = docker.from_env()
    except Exception:
        client = None
    for service, predicate in consumes.items():
        container = _find_compose_service_container(client, service) if client else None
        if container is None or getattr(container, "status", None) != "running":
            unknown.append(service)
            continue
        running = dict(item.split("=", 1) for item in (container.attrs.get("Config") or {}).get("Env") or []
                       if isinstance(item, str) and "=" in item)
        for key in sorted(k for k in saved.keys() | running.keys() if predicate(k)):
            if key not in running:
                change = "added"
            elif key not in saved:
                change = "removed"
            elif digest(saved[key]) != digest(running[key]):
                change = "changed"
            else:
                continue
            entry = found.setdefault(key, {
                "name": key, "containers": [], "change": change,
                "secret": is_secret_env_value(key, raw.get(key) or "", references),
            })
            entry["containers"].append(service)
            if entry["change"] != change:
                entry["change"] = "changed"
            if service not in restart:
                restart.append(service)
    variables = [found[key] for key in sorted(found)]
    return {
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "pending": bool(variables),
        "count": len(variables),
        "variables": variables,
        "containers_to_restart": restart,
        "unknown_containers": unknown,
    }

@router.get("/vad/resolved")
async def get_vad_resolved():
    """What the saved VAD mode and barge-in policy resolve to for each configured engine."""
    return await asyncio.to_thread(_vad_resolved)


def _active_agent_extras():
    from services.agent_writes import _agent_reader

    with _agent_reader() as db:
        if db is None:
            return []
        return [(row["slug"], row["extra_json"])
                for row in db.execute("SELECT slug,extra_json FROM agents WHERE is_active=1 ORDER BY slug")]


def _vad_resolved():
    from src.config import BargeInConfig, VADConfig
    from src.config.provider_instances import FULL_AGENT_KINDS, provider_kind

    merged = _read_merged_config_dict()
    vad = VADConfig.model_validate(merged.get("vad") or {})
    barge = BargeInConfig.model_validate(merged.get("barge_in") or {})
    # Same precedence as the engine: legacy use_provider_vad upgrades Auto to provider.
    mode = "provider" if vad.vad_mode == "auto" and vad.use_provider_vad else vad.vad_mode

    engines = []
    for key, block in (merged.get("providers") or {}).items():
        kind = provider_kind(key, block)
        if kind in FULL_AGENT_KINDS and (not isinstance(block, dict) or block.get("enabled") is not False):
            engines.append((key, kind, "full_agent"))
    engines += [(name, None, "pipeline") for name in (merged.get("pipelines") or {})]

    allow = set(barge.provider_fallback_providers or [])
    overrides = barge.provider_fallback_min_ms_by_provider or {}
    vad_rows, barge_rows = [], []
    for name, kind, engine_kind in engines:
        # Auto skips local VAD only for providers declaring native VAD, barge-in and
        # echo cancellation (engine `_should_use_local_vad`); no shipped provider declares AEC.
        vad_rows.append({"engine": name, "kind": engine_kind,
                         "resolves_to": "provider_vad" if mode == "provider" else "local_vad"})
        handling, after = "engine", None
        if engine_kind == "full_agent" and kind != "local":
            handling = "provider"
            if barge.enabled and barge.provider_fallback_enabled and (not allow or name in allow or kind in allow):
                handling = "provider_with_engine_fallback"
                scoped = name in overrides or kind in overrides
                after = max(40 if scoped else 1, int(overrides.get(name, overrides.get(kind, barge.min_ms))))
        barge_rows.append({"engine": name, "kind": engine_kind, "handling": handling, "fallback_after_ms": after})

    try:
        agents = _active_agent_extras()
    except Exception:
        logger.debug("Agent inactivity overrides unavailable", exc_info=True)
        inactivity = None
    else:
        overridden = []
        for slug, extra in agents:
            try:
                parsed = json.loads(extra or "{}")
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict) and isinstance(parsed.get("no_input"), dict) and parsed["no_input"]:
                overridden.append(slug)
        inactivity = {"count": len(overridden), "total_agents": len(agents), "agents": overridden}

    return {
        "transport": merged.get("audio_transport") or "externalmedia",
        "vad_mode": mode,
        "vad_resolved": vad_rows,
        "barge_in_resolved": barge_rows,
        "inactivity_overrides": inactivity,
    }


class ProviderTestRequest(BaseModel):
    name: str
    config: Dict[str, Any]

class _LocalAIAuthenticationError(RuntimeError):
    pass

class SmtpTestRequest(BaseModel):
    to_email: str
    from_email: Optional[str] = None
    subject: Optional[str] = None
    text: Optional[str] = None
    # Optional overrides (when testing unsaved UI form values).
    smtp_host: Optional[str] = None
    smtp_port: Optional[Union[int, str]] = None
    smtp_username: Optional[str] = None
    smtp_password: Optional[str] = None
    smtp_tls_mode: Optional[str] = None  # starttls | smtps | none
    smtp_tls_verify: Optional[Union[bool, str]] = None
    smtp_timeout_seconds: Optional[Union[float, str]] = None

@router.post("/providers/test")
async def test_provider_connection(request: ProviderTestRequest):
    """Test connection to a provider based on its configuration"""
    from services.checklist import note_http_verification
    try:
        import httpx
        import os
        
        marker_input = has_markers(request.config)
        draft = {"providers": {request.name: request.config}}
        if marker_input or credential_references(draft):
            if not os.path.isfile(settings.CONFIG_PATH):
                return {"success": False, "message": "Restore the saved configuration before verifying its credential sources."}
            current = _read_merged_config_dict()
            saved = (current.get("providers") or {}).get(request.name)
            try:
                resolved = restore_config(draft, current)["providers"][request.name]
            except CredentialDestinationError as exc:
                return {"success": False, "message": exc.public_message}
            except ValueError:
                return {"success": False, "message": "Reload the provider's saved configuration and retry."}
            # Untrusted form changes may alter both the destination and the
            # provider branch performing the probe. Bind stored inputs to the
            # complete saved instance before sending its credential.
            if marker_input and (not isinstance(saved, dict) or not _same(resolved, saved)):
                return {"success": False, "message": "Save provider changes before testing with a stored credential."}
            request = request.model_copy(update={"config": resolved})

        # Helper to read API keys from .env file
        def get_env_key(key_name: str) -> str:
            """Read API key from .env file"""
            if os.path.exists(settings.ENV_PATH):
                with open(settings.ENV_PATH, 'r') as f:
                    for line in f:
                        line = line.strip()
                        if line.startswith(f"{key_name}="):
                            value = line.split('=', 1)[1].strip()
                            # Strip surrounding single or double quotes (common .env convention)
                            if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                                value = value[1:-1]
                            return value
            return ''
        
        # Helper to substitute environment variables in config values
        def substitute_env_vars(item):
            if isinstance(item, dict):
                return {k: substitute_env_vars(v) for k, v in item.items()}
            elif isinstance(item, list):
                return [substitute_env_vars(i) for i in item]
            elif isinstance(item, str):
                def replace(var_name, operator, default_value, original):
                    # Check .env file FIRST - this has the latest values from UI edits
                    # The Admin UI container's os.environ may be stale (from container start)
                    val = get_env_key(var_name)
                    if val:
                        return val
                    # Fall back to os.environ (for vars not in .env or set at container start)
                    val = os.getenv(var_name)
                    if val is not None and val != "":
                        return val
                    # Then check if we have a default value
                    if operator is not None:
                        return default_value
                    # If neither, return empty string (standard shell behavior)
                    return ""

                return substitute_braced_env_vars(item, replace)
            return item

        # Apply substitution to the config
        provider_config = substitute_env_vars(request.config)
        provider_name = request.name.lower()
        provider_type = str(provider_config.get('type') or '').strip().lower()
        if not provider_type:
            # Preserve exact legacy modular keys; do not infer from arbitrary
            # substrings in operator-chosen instance names.
            legacy_kinds = {
                'openai_llm': 'openai', 'openai_stt': 'openai', 'openai_tts': 'openai',
                'groq_llm': 'openai', 'groq_stt': 'groq', 'groq_tts': 'groq',
                'telnyx': 'telnyx', 'telnyx_llm': 'telnyx',
                'telenyx': 'telenyx', 'telenyx_llm': 'telenyx',
                'minimax': 'minimax', 'minimax_llm': 'minimax',
            }
            provider_type = legacy_kinds.get(provider_name, '')
            if provider_type:
                provider_config['type'] = provider_type
            if provider_name == 'groq_llm' and not (provider_config.get('chat_base_url') or provider_config.get('base_url')):
                provider_config['chat_base_url'] = 'https://api.groq.com/openai/v1'
        # Explicit modular types take precedence over names and full-agent
        # leftover fields. Test the submitted form, not the persisted provider.
        if provider_type in MODULAR_HTTP_KINDS:
            # Let the scoped resolver interpret the original whole-key reference.
            # The legacy form substituter treats ':-'/':=' defaults differently.
            provider_config['api_key'] = request.config.get('api_key')
            api_key = _modular_validation_key(
                provider_name, provider_config,
                lambda name: get_env_key(name) or os.getenv(name, ''),
            )
            return await test_modular_provider(
                provider_name, provider_config, api_key,
                exercise_chat=provider_type in ('telnyx', 'telenyx'),
            )
        # Saved provider instances may keep credentials in owner-only files.
        # Resolve the key in memory for this verification request without ever
        # returning it to the browser or writing it back into YAML.
        if provider_config.get("api_key_file") or provider_config.get("api_key_env"):
            try:
                helpers = _provider_instances_module()
                kind = str(provider_config.get("type") or provider_name.rsplit("_llm", 1)[0]).lower()
                resolved_key = helpers["resolve_secret_value"](
                    provider_config,
                    file_field="api_key_file",
                    env_field="api_key_env",
                    inline_field="api_key",
                    legacy_env_names=_provider_legacy_api_key_env_names(provider_name, kind),
                )
                if resolved_key:
                    provider_config["api_key"] = resolved_key
            except Exception:
                logger.warning("Provider connection test could not resolve managed API key")
        
        provider_type = str(provider_config.get('type') or '').lower()

        # ============================================================
        # LOCAL PROVIDER - test connection to local_ai_server
        # ============================================================
        if 'local' in provider_name or provider_config.get('type') == 'local':
            import websockets
            import json
            
            # Get WebSocket URL from either base_url or ws_url
            ws_url = provider_config.get('base_url') or provider_config.get('ws_url') or 'ws://127.0.0.1:8765'
            # Handle env var format
            if '${' in ws_url:
                ws_url = 'ws://127.0.0.1:8765'  # Default fallback

            auth_token = str(
                provider_config.get("auth_token")
                or get_env_key("LOCAL_WS_AUTH_TOKEN")
                or os.getenv("LOCAL_WS_AUTH_TOKEN")
                or ""
            ).strip()
            
            try:
                def _fallback_ws_url(url: str) -> str:
                    """
                    In host-networked deployments, `local_ai_server` DNS does not resolve because it is not
                    a Docker bridge network hostname. Fall back to localhost for best compatibility.
                    """
                    try:
                        parsed = urlsplit(url)
                        if parsed.hostname == "local_ai_server":
                            userinfo, separator, host_port = parsed.netloc.rpartition("@")
                            _, colon, port = host_port.partition(":")
                            authority = userinfo + separator + "127.0.0.1" + colon + port
                            return parsed._replace(netloc=authority).geturl()
                    except ValueError:
                        pass
                    return url

                async def _try_connect(url: str):
                    class NoRedirect(websockets.connect):
                        def process_redirect(self, exc):
                            return exc

                    async with NoRedirect(url, open_timeout=5.0, proxy=None) as ws:
                        if auth_token:
                            await ws.send(json.dumps({"type": "auth", "auth_token": auth_token}))
                            response = await asyncio.wait_for(ws.recv(), timeout=5.0)
                            auth_response = json.loads(response)
                            if (
                                auth_response.get("type") != "auth_response"
                                or auth_response.get("status") != "ok"
                            ):
                                raise _LocalAIAuthenticationError(
                                    "Local AI Server authentication failed"
                                )

                        # Send status request to check models
                        await ws.send(json.dumps({"type": "status"}))
                        response = await asyncio.wait_for(ws.recv(), timeout=5.0)
                        data = json.loads(response)
                        return data

                try:
                    data = await _try_connect(ws_url)
                except _LocalAIAuthenticationError:
                    raise
                except Exception as e:
                    alt = _fallback_ws_url(ws_url)
                    if alt != ws_url:
                        data = await _try_connect(alt)
                    else:
                        raise e

                if data.get("type") == "status_response" and data.get("status") == "ok":
                    models = data.get("models", {})
                    stt_loaded = models.get("stt", {}).get("loaded", False)
                    llm_loaded = models.get("llm", {}).get("loaded", False)
                    tts_loaded = models.get("tts", {}).get("loaded", False)

                    declared_capabilities = provider_config.get("capabilities") or []
                    if isinstance(declared_capabilities, str):
                        declared_capabilities = [declared_capabilities]
                    loaded_by_capability = {
                        "stt": stt_loaded,
                        "llm": llm_loaded,
                        "tts": tts_loaded,
                    }
                    required_capabilities = {
                        str(capability).strip().lower()
                        for capability in declared_capabilities
                        if str(capability).strip().lower() in loaded_by_capability
                    }
                    if not required_capabilities:
                        required_capabilities = set(loaded_by_capability)

                    provider_ready = all(
                        loaded_by_capability[capability]
                        for capability in required_capabilities
                    )
                    status_parts = [
                        f"{name.upper()}: {'loaded' if loaded else 'not loaded'}"
                        for name, loaded in loaded_by_capability.items()
                    ]
                    return {
                        "success": provider_ready,
                        "message": f"Local AI Server connected. {' | '.join(status_parts)}",
                    }
                return {"success": False, "message": "Local AI Server responded but status invalid"}
            except Exception as e:
                logger.debug("Local AI Server validation failed")
                return {"success": False, "message": "Cannot connect to Local AI Server. Check its URL and authentication settings."}
        
        # ============================================================
        # FISH AUDIO TTS - perform a minimal real synthesis. A key-only model
        # listing can succeed even when the configured model returns 402 for
        # missing credit or entitlement. A loopback-only exception supports
        # the bundled mock; bearer credentials never reach arbitrary hosts.
        # ============================================================
        if provider_type == 'fishaudio':
            api_key = (
                str(provider_config.get('api_key') or '').strip()
                or get_env_key('FISH_AUDIO_API_KEY')
                or os.getenv('FISH_AUDIO_API_KEY')
                or ''
            )
            if not api_key:
                return {"success": False, "message": "Fish Audio API key is not configured"}
            reference_id = str(provider_config.get('reference_id') or '').strip()
            if not reference_id:
                return {"success": False, "message": "Fish Audio reference ID is not configured"}
            model = str(provider_config.get('model') or 's2.1-pro').strip()
            try:
                tts_url = fish_audio_synthesis_test_url(
                    str(provider_config.get('base_url') or 'https://api.fish.audio/v1')
                )
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=False) as client:
                    response = await client.post(
                        tts_url,
                        headers={
                            "Authorization": f"Bearer {api_key}",
                            "Content-Type": "application/json",
                            "model": model,
                        },
                        json={
                            "text": "Connection test.",
                            "reference_id": reference_id,
                            "format": "pcm",
                            "sample_rate": 8000,
                            "latency": "low",
                            "chunk_length": 200,
                            "normalize": True,
                            "temperature": 0.7,
                            "top_p": 0.7,
                        },
                    )
                if response.status_code == 200 and response.content:
                    return {"success": True, "message": "Fish Audio synthesis verified"}
                if response.status_code == 200:
                    return {"success": False, "message": "Fish Audio returned no audio"}
                if response.status_code == 401:
                    return {"success": False, "message": "Invalid Fish Audio API key (401)"}
                if response.status_code == 402:
                    return {
                        "success": False,
                        "message": "Fish Audio rejected synthesis (402): check model access or account credit",
                    }
                return {
                    "success": False,
                    "message": f"Fish Audio synthesis failed: HTTP {response.status_code}",
                }
            except Exception:
                logger.debug("Fish Audio provider validation failed", exc_info=True)
                return {
                    "success": False,
                    "message": "Cannot connect to the configured Fish Audio endpoint",
                }

        # ============================================================
        # ELEVENLABS AGENT - check before other providers
        # ============================================================
        if 'elevenlabs' in provider_name or 'agent_id' in provider_config:
            api_key = get_env_key('ELEVENLABS_API_KEY')
            if not api_key:
                return {"success": False, "message": "ELEVENLABS_API_KEY not set in .env file"}
            
            async with httpx.AsyncClient() as client:
                # Use /v1/voices endpoint for validation (works with all API key types)
                response = await client.get(
                    "https://api.elevenlabs.io/v1/voices",
                    headers={"xi-api-key": api_key, "Accept": "application/json"},
                    timeout=10.0
                )
                await note_http_verification("elevenlabs", api_key, response.status_code, authenticated=False)
                if response.status_code == 200:
                    data = response.json()
                    voice_count = len(data.get('voices', []))
                    return {"success": True, "message": f"Connected to ElevenLabs ({voice_count} voices available)"}
                return {"success": False, "message": f"ElevenLabs API error: HTTP {response.status_code}"}
        
        # ============================================================
        # OPENAI REALTIME
        # ============================================================
        if 'realtime_base_url' in provider_config or 'turn_detection' in provider_config:
            # OpenAI Realtime
            api_key = get_env_key('OPENAI_API_KEY')
            if not api_key:
                return {"success": False, "message": "OPENAI_API_KEY not set in .env file"}
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    "https://api.openai.com/v1/models",
                    headers={"Authorization": f"Bearer {api_key}"},
                    timeout=10.0
                )
                await note_http_verification("openai",api_key,response.status_code)
                if response.status_code == 200:
                    return {"success": True, "message": f"Connected to OpenAI (HTTP {response.status_code})"}
                return {"success": False, "message": f"OpenAI API error: HTTP {response.status_code}"}

        elif 'google_live' in provider_config or ('llm_model' in provider_config and 'gemini' in provider_config.get('llm_model', '')):
            # Google Live
            api_key = provider_config.get('api_key') or get_env_key('GOOGLE_API_KEY')
            if not api_key:
                return {"success": False, "message": "No Google API key configured (checked api_key_file/api_key_env and GOOGLE_API_KEY in .env)"}
            async with httpx.AsyncClient() as client:
                response = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": api_key},
                    timeout=10.0
                )
                await note_http_verification("google",api_key,response.status_code)
                if response.status_code == 200:
                    return {"success": True, "message": f"Connected to Google API (HTTP {response.status_code})"}
                return {"success": False, "message": f"Google API error: HTTP {response.status_code}"}
                
        elif 'ws_url' in provider_config:
            # Local provider (WebSocket)
            ws_url = provider_config.get('ws_url', '')
            if not ws_url:
                 return {"success": False, "message": "No WebSocket URL provided"}
            
            try:
                import websockets
                # Try connecting to the WebSocket
                async with websockets.connect(ws_url, open_timeout=5.0, proxy=None) as ws:
                    await ws.close()
                return {"success": True, "message": "Local AI server is reachable via WebSocket"}
            except ImportError:
                 return {"success": False, "message": "websockets library not installed"}
            except Exception as e:
                # If local-ai-server is on host network, ensure we use host.docker.internal or host networking properties
                return {"success": False, "message": "Cannot reach local AI server. Check its URL."}
        
        # ============================================================
        # OLLAMA - Self-hosted LLM
        # ============================================================
        if 'ollama' in provider_name or provider_config.get('type') == 'ollama':
            from services.admin_destinations import ollama_tags, ProviderValidationError
            try:
                status, models = await ollama_tags(provider_config.get("base_url", "http://localhost:11434"))
                if status == 200:
                    return {"success": True, "message": f"Connected to Ollama! Found {len(models)} models."}
                return {"success": False, "message": f"Ollama returned status {status}"}
            except ProviderValidationError:
                return {"success": False, "message": "Check the service hostname, port and scheme. Public endpoints require verified HTTPS."}
            except Exception:
                return {"success": False, "message": "Ollama connection failed. Check the configured URL."}

        elif 'model' in provider_config or 'stt_model' in provider_config or 'chat_model' in provider_config or 'tts_model' in provider_config:
            # Check if it's Deepgram or OpenAI standard
            # Deepgram often has 'deepgram' in name or model names like 'nova'
            if provider_config.get('model', '').startswith('nova') or 'deepgram' in provider_name.lower():
                # Deepgram
                api_key = get_env_key('DEEPGRAM_API_KEY')
                if not api_key:
                    return {"success": False, "message": "DEEPGRAM_API_KEY not set in .env file"}
                async with httpx.AsyncClient() as client:
                    response = await client.get(
                        "https://api.deepgram.com/v1/projects",
                        headers={"Authorization": f"Token {api_key}"},
                        timeout=10.0
                    )
                    await note_http_verification("deepgram",api_key,response.status_code)
                    if response.status_code == 200:
                        return {"success": True, "message": f"Connected to Deepgram (HTTP {response.status_code})"}
                    return {"success": False, "message": f"Deepgram API error: HTTP {response.status_code}"}
            else:
                # OpenAI Standard or Generic
                # Try OpenAI first
                api_key = get_env_key('OPENAI_API_KEY')
                if api_key:
                   async with httpx.AsyncClient() as client:
                        try:
                            response = await client.get(
                                "https://api.openai.com/v1/models",
                                headers={"Authorization": f"Bearer {api_key}"},
                                timeout=5.0
                            )
                            await note_http_verification("openai",api_key,response.status_code)
                            if response.status_code == 200:
                                return {"success": True, "message": f"Connected to OpenAI (HTTP {response.status_code})"}
                        except:
                            pass
                
                # If we are here, it might be a local provider using 'model' key (e.g. local_tts)
                # but without ws_url? Usually local providers have ws_url. 
                # If it's pure local without WS (e.g. wrapper), assume success if file paths exist?
                return {"success": True, "message": "Provider configuration valid (No specific connection test available)"}
        
        # ============================================================
        # AZURE SPEECH SERVICE (STT / TTS)
        # ============================================================
        if provider_config.get('type') == 'azure' or 'azure' in provider_name:
            api_key = get_env_key('AZURE_SPEECH_KEY') or os.getenv('AZURE_SPEECH_KEY') or ''
            if not api_key:
                return {"success": False, "message": "AZURE_SPEECH_KEY not set in .env file"}
            region = provider_config.get('region', 'eastus')
            # Validate region to prevent SSRF via crafted region values
            import re
            _azure_region_re = re.compile(r"^[a-z][a-z0-9-]{0,48}[a-z0-9]$")
            region = str(region).strip().lower()
            if not region or not _azure_region_re.match(region):
                return {"success": False, "message": "Invalid Azure region. Use a lowercase alphanumeric region such as eastus."}
            # Hit the token endpoint — a 200 or 400 response proves the key is recognized
            token_url = f"https://{region}.api.cognitive.microsoft.com/sts/v1.0/issueToken"
            try:
                async with httpx.AsyncClient() as client:
                    response = await client.post(
                        token_url,
                        headers={"Ocp-Apim-Subscription-Key": api_key},
                        timeout=10.0,
                    )
                    if response.status_code == 200:
                        capabilities = provider_config.get('capabilities', [])
                        cap_str = '/'.join(str(c).upper() for c in capabilities) if capabilities else 'Speech'
                        return {"success": True, "message": f"Connected to Azure Speech Service ({region}). {cap_str} key valid."}
                    if response.status_code == 401:
                        return {"success": False, "message": "Invalid AZURE_SPEECH_KEY (401 Unauthorized)"}
                    return {"success": False, "message": f"Azure Speech API returned HTTP {response.status_code} for region '{region}'"}
            except Exception as e:
                logger.debug("Azure Speech provider validation failed", error=str(e), exc_info=True)
                return {"success": False, "message": f"Cannot connect to Azure Speech Service at region '{region}' (see server logs)"}

        return {"success": False, "message": "Unknown provider type - cannot test"}
        
    except httpx.TimeoutException:
        return {"success": False, "message": "Connection timeout"}
    except Exception as e:
        return {"success": False, "message": "Provider test failed. Check the saved connection settings."}

class BackupExportRequest(BaseModel):
    password: SecretStr


_AGENTS_EXPORT_TIMEOUT_SECONDS = 30


@contextmanager
def _snapshot_agents_for_export():
    """Keep the private standalone snapshot alive only while the archive reads it."""
    with ExitStack() as resources:
        try:
            from services import archive_privacy
            path = os.getenv("AGENTS_DB_PATH", "/app/data/operator/agents.db")
            archive_privacy.allowed_source(path)
            try:
                mode = os.stat(path).st_mode
            except FileNotFoundError:
                try:
                    os.lstat(path)
                except FileNotFoundError:
                    mode = None
                else:
                    raise RuntimeError("Agents database target is unavailable") from None
            name = None
            if mode is not None:
                if not stat.S_ISREG(mode):
                    raise RuntimeError("Agents database is not a regular file")
                deadline = time.monotonic() + _AGENTS_EXPORT_TIMEOUT_SECONDS

                def progress(*_):
                    if time.monotonic() > deadline:
                        raise TimeoutError("Agents snapshot exceeded its backup deadline")

                uri = Path(path).resolve().as_uri() + "?mode=ro"
                source = resources.enter_context(closing(sqlite3.connect(uri, uri=True, timeout=5)))
                directory = resources.enter_context(tempfile.TemporaryDirectory(prefix="ava-agents-export-"))
                with tempfile.NamedTemporaryFile(dir=directory, suffix=".db", delete=False) as temporary:
                    name = temporary.name
                with closing(sqlite3.connect(name)) as target:
                    source.backup(target, pages=128, progress=progress, sleep=0.01)
                    if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                        raise RuntimeError("Agents snapshot integrity check failed")
                    tables = {row[0] for row in target.execute("SELECT name FROM sqlite_schema WHERE type='table'") if not row[0].startswith("sqlite_")}
                    if "agents" not in tables or tables - {"agents", "schema_migrations"}:
                        raise ValueError("Unexpected agent database schema")
                    target.execute("SELECT 1 FROM agents LIMIT 1")
                    target.execute("PRAGMA journal_mode=DELETE")
        except Exception:
            logger.warning("config_export failed stage=agents_snapshot")
            raise HTTPException(
                503,
                detail={"code": "agents_snapshot_failed", "message": "The Agents database could not be backed up. Check database access and integrity, then retry. No backup was created."},
                headers={"Cache-Control": "no-store", "X-AVA-Agents-Snapshot": "failed"},
            ) from None
        yield name


@router.get("/export", include_in_schema=False)
async def retired_export():
    # The frontend SPA otherwise intercepts unmatched GETs with a 404.
    raise HTTPException(405, "Use POST to export a backup.", headers={"Allow": "POST"})


@router.get("/export/knowledge-summary")
@policy(ADMIN)
def knowledge_export_summary(response: Response):
    from services import knowledge_backup
    response.headers["Cache-Control"] = "no-store"
    try:
        return knowledge_backup.summary()
    except (OSError, ValueError):
        raise HTTPException(409, "The knowledge vault is unavailable. Review its mount and retry.") from None


def _build_configuration_export(include_secrets: bool, include_knowledge: bool = True) -> tuple[io.BytesIO, str, str]:
    from services import archive_privacy
    import zipfile
    from datetime import datetime

    with _snapshot_agents_for_export() as agents_snapshot:
        agents_status = "included" if agents_snapshot is not None else "absent"
        timestamp = datetime.utcnow().isoformat() + "Z"

        # Create ZIP in memory
        zip_buffer = io.BytesIO()

        with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zip_file:
            # Add YAML config (base + local override)
            if os.path.exists(settings.CONFIG_PATH):
                zip_file.write(archive_privacy.allowed_source(settings.CONFIG_PATH), 'ai-agent.yaml')
            if os.path.exists(settings.LOCAL_CONFIG_PATH):
                zip_file.write(archive_privacy.allowed_source(settings.LOCAL_CONFIG_PATH), 'ai-agent.local.yaml')

            # .env contains credentials — excluded by default; opt-in via include_secrets=true
            env_actually_included = include_secrets and os.path.exists(settings.ENV_PATH)
            if env_actually_included:
                zip_file.write(archive_privacy.allowed_source(settings.ENV_PATH), '.env')
            # The local WhatsApp service's credentials and instance key are needed for a restore.
            from services import whatsapp_service
            whatsapp_files = whatsapp_service.backup_files() if include_secrets else []
            for name, data in whatsapp_files:
                zip_file.writestr("whatsapp/" + name, data)

            if agents_snapshot is not None:
                zip_file.write(agents_snapshot, "operator/agents.db")

            from services import account_backup, knowledge_backup
            try:
                note_count = knowledge_backup.add_snapshot(zip_file) if include_knowledge else None
            except knowledge_backup.KnowledgeBackupLimit:
                raise HTTPException(413, "The knowledge vault exceeds the backup size or note limit.") from None
            except (OSError, ValueError):
                raise HTTPException(409, "The knowledge vault is unavailable or changed during export. Review Knowledge and retry.",
                                    headers={"X-AVA-Backup-Error": "knowledge_unavailable"}) from None
            knowledge_line = (f"Confidential business data: {note_count} Markdown notes and their folder order.\n"
                              if note_count is not None else "")
            if not include_knowledge:
                knowledge_line = "Knowledge vault excluded by request.\n"
            elif note_count is not None:
                knowledge_line += "Config import preserves your installed knowledge vault. See docs/knowledge-restore.md to restore these files.\n"
            if include_secrets:
                snapshot = account_backup.export_snapshot()
                zip_file.writestr(account_backup.MEMBER, snapshot)
                access_line = ("Included: named operator accounts, password hashes and scoped API token hashes. "
                               "Restoring replaces named accounts, ends their sessions and re-issues service credentials.\n")
            else:
                access_line = "Excluded: operator accounts and scoped API token hashes. Existing access is preserved on restore.\n"
            access_line += "Service tokens and their hashes are never archived. Service credentials are re-issued on an account restore.\n"
            # README explaining what is (and is not) included — three distinct cases:
            # (1) secrets requested and .env present  (2) requested but no .env on disk
            # (3) not requested (default).
            if env_actually_included:
                env_line = ".env REQUESTED — CONTAINS API KEYS/SECRETS\n"
            elif include_secrets:
                env_line = "Note: .env was requested (include_secrets=true) but no .env file was found on disk.\n"
            else:
                env_line = "Excluded by default: .env (pass include_secrets=true to include — the file contains credentials)\n"
            agents_line = (
                "Agents snapshot: included — operator/agents.db contains your agent configurations including prompts.\n"
                if agents_snapshot is not None else
                "Agents snapshot: absent — no Agents database was found at the configured location. Agent configurations are not included; verify the configured database path before relying on this export.\n"
            )
            readme = (
                "AVA configuration export\n"
                f"Created: {timestamp}\n\n"
                + "Included: " + ", ".join(zip_file.namelist()) + "\n"
                + env_line
                + agents_line
                + access_line + knowledge_line
                + ("Included: whatsapp/ (REQUESTED — the local WhatsApp service's credentials and instance key). "
                   "To restore, copy these files to data/whatsapp (mode 0700, files 0600) before starting the WhatsApp service. "
                   "The paired session is in the service's Docker volumes; without them, pair the number again.\n"
                   if whatsapp_files else "")
            )
            zip_file.writestr("EXPORT_README.txt", readme)

            # Add timestamp file
            zip_file.writestr('backup_info.txt',
                              f'Backup created: {timestamp}\n'
                              + agents_line)
            manifest = {
                "format_version": 1,
                "scope": "configuration",
                "created_at": timestamp,
                "files": zip_file.namelist() + ["export_manifest.json"],
                "agents": {"status": agents_status, "archive_path": "operator/agents.db" if agents_snapshot is not None else None},
                "env": {"requested": include_secrets, "included": env_actually_included},
            }
            zip_file.writestr("export_manifest.json", json.dumps(manifest, indent=2))
        
        with zipfile.ZipFile(zip_buffer) as ready:
            archive_privacy.check_members(ready)
            if account_backup.archive_contains_issued_secret(ready):
                raise HTTPException(409, "Remove copied AVA credentials from exportable configuration before downloading.")
        zip_buffer.seek(0)
    return zip_buffer, agents_status, f"config-backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"


@router.post("/export")
async def export_configuration(
    payload: BackupExportRequest,
    request: Request,
    include_secrets: bool = False,
    include_knowledge: bool = True,
    current_user: auth.UserInDB = Depends(auth.get_current_user),
):
    """Reauthenticate the signed-in operator before reading any backup contents."""
    await auth.verify_export_password(request, current_user, payload.password.get_secret_value())
    try:
        zip_buffer, agents_status, filename = await asyncio.to_thread(_build_configuration_export, include_secrets, include_knowledge)
        from fastapi.responses import StreamingResponse
        from services.config_actor import actor_from_user
        from services.config_writers import record_export
        await asyncio.to_thread(record_export, actor_from_user(current_user))
        actor = current_user.username.replace("\\", "\\\\").replace("\r", "\\r").replace("\n", "\\n")
        actor = "".join(char if char.isprintable() else ascii(char)[1:-1] for char in actor)
        logger.info("config_export actor=%s", actor)
        return StreamingResponse(
            zip_buffer, 
            media_type="application/zip",
            headers={"Cache-Control": "no-store", "X-AVA-Agents-Snapshot": agents_status,
                     "Content-Disposition": f"attachment; filename={filename}"}
        )
    except HTTPException:
        raise
    except Exception:
        logger.warning("config_export failed stage=archive")
        raise HTTPException(status_code=500, detail="Configuration export failed. Check server file access and retry. No backup was created.", headers={"Cache-Control": "no-store"}) from None


@router.post("/env/smtp/test")
async def test_smtp_settings(req: SmtpTestRequest):
    """
    Send a test email using SMTP_* settings from the project's .env file.

    This validates connectivity + auth using the *configured* SMTP settings (as saved by the UI),
    even before the ai_engine container is force-recreated to pick up env_file changes.
    """
    try:
        from dotenv import dotenv_values
    except Exception as e:
        raise HTTPException(status_code=500, detail="python-dotenv is required for SMTP test") from e

    if not (req.to_email or "").strip():
        raise HTTPException(status_code=400, detail="to_email is required")

    env_map = dotenv_values(settings.ENV_PATH) if os.path.exists(settings.ENV_PATH) else {}

    host = str((req.smtp_host if req.smtp_host is not None else (env_map or {}).get("SMTP_HOST")) or "").strip()
    if not host:
        raise HTTPException(status_code=400, detail="SMTP_HOST is not set (save it in .env or pass smtp_host)")

    tls_mode = str((req.smtp_tls_mode if req.smtp_tls_mode is not None else (env_map or {}).get("SMTP_TLS_MODE")) or "starttls").strip().lower()
    if tls_mode not in {"starttls", "smtps", "none"}:
        raise HTTPException(status_code=400, detail="SMTP_TLS_MODE must be starttls, smtps, or none")

    def smtp_port(value, mode):
        raw = str(value if value is not None else "").strip()
        try:
            return int(raw) if raw else (465 if mode == "smtps" else 587)
        except ValueError:
            raise HTTPException(400, "SMTP_PORT must be an integer") from None

    port = smtp_port(req.smtp_port if req.smtp_port is not None else env_map.get("SMTP_PORT"), tls_mode)

    username = str((req.smtp_username if req.smtp_username is not None else (env_map or {}).get("SMTP_USERNAME")) or "").strip() or None
    password = str((req.smtp_password if req.smtp_password is not None else (env_map or {}).get("SMTP_PASSWORD")) or "").strip() or None

    timeout_raw = str((req.smtp_timeout_seconds if req.smtp_timeout_seconds is not None else (env_map or {}).get("SMTP_TIMEOUT_SECONDS")) or "10").strip()
    try:
        timeout_s = float(timeout_raw or "10")
    except Exception:
        timeout_s = 10.0

    tls_verify_raw = req.smtp_tls_verify if req.smtp_tls_verify is not None else (env_map or {}).get("SMTP_TLS_VERIFY")
    if isinstance(tls_verify_raw, bool):
        tls_verify = tls_verify_raw
    else:
        tls_verify = str(tls_verify_raw or "true").strip().lower() in {"1", "true", "yes", "on"}
    if req.smtp_password is None and password:
        saved_mode = (env_map.get("SMTP_TLS_MODE") or "starttls").strip().lower()
        saved_port = smtp_port(env_map.get("SMTP_PORT"), saved_mode)
        saved_verify = (env_map.get("SMTP_TLS_VERIFY") or "true").strip().lower() in {"1", "true", "yes", "on"}
        if (
            host != (env_map.get("SMTP_HOST") or "").strip()
            or port != saved_port or tls_mode != saved_mode or tls_verify != saved_verify
            or username != ((env_map.get("SMTP_USERNAME") or "").strip() or None)
        ):
            raise HTTPException(400, "Enter the SMTP password for the changed connection settings.")
    context = ssl.create_default_context()
    if not tls_verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE

    from_email = (req.from_email or "").strip()
    if not from_email:
        # Best-effort default: many SMTP servers expect From to match the authenticated mailbox.
        from_email = (username or "test@localhost")

    subject = (req.subject or "").strip() or "Asterisk AI Voice Agent - SMTP Test"
    text = (req.text or "").strip() or (
        "This is a test email sent by the Admin UI to verify your SMTP settings.\n\n"
        "If you received this, SMTP is configured correctly."
    )

    msg = EmailMessage()
    msg["To"] = req.to_email.strip()
    msg["From"] = from_email
    msg["Subject"] = subject
    msg.set_content(text)

    def _send_sync() -> None:
        if tls_mode == "smtps":
            with smtplib.SMTP_SSL(host=host, port=port, timeout=timeout_s, context=context) as smtp:
                smtp.ehlo()
                if username and password:
                    smtp.login(username, password)
                smtp.send_message(msg, to_addrs=[req.to_email.strip()])
            return

        with smtplib.SMTP(host=host, port=port, timeout=timeout_s) as smtp:
            smtp.ehlo()
            if tls_mode == "starttls":
                smtp.starttls(context=context)
                smtp.ehlo()
            if username and password:
                smtp.login(username, password)
            smtp.send_message(msg, to_addrs=[req.to_email.strip()])

    try:
        await asyncio.to_thread(_send_sync)
        return {
            "success": True,
            "message": "Test email accepted by SMTP server",
            "host": host,
            "port": port,
            "tls_mode": tls_mode,
            "tls_verify": tls_verify,
        }
    except Exception:
        raise HTTPException(status_code=500, detail="SMTP test failed. Check connectivity and authentication settings.")

@router.get("/export-logs")
async def export_logs():
    """Deprecated compatibility export: bounded, sanitized system diagnostics."""
    from api.support import SystemBundleRequest, _system_bundle_sync

    return await asyncio.to_thread(
        _system_bundle_sync,
        SystemBundleRequest(),
        deprecated=True,
    )

@router.post("/import")
async def import_configuration(request: Request, file: UploadFile = File(...)):
    """Import configuration from a ZIP file"""
    try:
        import zipfile
        import io
        from services.config_actor import current_actor
        from services.config_writers import import_backup
        from services import account_backup

        content = await file.read()
        zip_buffer = io.BytesIO(content)
        if not zipfile.is_zipfile(zip_buffer):
            raise HTTPException(status_code=400, detail="Invalid file format. Must be a ZIP file.")
        with zipfile.ZipFile(zip_buffer) as archive:
            names = set(archive.namelist())
            yaml_name = next((n for n in ("ai-agent.local.yaml", "ai-agent.yaml") if n in names), None)
            accounts = None
            members = [entry for entry in archive.infolist() if entry.filename == account_backup.MEMBER]
            if members:
                password = (await request.form()).get('password')
                if not isinstance(password, str) or not password or len(password) > 1024:
                    raise HTTPException(401, 'Enter your current password to restore operator accounts.',
                                        headers={'X-AVA-Reauthentication': 'required'})
                user = await auth.get_current_user(request, await auth.oauth2_scheme(request))
                await auth.verify_session_password(request, user, password)
                if len(members) != 1 or members[0].file_size > account_backup.MAX_BYTES:
                    raise HTTPException(400, "Invalid operator account backup.")
                try:
                    accounts = account_backup.parse(archive.read(members[0]))
                    await asyncio.to_thread(account_backup.check_destination, accounts)
                except (account_backup.InvalidSnapshot, zipfile.BadZipFile, RuntimeError):
                    raise HTTPException(400, "Invalid operator account backup.") from None
            if not yaml_name and ".env" not in names and accounts is None:
                raise HTTPException(400, "ZIP must contain ai-agent.yaml, ai-agent.local.yaml, or .env")
            try:
                yaml_text = archive.read(yaml_name).decode() if yaml_name else None
                env_text = archive.read(".env").decode() if ".env" in names else None
            except UnicodeDecodeError:
                raise HTTPException(400, "Configuration files must be UTF-8 text") from None
        if accounts is None:
            await asyncio.to_thread(import_backup, yaml_text, env_text, actor=current_actor())
        else:
            await asyncio.to_thread(import_backup, yaml_text, env_text, actor=current_actor(), accounts=accounts)
        from migrations.m4_agent_text import run_pending
        ready = await asyncio.to_thread(run_pending)
        message = "Configuration imported successfully. The installed knowledge vault was preserved."
        if not ready:
            message += " Agent text upgrade is pending. Check configuration and Change History."
        try:
            warnings = await asyncio.to_thread(dangling_references)
        except HTTPException:
            warnings = []  # Import already committed; reference reporting is best effort.
        return {"success": True, "message": message, "knowledge_recovery": "/knowledge#restore",
                "warnings": warnings}
        
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(500, "Import failed. Check Change History for the recovery status.") from None


def update_yaml_provider_field(provider_name: str, field: str, value: Any) -> bool:
    """
    Update a single field in a provider's YAML config.

    This helper is used by model-management flows (local-ai sync).

    Reads the merged config (base + local), applies the change, validates,
    and writes the result to the LOCAL override file so the git-tracked
    base stays clean.
    """
    with _CONFIG_UPDATE_LOCK:
        return _update_yaml_provider_field_locked(provider_name, field, value)


def _update_yaml_provider_field_locked(
    provider_name: str,
    field: str,
    value: Any,
) -> bool:
    """Update one provider field while the shared config lock is held."""
    try:
        base_config = _read_base_config_dict()
        merged_config = _read_merged_config_dict()
        if not merged_config:
            return False

        providers = merged_config.get('providers')
        if not isinstance(providers, dict):
            providers = {}
        provider_block = providers.get(provider_name)
        if not isinstance(provider_block, dict):
            provider_block = {}

        if value is None:
            provider_block.pop(field, None)
        else:
            provider_block[field] = value

        providers[provider_name] = provider_block
        merged_config['providers'] = providers

        # Validate the fully-merged config, then persist only minimal local override
        # so base defaults can continue to evolve across releases.
        merged_content = yaml.dump(merged_config, default_flow_style=False, sort_keys=False)

        # Validate before writing
        _validate_ai_agent_config(merged_content)

        local_override = _compute_local_override(base_config, merged_config)
        content = yaml.dump(local_override, default_flow_style=False, sort_keys=False)

        # Write to LOCAL override file
        _write_local_config(content)

        return True
    except Exception as e:
        print(f"Error updating YAML provider field: {e}")
        return False


@router.get("/options/{provider_type}")

async def get_provider_options(provider_type: str):
    """Return the same verified catalog consumed by runtime and provider forms."""
    catalog = provider_catalog()
    provider = catalog["providers"].get(provider_type)
    if provider is None:
        return {"error": "Unknown provider type"}
    if provider_type == "local":
        return {"message": "Use /api/local-ai/models for dynamic local models"}
    def options(items):
        return [{**item, "name": item.get("label", item["id"])} for item in items]
    models = provider.get("models", {})
    voices = provider.get("voices", {})
    result = {
        "defaults": provider.get("defaults", {}),
        "verified_at": catalog["verified_at"],
        "model_options": {role: options(items) for role, items in models.items()},
    }
    if provider_type == "openai":
        result.update({f"{role}_models": options(models.get(role, [])) for role in ("stt", "llm", "tts")})
    else:
        roles = ("stt", "flux_stt") if provider_type == "deepgram" else tuple(models)
        result["models"] = options([item for role in roles for item in models.get(role, [])])
    if voices:
        result["voices"] = options([item for items in voices.values() for item in items])
    return result



# ─────────────────────────────────────────────────────────────────────────────
# Vertex AI Service Account JSON Management
# ─────────────────────────────────────────────────────────────────────────────

# Store in project secrets dir - Admin UI has write access, ai_engine mounts it
VERTEX_CREDENTIALS_PATH = "/app/project/secrets/gcp-service-account.json"


def _provider_instances_module():
    project_root = getattr(settings, "PROJECT_ROOT", None)
    if project_root and project_root not in sys.path:
        sys.path.insert(0, project_root)
    from src.config.provider_instances import (
        API_KEY_COMPATIBLE_KINDS,
        CREDENTIAL_NAME_TO_FIELD,
        FULL_AGENT_KINDS,
        MODULAR_LLM_KINDS,
        ProviderInstanceError,
        credential_provider_kind,
        provider_kind,
        resolve_secret_value,
        safe_secret_path,
        validate_provider_key,
        write_secret_file_bytes,
    )
    return {
        "api_key_kinds": API_KEY_COMPATIBLE_KINDS,
        "credential_fields": CREDENTIAL_NAME_TO_FIELD,
        "full_agent_kinds": FULL_AGENT_KINDS,
        "modular_llm_kinds": MODULAR_LLM_KINDS,
        "ProviderInstanceError": ProviderInstanceError,
        "credential_provider_kind": credential_provider_kind,
        "provider_kind": provider_kind,
        "resolve_secret_value": resolve_secret_value,
        "safe_secret_path": safe_secret_path,
        "validate_provider_key": validate_provider_key,
        "write_secret_file_bytes": write_secret_file_bytes,
    }


def _get_provider_block(provider_key: str) -> tuple[Dict[str, Any], Dict[str, Any], str]:
    helpers = _provider_instances_module()
    try:
        helpers["validate_provider_key"](provider_key)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    merged = _read_merged_config_dict()
    providers = merged.get("providers") if isinstance(merged.get("providers"), dict) else {}
    provider_cfg = providers.get(provider_key)
    if not isinstance(provider_cfg, dict):
        raise HTTPException(status_code=404, detail=f"Provider '{provider_key}' not found")
    kind = helpers["credential_provider_kind"](provider_key, provider_cfg)
    if kind is None:
        raise HTTPException(
            status_code=400,
            detail=f"Provider '{provider_key}' does not support managed credentials",
        )
    return merged, provider_cfg, kind


def _provider_secret_path(provider_key: str, credential_name: str) -> str:
    """Build a secrets-root-bounded path for a per-provider credential file.

    Delegates to :func:`src.config.provider_instances.safe_secret_path`
    which (a) re-validates ``provider_key`` against the strict allowlist
    and (b) re-checks that the realpath stays inside
    :data:`PROVIDER_SECRETS_ROOT`. CodeQL flags string interpolation of
    request data into file paths, even when the input has already been
    sanitized — routing every call through the central helper makes the
    validation local to every filesystem operation and removes the
    finding.
    """
    filename_map = {
        "api-key": "api-key",
        "agent-id": "agent-id",
        "vertex-json": "vertex-service-account.json",
    }
    if credential_name not in filename_map:
        raise HTTPException(status_code=400, detail="credential_name must be one of: api-key, agent-id, vertex-json")
    helpers = _provider_instances_module()
    try:
        return helpers["safe_secret_path"](
            provider_key,
            filename_map[credential_name],
            root=PROVIDER_SECRETS_ROOT,
        )
    except helpers["ProviderInstanceError"] as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _credential_allowed_for_kind(kind: str, credential_name: str) -> bool:
    helpers = _provider_instances_module()
    if credential_name == "api-key":
        return kind in helpers["api_key_kinds"]
    if credential_name == "agent-id":
        return kind == "elevenlabs_agent"
    if credential_name == "vertex-json":
        return kind == "google_live"
    return False


def _write_provider_secret(provider_key: str, credential_name: str, content: bytes) -> None:
    """Atomically write a per-instance provider credential to disk.

    Sinks take ``(provider_key, credential_name)`` rather than a path
    string so the only request-derived value entering the filesystem
    operation is the strictly-validated provider key (regex
    ``[A-Za-z0-9_.-]{1,64}``). The path is constructed locally from
    that validated key plus a constant filename lookup, eliminating
    the cross-function taint flow that CodeQL's CWE-022 query could
    not see through (PR #396 — replaces alerts 1704–1726 with a
    refactor instead of mid-flow sanitizers).

    Storing credentials in chmod-600 files under
    :data:`PROVIDER_SECRETS_ROOT` is the intentional design (see
    :doc:`docs/Multi-Instance-Full-Agent-Providers`): runtime providers
    need to read them to make API calls, and the env-vars-only
    alternative does not scale to multi-tenant deployments.

    Atomic write via per-writer unique ``.tmp`` sibling + ``os.replace``.
    The temp file is created with mode 0o600, so it is owner-only readable
    before content is written and before the rename.
    """
    import uuid

    helpers = _provider_instances_module()
    try:
        target_str = helpers["safe_secret_path"](
            provider_key,
            _credential_filename(credential_name),
            root=PROVIDER_SECRETS_ROOT,
        )
    except helpers["ProviderInstanceError"] as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    target = Path(target_str)
    target.parent.mkdir(parents=True, exist_ok=True)
    # Per-writer unique temp filename so two concurrent uploads /
    # migrations to the same credential can't clobber each other's
    # ``.tmp`` mid-write or race on ``os.replace`` (CodeRabbit on
    # PR #396).
    temp_path = target.with_name(
        f"{target.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    )
    try:
        # nosec B306: writing the credential to a chmod-600 file under
        # the secrets root is the intended storage layer for
        # per-instance API keys; see docstring above.
        helpers["write_secret_file_bytes"](str(temp_path), content)
        os.replace(temp_path, target)
    finally:
        try:
            if temp_path.exists():
                temp_path.unlink()
        except OSError:
            pass


_CREDENTIAL_FILENAME_MAP = {
    "api-key": "api-key",
    "agent-id": "agent-id",
    "vertex-json": "vertex-service-account.json",
}


def _credential_filename(credential_name: str) -> str:
    """Resolve credential_name → on-disk filename via the static map.

    Raises HTTPException 400 if the credential_name is not one of the
    three allowlist values. The output is a constant string from the
    map — never request-derived — so any path constructed downstream
    has only validated provider_key + constant filename inputs.
    """
    fname = _CREDENTIAL_FILENAME_MAP.get(credential_name)
    if fname is None:
        raise HTTPException(
            status_code=400,
            detail="credential_name must be one of: api-key, agent-id, vertex-json",
        )
    return fname


def _save_merged_config(merged_config: Dict[str, Any]) -> None:
    base_config = _read_base_config_dict()
    merged_content = yaml.dump(merged_config, default_flow_style=False, sort_keys=False)
    _validate_ai_agent_config(merged_content)
    local_override = _compute_local_override(base_config, merged_config)
    content = yaml.dump(local_override or {}, default_flow_style=False, sort_keys=False)
    _write_local_config(content)


def _update_provider_credentials_field(provider_key: str, field: str, value: Optional[str]) -> None:
    merged, provider_cfg, _kind = _get_provider_block(provider_key)
    providers = merged.get("providers")
    if not isinstance(providers, dict):
        providers = {}
    if value:
        provider_cfg[field] = value
    else:
        provider_cfg.pop(field, None)
    providers[provider_key] = provider_cfg
    merged["providers"] = providers
    _save_merged_config(merged)


def _migrate_inline_provider_secrets(config_data: Dict[str, Any]) -> list[tuple[str, str, bytes]]:
    """Plan provider secret writes so validation can finish before files change."""
    helpers = _provider_instances_module()
    providers = config_data.get("providers") if isinstance(config_data.get("providers"), dict) else {}
    writes = []
    for provider_key, provider_cfg in providers.items():
        if not isinstance(provider_cfg, dict):
            continue
        kind = helpers["credential_provider_kind"](provider_key, provider_cfg)
        for inline_field, credential_name, file_field in (
            ("api_key", "api-key", "api_key_file"),
            ("agent_id", "agent-id", "agent_id_file"),
        ):
            value = provider_cfg.get(inline_field)
            if not isinstance(value, str) or not value.strip() or value.strip().startswith("${"):
                continue
            # OpenAI-compatible endpoints that do not authenticate commonly use
            # this documented sentinel.  It is configuration, not a credential,
            # and moving it to /secrets would make unrelated config writes fail
            # in environments where managed secret storage is unavailable.
            if inline_field == "api_key" and value.strip().lower() == "not-needed":
                continue
            if not _credential_allowed_for_kind(kind, credential_name):
                continue
            path = _provider_secret_path(str(provider_key), credential_name)
            writes.append((str(provider_key), credential_name, value.strip().encode("utf-8")))
            provider_cfg[file_field] = path
            provider_cfg.pop(inline_field, None)
    return writes


def _credential_metadata(provider_key: str, credential_name: str) -> Dict[str, Any]:
    """Stat + optional JSON-parse a per-instance credential file.

    Takes ``(provider_key, credential_name)`` so the path is constructed
    locally from the validated key + constant filename map — same
    no-taint-flow shape as ``_write_provider_secret`` (CodeQL CWE-022
    elimination via refactor, not mid-flow sanitizer).
    """
    helpers = _provider_instances_module()
    try:
        target_str = helpers["safe_secret_path"](
            provider_key,
            _credential_filename(credential_name),
            root=PROVIDER_SECRETS_ROOT,
        )
    except helpers["ProviderInstanceError"] as exc:
        return {"uploaded": False, "error": str(exc)}

    target = Path(target_str)
    if not target.exists():
        return {"uploaded": False, "path": str(target)}
    stat = target.stat()
    meta: Dict[str, Any] = {
        "uploaded": True,
        "path": str(target),
        "uploaded_at": stat.st_mtime,
    }
    if credential_name == "vertex-json":
        try:
            from google.oauth2 import service_account

            creds = service_account.Credentials.from_service_account_file(str(target))
            meta.update(
                {
                    "valid": True,
                    "project_id": creds.project_id,
                    "client_email": creds.service_account_email,
                }
            )
        except Exception:
            meta.update(
                {
                    "valid": False,
                    "error": "Invalid Google service-account credential file",
                }
            )
    return meta


def _configured_file_metadata(path: str, credential_name: str) -> Dict[str, Any]:
    """Return secret-safe metadata for an operator-configured credential file."""
    target = Path(str(path or "").strip())
    meta: Dict[str, Any] = {
        "uploaded": False,
        "configured": False,
        "path": str(target),
    }
    if not str(path or "").strip() or not target.is_file():
        return meta

    stat = target.stat()
    meta.update({"filename": target.name, "uploaded_at": stat.st_mtime})
    if credential_name == "vertex-json":
        try:
            from google.oauth2 import service_account

            creds = service_account.Credentials.from_service_account_file(str(target))
            meta.update(
                {
                    "configured": True,
                    "valid": True,
                    "project_id": creds.project_id,
                    "client_email": creds.service_account_email,
                }
            )
        except Exception:
            meta.update(
                {
                    "configured": False,
                    "valid": False,
                    "error": "Invalid Google service-account credential file",
                }
            )
    else:
        meta["configured"] = True
    return meta


def _provider_legacy_api_key_env_names(provider_key: str, kind: str) -> tuple[str, ...]:
    """Return the legacy env fallbacks used by each provider runtime."""
    if provider_key.endswith(("_stt", "_tts")):
        speech_env = {
            "openai": "OPENAI_API_KEY", "google": "GOOGLE_API_KEY",
            "deepgram": "DEEPGRAM_API_KEY", "groq": "GROQ_API_KEY",
            "azure": "AZURE_SPEECH_KEY", "cambai": "CAMB_API_KEY",
            "elevenlabs": "ELEVENLABS_API_KEY", "fishaudio": "FISH_AUDIO_API_KEY",
        }.get(kind)
        if speech_env:
            return (speech_env,)
    full_agent = {
        "openai_realtime": ("OPENAI_API_KEY",),
        "deepgram": ("DEEPGRAM_API_KEY",),
        "google_live": ("GOOGLE_API_KEY",),
        "elevenlabs_agent": ("ELEVENLABS_API_KEY",),
        "grok": ("XAI_API_KEY",),
        "fishaudio": ("FISH_AUDIO_API_KEY",),
    }.get(kind)
    if full_agent is not None:
        return full_agent
    return _llm_legacy_env_names(provider_key, kind)


def _api_key_credential_metadata(
    provider_key: str, provider_cfg: Dict[str, Any], kind: str
) -> Dict[str, Any]:
    """Describe the effective API-key source without returning the secret."""
    helpers = _provider_instances_module()
    meta = _credential_metadata(provider_key, "api-key")
    config_for_resolution = dict(provider_cfg)
    inline = str(config_for_resolution.get("api_key") or "").strip()
    env_ref = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}", inline)
    if env_ref:
        config_for_resolution["api_key"] = ""
        config_for_resolution.setdefault("api_key_env", env_ref.group(1))

    def _candidate_resolves(candidate: Dict[str, Any], legacy_env_names: tuple[str, ...] = ()) -> bool:
        """Return whether one isolated credential source resolves to a usable key."""
        value = str(
            helpers["resolve_secret_value"](
                candidate,
                file_field="api_key_file",
                env_field="api_key_env",
                inline_field="api_key",
                legacy_env_names=legacy_env_names,
            )
            or ""
        ).strip()
        return bool(value) and not (value.lower() == "not-needed" and kind != "openai")

    file_path = str(config_for_resolution.get("api_key_file") or "").strip()
    env_name = str(config_for_resolution.get("api_key_env") or "").strip()
    literal = str(config_for_resolution.get("api_key") or "").strip()
    legacy_env_names = _provider_legacy_api_key_env_names(provider_key, kind)
    managed_path = str(meta.get("path") or "").strip()
    file_is_managed = bool(
        file_path
        and meta.get("uploaded")
        and managed_path
        and os.path.abspath(file_path) == os.path.abspath(managed_path)
    )
    if file_path and not file_is_managed:
        meta = _configured_file_metadata(file_path, "api-key")

    configured = False
    source: Optional[str] = None
    if file_path and _candidate_resolves({"api_key_file": file_path}):
        configured = True
        source = "managed_file" if file_is_managed else "configured_file"
        meta["path"] = file_path
    elif env_name and _candidate_resolves({"api_key_env": env_name}):
        configured = True
        source = "env_var"
        meta["env_var"] = env_name
    elif literal and _candidate_resolves({"api_key": literal}):
        configured = True
        source = "inline"
    else:
        for legacy_name in legacy_env_names:
            if _candidate_resolves({}, (legacy_name,)):
                configured = True
                source = "legacy_env"
                meta["env_var"] = legacy_name
                break

    if source is None:
        if file_path:
            source = "configured_file"
            meta["path"] = file_path
        elif env_name:
            source = "env_var"
            meta["env_var"] = env_name
        elif literal:
            source = "inline"

    meta["configured"] = configured
    meta["source"] = source
    return meta


def _vertex_credential_metadata(provider_key: str, provider_cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Describe managed or legacy Vertex credentials without copying them."""
    managed = _credential_metadata(provider_key, "vertex-json")
    configured_path = str(provider_cfg.get("credentials_path") or "").strip()
    if configured_path:
        managed_path = str(managed.get("path") or "").strip()
        if (
            managed.get("uploaded")
            and managed.get("valid")
            and managed_path
            and os.path.abspath(configured_path) == os.path.abspath(managed_path)
        ):
            managed.update(
                {
                    "configured": True,
                    "source": "managed_file",
                    "filename": Path(managed_path).name,
                }
            )
            return managed
        if (
            managed.get("uploaded")
            and managed_path
            and os.path.abspath(configured_path) == os.path.abspath(managed_path)
        ):
            managed.update({"configured": False, "source": "managed_file"})
            return managed
        meta = _configured_file_metadata(configured_path, "vertex-json")
        meta["source"] = "configured_file"
        return meta

    env_path = str(os.getenv("GOOGLE_APPLICATION_CREDENTIALS") or "").strip()
    if env_path:
        meta = _configured_file_metadata(env_path, "vertex-json")
        meta.update({"source": "legacy_env_file", "env_var": "GOOGLE_APPLICATION_CREDENTIALS"})
        return meta

    if Path(VERTEX_CREDENTIALS_PATH).is_file():
        meta = _configured_file_metadata(VERTEX_CREDENTIALS_PATH, "vertex-json")
        meta["source"] = "legacy_shared_file"
        return meta

    managed.update(
        {
            "configured": False,
            "source": "orphaned_managed_file" if managed.get("uploaded") else None,
        }
    )
    return managed


def _llm_legacy_env_names(provider_key: str, kind: str) -> tuple[str, ...]:
    prefix = provider_key.rsplit("_llm", 1)[0].upper()
    names = [f"{prefix}_API_KEY"]
    canonical = {
        "google": "GOOGLE_API_KEY",
        "telnyx": "TELNYX_API_KEY",
        "telenyx": "TELNYX_API_KEY",
        "minimax": "MINIMAX_API_KEY",
    }.get(kind)
    if canonical and canonical not in names:
        names.append(canonical)
    return tuple(names)


def _summary_provider_api_key_configured(
    provider_key: str, provider_cfg: Dict[str, Any], kind: str
) -> bool:
    """Resolve readiness without treating an unresolved ``${ENV}`` as a key."""
    helpers = _provider_instances_module()
    config_for_resolution = dict(provider_cfg)
    inline = str(config_for_resolution.get("api_key") or "").strip()
    env_ref = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}", inline)
    if env_ref:
        config_for_resolution["api_key"] = ""
        config_for_resolution.setdefault("api_key_env", env_ref.group(1))
    resolved = str(
        helpers["resolve_secret_value"](
            config_for_resolution,
            file_field="api_key_file",
            env_field="api_key_env",
            inline_field="api_key",
            legacy_env_names=_provider_legacy_api_key_env_names(provider_key, kind),
        )
        or ""
    )
    # ``not-needed`` is supported only by OpenAI-compatible endpoints that
    # intentionally run without authentication. Vendor APIs always require a
    # real credential and must not be advertised as ready with this sentinel.
    if resolved.strip().lower() == "not-needed" and kind != "openai":
        return False
    return bool(resolved.strip())


@router.get("/providers/llm-options")
async def get_llm_provider_options():
    """Return a secret-safe catalog for post-call summary selection."""
    merged = _read_merged_config_dict()
    providers = merged.get("providers") if isinstance(merged.get("providers"), dict) else {}
    helpers = _provider_instances_module()
    options: list[Dict[str, Any]] = []
    seen: set[str] = set()

    for provider_key, provider_cfg in providers.items():
        if not isinstance(provider_cfg, dict):
            continue
        key = str(provider_key)
        if key.endswith("_llm"):
            component_key = key
            kind = str(provider_cfg.get("type") or key.rsplit("_llm", 1)[0]).lower()
        elif key in {"openai", "google", "local", "telnyx", "telenyx", "minimax"}:
            component_key = f"{key}_llm"
            kind = str(provider_cfg.get("type") or key).lower()
        else:
            continue
        if component_key in seen or kind not in helpers["modular_llm_kinds"]:
            continue
        seen.add(component_key)
        enabled = provider_cfg.get("enabled") is not False

        credential_required = kind in helpers["api_key_kinds"]
        credential_configured = True
        if credential_required:
            credential_configured = _summary_provider_api_key_configured(
                component_key, provider_cfg, kind
            )
        if kind == "google" and not credential_configured:
            credential_configured = bool(
                provider_cfg.get("credentials_path")
                or os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
            )

        options.append(
            {
                "key": component_key,
                "label": str(provider_cfg.get("display_name") or provider_cfg.get("name") or component_key),
                "type": kind,
                "model": str(
                    provider_cfg.get("chat_model")
                    or provider_cfg.get("llm_model")
                    or provider_cfg.get("model")
                    or ""
                ),
                "enabled": enabled,
                "credential_required": credential_required,
                "credential_configured": credential_configured,
                "ready": enabled and credential_configured,
                "readiness": (
                    "disabled"
                    if not enabled
                    else "ready"
                    if credential_configured
                    else "credential_missing"
                ),
            }
        )
    import httpx

    legacy_credential_configured = bool(str(os.getenv("OPENAI_API_KEY") or "").strip())
    legacy_url = os.getenv("OPENAI_BASE_URL")
    readiness = "ready" if legacy_credential_configured else "credential_missing"
    if legacy_url is not None:
        try:
            endpoint = httpx.URL(legacy_url)
            if endpoint.scheme not in ("https", "http") or not endpoint.host:
                raise ValueError("Invalid OpenAI endpoint")
            legacy_url = str(endpoint)
        except (httpx.InvalidURL, ValueError):
            # Do not echo userinfo, query parameters or parser errors.
            readiness = "invalid_endpoint"
    return {
        "providers": sorted(options, key=lambda item: item["label"].lower()),
        # Existing post-call webhooks without summary_provider use this exact
        # OpenAI path.  Returning its secret-safe readiness lets upgraded UIs
        # display the effective selection instead of a misleading blank field.
        "legacy_provider": {
            "key": "",
            "label": "OpenAI (legacy default)",
            "type": "openai",
            "model": webhook_summary_model(legacy_url) if readiness != "invalid_endpoint" else "",
            "enabled": True,
            "credential_required": True,
            "credential_configured": legacy_credential_configured,
            "ready": readiness == "ready",
            "readiness": readiness,
            "legacy": True,
        },
    }


# Default labels for the pipeline TTS components the engine can build.
_TTS_OPTION_LABELS = {
    "google_tts": "Google Cloud Text-to-Speech",
    "deepgram_tts": "Deepgram Aura",
    "openai_tts": "OpenAI TTS",
    "elevenlabs_tts": "ElevenLabs",
    "groq_tts": "Groq TTS",
    "azure_tts": "Azure Speech",
    "cambai_tts": "CAMB AI",
    "fishaudio_tts": "Fish Audio",
}

_TTS_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}")


def _tts_provider_block(providers: Dict[str, Any], name: str) -> Optional[Dict[str, Any]]:
    block = providers.get(name)
    return block if isinstance(block, dict) and block else None


def _is_tts_component_key(name: Any) -> bool:
    parts = str(name).rsplit("_", 1)
    return len(parts) == 2 and parts[1] == "tts"


def _tts_secret_configured(
    provider_cfg: Dict[str, Any],
    *,
    env_names: tuple[str, ...],
    inline: bool,
    file_fields: bool,
) -> bool:
    """Report whether the engine would find a key, without returning it.

    ``inline=False`` is for providers whose inline YAML ``api_key`` the engine
    replaces with the environment variable at load time
    (``inject_provider_api_keys``). ``file_fields=False`` is for adapters that
    never read ``api_key_file`` / ``api_key_env``.
    """
    candidate: Dict[str, Any] = {}
    if file_fields:
        for field in ("api_key_file", "api_key_env"):
            value = str(provider_cfg.get(field) or "").strip()
            if value:
                candidate[field] = value
    if inline:
        raw = str(provider_cfg.get("api_key") or "").strip()
        env_ref = _TTS_ENV_REFERENCE.fullmatch(raw)
        if env_ref:
            candidate.setdefault("api_key_env", env_ref.group(1))
        elif raw:
            candidate["api_key"] = raw
    resolved = str(
        _provider_instances_module()["resolve_secret_value"](
            candidate,
            file_field="api_key_file",
            env_field="api_key_env",
            inline_field="api_key",
            legacy_env_names=env_names,
        )
        or ""
    ).strip()
    return bool(resolved) and resolved.lower() != "not-needed"


def _google_service_account_file_present() -> bool:
    """Google pipeline adapters read only GOOGLE_APPLICATION_CREDENTIALS.

    The engine points that variable at the shared service-account file when
    the file exists and drops a stale path, so the file has to exist to count.
    ``providers.google.credentials_path`` is never read by these adapters.
    """
    env_path = str(os.getenv("GOOGLE_APPLICATION_CREDENTIALS") or "").strip()
    if env_path and os.path.isfile(env_path):
        return True
    return os.path.isfile(VERTEX_CREDENTIALS_PATH)


def _tts_component_disabled(providers: Dict[str, Any], component_key: str) -> bool:
    """Mirror ``PipelineOrchestrator._provider_explicitly_disabled``.

    The engine checks a block named after the component key, then the
    provider prefix (``google_tts`` -> ``google``), and the first block found
    decides.
    """
    parts = component_key.rsplit("_", 1)
    prefix = parts[0] if len(parts) == 2 else None
    for key in (component_key, prefix):
        if not key or key not in providers:
            continue
        block = providers.get(key)
        if isinstance(block, dict):
            return block.get("enabled") is False
    return False


@router.get("/providers/tts-options")
async def get_tts_provider_options():
    return await asyncio.to_thread(_build_tts_provider_options)


def _build_tts_provider_options() -> list[Dict[str, Any]]:
    """Return a secret-safe catalog for the attended-transfer announcement voice.

    Lists the pipeline TTS components the engine registers from configured
    provider blocks, in its registration order so a later registration of the
    same key wins (``PipelineOrchestrator._register_builtin_factories``).
    ``local_tts`` is omitted: leaving ``tts_provider`` unset already uses
    Local AI Server. Readiness counts only credentials the engine reads.

    Deliberately stricter than the engine in a few places, so it under-reports
    on purpose: Deepgram without a key, CAMB, and the non-canonical ElevenLabs
    blocks are reported not ready even where the engine might still build them.
    """
    merged = _read_merged_config_dict()
    providers = merged.get("providers") if isinstance(merged.get("providers"), dict) else {}
    # component key -> (provider block, credential configured, voice configured)
    entries: Dict[str, tuple[Dict[str, Any], bool, bool]] = {}

    deepgram = _tts_provider_block(providers, "deepgram")
    if deepgram:
        entries["deepgram_tts"] = (
            deepgram,
            _tts_secret_configured(
                deepgram, env_names=("DEEPGRAM_API_KEY",), inline=False, file_fields=False
            ),
            True,
        )

    openai_base = _tts_provider_block(providers, "openai")
    openai_tts = _tts_provider_block(providers, "openai_tts")
    openai_block = openai_tts or openai_base
    if openai_block:
        openai_cfg: Dict[str, Any] = {}
        if openai_tts and openai_base and openai_base.get("enabled", True):
            openai_cfg.update(openai_base)
        openai_cfg.update(openai_block)
        entries["openai_tts"] = (
            openai_block,
            _tts_secret_configured(
                openai_cfg, env_names=("OPENAI_API_KEY",), inline=False, file_fields=True
            ),
            True,
        )

    google = _tts_provider_block(providers, "google")
    if google:
        entries["google_tts"] = (
            google,
            _tts_secret_configured(
                google, env_names=("GOOGLE_API_KEY",), inline=True, file_fields=True
            )
            or _google_service_account_file_present(),
            True,
        )

    groq = _tts_provider_block(providers, "groq_tts")
    if not groq:
        for name, cfg in providers.items():
            if (
                isinstance(cfg, dict)
                and _is_tts_component_key(name)
                and str(cfg.get("type", "")).lower() == "groq"
            ):
                groq = cfg
                break
    if groq:
        entries["groq_tts"] = (
            groq,
            _tts_secret_configured(
                groq, env_names=("GROQ_API_KEY",), inline=False, file_fields=False
            ),
            True,
        )

    elevenlabs = _tts_provider_block(providers, "elevenlabs")
    if not elevenlabs:
        for name, cfg in providers.items():
            if not isinstance(cfg, dict):
                continue
            cfg_type = str(cfg.get("type", "")).lower()
            if cfg_type in ("elevenlabs_agent", "full"):
                continue
            caps = cfg.get("capabilities", [])
            if isinstance(caps, list) and "stt" in caps and "llm" in caps and "tts" in caps:
                continue
            if str(name).lower().startswith("elevenlabs_") or cfg_type == "elevenlabs":
                elevenlabs = cfg or None
                break
    if elevenlabs:
        entries["elevenlabs_tts"] = (
            elevenlabs,
            _tts_secret_configured(
                elevenlabs, env_names=("ELEVENLABS_API_KEY",), inline=False, file_fields=False
            ),
            True,
        )

    cambai = _tts_provider_block(providers, "cambai") or _tts_provider_block(providers, "cambai_tts")
    if cambai:
        entries["cambai_tts"] = (
            cambai,
            _tts_secret_configured(
                cambai, env_names=("CAMB_API_KEY",), inline=True, file_fields=False
            ),
            True,
        )

    fish_blocks: Dict[str, Dict[str, Any]] = {}
    for name, cfg in providers.items():
        if not isinstance(cfg, dict):
            continue
        key = str(name)
        if key in {"fishaudio", "fishaudio_tts"} or (
            _is_tts_component_key(key) and str(cfg.get("type") or "").strip().lower() == "fishaudio"
        ):
            fish_blocks["fishaudio_tts" if key == "fishaudio" else key] = cfg
    for component_key, cfg in fish_blocks.items():
        entries[component_key] = (
            cfg,
            _tts_secret_configured(
                cfg, env_names=("FISH_AUDIO_API_KEY",), inline=True, file_fields=True
            ),
            bool(str(cfg.get("reference_id") or "").strip()),
        )

    azure = _tts_provider_block(providers, "azure_tts")
    if azure:
        entries["azure_tts"] = (
            azure,
            _tts_secret_configured(
                azure, env_names=("AZURE_SPEECH_KEY",), inline=False, file_fields=False
            ),
            True,
        )

    options: list[Dict[str, Any]] = []
    for component_key, (cfg, credential_configured, voice_configured) in entries.items():
        if cfg.get("enabled") is False or _tts_component_disabled(providers, component_key):
            reason = "disabled"
        elif not credential_configured:
            reason = "credential_missing"
        elif not voice_configured:
            reason = "voice_missing"
        else:
            reason = ""
        option: Dict[str, Any] = {
            "key": component_key,
            "label": str(
                cfg.get("display_name")
                or _TTS_OPTION_LABELS.get(component_key)
                or cfg.get("name")
                or component_key
            ),
            "ready": not reason,
        }
        if reason:
            option["reason"] = reason
        options.append(option)
    return sorted(options, key=lambda item: item["label"].lower())


@router.get("/providers/{provider_key}/credentials")
async def get_provider_credentials_status(provider_key: str):
    merged, provider_cfg, kind = _get_provider_block(provider_key)
    helpers = _provider_instances_module()
    fields = helpers["credential_fields"]
    credentials: Dict[str, Any] = {}
    for credential_name, field in fields.items():
        if not _credential_allowed_for_kind(kind, credential_name):
            continue
        if credential_name == "api-key":
            credentials[credential_name] = _api_key_credential_metadata(
                provider_key, provider_cfg, kind
            )
        elif credential_name == "vertex-json":
            credentials[credential_name] = _vertex_credential_metadata(
                provider_key, provider_cfg
            )
        else:
            credentials[credential_name] = _credential_metadata(provider_key, credential_name)
            credentials[credential_name]["configured"] = bool(
                provider_cfg.get(field) and credentials[credential_name].get("uploaded")
            )
    return {
        "provider_key": provider_key,
        "type": kind,
        "credentials": credentials,
    }


@router.post("/providers/{provider_key}/credentials/api-key")
async def upload_provider_api_key(provider_key: str, payload: Dict[str, Any]):
    _merged, _provider_cfg, kind = _get_provider_block(provider_key)
    if not _credential_allowed_for_kind(kind, "api-key"):
        raise HTTPException(status_code=400, detail=f"api-key is not valid for provider type '{kind}'")
    api_key = str(payload.get("api_key") or "").strip()
    if not api_key:
        raise HTTPException(status_code=400, detail="api_key is required")
    path = _provider_secret_path(provider_key, "api-key")
    await asyncio.to_thread(
        _write_provider_secret,
        provider_key,
        "api-key",
        api_key.encode("utf-8"),
    )
    await asyncio.to_thread(
        _update_provider_credentials_field,
        provider_key,
        "api_key_file",
        path,
    )
    return {"status": "success", "restart_pending": True, "path": path}


@router.post("/providers/{provider_key}/credentials/agent-id")
async def upload_provider_agent_id(provider_key: str, payload: Dict[str, Any]):
    _merged, _provider_cfg, kind = _get_provider_block(provider_key)
    if not _credential_allowed_for_kind(kind, "agent-id"):
        raise HTTPException(status_code=400, detail=f"agent-id is not valid for provider type '{kind}'")
    agent_id = str(payload.get("agent_id") or "").strip()
    if not agent_id:
        raise HTTPException(status_code=400, detail="agent_id is required")
    path = _provider_secret_path(provider_key, "agent-id")
    await asyncio.to_thread(
        _write_provider_secret,
        provider_key,
        "agent-id",
        agent_id.encode("utf-8"),
    )
    await asyncio.to_thread(
        _update_provider_credentials_field,
        provider_key,
        "agent_id_file",
        path,
    )
    return {"status": "success", "restart_pending": True, "path": path}


@router.post("/providers/{provider_key}/credentials/vertex-json")
async def upload_provider_vertex_json(provider_key: str, file: UploadFile = File(...)):
    import json

    _merged, _provider_cfg, kind = _get_provider_block(provider_key)
    if not _credential_allowed_for_kind(kind, "vertex-json"):
        raise HTTPException(status_code=400, detail=f"vertex-json is not valid for provider type '{kind}'")
    if not file.filename or not file.filename.endswith(".json"):
        raise HTTPException(status_code=400, detail="File must be a JSON file")
    try:
        content = await file.read()
        creds = json.loads(content)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON file")
    required_fields = ["type", "project_id", "private_key", "client_email"]
    missing = [field for field in required_fields if field not in creds]
    if missing:
        raise HTTPException(status_code=400, detail=f"Invalid service account JSON. Missing fields: {', '.join(missing)}")
    if creds.get("type") != "service_account":
        raise HTTPException(status_code=400, detail="JSON file must be a service account key (type: service_account)")
    path = _provider_secret_path(provider_key, "vertex-json")
    await asyncio.to_thread(
        _write_provider_secret,
        provider_key,
        "vertex-json",
        content,
    )
    await asyncio.to_thread(
        _update_provider_credentials_field,
        provider_key,
        "credentials_path",
        path,
    )
    return {
        "status": "success",
        "restart_pending": True,
        "path": path,
        "project_id": creds.get("project_id"),
        "client_email": creds.get("client_email"),
    }


@router.delete("/providers/{provider_key}/credentials/{credential_name}")
async def delete_provider_credential(provider_key: str, credential_name: str):
    helpers = _provider_instances_module()
    fields = helpers["credential_fields"]
    if credential_name not in fields:
        raise HTTPException(status_code=400, detail="credential_name must be one of: api-key, agent-id, vertex-json")
    merged, provider_cfg, kind = _get_provider_block(provider_key)
    if not _credential_allowed_for_kind(kind, credential_name):
        raise HTTPException(status_code=400, detail=f"{credential_name} is not valid for provider type '{kind}'")
    field = fields[credential_name]
    path = str(provider_cfg.get(field) or _provider_secret_path(provider_key, credential_name))
    providers = merged.get("providers") if isinstance(merged.get("providers"), dict) else {}
    references = [
        name
        for name, cfg in providers.items()
        if isinstance(cfg, dict) and str(cfg.get(field) or "") == path
    ]
    if references and references != [provider_key]:
        raise HTTPException(
            status_code=409,
            detail={"message": "Credential file is referenced by other providers", "references": references},
        )
    provider_cfg.pop(field, None)
    providers[provider_key] = provider_cfg
    merged["providers"] = providers
    await asyncio.to_thread(_save_merged_config, merged)
    # Compute the on-disk path locally from (provider_key,
    # credential_name) so the unlink target is constructed from
    # validated inputs only — same no-taint shape as
    # _write_provider_secret / _credential_metadata.
    try:
        canonical_str = helpers["safe_secret_path"](
            provider_key,
            _credential_filename(credential_name),
            root=PROVIDER_SECRETS_ROOT,
        )
    except helpers["ProviderInstanceError"]:
        # Defensive: provider_key just passed validation above, so this
        # shouldn't happen in practice. If it does, the YAML field has
        # already been popped and we just don't unlink.
        return {"status": "success", "restart_pending": True}
    canonical = Path(canonical_str)
    if canonical.exists():
        await asyncio.to_thread(canonical.unlink)
    return {"status": "success", "restart_pending": True}


@router.post("/providers/{provider_key}/credentials/verify")
async def verify_provider_credentials(provider_key: str):
    _merged, provider_cfg, kind = _get_provider_block(provider_key)
    return await _verify_provider_credentials(provider_key, provider_cfg, kind)


async def _verify_provider_credentials(provider_key: str, provider_cfg: Dict[str, Any], kind: str):
    """Shared normal credential validation, including an already-frozen config."""
    import httpx
    from services.checklist import note_http_verification

    helpers = _provider_instances_module()
    if kind in {"openai", "telnyx", "telenyx", "minimax"}:
        effective_config = {**provider_cfg, "type": kind}
        api_key = _modular_validation_key(provider_key, effective_config)
        result = await test_modular_provider(provider_key, effective_config, api_key)
        if not result["success"]:
            raise HTTPException(status_code=400, detail=f"{kind} verification failed: {result['message']}")
        return {
            "status": "success", "message": result["message"],
            "endpoint": result["endpoint"], "validation_level": result["validation_level"],
        }
    legacy_env_names = {
        "openai_realtime": ("OPENAI_API_KEY",),
        "openai": (f"{provider_key.rsplit('_llm', 1)[0].upper()}_API_KEY", "OPENAI_API_KEY"),
        "deepgram": ("DEEPGRAM_API_KEY",),
        "google_live": ("GOOGLE_API_KEY",),
        "google": ("GOOGLE_API_KEY",),
        "telnyx": ("TELNYX_API_KEY",),
        "telenyx": ("TELNYX_API_KEY",),
        "minimax": ("MINIMAX_API_KEY",),
        "elevenlabs_agent": ("ELEVENLABS_API_KEY",),
        "grok": ("XAI_API_KEY",),
        "fishaudio": ("FISH_AUDIO_API_KEY",),
    }.get(kind, ())
    api_key = helpers["resolve_secret_value"](
        provider_cfg,
        file_field="api_key_file",
        env_field="api_key_env",
        inline_field="api_key",
        legacy_env_names=legacy_env_names,
    )
    try:
        if kind == "google_live" and provider_cfg.get("credentials_path"):
            from services.google_live_validation import refresh_vertex_credentials
            credentials = await asyncio.to_thread(refresh_vertex_credentials, provider_cfg["credentials_path"])
            return {
                "status": "success",
                "message": "Vertex credentials verified successfully",
                "token_expiry": credentials.expiry.isoformat() if credentials.expiry else None,
            }
        if kind == "openai_realtime":
            if not api_key:
                raise HTTPException(status_code=400, detail="OpenAI API key is not configured")
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {api_key}"})
            await note_http_verification("openai", api_key, resp.status_code)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="OpenAI API key verification failed")
            return {"status": "success", "message": "OpenAI API key verified"}
        if kind == "deepgram":
            if not api_key:
                raise HTTPException(status_code=400, detail="Deepgram API key is not configured")
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get("https://api.deepgram.com/v1/projects", headers={"Authorization": f"Token {api_key}"})
            await note_http_verification("deepgram", api_key, resp.status_code)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="Deepgram API key verification failed")
            return {"status": "success", "message": "Deepgram API key verified"}
        if kind == "google_live":
            if not api_key:
                raise HTTPException(status_code=400, detail="Google API key or Vertex credentials are not configured")
            # Pass the API key via httpx `params=` rather than f-string
            # interpolation. The hostname is hardcoded, so this isn't an
            # SSRF risk in practice, but the f-string trips CodeQL's
            # partial-SSRF rule (alert ID 1715) because the interpolated
            # value crosses the URL boundary; httpx handles encoding
            # cleanly and the request stays on the intended host.
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": api_key},
                )
            await note_http_verification("google", api_key, resp.status_code)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="Google API key verification failed")
            return {"status": "success", "message": "Google Developer API key verified"}
        if kind == "elevenlabs_agent":
            agent_id = helpers["resolve_secret_value"](
                provider_cfg,
                file_field="agent_id_file",
                env_field="agent_id_env",
                inline_field="agent_id",
                legacy_env_names=("ELEVENLABS_AGENT_ID",),
            )
            if not api_key or not agent_id:
                raise HTTPException(status_code=400, detail="ElevenLabs API key and agent_id are required")
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get("https://api.elevenlabs.io/v1/voices", headers={"xi-api-key": api_key})
            await note_http_verification("elevenlabs", api_key, resp.status_code, authenticated=False)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="ElevenLabs API key verification failed")
            return {"status": "success", "message": "ElevenLabs credentials verified"}
        if kind == "grok":
            if not api_key:
                raise HTTPException(status_code=400, detail="xAI API key is not configured")
            # xAI exposes an OpenAI-compatible /v1/models endpoint for credential check.
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get("https://api.x.ai/v1/models", headers={"Authorization": f"Bearer {api_key}"})
            await note_http_verification("grok", api_key, resp.status_code)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="xAI API key verification failed")
            return {"status": "success", "message": "xAI API key verified"}
        if kind == "fishaudio":
            if not api_key:
                raise HTTPException(status_code=400, detail="Fish Audio API key is not configured")
            try:
                model_url = fish_audio_verification_url(
                    str(provider_cfg.get("base_url") or "https://api.fish.audio/v1")
                )
            except RuntimeError as exc:
                # This validator returns fixed messages with the supported endpoints.
                raise HTTPException(400, detail=str(exc)) from exc
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    model_url,
                    params={"page_size": 1},
                    headers={"Authorization": f"Bearer {api_key}"},
                )
            await note_http_verification("fish", api_key, resp.status_code, authenticated=False)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="Fish Audio API key verification failed")
            return {"status": "success", "message": "Fish Audio API key verified"}
        if kind == "google":
            if not api_key:
                raise HTTPException(status_code=400, detail="Google API key is not configured")
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": api_key},
                )
            await note_http_verification("google", api_key, resp.status_code)
            if resp.status_code != 200:
                raise HTTPException(status_code=400, detail="Google API key verification failed")
            return {"status": "success", "message": "Google API key verified"}
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Provider credential verification failed")
        raise HTTPException(status_code=400, detail="Provider credential verification failed.") from exc
    raise HTTPException(status_code=400, detail=f"Unsupported provider type '{kind}'")
VERTEX_REGIONS = [
    {"value": "us", "label": "US (multi-region)"},
    {"value": "eu", "label": "EU (multi-region)"},
    {"value": "us-central1", "label": "US Central (Iowa)"},
    {"value": "us-east1", "label": "US East (South Carolina)"},
    {"value": "us-east4", "label": "US East (Northern Virginia)"},
    {"value": "us-east5", "label": "US East (Ohio)"},
    {"value": "us-south1", "label": "US South (Texas)"},
    {"value": "us-west1", "label": "US West (Oregon)"},
    {"value": "us-west4", "label": "US West (Las Vegas)"},
    {"value": "europe-central2", "label": "Europe Central (Warsaw)"},
    {"value": "europe-north1", "label": "Europe North (Finland)"},
    {"value": "europe-southwest1", "label": "Europe Southwest (Madrid)"},
    {"value": "europe-west1", "label": "Europe West (Belgium)"},
    {"value": "europe-west2", "label": "Europe West (London)"},
    {"value": "europe-west3", "label": "Europe West (Frankfurt)"},
    {"value": "europe-west4", "label": "Europe West (Netherlands)"},
    {"value": "europe-west8", "label": "Europe West (Milan)"},
    {"value": "asia-east1", "label": "Asia East (Taiwan)"},
    {"value": "asia-northeast1", "label": "Asia Northeast (Tokyo)"},
    {"value": "asia-south1", "label": "Asia South (Mumbai)"},
    {"value": "asia-southeast1", "label": "Asia Southeast (Singapore)"},
    {"value": "australia-southeast1", "label": "Australia (Sydney)"},
]


@router.get("/vertex-ai/regions")
async def get_vertex_regions():
    """Return available Vertex AI regions."""
    return {"regions": VERTEX_REGIONS}


@router.get("/vertex-ai/credentials")
async def get_vertex_credentials_status():
    """Check if Vertex AI credentials are uploaded and return metadata."""
    import json
    
    if not os.path.exists(VERTEX_CREDENTIALS_PATH):
        return {
            "uploaded": False,
            "filename": None,
            "project_id": None,
            "client_email": None,
            "uploaded_at": None,
        }
    
    try:
        stat = os.stat(VERTEX_CREDENTIALS_PATH)
        with open(VERTEX_CREDENTIALS_PATH, 'r') as f:
            creds = json.load(f)
        
        return {
            "uploaded": True,
            "filename": "gcp-service-account.json",
            "project_id": creds.get("project_id"),
            "client_email": creds.get("client_email"),
            "uploaded_at": stat.st_mtime,
        }
    except Exception as e:
        logger.error(f"Error reading Vertex AI credentials: {e}")
        return {
            "uploaded": True,
            "filename": "gcp-service-account.json",
            "project_id": None,
            "client_email": None,
            "error": "Failed to read credentials file",
        }


@router.post("/vertex-ai/credentials")
async def upload_vertex_credentials(file: UploadFile = File(...)):
    """Upload a GCP service account JSON file for Vertex AI authentication."""
    import json
    
    if not file.filename or not file.filename.endswith('.json'):
        raise HTTPException(status_code=400, detail="File must be a JSON file")
    
    try:
        content = await file.read()
        # Validate JSON structure
        creds = json.loads(content)
        
        required_fields = ["type", "project_id", "private_key", "client_email"]
        missing = [f for f in required_fields if f not in creds]
        if missing:
            raise HTTPException(
                status_code=400, 
                detail=f"Invalid service account JSON. Missing fields: {', '.join(missing)}"
            )
        
        if creds.get("type") != "service_account":
            raise HTTPException(
                status_code=400,
                detail="JSON file must be a service account key (type: service_account)"
            )
        
        # Ensure directory exists
        os.makedirs(os.path.dirname(VERTEX_CREDENTIALS_PATH), exist_ok=True)
        
        # Write atomically
        temp_path = VERTEX_CREDENTIALS_PATH + ".tmp"
        with open(temp_path, 'wb') as f:
            f.write(content)
        os.chmod(temp_path, 0o600)  # Restrict permissions
        os.replace(temp_path, VERTEX_CREDENTIALS_PATH)
        
        # Auto-upsert GOOGLE_APPLICATION_CREDENTIALS in .env so the env var
        # persists across container recreates.  The container mount path is
        # /app/project/secrets/gcp-service-account.json (see docker-compose.yml).
        try:
            from services.config_actor import run_actor_io
            await run_actor_io(_upsert_env_key, "GOOGLE_APPLICATION_CREDENTIALS", "/app/project/secrets/gcp-service-account.json")
        except Exception:
            logger.warning("Could not auto-set GOOGLE_APPLICATION_CREDENTIALS in .env")

        logger.info(f"Vertex AI credentials uploaded: project={creds.get('project_id')}")
        
        return {
            "status": "success",
            "message": "Service account JSON uploaded successfully",
            "project_id": creds.get("project_id"),
            "client_email": creds.get("client_email"),
        }
        
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON file")
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error uploading Vertex AI credentials: {e}")
        raise HTTPException(status_code=500, detail="Failed to upload credentials")


@router.delete("/vertex-ai/credentials")
async def delete_vertex_credentials():
    """Delete the uploaded Vertex AI credentials file."""
    if not os.path.exists(VERTEX_CREDENTIALS_PATH):
        raise HTTPException(status_code=404, detail="No credentials file found")
    
    try:
        os.remove(VERTEX_CREDENTIALS_PATH)
        logger.info("Vertex AI credentials deleted")
        return {"status": "success", "message": "Credentials deleted"}
    except Exception as e:
        logger.error(f"Error deleting Vertex AI credentials: {e}")
        raise HTTPException(status_code=500, detail="Failed to delete credentials")


@router.post("/vertex-ai/verify")
async def verify_vertex_credentials():
    """Verify Vertex AI credentials by attempting to get an access token."""
    import json
    
    if not os.path.exists(VERTEX_CREDENTIALS_PATH):
        raise HTTPException(status_code=400, detail="No credentials file uploaded")
    
    try:
        # Try to use google-auth to verify credentials
        import asyncio
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
        
        def _refresh_credentials():
            """Blocking credential refresh - run in thread to avoid blocking event loop."""
            creds = service_account.Credentials.from_service_account_file(
                VERTEX_CREDENTIALS_PATH,
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            creds.refresh(Request())
            return creds
        
        # Run blocking credential refresh in thread pool
        credentials = await asyncio.to_thread(_refresh_credentials)
        
        # Read project info
        with open(VERTEX_CREDENTIALS_PATH, 'r') as f:
            creds_data = json.load(f)
        
        return {
            "status": "success",
            "message": "Credentials verified successfully",
            "project_id": creds_data.get("project_id"),
            "client_email": creds_data.get("client_email"),
            "token_expiry": credentials.expiry.isoformat() if credentials.expiry else None,
        }
        
    except ImportError:
        # google-auth not installed in admin_ui - just validate JSON structure
        try:
            with open(VERTEX_CREDENTIALS_PATH, 'r') as f:
                creds_data = json.load(f)
            
            required = ["type", "project_id", "private_key", "client_email"]
            if all(k in creds_data for k in required):
                return {
                    "status": "success",
                    "message": "Credentials file structure is valid (full verification requires google-auth)",
                    "project_id": creds_data.get("project_id"),
                    "client_email": creds_data.get("client_email"),
                    "warning": "Install google-auth for full token verification",
                }
            else:
                raise HTTPException(status_code=400, detail="Invalid credentials structure")
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid JSON in credentials file")
            
    except Exception as e:
        logger.error(f"Error verifying Vertex AI credentials: {e}")
        raise HTTPException(status_code=400, detail="Verification failed - check credentials are valid")


# ─────────────────────────────────────────────────────────────────────────────
# Google Calendar — Per-Key Info & Verify
# ─────────────────────────────────────────────────────────────────────────────
#
# These endpoints support the Tools page Google Calendar section. They cover:
#   - Surfacing the service account identity (client_email + client_id) for
#     each calendar entry, so operators don't have to grep the JSON file to
#     know what email to share their calendar with, and so DWD setup can use
#     the correct client_id (NOT the email — admin.google.com expects the
#     OAuth client ID).
#   - Verifying that the configured credentials can actually read the
#     configured calendar — distinguishing "bad credentials" from "calendar
#     not shared" from "wrong calendar id" with separate error codes.
#
# Verify uses the raw googleapiclient (not the GCalendar wrapper, which
# swallows API exceptions as [] / None / False — unusable for diagnostics).
# Per Codex feedback: error codes must surface 401 / 403 / 404 distinctly.
#
# Verify accepts an optional POST body so the UI can test unsaved form state
# without forcing a save first. Body fields override persisted config.

# Calendar keys are user-chosen identifiers (e.g. "work", "calendar_1").
# They appear in URL paths for these endpoints, so we constrain them tightly
# to prevent path-traversal-shaped values from being smuggled through.
# The same regex is used by the gcal tool's calendar resolver — keys outside
# this set are not addressable in YAML either.
_CALENDAR_KEY_PATTERN = re.compile(r"^[a-z0-9_-]{1,64}$", re.IGNORECASE)


def _validate_calendar_key_or_400(key: str) -> str:
    """Validate a calendar key from a URL path. Raise 400 on bad input.

    Allowed: alphanumeric, underscore, hyphen, 1-64 chars. Rejects path
    components, slashes, dots, control chars, oversized values, unicode etc.
    """
    if not isinstance(key, str) or not _CALENDAR_KEY_PATTERN.fullmatch(key or ""):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_calendar_key",
                "message": "Calendar key must be 1-64 chars of [a-z0-9_-] only.",
            },
        )
    return key


def _read_google_calendar_entry(key: str) -> dict:
    """Look up the persisted config for one calendar key. Returns {} if absent."""
    try:
        merged = _read_merged_config_dict()
    except Exception:
        return {}
    gcal = (merged.get("tools") or {}).get("google_calendar") or {}
    cals = gcal.get("calendars") or {}
    if not isinstance(cals, dict):
        return {}
    entry = cals.get(key)
    return entry if isinstance(entry, dict) else {}


_ALLOWED_CREDENTIALS_DIRS = (
    "/app/project/secrets/providers",
    "/app/project/secrets",
    "/app/secrets",
    "/secrets",
)


def _assert_creds_path_in_allowed_dir(norm_path: str, original: str) -> None:
    """Reject any path that doesn't resolve under one of our known secrets
    directories. Defense-in-depth even when ``creds_path`` came from
    persisted config (the UI writes new uploads into GOOGLE_CALENDAR_SECRETS_DIR
    but legacy YAML may point elsewhere — we still constrain to a fixed set
    of mount roots so user-controlled values can never escape into reading
    arbitrary host files via this endpoint). Closes CodeQL warnings re
    ``Uncontrolled data used in path expression``.
    """
    real_dirs = [os.path.realpath(d) for d in _ALLOWED_CREDENTIALS_DIRS]
    for safe in real_dirs:
        try:
            common = os.path.commonpath([norm_path, safe])
        except ValueError:
            continue
        if common == safe:
            return
    raise HTTPException(
        status_code=400,
        detail={
            "error_code": "credentials_path_outside_allowed_dirs",
            "message": (
                f"credentials_path '{original}' resolves outside the allowed "
                f"secrets directories ({', '.join(_ALLOWED_CREDENTIALS_DIRS)}). "
                "Move the file under one of those mounts and update the path."
            ),
        },
    )


def _load_sa_metadata(creds_path: str) -> dict:
    """Read the SA JSON at ``creds_path`` and return its identity metadata.

    Raises HTTPException with structured detail on any failure: file missing,
    not JSON, not a service-account file, unreadable, etc.
    """
    import json

    if not creds_path:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "missing_credentials_path",
                "message": "No credentials_path configured for this calendar key.",
            },
        )

    # Canonicalize and resolve; refuse traversal-shaped paths.
    try:
        norm_path = os.path.realpath(creds_path)
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_credentials_path",
                "message": "credentials_path could not be resolved.",
            },
        ) from e

    # Constrain user-supplied creds_path to a known set of mount roots
    # via Path.relative_to() — the CodeQL-recognized sanitizer pattern.
    # Without this, an operator (or a UI bug) could submit a path like
    # "/etc/passwd" and trigger a file read against an arbitrary host
    # file. After this guard, `safe_path` is provably-rooted under one
    # of the allow-listed dirs and CAN be used in subsequent file ops.
    #
    # Past attempts using commonpath() in a list-loop weren't recognized
    # by CodeQL's py/path-injection analyzer; the relative_to() pattern
    # below is the canonical sanitizer per CodeQL's published
    # documentation.
    from pathlib import Path
    _candidate_path = Path(norm_path)
    safe_path: Path | None = None
    for _allowed in _ALLOWED_CREDENTIALS_DIRS:
        _allowed_real = Path(_allowed).resolve()
        try:
            _candidate_path.relative_to(_allowed_real)
        except ValueError:
            continue
        # `relative_to` succeeded → _candidate_path is provably under
        # _allowed_real. Construct the sanitized path by re-rooting at
        # the safe prefix to make the constraint visible to data-flow
        # analysis rather than relying on the unmodified user input.
        safe_path = _allowed_real / _candidate_path.relative_to(_allowed_real)
        break
    if safe_path is None:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_path_outside_allowed_dirs",
                "message": (
                    f"credentials_path '{creds_path}' resolves outside the allowed "
                    f"secrets directories ({', '.join(_ALLOWED_CREDENTIALS_DIRS)}). "
                    "Move the file under one of those mounts and update the path."
                ),
            },
        )

    if not safe_path.exists():
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "credentials_file_not_found",
                "message": f"No file at credentials_path '{creds_path}'.",
            },
        )

    if not safe_path.is_file():
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_path_not_a_file",
                "message": f"credentials_path '{creds_path}' is not a regular file.",
            },
        )

    try:
        with safe_path.open("r") as f:
            raw = f.read()
    except OSError as e:
        # Most common case here is a permissions error (e.g. file owned by
        # root with mode 600 and admin_ui running as appuser). Surface it
        # explicitly so the operator knows to chmod 640 + chgrp appuser.
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_file_unreadable",
                "message": (
                    f"Cannot read credentials file: {e}. "
                    "This is usually a permissions issue — the admin_ui "
                    "process needs read access (try chmod 640 + group "
                    "ownership 'appuser')."
                ),
            },
        ) from e

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_not_json",
                "message": "credentials_path file does not contain valid JSON.",
            },
        ) from e

    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_not_service_account",
                "message": "credentials_path does not point to a Google service-account JSON file.",
            },
        )

    required = ("client_email", "private_key", "private_key_id")
    if not all(data.get(k) for k in required):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_missing_fields",
                "message": f"Service account JSON missing required fields: {required}.",
            },
        )

    return {
        "client_email": data.get("client_email", ""),
        "client_id": data.get("client_id", ""),
        "project_id": data.get("project_id", ""),
        "private_key_id": data.get("private_key_id", ""),
    }


@router.get("/google-calendar/{key}/info")
async def get_google_calendar_info(key: str, credentials_path: Optional[str] = None):
    """Return SA identity metadata for a configured calendar entry.

    The operator needs `client_email` to share their calendar with the SA,
    and `client_id` for Domain-Wide Delegation setup. Both are surfaced so
    the operator never has to crack open the JSON file by hand.

    Accepts an optional ``credentials_path`` query parameter so the UI can
    load identity for unsaved form state (e.g. a manual path edit before
    Save). Without this, the UI would load stale identity from the
    persisted YAML for any path that's been typed but not saved. Symmetric
    with /verify's POST-body override. Codex feedback #4.
    """
    _validate_calendar_key_or_400(key)
    entry = _read_google_calendar_entry(key)
    # Override-then-fallback: if the caller passed credentials_path explicitly,
    # use that; otherwise fall back to the persisted entry's path.
    effective_path = (credentials_path or "").strip() or (entry.get("credentials_path") or "").strip()
    metadata = _load_sa_metadata(effective_path)
    return {
        "key": key,
        "calendar_id": entry.get("calendar_id", ""),
        "configured_timezone": entry.get("timezone", ""),
        **metadata,
    }


class _GoogleCalendarVerifyRequest(BaseModel):
    """Optional overrides so the UI can verify unsaved form state.

    All fields are optional; missing fields fall back to the persisted
    configuration for the calendar key. This means the operator can edit
    the form and click Verify without saving first — Codex feedback #1.
    """
    credentials_path: Optional[str] = None
    calendar_id: Optional[str] = None
    timezone: Optional[str] = None
    subject: Optional[str] = None  # For Domain-Wide Delegation (Phase 1)


def _verify_calendar_access_sync(
    creds_path: str,
    calendar_id: str,
    configured_timezone: str,
    subject: Optional[str],
) -> dict:
    """Blocking work: build SA creds, optionally impersonate, hit Calendar API.

    Run via asyncio.to_thread. Raises HTTPException with structured detail on
    any failure (so the FastAPI handler doesn't have to translate exceptions).

    Per Codex feedback #5: when ``subject`` is set, refresh the token and call
    ``calendars.get()`` as the impersonated user. Building the credential with
    ``with_subject()`` alone can succeed even when DWD scopes/admin consent
    haven't been configured — the failure only surfaces on the first API call.
    """
    import json

    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "google_libs_not_installed",
                "message": "google-auth + googleapiclient are required for verify.",
            },
        )

    # Constrain creds_path to the allow-listed secrets dirs before opening
    # the file. The verify endpoint accepts creds_path from the request body
    # (so operators can verify unsaved UI edits), so without this check it
    # could be used to read arbitrary host files. Same guard applied in
    # _load_sa_metadata and _discover_accessible_calendars; this closes the
    # gap CodeRabbit flagged on this endpoint specifically.
    try:
        norm_creds_path = os.path.realpath(creds_path)
    except Exception as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_credentials_path",
                "message": f"credentials_path could not be resolved: {e}",
            },
        ) from e
    _assert_creds_path_in_allowed_dir(norm_creds_path, creds_path)

    # Build SA creds. Failures here are credential-shape problems, not
    # API-side problems — distinguish them.
    try:
        creds = service_account.Credentials.from_service_account_file(
            norm_creds_path,
            scopes=["https://www.googleapis.com/auth/calendar"],
        )
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_credentials",
                "message": f"Could not load service-account credentials: {e}",
            },
        ) from e

    if subject:
        creds = creds.with_subject(subject)

    # Force a token refresh — surfaces DWD misconfiguration BEFORE we hit the
    # Calendar API. With DWD, with_subject() succeeds at construction but the
    # token mint can fail (admin consent not granted, scopes wrong, etc.).
    try:
        creds.refresh(Request())
    except Exception as e:
        # Heuristic: "unauthorized_client" is the canonical DWD-not-configured
        # response from Google's token endpoint.
        msg = str(e).lower()
        if subject and ("unauthorized_client" in msg or "invalid_grant" in msg):
            raise HTTPException(
                status_code=401,
                detail={
                    "error_code": "dwd_not_configured",
                    "message": (
                        f"Domain-Wide Delegation is not configured for "
                        f"subject '{subject}'. Add the service account's "
                        f"client_id (NOT email) at admin.google.com → "
                        f"Security → Access and data control → API controls "
                        f"→ Domain-wide delegation, with scope "
                        f"'https://www.googleapis.com/auth/calendar'. "
                        f"Underlying error: {e}"
                    ),
                },
            )
        raise HTTPException(
            status_code=401,
            detail={
                "error_code": "auth_failed",
                "message": f"Could not obtain access token: {e}",
            },
        )

    # Now hit the Calendar API. Distinguish 401/403/404 cleanly.
    try:
        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        cal = service.calendars().get(calendarId=calendar_id).execute()
    except HttpError as e:
        status = getattr(getattr(e, "resp", None), "status", None)
        # Try to extract Google's own error reason for nicer messages.
        try:
            err_payload = json.loads(e.content.decode("utf-8")) if hasattr(e, "content") else {}
            reason = (((err_payload.get("error") or {}).get("errors") or [{}])[0]).get("reason", "")
        except Exception:
            reason = ""

        if status == 401:
            raise HTTPException(
                status_code=401,
                detail={
                    "error_code": "auth_failed",
                    "message": f"Calendar API rejected the credentials (401). reason={reason!r}",
                },
            )
        if status == 403:
            # Most common cause: calendar exists but isn't shared with the SA.
            raise HTTPException(
                status_code=403,
                detail={
                    "error_code": "forbidden_calendar",
                    "message": (
                        f"The service account is not authorized to access "
                        f"calendar '{calendar_id}'. Most commonly this means "
                        f"the calendar hasn't been shared with the service "
                        f"account email. (HTTP 403, reason={reason!r})"
                    ),
                },
            )
        if status == 404:
            raise HTTPException(
                status_code=404,
                detail={
                    "error_code": "calendar_not_found",
                    "message": (
                        f"Calendar '{calendar_id}' not found. Check the ID — "
                        f"primary calendars use the user's email; secondary "
                        f"calendars look like 'c_xxx@group.calendar.google.com'."
                    ),
                },
            )
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "calendar_api_error",
                "message": f"Calendar API error: HTTP {status} reason={reason!r}",
            },
        )
    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "unknown",
                "message": f"Unexpected error during verify: {e}",
            },
        )

    actual_tz = cal.get("timeZone") or ""
    drift_warning = None
    if configured_timezone and actual_tz and configured_timezone != actual_tz:
        drift_warning = (
            f"Configured timezone '{configured_timezone}' does not match the "
            f"calendar's actual timezone '{actual_tz}'. Events will use the "
            f"configured timezone, which may produce wrong wall-clock times. "
            f"Update the Timezone field to match."
        )

    # Auto-subscribe: when Verify succeeds against a calendar that ISN'T in
    # the SA's calendarList, insert it so future discovery (calendarList.list)
    # actually returns it. Without this, calendars shared via "Share with
    # specific people" remain invisible to discovery even though they're
    # fully accessible via direct calendars.get(). Best-effort — the verify
    # itself succeeded, so we report success regardless of insert outcome.
    auto_subscribed = False
    try:
        # Cheap check: was this calendar already in the SA's calendarList?
        try:
            service.calendarList().get(calendarId=calendar_id).execute()
        except HttpError as e:
            # 404 here = not subscribed → insert it
            if getattr(getattr(e, "resp", None), "status", None) == 404:
                try:
                    service.calendarList().insert(body={"id": calendar_id}).execute()
                    auto_subscribed = True
                except HttpError as insert_err:
                    # If insert fails (e.g. policy block, quota), the verify
                    # is still valid — just no subscription. Don't surface
                    # as a failure to the user, but log so an operator
                    # debugging "why isn't this showing in the picker"
                    # can see what happened. CodeRabbit minor finding.
                    logger.debug(
                        "calendarList().insert failed for %s (auto-subscribe non-fatal): %s",
                        calendar_id, insert_err,
                    )
            else:
                logger.debug(
                    "calendarList().get returned non-404 error for %s (non-fatal): %s",
                    calendar_id, e,
                )
    except Exception as outer_err:
        logger.debug(
            "Auto-subscribe outer try failed for %s (non-fatal): %s",
            calendar_id, outer_err, exc_info=True,
        )

    return {
        "status": "ok",
        "calendar_summary": cal.get("summary", ""),
        "calendar_actual_timezone": actual_tz,
        "configured_timezone": configured_timezone,
        "drift_warning": drift_warning,
        "impersonating_subject": subject or None,
        "auto_subscribed": auto_subscribed,  # True iff we just added this to the SA's calendarList
    }


@router.post("/google-calendar/{key}/verify")
async def verify_google_calendar(key: str, override: Optional[_GoogleCalendarVerifyRequest] = None):
    """Verify that the configured (or about-to-be-configured) credentials can
    read the configured calendar. Returns structured success or 4xx with an
    error_code field the UI can display nicely.

    Override fields in the POST body win over persisted config so the UI can
    test unsaved form state without forcing a save first.
    """
    _validate_calendar_key_or_400(key)

    entry = _read_google_calendar_entry(key)

    # Effective config = persisted, with optional POST-body overrides on top.
    # Subject must initialize from the persisted entry too — without this,
    # API callers (or future UI paths) that omit subject in the POST body
    # would verify without impersonation and get a false success/failure.
    # Codex feedback #5.
    creds_path = (entry.get("credentials_path") or "").strip()
    calendar_id = (entry.get("calendar_id") or "").strip()
    configured_tz = (entry.get("timezone") or "").strip()
    persisted_subject = (entry.get("subject") or "").strip()
    subject: Optional[str] = persisted_subject or None
    if override is not None:
        if override.credentials_path is not None:
            creds_path = override.credentials_path.strip()
        if override.calendar_id is not None:
            calendar_id = override.calendar_id.strip()
        if override.timezone is not None:
            configured_tz = override.timezone.strip()
        if override.subject is not None:
            subject = override.subject.strip() or None

    if not creds_path:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "missing_credentials_path",
                "message": "No credentials_path configured or supplied for this calendar key.",
            },
        )
    if not calendar_id:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "missing_calendar_id",
                "message": "No calendar_id configured or supplied for this calendar key.",
            },
        )

    return await asyncio.to_thread(
        _verify_calendar_access_sync,
        creds_path,
        calendar_id,
        configured_tz,
        subject,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Google Calendar — JSON Upload + Auto-discover
# ─────────────────────────────────────────────────────────────────────────────
#
# Drag-drop upload flow. After file save, the endpoint authenticates as the
# uploaded SA and calls calendarList.list() to discover which calendars the
# SA has been shared with. The UI uses the discovery result to:
#   - Auto-fill calendar_id + timezone if exactly one calendar is accessible
#   - Show a picker if multiple calendars are accessible
#   - Show a "share your calendar with this email" hint if zero calendars
#
# This collapses what was a multi-step flow (SCP file, configure path,
# share calendar in Google UI, paste calendar ID, paste timezone, click
# Verify) into a single drag-drop that auto-fills the row and auto-verifies.

# Where uploaded SA files live. Bind-mounted between admin_ui (writer) and
# ai_engine (reader) by docker-compose.yml; this matches the existing path
# scheme used by VERTEX_CREDENTIALS_PATH.
GOOGLE_CALENDAR_SECRETS_DIR = "/app/project/secrets"

# Stable filename pattern keyed off the SA's client_email hash. This means:
# - Re-uploading the same SA (e.g. private key rotation) overwrites the same
#   file → existing UI/YAML credentials_path references stay valid.
# - Uploading a different SA writes to a different file → no silent collision.
# - Calendar UI key renames don't require renaming the file (keys are UI
#   labels, files are content-addressed). Per Codex feedback #3.
_CALENDAR_UPLOAD_FILENAME_RE = re.compile(r"^google-calendar-[a-f0-9]{12}\.json$")


def _calendar_filename_for_email(client_email: str) -> str:
    """Compute the stable filename for an uploaded SA file.

    sha256(client_email)[:12] is enough entropy to avoid accidental collisions
    while keeping the filename short and human-recognizable in `ls`.
    """
    import hashlib
    digest = hashlib.sha256(client_email.encode("utf-8")).hexdigest()[:12]
    return f"google-calendar-{digest}.json"


def _resolve_calendar_secret_path(filename: str) -> str:
    """Resolve `filename` to an absolute path under GOOGLE_CALENDAR_SECRETS_DIR.

    Refuses anything outside the secrets dir (path traversal protection) or
    that doesn't match the stable-hash filename pattern. Returns the
    canonical absolute path. Per Codex feedback #2.
    """
    if not _CALENDAR_UPLOAD_FILENAME_RE.fullmatch(filename or ""):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_filename",
                "message": "Filename must match the stable-hash pattern google-calendar-XXXXXXXXXXXX.json.",
            },
        )
    candidate = os.path.realpath(os.path.join(GOOGLE_CALENDAR_SECRETS_DIR, filename))
    secrets_dir = os.path.realpath(GOOGLE_CALENDAR_SECRETS_DIR)
    # Final defense: must be a direct child of the secrets dir
    if os.path.dirname(candidate) != secrets_dir:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "path_outside_secrets_dir",
                "message": "Resolved path escapes the secrets directory.",
            },
        )
    return candidate


def _discover_accessible_calendars(creds_path: str) -> dict:
    """Authenticate as the SA and list all calendars it can access.

    Returns a dict with two keys:
      "ok": True/False
      "calendars": [{ id, summary, timezone, access_role }, ...]  (only on success)
      "error_code"/"error_message" on failure

    Failures here are non-fatal for the upload itself — the file IS saved
    even if discovery fails. The UI shows a yellow "Re-check" button.
    """
    try:
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
    except ImportError:
        return {
            "ok": False,
            "error_code": "google_libs_not_installed",
            "error_message": "google-auth + googleapiclient are required to discover calendars.",
        }

    # Constrain creds_path to known secrets dirs (defense-in-depth — same
    # rationale as in _load_sa_metadata; keeps CodeQL happy and prevents
    # this endpoint from being a vector for reading arbitrary host files).
    try:
        norm_creds = os.path.realpath(creds_path)
    except Exception:
        return {"ok": False, "error_code": "invalid_credentials_path",
                "error_message": "credentials_path could not be resolved."}
    try:
        _assert_creds_path_in_allowed_dir(norm_creds, creds_path)
    except HTTPException:
        return {"ok": False, "error_code": "credentials_path_disallowed",
                "error_message": "The calendar credential path is outside the allowed directory."}

    try:
        creds = service_account.Credentials.from_service_account_file(
            norm_creds,
            scopes=["https://www.googleapis.com/auth/calendar"],
        )
    except Exception as exc:
        logger.warning("Google Calendar discovery failed (%s, %s)", "invalid_credentials", type(exc).__name__)
        return {"ok": False, "error_code": "invalid_credentials", "error_message": "The calendar credential file could not be parsed."}

    try:
        creds.refresh(Request())
    except Exception as exc:
        logger.warning("Google Calendar discovery failed (%s, %s)", "auth_failed", type(exc).__name__)
        return {"ok": False, "error_code": "auth_failed", "error_message": "Google Calendar could not authenticate the service account."}

    try:
        service = build("calendar", "v3", credentials=creds, cache_discovery=False)
        result = service.calendarList().list(maxResults=250).execute()
    except HttpError as e:
        status = getattr(getattr(e, "resp", None), "status", None)
        status = status if type(status) is int and 100 <= status <= 599 else None
        logger.warning("Google Calendar list request failed (HTTP %s)", status)
        return {
            "ok": False,
            "error_code": f"calendar_list_http_{status or 'unknown'}",
            "error_message": "Google Calendar refused the calendar list request.",
        }
    except Exception as exc:
        logger.warning("Google Calendar discovery failed (%s, %s)", "unknown", type(exc).__name__)
        return {"ok": False, "error_code": "unknown", "error_message": "Google Calendar discovery failed."}

    calendars = []
    for c in result.get("items", []) or []:
        calendars.append({
            "id": c.get("id", ""),
            "summary": c.get("summary", ""),
            "timezone": c.get("timeZone", ""),
            "access_role": c.get("accessRole", ""),
        })
    # Surface higher-permission calendars first so the UI's auto-pick prefers
    # the most useful one when there are multiples
    role_priority = {"owner": 0, "writer": 1, "reader": 2, "freeBusyReader": 3}
    calendars.sort(key=lambda c: (role_priority.get(c["access_role"], 99), c["summary"].lower()))
    return {"ok": True, "calendars": calendars}


@router.post("/google-calendar/credentials")
async def upload_google_calendar_credentials(file: UploadFile = File(...)):
    """Upload a Google service-account JSON file and discover accessible calendars.

    Single round-trip:
      1. Validate the upload (size, JSON shape, SA shape)
      2. Compute stable-hash filename (so re-uploading same SA reuses path)
      3. Write atomically to secrets/<filename> with broad-read perms so the
         ai_engine container's appuser can read the file at runtime
      4. Authenticate as the SA and call calendarList.list() to discover
         which calendars the SA has been shared with
      5. Return identity + container path + accessible calendar list

    The UI uses the response to:
      - Auto-fill calendar_id + timezone if exactly 1 calendar is accessible
      - Show a picker if >1 calendars are accessible
      - Tell the operator to share their calendar with the SA email if 0
    """
    import json

    # Hard cap on file size — SA JSONs are ~2KB; anything close to 100KB is
    # almost certainly malicious or wrong. Read into memory directly because
    # we need to validate JSON shape before touching disk.
    MAX_BYTES = 100 * 1024
    raw = await file.read()
    if not raw:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "empty_file", "message": "Uploaded file is empty."},
        )
    if len(raw) > MAX_BYTES:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "file_too_large",
                "message": f"Service account JSON files are typically 2-3 KB; rejected file is {len(raw)} bytes (cap {MAX_BYTES}).",
            },
        )

    try:
        data = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "credentials_not_json", "message": "Uploaded file is not valid JSON."},
        )

    if not isinstance(data, dict) or data.get("type") != "service_account":
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_not_service_account",
                "message": "Uploaded JSON must be a Google service-account key (type: service_account).",
            },
        )

    required = ("client_email", "private_key", "private_key_id")
    if not all(data.get(k) for k in required):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "credentials_missing_fields",
                "message": f"Service-account JSON is missing required fields: {required}.",
            },
        )

    client_email = data["client_email"]
    filename = _calendar_filename_for_email(client_email)
    target_path = _resolve_calendar_secret_path(filename)
    container_path = f"{GOOGLE_CALENDAR_SECRETS_DIR}/{filename}"

    # Detect overwrite for the UI to surface "replaced existing credential"
    # — Codex feedback #3 about key rotation visibility
    was_replaced = os.path.exists(target_path)
    previous_key_id: Optional[str] = None
    if was_replaced:
        try:
            with open(target_path, "r") as f:
                prev_data = json.load(f)
            previous_key_id = prev_data.get("private_key_id")
        except Exception:
            previous_key_id = None

    # Atomic write: tmp + replace, so a crash mid-write doesn't leave an
    # invalid file at the target path. Use a unique tmp filename per
    # request (PID + monotonic counter via uuid) so two concurrent uploads
    # of the same SA file don't race on os.replace — each request writes
    # its own tmp and they replace serially. Without this, a second upload
    # could see the first's half-written tmp and either overwrite mid-
    # write or replace away from a corrupted source.
    import uuid
    os.makedirs(GOOGLE_CALENDAR_SECRETS_DIR, exist_ok=True)
    tmp_path = f"{target_path}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp_path, "wb") as f:
            f.write(raw)
        # 0o640 is the minimum permission set required by AAVA's split-
        # container architecture: admin_ui (writer, runs as root) owns the
        # file; ai_engine (reader, runs as `appuser` in the `asterisk`
        # group) reads via group permissions; world has no access. Going
        # tighter (0o600 / owner-only) would block ai_engine from reading
        # the SA credential and break the calendar tool entirely.
        # CodeQL still flags 0o640 as "group-readable", which is true but
        # a deliberate cross-container boundary, not a security weakness —
        # the bind-mount is scoped to two specific containers and group
        # membership is set at image-build time, not at runtime. The
        # `nosec` annotation below documents this intent so the warning
        # doesn't keep recurring on every rescan.
        os.chmod(tmp_path, 0o640)  # nosec B103 - cross-container read; see comment above
        os.replace(tmp_path, target_path)
    except OSError as e:
        # Clean up the .tmp on failure
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "write_failed",
                "message": f"Failed to write credentials file: {e}",
            },
        )

    # Now discover which calendars the SA can actually access. This is done
    # in a thread because both creds.refresh() and the API call are blocking.
    # Failures here are NON-fatal for the upload — the file is on disk
    # successfully; the UI just falls back to the manual-fill flow.
    discovery = await asyncio.to_thread(_discover_accessible_calendars, target_path)

    return {
        "status": "success",
        "filename": filename,
        "container_path": container_path,
        "replaced": was_replaced,
        "previous_key_id": previous_key_id,
        "identity": {
            "client_email": client_email,
            "client_id": data.get("client_id", ""),
            "project_id": data.get("project_id", ""),
            "private_key_id": data.get("private_key_id", ""),
        },
        "discovery": discovery,
    }


@router.delete("/google-calendar/credentials/{filename}")
async def delete_google_calendar_credentials(filename: str):
    """Remove an uploaded SA credentials file.

    Only filenames matching the stable-hash pattern are accepted; any other
    shape is rejected with 400 (path traversal protection). Returns 404 if
    the file doesn't exist (idempotent-ish — repeated DELETEs after the
    first are safe to retry but the second one tells the operator the file
    was already gone).

    Refuses to delete if any other calendar entry still references the
    same credentials file. Filenames are content-addressed by client_email,
    so reusing one SA across multiple calendar keys is intentional and
    common (e.g., one SA managing multiple calendars in the same domain).
    Without this check, deleting via one key would silently break every
    OTHER key that pointed at the same file.
    """
    # Resolve the requested filename inside the secrets dir. The helper
    # validates the filename pattern + path-traversal protection, but
    # CodeQL doesn't trace value-flow through helpers, so we re-state the
    # constraint inline below using Path.relative_to() — the canonical
    # CodeQL-recognized sanitizer. (Same approach as _load_sa_metadata.)
    target_path = _resolve_calendar_secret_path(filename)
    from pathlib import Path
    _secrets_dir = Path(GOOGLE_CALENDAR_SECRETS_DIR).resolve()
    _candidate = Path(target_path).resolve()
    try:
        _candidate.relative_to(_secrets_dir)
    except ValueError:
        # Defense-in-depth — should be unreachable given
        # _resolve_calendar_secret_path's filename regex + dirname check,
        # but keeps the constraint visible to static analysis.
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "path_outside_secrets_dir",
                "message": "Resolved path escapes the secrets directory.",
            },
        )
    # Reconstruct the safe path explicitly under the secrets dir so the
    # sanitization is visible to data-flow analysis rather than relying
    # on the unmodified input.
    safe_target_path = _secrets_dir / _candidate.relative_to(_secrets_dir)
    if not safe_target_path.exists():
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "credentials_file_not_found",
                "message": f"No credentials file at {filename}.",
            },
        )

    # Check for other calendar entries still pointing at this file
    container_path = f"{GOOGLE_CALENDAR_SECRETS_DIR}/{filename}"
    try:
        merged = _read_merged_config_dict()
    except Exception:
        merged = {}
    referenced_by: list[str] = []
    cals = ((merged.get("tools") or {}).get("google_calendar") or {}).get("calendars") or {}
    if isinstance(cals, dict):
        for k, v in cals.items():
            if not isinstance(v, dict):
                continue
            entry_path = (v.get("credentials_path") or "").strip()
            if not entry_path:
                continue
            try:
                entry_real = os.path.realpath(entry_path)
            except Exception:
                entry_real = entry_path
            if entry_real == str(safe_target_path) or entry_path == container_path:
                referenced_by.append(str(k))
    if referenced_by:
        raise HTTPException(
            status_code=409,
            detail={
                "error_code": "credentials_file_in_use",
                "message": (
                    f"Cannot delete '{filename}': still referenced by calendar "
                    f"key(s) {sorted(referenced_by)}. Remove or reassign those "
                    f"calendar entries first, then retry the delete."
                ),
                "referenced_by": sorted(referenced_by),
            },
        )
    try:
        # safe_target_path is provably under _secrets_dir via the
        # Path.relative_to() guard above. Using the Path object's
        # unlink() method here keeps the data-flow chain explicit
        # for static analysis.
        safe_target_path.unlink()
    except OSError as e:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "delete_failed",
                "message": f"Failed to remove credentials file: {e}",
            },
        ) from e
    return {"status": "success", "filename": filename}


# ─────────────────────────────────────────────────────────────────────────────
# Microsoft Calendar — Device-Code OAuth + Verify
# ─────────────────────────────────────────────────────────────────────────────

MICROSOFT_CALENDAR_SECRETS_DIR = "/app/project/secrets"
# V1 is single-account by design: only `accounts.default` is supported.
# The token-cache file path is therefore a literal constant — never derived
# from user input. When multi-account ships (V2), this constraint can be
# lifted and the path will be derived from a per-account allowlist. Keeping
# the path as a literal is what lets CodeQL's `py/path-injection` query
# treat the value as untainted; it's also what the deployed product
# contract has been all along (UI hardcodes `account_key="default"`,
# docs document one-account V1).
MICROSOFT_CALENDAR_TOKEN_CACHE_PATH = (
    f"{MICROSOFT_CALENDAR_SECRETS_DIR}/microsoft-calendar-default-token-cache.json"
)
_MS_TENANT_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")
_MS_CLIENT_ID_PATTERN = re.compile(r"^[0-9a-fA-F-]{32,64}$")
_MS_DEVICE_FLOWS: dict[str, dict] = {}


def _ms_flow_lock():
    import threading
    if not hasattr(_ms_flow_lock, "_lock"):
        _ms_flow_lock._lock = threading.Lock()  # type: ignore[attr-defined]
    return _ms_flow_lock._lock  # type: ignore[attr-defined]


def _validate_ms_account_key_or_400(key: str) -> str:
    """V1 supports exactly one Microsoft Calendar account: `default`.

    Rejecting all other keys with a literal-string equality check (rather
    than a regex pattern) is the simplest contract that matches what the
    UI already enforces and what the docs document, and it lets CodeQL's
    `py/path-injection` query treat any downstream path that depends on
    the validated key as untainted (a literal-string equality check is a
    recognized sanitizer; `re.fullmatch` against a character class is
    not). When multi-account ships in V2, this validator can grow to
    accept a finite allowlist of keys; the path resolver should then
    derive from a per-key allowlist rather than a free-form string.
    """
    candidate = (key if isinstance(key, str) else "").strip()
    if candidate != "default":
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "unsupported_account_key",
                "message": (
                    "Microsoft Calendar V1 supports only account_key='default'. "
                    "Multi-account support is planned for a future release."
                ),
            },
        )
    return "default"


def _validate_ms_tenant_client_or_400(tenant_id: str, client_id: str) -> tuple[str, str]:
    tenant = (tenant_id or "").strip()
    client = (client_id or "").strip()
    if not tenant or not _MS_TENANT_PATTERN.fullmatch(tenant):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_tenant_id",
                "message": "tenant_id must be an explicit Entra tenant id or tenant domain. Do not use 'common' in V1.",
            },
        )
    if tenant.lower() == "common":
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "common_tenant_not_supported",
                "message": "Microsoft Calendar V1 requires an explicit tenant_id, not /common.",
            },
        )
    if not client or not _MS_CLIENT_ID_PATTERN.fullmatch(client):
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "invalid_client_id",
                "message": "client_id must be the Application (client) ID from Azure App registrations.",
            },
        )
    return tenant, client


def _ms_token_cache_path_for_key(account_key: str) -> str:
    # V1 single-account: validate the key (only "default" is accepted) and
    # return the literal constant path. No user-controlled bytes flow into
    # the result.
    _validate_ms_account_key_or_400(account_key)
    return MICROSOFT_CALENDAR_TOKEN_CACHE_PATH


class _MicrosoftDeviceStartRequest(BaseModel):
    tenant_id: str
    client_id: str
    account_key: str = "default"


class _MicrosoftVerifyRequest(BaseModel):
    tenant_id: Optional[str] = None
    client_id: Optional[str] = None
    token_cache_path: Optional[str] = None
    user_principal_name: Optional[str] = None
    calendar_id: Optional[str] = None
    timezone: Optional[str] = None
    account_key: str = "default"
    teams_enabled: Optional[StrictBool] = None


class _MicrosoftDisconnectRequest(BaseModel):
    token_cache_path: Optional[str] = None
    account_key: str = "default"


def _ms_graph_request_with_token(token: str, method: str, path: str, body: Optional[dict] = None) -> dict:
    import json
    import urllib.error
    import urllib.request

    # Accept either a relative path (e.g. "/me") or an absolute Graph URL
    # (e.g. an "@odata.nextLink" returned from a paginated response). Same
    # shape as `MicrosoftGraphClient._request` in the runtime client.
    if path.startswith("https://"):
        url = path
    else:
        url = f"https://graph.microsoft.com/v1.0{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Prefer": 'outlook.timezone="UTC"',
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw}
        raise HTTPException(
            status_code=e.code,
            detail={
                "error_code": "microsoft_graph_error",
                "message": ((payload.get("error") or {}).get("message") or f"Microsoft Graph HTTP {e.code}"),
                "graph": payload,
            },
        )


def _persist_ms_token_cache(cache, account_key: str) -> None:
    # Derive the cache path from the validated account_key (regex-allowlisted
    # in `_ms_token_cache_path_for_key`). The user-supplied token_cache_path
    # never reaches `os.path.*` operations — see Codex review feedback on PR
    # #357 for context (CodeQL py/path-injection couldn't track the previous
    # sanitizer through a function return).
    safe_path = _ms_token_cache_path_for_key(account_key)
    import portalocker  # type: ignore

    os.makedirs(os.path.dirname(safe_path), exist_ok=True)
    lock_path = f"{safe_path}.lock"
    with portalocker.Lock(lock_path, timeout=10):
        tmp_path = f"{safe_path}.tmp"
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(cache.serialize())
        # Owner-only (0o600). admin_ui and ai_engine both run as uid 1000 in
        # the production containers, so they share owner-rw access; no group
        # bit is required for cross-container token-cache coordination.
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, safe_path)
        try:
            os.chmod(safe_path, 0o600)
        except OSError:
            pass


def _ms_device_flow_worker(flow_id: str, tenant_id: str, client_id: str, account_key: str) -> None:
    import msal  # type: ignore

    cache = msal.SerializableTokenCache()
    app = msal.PublicClientApplication(
        client_id,
        authority=f"https://login.microsoftonline.com/{tenant_id}",
        token_cache=cache,
    )
    with _ms_flow_lock():
        flow = dict(_MS_DEVICE_FLOWS.get(flow_id, {}).get("flow") or {})
    try:
        result = app.acquire_token_by_device_flow(flow)
        if not result or "access_token" not in result:
            with _ms_flow_lock():
                _MS_DEVICE_FLOWS[flow_id]["status"] = "error"
                _MS_DEVICE_FLOWS[flow_id]["error"] = {
                    "error_code": "authorization_failed",
                    "message": "Microsoft device-code authorization failed.",
                }
            return
        # This cache is fresh for the explicitly authorized device flow. Persist
        # its canonical MSAL username, rather than a Graph mail address/alias that
        # will fail the runtime's strict configured-account lookup on upgrade.
        claimed_username = str(
            (result.get("id_token_claims") or {}).get("preferred_username") or ""
        ).strip()
        cached_accounts = app.get_accounts()
        matches = [
            item
            for item in cached_accounts
            if isinstance(item.get("username"), str)
            and item["username"].casefold() == claimed_username.casefold()
        ]
        signed_in = None
        if len(matches) == 1:
            signed_in = matches[0]
        elif len(cached_accounts) == 1:
            signed_in = cached_accounts[0]
        username = (signed_in or {}).get("username")
        if not isinstance(username, str) or not username.strip():
            raise ValueError(
                "Cannot identify the account authorized by this device flow; "
                "retry Connect with the intended scheduling account."
            )
        username = username.strip()
        _persist_ms_token_cache(cache, account_key)
        # Capture the canonical cache path for the success payload. The
        # caller surfaces this in /devices/poll so the UI can show where
        # the token cache landed. Was referenced at the result-dict
        # assembly below but never defined in this scope — CodeRabbit
        # critical on PR #396.
        token_cache_path = _ms_token_cache_path_for_key(account_key)
        access_token = result["access_token"]
        me = _ms_graph_request_with_token(access_token, "GET", "/me")
        # Paginate /me/calendars. Without this, accounts with many calendars
        # would see a truncated picker on Connect (caught by CodeRabbit on
        # PR #357). Mirrors `MicrosoftGraphClient.list_calendars()`'s shape.
        calendars: list = []
        next_url: Optional[str] = "/me/calendars"
        while next_url:
            page = _ms_graph_request_with_token(access_token, "GET", next_url)
            calendars.extend(page.get("value") or [])
            next_url = page.get("@odata.nextLink")
        with _ms_flow_lock():
            _MS_DEVICE_FLOWS[flow_id]["status"] = "success"
            _MS_DEVICE_FLOWS[flow_id]["result"] = {
                "token_cache_path": token_cache_path,
                "user_principal_name": username,
                "display_name": me.get("displayName") or "",
                "mail": me.get("mail") or "",
                "calendars": [
                    {
                        "id": cal.get("id"),
                        "name": cal.get("name"),
                        "is_default_calendar": cal.get("isDefaultCalendar"),
                    }
                    for cal in calendars
                ],
            }
    except Exception as exc:
        logger.warning("Microsoft device-code flow failed (%s)", type(exc).__name__)
        with _ms_flow_lock():
            _MS_DEVICE_FLOWS[flow_id]["status"] = "error"
            _MS_DEVICE_FLOWS[flow_id]["error"] = {
                "error_code": "authorization_failed",
                "message": "Microsoft device-code authorization failed.",
            }


@router.post("/microsoft-calendar/device/start")
async def start_microsoft_calendar_device_flow(req: _MicrosoftDeviceStartRequest):
    import threading
    import time
    import uuid

    try:
        import msal  # type: ignore
    except ImportError:
        raise HTTPException(
            status_code=500,
            detail={
                "error_code": "msal_not_installed",
                "message": "msal is required for Microsoft Calendar device-code OAuth.",
            },
        )

    tenant_id, client_id = _validate_ms_tenant_client_or_400(req.tenant_id, req.client_id)
    account_key = _validate_ms_account_key_or_400(req.account_key or "default")
    token_cache_path = _ms_token_cache_path_for_key(account_key)

    app = msal.PublicClientApplication(
        client_id,
        authority=f"https://login.microsoftonline.com/{tenant_id}",
    )
    # MSAL Python only treats `openid`, `profile`, and `offline_access` as
    # reserved — it auto-adds those itself and raises ValueError if the
    # caller passes them. `User.Read` is a regular Graph delegated
    # permission and MUST be requested explicitly; otherwise the issued
    # access token cannot call `/me` (Authorization_RequestDenied 403),
    # which we use post-auth to confirm the signed-in identity.
    flow = app.initiate_device_flow(scopes=["User.Read", "Calendars.ReadWrite"])
    if not flow or "user_code" not in flow:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "device_flow_start_failed",
                "message": "Could not start Microsoft device-code flow.",
            },
        )

    flow_id = uuid.uuid4().hex
    now = int(time.time())
    with _ms_flow_lock():
        _MS_DEVICE_FLOWS[flow_id] = {
            "status": "pending",
            "flow": flow,
            "created_at": now,
            "expires_at": now + int(flow.get("expires_in") or 900),
            "tenant_id": tenant_id,
            "client_id": client_id,
            "account_key": account_key,
            "token_cache_path": token_cache_path,
        }
    worker = threading.Thread(
        target=_ms_device_flow_worker,
        args=(flow_id, tenant_id, client_id, account_key),
        daemon=True,
    )
    worker.start()
    return {
        "status": "pending",
        "flow_id": flow_id,
        "user_code": flow.get("user_code"),
        "verification_uri": flow.get("verification_uri") or flow.get("verification_url"),
        "message": flow.get("message"),
        "expires_in": flow.get("expires_in"),
        "interval": flow.get("interval", 5),
    }


@router.get("/microsoft-calendar/device/status/{flow_id}")
async def get_microsoft_calendar_device_flow_status(flow_id: str):
    import time

    if not re.fullmatch(r"^[a-f0-9]{32}$", flow_id or ""):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "invalid_flow_id", "message": "Invalid device flow id."},
        )
    with _ms_flow_lock():
        item = dict(_MS_DEVICE_FLOWS.get(flow_id) or {})
    if not item:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "flow_not_found", "message": "Microsoft device flow not found or expired."},
        )
    if item.get("status") == "pending" and item.get("expires_at") and int(time.time()) > int(item["expires_at"]):
        with _ms_flow_lock():
            if flow_id in _MS_DEVICE_FLOWS:
                _MS_DEVICE_FLOWS[flow_id]["status"] = "expired"
        item["status"] = "expired"
    response = {
        "status": item.get("status"),
        "expires_at": item.get("expires_at"),
        "account_key": item.get("account_key"),
    }
    if item.get("result"):
        response["result"] = item["result"]
    if item.get("error"):
        response["error"] = item["error"]
    return response


def _read_microsoft_calendar_account(account_key: str) -> dict:
    try:
        merged = _read_merged_config_dict()
    except Exception:
        return {}
    ms_cfg = (merged.get("tools") or {}).get("microsoft_calendar") or {}
    accounts = ms_cfg.get("accounts") or {}
    if isinstance(accounts, dict) and account_key in accounts and isinstance(accounts[account_key], dict):
        return accounts[account_key]
    return ms_cfg if isinstance(ms_cfg, dict) else {}


@router.post("/microsoft-calendar/verify")
async def verify_microsoft_calendar(req: _MicrosoftVerifyRequest):
    project_root = getattr(settings, "PROJECT_ROOT", None)
    if project_root and project_root not in sys.path:
        sys.path.insert(0, project_root)
    from src.tools.business.ms_graph_client import MicrosoftAccountConfig, MicrosoftGraphApiError, MicrosoftGraphClient
    from src.tools.business.microsoft_teams import require_teams_calendar, teams_enabled
    from src.tools.business.microsoft_booking import BookingValidationError

    account_key = _validate_ms_account_key_or_400(req.account_key or "default")
    persisted = _read_microsoft_calendar_account(account_key)
    tenant_id = (req.tenant_id if req.tenant_id is not None else persisted.get("tenant_id", "") or "").strip()
    client_id = (req.client_id if req.client_id is not None else persisted.get("client_id", "") or "").strip()
    token_cache_path = (req.token_cache_path if req.token_cache_path is not None else persisted.get("token_cache_path", "") or "").strip()
    user_principal_name = (
        req.user_principal_name if req.user_principal_name is not None else persisted.get("user_principal_name", "") or ""
    ).strip()
    calendar_id = (req.calendar_id if req.calendar_id is not None else persisted.get("calendar_id", "") or "").strip()
    timezone = (req.timezone if req.timezone is not None else persisted.get("timezone", "") or "UTC").strip() or "UTC"

    _validate_ms_tenant_client_or_400(tenant_id, client_id)
    # Derive the path from the validated account_key. Any user-supplied
    # token_cache_path is accepted only as a basename consistency check —
    # it never reaches `os.path.*` operations. (Codex review feedback on
    # PR #357: CodeQL py/path-injection couldn't track the previous
    # sanitizer through a function return; deriving from account_key
    # eliminates the user-controlled path data entirely.)
    safe_token_path = _ms_token_cache_path_for_key(account_key)
    if token_cache_path:
        posted_basename = os.path.basename(token_cache_path)
        if posted_basename and posted_basename != os.path.basename(safe_token_path):
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "token_cache_path_mismatch",
                    "message": (
                        "Supplied token_cache_path does not match the canonical path "
                        "derived from account_key. Omit token_cache_path or align it "
                        "to the canonical filename."
                    ),
                },
            )
    # `safe_token_path` is `MICROSOFT_CALENDAR_TOKEN_CACHE_PATH`, a literal
    # constant — no user input can affect it (V1 is single-account; the
    # validator above only accepts `account_key="default"`).
    if not os.path.exists(safe_token_path):
        raise HTTPException(
            status_code=401,
            detail={
                "error_code": "auth_expired",
                "message": "Microsoft Calendar is not connected yet. Use Connect to authorize this account.",
            },
        )
    missing = [
        name for name, value in {
            "user_principal_name": user_principal_name,
            "calendar_id": calendar_id,
        }.items() if not value
    ]
    if missing:
        raise HTTPException(
            status_code=400,
            detail={
                "error_code": "missing_fields",
                "message": f"Missing required Microsoft Calendar fields: {', '.join(missing)}.",
            },
        )

    account = MicrosoftAccountConfig(
        tenant_id=tenant_id,
        client_id=client_id,
        token_cache_path=safe_token_path,
        user_principal_name=user_principal_name,
        calendar_id=calendar_id,
        timezone=timezone,
    )
    client = MicrosoftGraphClient(account)
    try:
        me = await asyncio.to_thread(client.me)
        # Graph may enumerate a different ID representation for the same calendar.
        # The configured endpoint is authoritative; never choose a default/name match.
        matched = await asyncio.to_thread(client.get_calendar)
    except MicrosoftGraphApiError as exc:
        raise HTTPException(
            status_code=exc.status or 400,
            detail={
                "error_code": exc.error_code,
                "message": ("Verify the signed-in account and correct user_principal_name."
                            if exc.error_code == "account_identity_mismatch"
                            else "Microsoft Graph could not verify the selected calendar."),
            },
        )
    if not isinstance(matched, dict) or not matched.get("id"):
        raise HTTPException(
            status_code=404,
            detail={
                "error_code": "calendar_not_found",
                "message": "The connected Microsoft account cannot see the configured calendar_id.",
            },
        )
    if matched.get("canEdit") is False:
        raise HTTPException(status_code=403, detail={"error_code": "calendar_read_only", "message": "The selected calendar is read-only; choose an editable calendar."})
    try:
        mode = req.teams_enabled
        if mode is None:
            mode = teams_enabled((_read_merged_config_dict().get("tools") or {}).get("microsoft_calendar") or {})
        if mode:
            require_teams_calendar(matched)
    except BookingValidationError as exc:
        raise HTTPException(status_code=400, detail={"error_code": exc.code, "message": str(exc)})
    return {
        "status": "ok",
        "can_edit": matched.get("canEdit"),
        "user_principal_name": me.get("userPrincipalName") or user_principal_name,
        "display_name": me.get("displayName") or "",
        "calendar_id": calendar_id,
        "calendar_name": matched.get("name") or "",
        "configured_timezone": timezone,
        "teams_enabled": mode,
        "teams_supported": "teamsForBusiness" in (matched.get("allowedOnlineMeetingProviders") or []),
        "allowed_online_meeting_providers": matched.get("allowedOnlineMeetingProviders") or [],
    }


@router.post("/microsoft-calendar/disconnect")
async def disconnect_microsoft_calendar(req: _MicrosoftDisconnectRequest):
    account_key = _validate_ms_account_key_or_400(req.account_key or "default")
    # Derive the path from the validated account_key (regex-allowlisted).
    # Any user-supplied token_cache_path is accepted only as a basename
    # consistency check — it never reaches `os.path.*` operations. (See
    # Codex review feedback on PR #357.)
    safe_path = _ms_token_cache_path_for_key(account_key)
    posted = (req.token_cache_path or "").strip()
    if posted:
        posted_basename = os.path.basename(posted)
        if posted_basename and posted_basename != os.path.basename(safe_path):
            raise HTTPException(
                status_code=400,
                detail={
                    "error_code": "token_cache_path_mismatch",
                    "message": (
                        "Supplied token_cache_path does not match the canonical path "
                        "derived from account_key. Omit token_cache_path or align it "
                        "to the canonical filename."
                    ),
                },
            )
    removed = False
    # `safe_path` is `MICROSOFT_CALENDAR_TOKEN_CACHE_PATH`, a literal
    # constant — no user input can affect it (V1 is single-account; the
    # validator above only accepts `account_key="default"`). The `.lock`
    # sibling shares the same trusted prefix.
    for path in (safe_path, f"{safe_path}.lock"):
        try:
            if os.path.exists(path):
                os.remove(path)
                removed = True
        except OSError as exc:
            raise HTTPException(
                status_code=500,
                detail={
                    "error_code": "disconnect_failed",
                    "message": f"Failed to remove Microsoft token cache: {exc}",
                },
            ) from exc
    return {"status": "success", "removed": removed, "token_cache_path": safe_path}


@router.get("/providers/voice-catalog/{kind}")
async def get_provider_voice_catalog(kind: str):
    """Voice choices for the provider editor, including the first unsaved instance."""
    return provider_voice_meta(kind)


@router.get("/providers/meta")
@policy(cap("config.read"))
async def get_providers_voice_meta():
    """Per-provider voice metadata for the Agent form (v7.3.0).

    Returns each configured provider instance with its full-agent kind,
    voice_mode (static | freeform | platform_managed | unsupported), the
    curated voice list for that kind, and the instance's configured default
    voice. Deepgram entries also expose their normalized Voice Agent language
    so the Agent form cannot offer a voice that runtime preflight will reject.
    Catalog + kind inference live in src/utils/voice_catalog.py (single source
    shared with the engine's soft validation).
    """
    cfg = _read_merged_config_dict() or {}
    providers = cfg.get("providers") or {}
    out = []
    for name, entry in providers.items():
        if not isinstance(entry, dict):
            continue
        kind = full_agent_kind(name, entry)
        meta = provider_voice_meta(kind)
        voice_field = meta.get("voice_field")
        default_voice = entry.get(voice_field) if voice_field else None
        agent_language = None
        tts_version = None
        if kind == "deepgram":
            raw_language = str(entry.get("agent_language") or "en").strip().lower()
            agent_language = raw_language.replace("_", "-").split("-", 1)[0] or "en"
            from src.config.loaders import _expand_env_vars_with_defaults
            with _temporary_dotenv(settings.ENV_PATH):
                version = _expand_env_vars_with_defaults(str(entry.get("tts_version") or "v1"))
                tts_version = "v2" if version == "v2" else "v1"
        out.append({
            "name": name,
            "kind": kind,
            "is_full_agent": kind is not None,
            "enabled": bool(entry.get("enabled", True)),
            "voice_mode": meta["voice_mode"],
            "voices": meta["voices"],
            "default_voice": default_voice,
            "agent_language": agent_language,
            "tts_version": tts_version,
        })
    return {"providers": out}
