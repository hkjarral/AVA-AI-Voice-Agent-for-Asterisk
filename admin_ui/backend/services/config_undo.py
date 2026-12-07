"""Apply all inverse field edits under the same lock as normal writer operations."""

from dataclasses import dataclass, field
import json

import yaml

from services.config_diff import SECRET, apply_changes, get_path, parse_path, revision_changes, state_snapshot
from services.config_state import file_hash, file_state, observe, read_file
from services.revisions import RevisionStore
from services.revision_privacy import list_digest, outer_list_paths


@dataclass
class UndoResult:
    ok: bool
    new_rev: int | None = None
    conflicts: list[dict] = field(default_factory=list)
    reason: str | None = None


def _overlap(first, second):
    a, b = parse_path(first), parse_path(second)
    size = min(len(a), len(b))
    return a[:size] == b[:size]


def _check_fields(store, row, document, later, names):
    protected = state_snapshot(document, target=row.target, secret_names=names, secret_digest=lambda _: "")
    conflicts = []
    guarded = store.list_guards(row.rev)
    for path in outer_list_paths(row.inverse):
        if guarded.get(path) == list_digest(store, row.target, document, path):
            continue
        last = next((r for r in later if any(_overlap(path, c["path"]) for c in r.changes)), None)
        conflicts.append(dict(path=path, target=row.target, expected="List as originally saved",
                              current="List changed" if path in guarded else "Original list unavailable",
                              actor_id=last.actor_id if last else None, ts=last.ts if last else None,
                              rev=last.rev if last else None))
    if conflicts:
        return conflicts
    for change in row.inverse:
        path = change["path"]
        actual = get_path(document, path)
        hidden = any(isinstance(value, dict) and "secret_hmac" in value and _overlap(candidate, path)
                     for candidate, value in protected.items())
        expected = change["before"]
        if json.dumps(actual, sort_keys=True) == json.dumps(expected, sort_keys=True) and not hidden:
            continue
        last = next((r for r in later if any(_overlap(path, c["path"]) for c in r.changes)), None)
        conflicts.append(dict(path=path, target=row.target, expected=SECRET if hidden else expected,
                              current=SECRET if hidden else actual, actor_id=last.actor_id if last else None,
                              ts=last.ts if last else None, rev=last.rev if last else None))
    return conflicts


def _validate_yaml(current, desired):
    from api import config
    from services.yaml_secrets import mask_config, restore_config
    from services.a2a_tools import protect_assigned_tools
    base = config._read_base_config_dict()
    old = config._deep_merge_dicts(base, current)
    new = config._deep_merge_dicts(base, desired)
    # A public change can affect the destination of a credential added later.
    # Check the projected edit with exactly the same markers as the editor.
    changes = revision_changes(old, new)
    restore_config(apply_changes(mask_config(old, raw=True), changes), old)
    config._assert_in_use_audio_profiles_unchanged(old, new)
    protect_assigned_tools(old, new)
    if base:
        content = yaml.safe_dump(new, sort_keys=False)
        config._assert_tool_emails_valid(content)
        config._validate_ai_agent_config(content, previous_config=old)


def undo_revision(rev, actor):
    from fastapi import HTTPException
    from services.env_writes import EnvRestoreError
    from services import config_writers as writers
    from services.agent_writes import agent_snapshot, restore_agents, snapshot_hash
    store = RevisionStore()
    with writers.writer_lock(store):
        members = store.group(rev)
        if not members or any(row.state != "committed" for row in members):
            return UndoResult(False, reason="Only committed revisions can be undone.")
        if any(row.target == "pbx_setup" for row in members):
            from services.pbx_history import UNDO_REASON
            return UndoResult(False, reason=UNDO_REASON)
        from services.journal_rekey import historical_undo_blocked, REKEY_UNDO_REASON
        if historical_undo_blocked(store, members):
            return UndoResult(False, reason=REKEY_UNDO_REASON)
        if any(row.actor_type == "migration" for row in members):
            return UndoResult(False, reason="Migration revisions cannot be undone.")
        if any(row.summary == "Backup imported" for row in members):
            return UndoResult(False, reason="Restore an earlier backup to reverse an import.")
        if any(row.actor_type == "external" for row in members):
            return UndoResult(False, reason="This change was made outside AVA.")
        if any(row.has_secret_change for row in members):
            return UndoResult(False, reason="The previous secret value was never stored.")
        if any(not row.inverse for row in members):
            return UndoResult(False, reason="This revision has no field changes to undo.")
        if any(row.target.startswith("knowledge:") for row in members):
            from services.knowledge_writes import undo_knowledge
            if len(members) != 1:
                return UndoResult(False, reason="This group cannot be undone.")
            return undo_knowledge(store, members[0], actor)
        targets, hashes, conflicts = {}, {}, []
        for row in members:
            target = row.target
            if target.startswith("agent:"):
                slug = target[6:]
                document = agent_snapshot(slug)
                names = ()
                hashes[target] = snapshot_hash(document)
                observe(store, target, document, hashes[target])
            else:
                writers.detect_external(target)
                raw = read_file(writers._file_path(target))
                hashes[target] = file_hash(raw)
                document, names = file_state(target, raw.decode())
            later = store.later_committed(target, row.rev)
            if target.startswith("agent:") and any(ch["path"] == "id" for r in later for ch in r.changes):
                return UndoResult(False, reason="The agent identity changed after this revision.")
            conflicts.extend(_check_fields(store, row, document, later, names))
            targets[target] = document
        if conflicts:
            return UndoResult(False, conflicts=conflicts, reason="A field changed after the revision.")
        summary = f"Undo of revision {rev}"
        options = dict(actor=actor, summary=summary, undo_of=rev)
        try:
            desired = {row.target: apply_changes(targets[row.target], row.inverse) for row in members}
            selected = store.get(rev)
            if selected.target.startswith("agent:"):
                result = restore_agents({key[6:]: doc for key, doc in desired.items()},
                                        expected_hashes={key[6:]: digest for key, digest in hashes.items()}, **options)
                new_rev = result[selected.target]
            elif selected.target == "env":
                from services.env_writes import restore_env_fields
                new_rev = restore_env_fields(targets["env"], selected.inverse, expected_hash=hashes["env"], **options)
            else:
                _validate_yaml(targets["yaml"], desired["yaml"])
                new_rev = writers.write_yaml(yaml.safe_dump(desired["yaml"], sort_keys=False), expected_hash=hashes["yaml"], **options)
        except EnvRestoreError as exc:
            return UndoResult(False, reason=str(exc))
        except (ValueError, HTTPException):
            return UndoResult(False, reason="The current configuration no longer supports this change.")
        return UndoResult(True, new_rev=new_rev)
