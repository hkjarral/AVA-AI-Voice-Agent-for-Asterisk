"""Materialize route-equivalent agent text in a single audited SQLite batch."""
from contextlib import redirect_stdout
from dataclasses import asdict, dataclass
import json
import logging
import os
from pathlib import Path
import stat
import subprocess
import sys
from uuid import uuid4

import agents_store
from agents_store import AgentsStore, _now
from services.admin_state_migration import journal_path
from services.agent_writes import audit_mutation, observe_agents, store_operation
from services.config_actor import MIGRATION
from services.config_writers import writer_lock
from services.revisions import RevisionStore
from src.core.agent_text_markers import owns_text, text_hash
from src.core.agent_text_ownership import assess_agent_text


@dataclass(frozen=True)
class Edit:
    slug: str
    fields: dict
    sources: dict


def _inheriting(row, field):
    return not row.get(field + "_owned_at") and not row.get(field + "_owned_hash") and not row.get(field)


def _private_literals(config):
    from services.secret_keys import is_secret_env_value
    from services.yaml_secrets import credential_literals

    private = {value for name, value in os.environ.items() if value and is_secret_env_value(name, value)}
    if hasattr(config, "model_dump"):
        private.update(credential_literals(config.model_dump()))
    return private


def _private_text(value, private):
    from services.credential_spans import credential_spans
    return isinstance(value, str) and (bool(credential_spans(value, template=True))
                                       or any(literal in value for literal in private))


def plan(config, agents):
    private = _private_literals(config)
    edits = []
    for row in agents:
        decisions = assess_agent_text(config, row)
        fields, sources = {}, {}
        for field, decision in decisions.items():
            if _inheriting(row, field) and decision.materializable:
                value = decision.value
                if _private_text(value, private):
                    # Expanded provider credentials must never be promoted to ordinary visible agent text.
                    continue
                fields[field] = value
                # Custom identifiers are operator-controlled; keep summaries value-free.
                categories = {"provider settings" if source.startswith("provider:") else
                              "LLM Defaults" if source == "llm_defaults" else "built-in defaults"
                              for source in decision.sources}
                sources[field] = ", ".join(sorted(categories))
        if fields:
            edits.append(Edit(row["slug"], fields, sources))
    return edits


def mark_editor_fields(data, submitted, existing=None, *, modes=None):
    """Distinguish a whole-form blank from deliberate selection of a built-in default."""
    modes = modes or {}
    for field in ("greeting", "prompt"):
        mode = modes.get(field)
        if field not in submitted and mode is None:
            continue
        value = data.get(field) or ""
        if mode and existing and not existing.get(field):
            if (mode == "builtin") == owns_text(existing, field):
                data.pop(field, None)
                continue
        if mode == "inherit":
            data[field] = ""
            data[field + "_owned_at"] = None
            # Releasing existing ownership survives later migration scans.
            data[field + "_owned_hash"] = text_hash(None) if existing else None
            continue
        if not mode and existing and value == (existing.get(field) or ""):
            data.pop(field, None)
            continue
        if not value.strip():
            data[field] = ""  # 7.7.4's prompt column is NOT NULL.
            if not existing and mode != "builtin":
                continue
        data[field + "_owned_hash"] = text_hash(data.get(field))
        data[field + "_owned_at"] = _now()


def _exists(path):
    try:
        mode = Path(path).stat().st_mode
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(mode):
        raise ValueError("Agent database is unavailable")
    return True


def _file_version(path):
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _config_version():
    """Fingerprint the file generations and inherited environment used by the planner."""
    import settings
    base = Path(settings.CONFIG_PATH)
    paths = [base, base.with_suffix(".local" + base.suffix), Path(settings.ENV_PATH)]
    contexts = base.parent / "contexts"
    if contexts.is_dir():
        paths.extend(sorted(p for p in contexts.iterdir() if p.suffix in {".yaml", ".yml"}))
    return [(p, _file_version(p)) for p in paths], os.environ.copy()


def _apply(make_plan, path, *, source_version=None):
    path = Path(path)
    if not _exists(path):
        return []
    lock_path = journal_path(path)
    with writer_lock(lock_path):
        version = _file_version(path)
        store = AgentsStore(str(path), existing_only=True)
    with store:
        # SELECT runs in autocommit. A slow configuration load must never hold
        # the writer lock needed by the engine's independent startup migration.
        rows = {row["slug"]: row for row in store.list_all()
                if any(_inheriting(row, field) for field in ("greeting", "prompt"))}
        inputs = source_version() if rows and source_version else None
        edits = make_plan(list(rows.values())) if rows else []
        summaries = {}

        def update():
            if edits and source_version and source_version() != inputs:
                raise ValueError("Agent text configuration changed during planning")
            now = _now()
            for edit in edits:
                # The classifier sees both fields and every selectable route.
                # Compare the whole row, including identity and both ownership
                # fingerprints, under BEGIN IMMEDIATE before accepting its plan.
                if store.get_by_slug(edit.slug) != rows[edit.slug]:
                    continue
                fields = {field: value if field != "prompt" or value is not None else ""
                          for field, value in edit.fields.items()}
                fields.update({field + "_owned_at": now for field in edit.fields})
                fields.update({field + "_owned_hash": text_hash(value) for field, value in edit.fields.items()})
                store_operation(store, "update", edit.slug, fields, preserve_default=True)
                provenance = ", ".join(f"{field} from {source}" for field, source in edit.sources.items())
                summaries["agent:" + edit.slug] = "8.0 upgrade: " + provenance

        with writer_lock(lock_path):
            live = _file_version(path)
            if live is None or version is None or live[:2] != version[:2]:
                raise ValueError("Agent database changed during planning")
            if not edits:
                # Still reconcile outside writers and recover pending audit entries.
                # The usual unchanged/inheriting roster needs only a read scan.
                observe_agents(RevisionStore(lock_path), db_path=path)
                return []
            _, revisions = audit_mutation(store, update, actor=MIGRATION, summary=summaries.__getitem__,
                                          require_history=True, group_id=uuid4().hex,
                                          affected_slugs={edit.slug for edit in edits})
            return list(revisions.values())


def apply(config, db_path):
    """Apply the currently valid plan, checking the live rows inside the write lock."""
    return _apply(lambda rows: plan(config, rows), db_path)


def _worker(mode, db_path, rows=None):
    import settings
    # Config loaders may write provider validation details to stdout/stderr. Keep
    # diagnostics and dotenv changes wholly within a short-lived read-only process.
    result = subprocess.run(
        [sys.executable, "-m", "migrations.m4_agent_text", mode, str(settings.CONFIG_PATH),
         str(settings.ENV_PATH), str(db_path)],
        input=json.dumps(rows), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        cwd=Path(__file__).resolve().parents[1], timeout=60, check=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(str(Path(p or ".").resolve()) for p in sys.path)},
    )
    return json.loads(result.stdout)


def _classify_from_files(rows):
    fields = ("slug", "greeting", "prompt", "provider", "greeting_owned_at", "prompt_owned_at", "greeting_owned_hash", "prompt_owned_hash")
    inputs = [{key: row.get(key) for key in fields} for row in rows]
    return [Edit(**edit) for edit in _worker("plan", "", inputs)]


def _db_path():
    return os.environ.get("AGENTS_DB_PATH") or agents_store.DB_DEFAULT


def read_agent_text_state():
    """Obtain the editor report without initializing or migrating any agent database."""
    try:
        path = _db_path()
        _exists(path)  # Missing is a supported installation, inaccessible is unknown.
        return _worker("report", path)
    except Exception:
        return {"status": "unavailable"}


def _report(config, db_path):
    from src.core.agent_text_ownership import ownership_report

    report = ownership_report(config, db_path)
    private = _private_literals(config)
    for decisions in report.get("agent_text", {}).values():
        for decision in decisions.values():
            for route in decision.get("routes", []):
                if decision["owned"]:
                    route["value"] = None
                elif _private_text(route.get("value"), private):
                    route["value"] = None
                    route["value_hidden"] = True

    # Identifiers and display labels are also operator-defined. Withhold the
    # report if other projected strings or keys contain a known credential.
    def contains_private(item):
        if isinstance(item, dict):
            return any(_private_text(key, private) or contains_private(value) for key, value in item.items())
        if isinstance(item, list):
            return any(contains_private(value) for value in item)
        return _private_text(item, private)
    return {"status": "unavailable"} if contains_private(report) else report


def run_pending(*, db_path=None):
    """Keep the repair editor available when a legacy source or journal requires repair."""
    try:
        _apply(_classify_from_files, db_path or _db_path(), source_version=_config_version)
        return True
    except Exception:
        logging.getLogger(__name__).warning("Agent text upgrade deferred. Check configuration and Change History.")
        return False


if __name__ == "__main__":
    # Application and validation logging is confined to the discarded child stderr.
    # Unexpected stdout bytes invalidate the private protocol and defer the migration.
    with redirect_stdout(sys.stderr):
        from dotenv import load_dotenv
        from src.config import load_config
        mode, yaml_path, env_path, db_path = sys.argv[1:]
        load_dotenv(env_path, override=True)
        resolved = load_config(yaml_path)
        if mode == "report":
            payload = _report(resolved, db_path)
        else:
            payload = [asdict(edit) for edit in plan(resolved, json.load(sys.stdin))]
    json.dump(payload, sys.stdout)
