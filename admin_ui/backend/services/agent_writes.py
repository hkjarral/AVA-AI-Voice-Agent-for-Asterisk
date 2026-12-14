"""Journal Agent changes at the same boundary as their SQLite transaction."""

import json
import os
import sqlite3
import time
from datetime import datetime
from itertools import combinations
from uuid import UUID, uuid4
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path

import agents_store
from agents_store import AgentsStore, _now, has_agent_routing, slugify
from services.config_actor import MIGRATION, current_actor
from services.revisions import RevisionStore
from src.core import agent_revision_marker as marker
from src.core.revision_privacy import receipt_digest
from src.core.agent_revision_marker import canonical as _canonical, digest as snapshot_hash, row_document as _document


def _agent_path():
    return Path(os.getenv("AGENTS_DB_PATH") or agents_store.DB_DEFAULT)


@contextmanager
def _agent_reader(path=None, *, wait_for_schema=False):
    path = Path(path) if path is not None else _agent_path()
    try:
        path.stat()
    except FileNotFoundError:
        yield None
        return
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        # File operations already allow SQLite's default wait for their row
        # query. Use the same wait for schema discovery so a busy first open
        # cannot be mistaken for a committed agents table. Other readers
        # retain their own lock policy and the nonblocking probe.
        if not wait_for_schema:
            db.execute("PRAGMA busy_timeout=0")
        try:
            empty = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agents'").fetchone() is None
        except sqlite3.OperationalError:
            if wait_for_schema:
                raise
            empty = False
        if not wait_for_schema:
            db.execute("PRAGMA busy_timeout=5000")  # sqlite3.connect's default wait
        if empty:
            yield None
            return
        yield db


def agent_snapshot(slug, *, agent_store=None):
    """Inspect an agent without creating or upgrading its database."""
    if agent_store is not None:
        return _document(agent_store.get_by_slug(slug))
    with _agent_reader() as db:
        row = db.execute("SELECT * FROM agents WHERE slug=?", (slug,)).fetchone() if db else None
        return _document(dict(row)) if row else {}


def _matches_policy_upgrade(history, document, before):
    """Reconstruct the predecessor and prove the migration's exact forward change."""
    from src.tools.runtime_config import GOOGLE_CALENDAR_SCOPE, MICROSOFT_CALENDAR_SCOPE, merge_legacy_tool_overrides

    current = document.get("tool_configs_json")
    extra = document.get("extra_json")
    if not isinstance(current, dict) or not isinstance(extra, dict):
        return False
    scopes = [scope for scope in (GOOGLE_CALENDAR_SCOPE, MICROSOFT_CALENDAR_SCOPE) if scope in current]
    for count in range(1, len(scopes) + 1):
        for added in combinations(scopes, count):
            previous = {key: value for key, value in current.items() if key not in added}
            try:
                if merge_legacy_tool_overrides(previous, extra.get("tool_overrides")) != current:
                    continue
            except ValueError:
                continue
            for old in ([previous] if previous else [{}, None]):
                restored = {**document, "tool_configs_json": old}
                if history.document_digest(snapshot_hash(restored)) == before:
                    return True
    return False


def _matches_import(batch, pending, since, receipt, imported):
    """Compare the entire imported batch to independent legacy configuration."""
    import settings
    import yaml
    from src.core.legacy_agent_migration import (IMPORT_COLUMNS, LegacyAgentMigrationError, contexts_hash,
        _is_bundled_demo_context, legacy_import_rows, merged_raw_legacy_contexts)

    documents = {target[6:]: pending[target][0] for target, _, _ in batch}
    try:
        contexts = merged_raw_legacy_contexts(settings.CONFIG_PATH, str(Path(settings.CONFIG_PATH).parent / "contexts"))
        contexts = {k: v for k, v in contexts.items() if not _is_bundled_demo_context(k, v)}
        if not imported or contexts_hash(contexts) != imported["contexts_hash"] or len(contexts) != len(documents):
            return False
        created = next(iter(documents.values()))["created_at"]
        if imported["applied_at"] != created or not since < datetime.fromisoformat(created).timestamp() <= receipt["time"]:
            return False
        source = {name: {key: value for key, value in context.items() if key != "_source_file"}
                  for name, context in contexts.items()}
        rows, slugs = legacy_import_rows(source, created, lambda slug: documents[slug]["id"])
        default = "default" if "default" in slugs else rows[0][1]
        for values in rows:
            expected = _document(dict(zip(IMPORT_COLUMNS, values)))
            slug = expected["slug"]
            expected["is_default"] = int(slug == default)
            actual = dict(documents[slug])
            if UUID(actual["id"]).version != 4:
                return False
            for key in agents_store.NULLABLE_MIGRATION_COLUMNS - expected.keys():
                if actual.get(key) is None:
                    actual.pop(key, None)
            if _canonical(actual) != _canonical(expected):
                return False
        return True
    except (AttributeError, KeyError, OSError, TypeError, ValueError, yaml.YAMLError, LegacyAgentMigrationError):
        return False


def _explained_changes(history, records, pending, previous, since, imported):
    if not records:
        return {}
    candidates = {marker.IMPORT: [], marker.POLICIES: []}
    empty = history.document_digest(snapshot_hash({}))
    for target, (document, after) in pending.items():
        before = previous.get(target, empty)
        if before == empty and document.get("source_file") == "legacy YAML Context":
            candidates[marker.IMPORT].append((target, before, after))
        elif before and document:
            # Legacy receipts sign the complete old and new rows, including any
            # old policy encoding. Plain receipts require independent shape proof.
            candidates[marker.POLICIES].append((target, before, after))
    matched = {}
    for record in records:
        op = record["operation"]
        batch = candidates[op]
        if op == marker.POLICIES:
            if "checksum" in record:
                from services.config_state import snapshot
                def policy_only(candidate):
                    target = candidate[0]
                    baseline = history.baseline(target)
                    if baseline is None:
                        return False
                    old = baseline[1]
                    new = snapshot(history, target, pending[target][0], ())
                    keys = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k) or (k in old) != (k in new)}
                    return bool(keys) and all(k == "tool_configs_json" or k.startswith("tool_configs_json.") for k in keys)
                batch = [entry for entry in batch if policy_only(entry)]
            else:
                batch = [entry for entry in batch if _matches_policy_upgrade(history, pending[entry[0]][0], entry[1])]
        if len(batch) != record["count"]:
            continue
        if "checksum" in record:
            if receipt_digest(history.privacy_key, [(a,b) for _,a,b in batch]) != record["checksum"]:
                continue
        elif sum(r["operation"] == op for r in records) != 1:
            continue
        elif op == marker.IMPORT and not _matches_import(batch, pending, since, record, imported):
            continue
        matched.update((target, op) for target, _, _ in batch)
    return matched


def _ownership_repairs(row):
    from src.core.agent_text_markers import owns_text, text_hash

    fields, reasons = {}, []
    for field in ("greeting", "prompt"):
        stamp = field + "_owned_at"
        fingerprint = field + "_owned_hash"
        if not row[stamp] and not row[fingerprint]:
            continue
        if not row[stamp] and not row[field] and row[fingerprint] == text_hash(None):
            continue  # A previous release remains deliberately inheriting.
        if not owns_text(row, field):
            fields[fingerprint] = text_hash(row[field])
            if row[field]:
                fields[stamp] = _now()
                reasons.append(field.capitalize() + " edited outside 8.0; agent ownership verified")
            else:
                # The remaining empty fingerprint distinguishes a released field
                # from an unprocessed 7.x row. Keep this operator choice on restart.
                fields[stamp] = None
                reasons.append(field.capitalize() + " cleared outside 8.0; this agent inherits again")
    return fields, ". ".join(reasons)


def reconcile_text_ownership(history, path, *, slug=None):
    """Repair legacy writes and journal the observed value/ownership change together."""
    from services.config_state import observe

    query = """SELECT slug,greeting,prompt,greeting_owned_at,prompt_owned_at,greeting_owned_hash,prompt_owned_hash
               FROM agents WHERE (greeting_owned_at IS NOT NULL OR prompt_owned_at IS NOT NULL
                OR greeting_owned_hash IS NOT NULL OR prompt_owned_hash IS NOT NULL)"""
    with _agent_reader(path) as reader:
        if reader is None or "greeting_owned_hash" not in {r[1] for r in reader.execute("PRAGMA table_info(agents)")}:
            return []
        candidates = [row["slug"] for row in reader.execute(query + (" AND slug=?" if slug else ""),
                                                             (slug,) if slug else ()) if _ownership_repairs(row)[0]]
    if not candidates:
        return []
    group = uuid4().hex
    pending = []
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True)) as db:
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            for key in candidates:
                row = db.execute("SELECT * FROM agents WHERE slug=?", (key,)).fetchone()
                if row is None:
                    continue
                fields, summary = _ownership_repairs(row)
                if not fields:
                    continue
                target = "agent:" + key
                previous = _document(row)
                before_hash = snapshot_hash(previous)
                if history.baseline(target) is None:
                    observe(history, target, previous, before_hash)
                assignments = ", ".join(f"{column}=?" for column in fields)
                db.execute(f"UPDATE agents SET {assignments} WHERE slug=?", (*fields.values(), key))
                document = _document({**dict(row), **fields})
                rev = observe(history, target, document, snapshot_hash(document), summary=summary,
                              observed_digest=before_hash, prepare=True, group_id=group)
                if rev is not None:
                    pending.append(rev)
            db.commit()
        except Exception:
            db.rollback()
            history.finish_many(pending, failed=True)
            raise
    history.finish_many(pending)
    return pending


def observe_agents(history, *, db_path=None):
    """Refresh externally added, edited and deleted agents from one read-only scan."""
    from services.config_state import observe
    from services.config_writers import writer_lock
    path = Path(db_path) if db_path is not None else _agent_path()
    with writer_lock(history):
        started = time.time()
        scanned, previous = history.agent_observation_targets()
        since = history.agent_observed_at()
        records = marker.recent_receipts(path, since, started) if since is not None else []
        if not scanned:
            # Migrate supported Admin schemas before taking their first baseline.
            # Engine-only/minimal databases remain readable without changing them.
            with _agent_reader(path) as db:
                columns = {row[1] for row in db.execute("PRAGMA table_info(agents)")} if db else set()
            missing = set(AgentsStore.COLUMNS) - columns
            if missing and missing <= agents_store.NULLABLE_MIGRATION_COLUMNS:
                with AgentsStore(str(path)):
                    pass
        repaired = reconcile_text_ownership(history, path)
        seen = set()
        pending = {}
        empty_digest = history.document_digest(snapshot_hash({}))

        def inspect(target, document, digest):
            digest = history.document_digest(digest)
            if previous.get(target) != digest:
                pending[target] = (document, digest)

        imported = None
        with _agent_reader(path) as db:
            if db:
                db.execute("BEGIN")
                if any(r["operation"] == marker.IMPORT and "checksum" not in r for r in records):
                    if {"version","applied_at","contexts_hash"} <= {col[1] for col in db.execute("PRAGMA table_info(schema_migrations)")}:
                        from src.core.legacy_agent_migration import MIGRATION_VERSION
                        imported = db.execute("SELECT applied_at,contexts_hash FROM schema_migrations WHERE version=?",
                                              (MIGRATION_VERSION,)).fetchone()
                for row in db.execute("SELECT * FROM agents ORDER BY slug"):
                    document = _document(row)
                    target = f"agent:{row['slug']}"
                    seen.add(target)
                    inspect(target, document, snapshot_hash(document))
        for target in sorted(previous.keys() - seen):
            inspect(target, {}, empty_digest)
        explained = _explained_changes(history, records, pending, previous, since, imported)
        revisions = list(repaired)
        for target, (document, digest) in pending.items():
            if scanned and target not in previous:
                observe(history, target, {}, empty_digest)
            op = explained.get(target)
            rev = observe(history, target, document, digest, actor=MIGRATION if op else None,
                          summary=f"Engine upgrade: {op}" if op else None)
            if rev is not None:
                revisions.append(rev)
        history.finish_agent_observation(started)
        return revisions


def agent_hash(slug, *, agent_store=None):
    return snapshot_hash(agent_snapshot(slug, agent_store=agent_store))


def _documents(store, slugs):
    if slugs is None:
        return {row["slug"]: _document(row) for row in store.list_all()}
    return {slug: _document(store.get_by_slug(slug)) for slug in slugs}


def _affected_slugs(store, slug):
    # In addition to the requested row, the old default may lose its flag and
    # the oldest remaining active row can become default.
    affected = {slug}
    for query, values in [
        ("SELECT slug FROM agents WHERE is_default=1", ()),
        ("SELECT slug FROM agents WHERE slug!=? AND is_active=1 ORDER BY created_at LIMIT 1", (slug,)),
    ]:
        affected.update(row[0] for row in store.conn.execute(query, values))
    return affected


class ProposalTargetChanged(ValueError):
    """The agent observed under its write lock differs from the approved draft."""


def audit_mutation(store, mutate, *, actor, summary, slug=None, approved_by=None, undo_of=None, publish=None, require_history=False, group_id=None, affected_slugs=None,
                   expected_rev=None, precondition=None, postcondition=None):
    """Commit the Agent transaction once, including when audit storage is unavailable."""
    from services.config_writers import _confirmed_unrecorded, _history_gap, record_writes, writer_lock
    from services.config_state import observe

    if store._writing_agents:
        return mutate(), {}
    from services.admin_state_migration import journal_path
    path = journal_path(store.db_path)
    with writer_lock(path):
        history = None
        try:
            history = RevisionStore(path)
            reconcile_text_ownership(history, store.db_path, slug=slug)
            scanned_at = history.agent_observed_at()
            if scanned_at is not None and marker.recent_receipts(store.db_path, scanned_at, time.time()):
                observe_agents(history, db_path=store.db_path)
        except Exception as exc:
            _history_gap(path, exc)
            if require_history or undo_of is not None:
                raise
            history = None
        store.conn.execute("BEGIN IMMEDIATE")
        store._writing_agents = True
        committed = False
        try:
            before = None
            try:
                slugs = affected_slugs if affected_slugs is not None else (_affected_slugs(store, slug) if slug else None)
                before = _documents(store, slugs)
                if history is not None:
                    for key, document in before.items():
                        target = f"agent:{key}"
                        if scanned_at is not None and document and history.baseline(target) is None:
                            observe(history, target, {}, snapshot_hash({}))
                        observe(history, target, document, snapshot_hash(document))
            except Exception as exc:
                _history_gap(path, exc)
                if require_history or undo_of is not None:
                    raise
                history = None

            if expected_rev is not None:
                if history is None:
                    raise RuntimeError("Proposal requires change history")
                latest = history.last_committed(f"agent:{slug}")
                if (latest.rev if latest else 0) != expected_rev:
                    raise ProposalTargetChanged()
            if precondition is not None and not precondition():
                raise ProposalTargetChanged()

            result = mutate()
            if postcondition is not None and not postcondition():
                raise ProposalTargetChanged()
            def persist():
                nonlocal committed
                store.conn.commit()
                committed = True
                if publish is not None:
                    publish(result)

            entries = []
            if history is not None:
                try:
                    entries = _agent_entries(store, history, slugs, before)
                except Exception as exc:
                    _history_gap(path, exc)
                    if require_history or undo_of is not None:
                        raise
                    history = None
            if entries:
                revisions = record_writes(store=history, entries=entries, persist=persist, actor=actor,
                                          summary=summary, approved_by=approved_by, undo_of=undo_of,
                                          group_id=group_id, require_history=require_history)
            else:
                lost = []
                if history is None and before is not None:
                    try:
                        after = _documents(store, slugs)
                        lost = [f"agent:{key}" for key in before.keys() | after.keys()
                                if _canonical(before.get(key, {})) != _canonical(after.get(key, {}))]
                    except Exception as exc:
                        _history_gap(path, exc)
                persist()
                _confirmed_unrecorded(path, lost)
                revisions = {}
                if history is not None and slug:
                    try:
                        last = history.last_committed(f"agent:{slug}")
                        if last:
                            revisions[f"agent:{slug}"] = last.rev
                    except Exception as exc:
                        _history_gap(path, exc)
            return result, revisions
        finally:
            if not committed and store.conn.in_transaction:
                store.conn.rollback()
            store._writing_agents = False


def _agent_entries(store, history, slugs, before):
    from services.config_state import observe
    after = _documents(store, slugs)
    for key in after.keys() - before.keys():
        observe(history, f"agent:{key}", {}, snapshot_hash({}))
    entries = []
    for key in sorted(before.keys() | after.keys()):
        previous, current = before.get(key, {}), after.get(key, {})
        if _canonical(previous) == _canonical(current):
            continue
        old, new = previous.copy(), current.copy()
        # Normal edits describe configuration fields only. Creation
        # and deletion retain the timestamps required to restore a row.
        if old and new:
            old.pop("updated_at", None)
            new.pop("updated_at", None)
        if _canonical(old) != _canonical(new):
            entries.append(dict(target=f"agent:{key}", before=old, after=new,
                                base_hash=snapshot_hash(previous), new_hash=snapshot_hash(current),
                                state_after=current))
    return entries


_SUMMARIES = {"create": "Agent created", "update": "Agent updated", "delete": "Agent deleted",
              "set_default": "Default agent changed", "set_active": "Agent activation changed"}


def store_operation(store, op, slug, fields, *, actor=None, summary=None, approved_by=None, return_row=False, preserve_default=False,
                    group_id=None, require_history=False, expected_rev=None, precondition=None, postcondition=None):
    if op not in _SUMMARIES:
        raise ValueError("unknown agent operation")
    if op == "create":
        slug = slug or slugify(fields["display_name"])

    def mutate():
        if op == "create":
            return store._create(slug=slug, **fields)
        if op == "update":
            current = store.get_by_slug(slug)
            # Ignore JSON formatting-only edits; an ordinary no-op must not
            # advance the timestamp or appear later as an external SQL edit.
            submitted = _document(fields)
            previous = _document(current)
            changed = {key: value for key, value in fields.items()
                       if not key.endswith("_json") or key not in previous
                       or _canonical(previous[key]) != _canonical(submitted[key])}
            return store._update(slug, preserve_default=preserve_default, **changed)
        if op == "delete":
            promoted = store._delete(slug)
            return None if return_row else promoted
        if op == "set_default":
            result = store._set_default(slug)
        else:
            result = store._set_active(slug, fields["is_active"])
        return store.get_by_slug(slug) if return_row else result

    result, revisions = audit_mutation(store, mutate, slug=slug, actor=actor or current_actor(),
                                       summary=summary or _SUMMARIES[op], approved_by=approved_by,
                                       group_id=group_id, require_history=require_history,
                                       expected_rev=expected_rev, precondition=precondition, postcondition=postcondition)
    return result, revisions.get(f"agent:{slug}", 0)


def update_agents_group(updates, *, actor, summary, group_id, approved_by=None,
                        precondition=None, postcondition=None, agent_store=None):
    """Apply exact routed-agent updates in one audited, conflict-checked transaction."""
    if not isinstance(updates, dict) or not updates:
        raise ValueError("agent update group is empty")
    with nullcontext(agent_store) if agent_store is not None else AgentsStore() as store:
        def mutate():
            if any(store.get_by_slug(slug) is None for slug in updates):
                raise ProposalTargetChanged()
            for slug, fields in updates.items():
                store._update(slug, preserve_default=True, **fields)
        return audit_mutation(store, mutate, actor=actor, summary=summary,
                              approved_by=approved_by, group_id=group_id,
                              require_history=True, affected_slugs=set(updates),
                              precondition=precondition, postcondition=postcondition)[1]


def write_agent(op, slug, fields, *, actor, summary, approved_by=None, agent_store=None):
    with nullcontext(agent_store) if agent_store is not None else AgentsStore() as store:
        return store_operation(store, op, slug, fields, actor=actor, summary=summary,
                               approved_by=approved_by, return_row=True)


def restore_agents(snapshots, *, actor, summary, undo_of, agent_store=None, expected_hashes=None):
    """Apply a conflict-checked group in one DB transaction, preserving row identities."""
    with nullcontext(agent_store) if agent_store is not None else AgentsStore() as store:
        def restore():
            current = {slug: store.get_by_slug(slug) for slug in snapshots}
            if expected_hashes is not None and (
                expected_hashes.keys() != snapshots.keys() or any(
                    snapshot_hash(_document(row)) != expected_hashes[slug] for slug, row in current.items()
                )
            ):
                raise ValueError("agent changed during undo")
            default = store.get_default()
            desired_defaults = [key for key, doc in snapshots.items() if doc.get("is_default")]
            if len(desired_defaults) > 1 or (desired_defaults and default and default["slug"] not in snapshots):
                raise ValueError("agent default selection changed")
            for slug, desired in snapshots.items():
                existing = current[slug]
                if desired:
                    if desired.get("slug") != slug or set(desired) | {"greeting_owned_at", "prompt_owned_at", "greeting_owned_hash", "prompt_owned_hash"} != set(store.COLUMNS):
                        raise ValueError("incomplete agent row")
                    if existing and existing["id"] != desired["id"]:
                        raise ValueError("agent identity changed")
                    if (existing and has_agent_routing(existing["provider"], existing["extra_json"])
                            and not has_agent_routing(desired["provider"], desired["extra_json"])):
                        raise ValueError("agent requires a provider or pipeline")
                if not existing:
                    continue
                if not desired:
                    store.conn.execute("DELETE FROM agents WHERE slug=?", (slug,))
                elif existing["is_default"] and not desired["is_default"]:
                    # Release the unique default before another row takes it.
                    store.conn.execute("UPDATE agents SET is_default=0 WHERE slug=?", (slug,))

            for slug, desired in snapshots.items():
                if not desired:
                    continue
                existing = current[slug]
                previous = _document(existing)
                values = {}
                for key in store.COLUMNS:
                    value = desired.get(key)
                    if key in ("greeting_owned_hash", "prompt_owned_hash"):
                        from src.core.agent_text_markers import text_hash
                        field = key.split("_", 1)[0]
                        value = text_hash(desired.get(field)) if value is True else None
                        if existing and existing.get(key) == value:
                            continue
                    elif existing and _canonical(value) == _canonical(previous.get(key)):
                        continue
                    if key.endswith("_json") and isinstance(value, (dict, list)):
                        value = json.dumps(value, ensure_ascii=False)
                    values[key] = value
                if not values:
                    continue
                if existing:
                    if set(values) - {"is_default", "updated_at"} and "updated_at" not in values:
                        values["updated_at"] = _now()
                    assignments = ", ".join(f"{key}=?" for key in values)
                    store.conn.execute(f"UPDATE agents SET {assignments} WHERE slug=?", (*values.values(), slug))
                else:
                    columns = ", ".join(values)
                    placeholders = ", ".join("?" for _ in values)
                    store.conn.execute(f"INSERT INTO agents ({columns}) VALUES ({placeholders})", list(values.values()))
            active, defaults, inactive_defaults = store.conn.execute(
                "SELECT count(*) FILTER (WHERE is_active=1), count(*) FILTER (WHERE is_default=1), "
                "count(*) FILTER (WHERE is_default=1 AND is_active!=1) FROM agents"
            ).fetchone()
            if defaults != int(active > 0) or inactive_defaults:
                raise ValueError("agent default selection changed")

        return audit_mutation(store, restore, actor=actor, summary=summary, undo_of=undo_of)[1]
