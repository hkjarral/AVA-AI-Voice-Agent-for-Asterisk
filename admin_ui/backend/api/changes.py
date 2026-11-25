"""Authenticated access to the public portion of the revision journal."""
from services.route_policy import ADMIN, cap, policy
from services.private_inputs import PrivateInputRoute
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

import auth
from services.apply_advice import public_steps
from services.config_actor import current_actor
from services.config_diff import has_secret_change, redact
from services.principal import Principal, get_principal
from services.viewer_projection import viewer_target
from services.pbx_history import UNDO_LINK, UNDO_REASON
from services.revisions import IMPORT_FILE_STATES, JournalNotReady, RevisionStore

router = APIRouter(dependencies=[Depends(auth.config_actor_dependency)])
_MAX_REV = 2**63 - 1
_PUBLIC_REFUSALS = {
    'Only committed revisions can be undone.',
    'The knowledge item changed on disk.',
    'The knowledge item or its earlier version is unavailable.',
    'Migration revisions cannot be undone.',
    'This change was made outside AVA.',
    'The previous secret value was never stored.',
    'This revision has no field changes to undo.',
    'The agent identity changed after this revision.',
    'This environment binding cannot be restored exactly. Edit it manually.',
    'The current configuration no longer supports this change.',
}
_PUBLIC_FIELDS = ('rev', 'ts', 'actor_id', 'actor_type', 'actor_principal_id', 'approved_by', 'target', 'summary', 'state',
                  'has_secret_change', 'undo_of')


def _refresh():
    from services.config_writers import refresh_history
    refresh_history()


def _undo(rev, *, actor):
    from services.config_writers import undo
    return undo(rev, actor=actor)


def _summary(revision):
    return {key: getattr(revision, key) for key in _PUBLIC_FIELDS}


def _require(store, rev):
    row = store.get(rev)
    if row is None:
        raise HTTPException(404, 'Revision not found')
    return row


def _env_aliases(targets):
    if 'env' in targets:
        from api.config import _credential_env_references
        return _credential_env_references()
    return ()


def _group_member(row):
    summary = {'rev': row.rev, 'target': row.target}
    if row.summary == 'Backup imported' and row.state == 'failed':
        summary['file_state'] = (row.fail_reason if row.fail_reason in IMPORT_FILE_STATES
                                 else 'recovery evidence unavailable')
    return summary


def _blocked(rows, aliases, store=None):
    if store is not None:
        from services.journal_rekey import historical_undo_blocked, REKEY_UNDO_REASON
        if historical_undo_blocked(store, rows):
            return REKEY_UNDO_REASON
    for row in rows:
        if row.target in {"ava_bot", "chat_activity"}:
            return "Manage AVA Bot or activity capture in its settings."
        if row.target == "pbx_setup":
            return UNDO_REASON
        if row.target == "call_ava":
            return "Manage Call AVA in its settings."
        if row.target == "mcp_server" or row.target.startswith(("user:", "api_token:")):
            return "Manage access in Users & Roles."
        if row.summary == "Backup imported":
            return "Restore an earlier backup to reverse an import."
        if row.state == 'pending':
            return 'Undo is unavailable while this revision is still pending.'
        if row.state == 'failed':
            return 'This revision failed before it was committed.'
        if row.actor_type == 'migration':
            return 'Migration revisions cannot be undone.'
        if row.actor_type == 'external':
            return 'This configuration was changed outside AVA and cannot be undone here.'
        if row.has_secret_change or any(
            has_secret_change(redact(entries, target=row.target, secret_names=aliases))
            for entries in (row.changes, row.inverse)
        ):
            return 'Undo is unavailable because the previous secret value was never stored.'
        if not row.changes or not any(json.dumps(change['before'], sort_keys=True) != json.dumps(change['after'], sort_keys=True)
                                      for change in row.inverse):
            return 'No field changes are available to undo.'
    return None


def _viewer_summary(row):
    actor = row.actor_type if row.actor_type in {"user", "assistant", "migration", "external", "system"} else "unknown"
    return {"rev": row.rev, "ts": row.ts, "actor_type": actor, "actor_id": None,
            "target": viewer_target(row.target), "summary": "Configuration change", "state": row.state,
            "has_secret_change": row.has_secret_change, "approved_by": None, "undo_of": row.undo_of}


def _viewer_fields(row):
    # Paths can contain unrestricted mapping keys and values can contain prompts
    # and caller identities. Expose the count and preserve the true secret flag.
    return [{"path": f"Field {index}", "values_hidden": True}
            for index in range(1, len(row.changes) + 1)]


def _can_accept_recovery(principal):
    return (principal.kind == "user" and principal.is_admin
            and (principal.id != "recovery" or principal.name == "admin"))


@router.get('')
@policy(cap("config.read"))
def list_changes(limit: int = Query(50, ge=1, le=500), before: int | None = Query(None, ge=1, le=_MAX_REV),
                 target: str | None = Query(None, max_length=512),
                 state: Literal['pending', 'committed', 'failed'] | None = None,
                 principal: Principal = Depends(get_principal)):
    incidents = []
    if principal.is_admin:
        try:
            _refresh()
        except HTTPException as exc:
            if exc.status_code != 503 or not _can_accept_recovery(principal):
                raise
            from services.backup_import import unresolved_imports
            from services.config_writers import _history_path
            try:
                incidents = unresolved_imports(_history_path())
            except Exception:
                raise HTTPException(503, "Could not read backup recovery status") from None
            if not incidents:
                raise
        store = RevisionStore()
    else:
        store = RevisionStore(read_only=True)
        if (target is not None and target != viewer_target(target)) or not store.path.exists():
            return {'revisions': [], 'next_before': None, 'history_incomplete': False}
    try:
        rows = store.list(limit=limit, before=before, target=target, state=state, collapse_imports=True)
    except JournalNotReady:
        raise HTTPException(503, 'Change history is not ready.') from None
    cursor = None
    if len(rows) == limit and store.list(limit=1, before=rows[-1].rev, target=target, state=state, collapse_imports=True):
        cursor = rows[-1].rev
    from services.config_writers import history_incomplete
    return {'revisions': [(_summary(row) if principal.is_admin else _viewer_summary(row)) for row in rows], 'next_before': cursor,
            'history_incomplete': history_incomplete(store.path), **({'import_recovery': incidents} if incidents else {})}


class AcceptCurrentFiles(BaseModel):
    model_config = ConfigDict(extra='forbid')
    decision: Literal['accept_current_files']


@policy(ADMIN)
def accept_import_recovery(decision: AcceptCurrentFiles, group_id: str = Path(pattern='^[0-9a-f]{32}$'),
                           principal: Principal = Depends(get_principal)):
    if not _can_accept_recovery(principal):
        raise HTTPException(403, 'Administrator access required')
    from services.backup_import import ResolvedImportError, accept_current_files
    try:
        return {'rev': accept_current_files(RevisionStore(), group_id, current_actor())}
    except ResolvedImportError:
        raise HTTPException(409, 'This import no longer needs a recovery decision') from None
    except Exception:
        raise HTTPException(503, 'Could not complete the recovery audit. Refresh Change History and retry.') from None


router.add_api_route('/import-recovery/{group_id}/accept', accept_import_recovery, methods=['POST'],
                     route_class_override=PrivateInputRoute)


@router.get('/{rev}')
@policy(cap("config.read"))
def read_change_detail(rev: int = Path(ge=1, le=_MAX_REV), principal: Principal = Depends(get_principal)):
    if not principal.is_admin:
        store = RevisionStore(read_only=True)
        if not store.path.exists():
            raise HTTPException(404, 'Revision not found')
        try:
            row = _require(store, rev)
        except JournalNotReady:
            raise HTTPException(503, 'Change history is not ready.') from None
        return {**_viewer_summary(row), "changes": _viewer_fields(row), "group": [], "apply_steps": []}
    return change_detail(rev)


def change_detail(rev: int):
    """Full redacted edit detail for the administrator and internal revision callers."""
    store = RevisionStore()
    row = _require(store, rev)
    members = store.group(rev) or [row]
    aliases = _env_aliases(member.target for member in members)
    return {**_summary(row), 'changes': redact(row.changes, target=row.target, secret_names=aliases),
            'group': [_group_member(member) for member in members],
            'apply_steps': public_steps(row.apply_plan),
            'undo_blocked_reason': _blocked(members, aliases, store),
            **({'undo_link': UNDO_LINK} if row.target == 'pbx_setup' else {})}


def _public_conflict(conflict, default_target, aliases):
    target = conflict.get('target') or default_target
    safe = redact([{'path': conflict['path'], 'before': conflict.get('expected'),
                    'after': conflict.get('current')}], target=target, secret_names=aliases)[0]
    return {'path': safe['path'], 'target': target, 'expected': safe['before'], 'current': safe['after'],
            'actor_id': conflict.get('actor_id'), 'ts': conflict.get('ts'), 'rev': conflict.get('rev')}


@router.post('/{rev}/undo')
def undo_change(rev: int = Path(ge=1, le=_MAX_REV)):
    store = RevisionStore()
    row = _require(store, rev)
    members = store.group(rev) or [row]
    aliases = _env_aliases(member.target for member in members)
    reason = _blocked(members, aliases, store)
    conflicts = []
    if reason is None:
        result = _undo(rev, actor=current_actor())
        if result.ok:
            return {'ok': True, 'new_rev': result.new_rev, 'conflicts': [], 'reason': None}
        conflicts = [_public_conflict(conflict, row.target, aliases) for conflict in result.conflicts]
        if conflicts:
            reason = 'One or more fields changed after this revision.'
        elif result.reason in _PUBLIC_REFUSALS:
            reason = result.reason
        else:
            reason = 'The revision could not be undone. Refresh Change History to see the current state.'
    return JSONResponse(status_code=409, content={'ok': False, 'new_rev': None, 'conflicts': conflicts, 'reason': reason})
