"""Read and edit the installation's Markdown knowledge vault."""
import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timezone
from dataclasses import asdict
import os
import re
import sqlite3

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from services import knowledge_adoption as adoption, knowledge_uploads as uploads
from services.knowledge_convert import MAX_UPLOAD
from services.knowledge_import_check import readiness as import_readiness
from services import knowledge_identity as identity
from services import knowledge_recovery as recovery
from services import knowledge_agents, knowledge_scan, knowledge_writes as writes
from services.agent_writes import agent_snapshot
from services.config_actor import actor_from_principal
from services.route_policy import ADMIN, cap, get_principal, policy
from src.knowledge.grants import agent_folders, existing_folders
from src.knowledge.projection import model_passage
from src.knowledge import vault
from src.knowledge.fts import FTSBackend
from src.knowledge.passages import split
from src.knowledge.search import COMPANION_FLOOR, MATCH_THRESHOLD, search

router = APIRouter()


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=vault.MAX_NOTE_BYTES)


class NewNote(Document):
    path: str = Field(max_length=161)


class NewFolder(BaseModel):
    name: str = Field(max_length=vault.MAX_NAME)


class FolderOrder(BaseModel):
    folders: list[str] = Field(max_length=1024)


class Adoption(BaseModel):
    proof: str = Field(min_length=1, max_length=256)


def fingerprint(value):
    if value is None:
        raise HTTPException(428, "AVA could not confirm which version you reviewed. Reopen the note and review the latest text before trying again.")
    match = re.fullmatch(r'"([a-f0-9]{64})"', value)
    if not match:
        raise HTTPException(400, "AVA could not recognize this note version. Reopen the note and review the latest text before trying again.")
    return match[1]


@contextmanager
def errors(path=None):
    try:
        yield
    except writes.ChangedOnDisk as exc:
        # Recovery metadata is available only on the same administrator edit endpoints.
        detail = dict(code=exc.code, current_text=exc.current_text, current_sha256=exc.current_sha256)
        if path:
            try:
                detail["recovered_copies"] = recovery.list_copies(path)
            except (OSError, ValueError):
                detail["recovered_copies"] = []
            detail["recovered_copies"] = [asdict(copy) for copy in detail["recovered_copies"]]
        raise HTTPException(409, detail) from None
    except uploads.UploadConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except adoption.StaleVaultPreview:
        raise HTTPException(409, "The folder changed. Refresh Knowledge and review the new note count before adopting the folder.") from None
    except (identity.VaultIdentityError, writes.KnowledgeWriteUnavailable):
        raise HTTPException(503, "AVA cannot verify the knowledge folder. Open Recovery in Knowledge and ask your administrator to check the mounted folder before trying again.") from None
    except FileNotFoundError:
        raise HTTPException(404, "AVA could not find this item. Refresh Knowledge and select it again, or upload the document again if its preview expired.") from None
    except FileExistsError:
        raise HTTPException(409, "An item with this name already exists. Choose another name, or open the existing item to edit it.") from None
    except (OSError, RuntimeError):
        raise HTTPException(503, "AVA cannot access knowledge storage. Ask your administrator to check the data folder and its permissions, then refresh Knowledge.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


@router.get("/tree")
@policy(cap("config.read"))
def tree():
    with errors(), knowledge_scan.verified_directory() as directory:
        available = set(knowledge_scan.available_folders(directory))
        order = [name for name in writes.folder_order() if name in available]
        return {"folders": order + sorted(available.difference(order)),
                "notes": vault.list_notes(root_fd=directory)}


@router.get("/notes/{path:path}")
@policy(cap("config.read"))
def read_note(path: str, response: Response, principal=Depends(get_principal)):
    with errors(), knowledge_scan.verified_directory() as directory:
        note = vault.read_note(path, root_fd=directory)
        response.headers["ETag"] = f'"{note.sha256}"'
        response.headers["Cache-Control"] = "no-store"
        warnings = list(dict.fromkeys([*note.warnings, *(w for passage in split(note) for w in passage.warnings)]))
        return {"path": note.path, "title": note.title, "source": note.source_label, "effective": note.effective,
                "sha256": note.sha256, "warnings": warnings, "text": note.front_matter + note.body,
                "recovered_copies": recovery.list_copies(note.path) if principal.is_admin else []}


@router.post("/notes", status_code=201)
@policy(ADMIN)
def create_note(document: NewNote, response: Response, principal=Depends(get_principal)):
    with errors(document.path):
        result = writes.create_note(document.path, document.text, actor=actor_from_principal(principal))
        response.headers["ETag"] = f'"{result.sha256}"'
        return result


@router.put("/notes/{path:path}")
@policy(ADMIN)
def edit_note(path: str, document: Document, response: Response, if_match: str | None = Header(None),
              principal=Depends(get_principal)):
    with errors(path):
        result = writes.save_note(path, document.text, expected_sha256=fingerprint(if_match),
                                  actor=actor_from_principal(principal))
        response.headers["ETag"] = f'"{result.sha256}"'
        return result


class Rename(BaseModel):
    new_path: str = Field(min_length=1, max_length=161)


@router.patch("/notes/{path:path}")
@policy(ADMIN)
def rename_note(path: str, document: Rename, response: Response, if_match: str | None = Header(None),
                principal=Depends(get_principal)):
    with errors(path):
        if vault._parts(path)[:-1] != vault._parts(document.new_path)[:-1]:
            raise ValueError("Choose a new note title in the same folder.")
        result = writes.rename_note(path, document.new_path, expected_sha256=fingerprint(if_match),
                                    actor=actor_from_principal(principal))
        response.headers["ETag"] = f'"{result.sha256}"'
        return result


@router.delete("/notes/{path:path}")
@policy(ADMIN)
def delete_note(path: str, if_match: str | None = Header(None), principal=Depends(get_principal)):
    with errors(path):
        return writes.delete_note(path, expected_sha256=fingerprint(if_match), actor=actor_from_principal(principal))


@router.post("/folders", status_code=201)
@policy(ADMIN)
def create_folder(folder: NewFolder, principal=Depends(get_principal)):
    with errors():
        return writes.create_folder(folder.name, actor=actor_from_principal(principal))


@router.put("/folder-order")
@policy(ADMIN)
def order_folders(order: FolderOrder, principal=Depends(get_principal)):
    with errors():
        return writes.set_folder_order(order.folders, actor=actor_from_principal(principal))


@router.get("/recovered")
@policy(ADMIN)
def copies(path: str, after: str | None = None, limit: int = Query(20, ge=1, le=50)):
    with errors(), knowledge_scan.verified_directory():
        return {"copies": recovery.list_copies(path, after=after, limit=limit)}


@router.get("/recovered/{copy_id}")
@policy(ADMIN)
def inspect(copy_id: str, path: str, response: Response):
    with errors(), knowledge_scan.verified_directory():
        result = recovery.inspect_copy(path, copy_id)
        response.headers["ETag"] = f'"{result.copy.sha256}"'
        response.headers["Cache-Control"] = "no-store"
        return result


@router.delete("/recovered/{copy_id}", status_code=204)
@policy(ADMIN)
def acknowledge(copy_id: str, path: str, if_match: str | None = Header(None)):
    with errors():
        recovery.acknowledge_copy(path, copy_id, expected_sha256=fingerprint(if_match))
        return Response(status_code=204)


@router.get("/vault-adoption")
@policy(ADMIN)
def preview_adoption(response: Response, principal=Depends(get_principal)):
    response.headers["Cache-Control"] = "no-store"
    with errors():
        return {"candidate": adoption.preview_adoption(principal)}


@router.post("/vault-adoption")
@policy(ADMIN)
def adopt(document: Adoption, principal=Depends(get_principal)):
    with errors():
        return adoption.adopt_vault(principal, proof=document.proof)


@router.post("/rebuild")
@policy(ADMIN)
def rebuild():
    with errors():
        return knowledge_scan.reconcile()


def _agent_grants():
    """Folder lists granted to each active Agent with knowledge access."""
    from services.agent_writes import _agent_reader
    grants = []
    with _agent_reader() as db:
        if db is None:
            return []
        for row in db.execute("SELECT tool_configs_json FROM agents WHERE is_active=1"):
            try:
                folders = agent_folders(row["tool_configs_json"])
            except ValueError:
                continue
            if folders:
                grants.append(folders)
    return grants


def _index_state(location, notes):
    if not location.index.exists():
        return {"status": "missing", "rebuilt_at": None, "chunks": 0}
    # WAL commits land in index.db-wal first; the later of the two is the last index write.
    written = max(os.stat(path).st_mtime_ns for path in (location.index, location.index.with_name("index.db-wal"))
                  if path.exists())
    rebuilt_at = datetime.fromtimestamp(written / 1e9, timezone.utc).isoformat()
    backend = FTSBackend(location.index)
    try:
        chunks = backend.stats()["passages"]
        indexed = backend.indexed_notes()
    except sqlite3.DatabaseError:
        return {"status": "stale", "rebuilt_at": rebuilt_at, "chunks": 0}
    current = indexed.keys() == {note.path for note in notes} and all(note.mtime_ns <= written for note in notes)
    return {"status": "ready" if current else "stale", "rebuilt_at": rebuilt_at, "chunks": chunks}


@router.get("/summary")
@policy(cap("config.read"))
def summary():
    """Card counts: notes, folders, imported documents, index state and Agent scope. No note text."""
    location = writes._layout()
    folders = None
    body = {"notes": None, "folders": None, "imported_docs": None, "index": None, "last_test": None}
    try:
        with knowledge_scan.verified_directory() as directory:
            folders = knowledge_scan.available_folders(directory)
            notes = vault.list_notes(root_fd=directory)
            imported = 0
            for folder in folders:
                try:
                    with uploads._originals(directory, folder, create=False) as originals:
                        imported += sum(name.endswith(".json") for name in os.listdir(originals))
                except FileNotFoundError:
                    pass
        body.update(notes=len(notes), folders=len(folders), imported_docs=imported,
                    index=_index_state(location, notes))
    except (OSError, ValueError, sqlite3.DatabaseError):
        folders = None
    try:
        grants = _agent_grants()
    except (OSError, sqlite3.DatabaseError):
        body["used_by"] = None
    else:
        scope = {name for grant in grants for name in grant}
        body["used_by"] = {"agents": len(grants),
                           "folders_in_scope": len(scope & set(folders)) if folders is not None else None}
    return body


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1, max_length=2000)
    agent: str | None = Field(None, min_length=1, max_length=128)
    folders: list[str] | None = Field(None, max_length=1024)


def _inspector_hit(hit):
    return {**model_passage(hit), "folder": hit.folder, "score": hit.score, "ordinal": hit.ordinal,
            "warnings": hit.warnings, "linked_from": hit.linked_from}


def _inactive(reason):
    return {"status": "inactive", "reason": reason, "passages": [], "considered": [],
            "match_threshold": MATCH_THRESHOLD, "companion_floor": COMPANION_FLOOR}



@router.post("/test-question")
@policy(cap("config.read"))
def test_question(request: Question):
    if (request.agent is None) == (request.folders is None):
        raise HTTPException(422, "Choose one Agent or a list of folders.")
    with errors(), knowledge_scan.verified_directory():
        location = writes._layout()
        folders = request.folders
        if request.agent is not None:
            agent = agent_snapshot(request.agent)
            if not agent:
                raise HTTPException(404, "The selected Agent was not found.")
            try:
                folders = agent_folders(agent.get("tool_configs_json"))
            except ValueError:
                return _inactive("invalid_grant")
            if not folders:
                return _inactive("no_folders")
            if knowledge_agents.hosted_prompt_missing(agent, knowledge_agents.provider_blocks()):
                return _inactive("hosted_prompt_required")
        grant = existing_folders(folders, data_dir=location.root.parent)
        if request.agent is not None and not grant:
            return _inactive("missing_folders")
        result = search(request.question, grant, backend=FTSBackend(location.index),
                        folder_order_path=location.folder_order)
        return {"status": result.status, "reason": result.reason,
                "match_threshold": MATCH_THRESHOLD, "companion_floor": COMPANION_FLOOR,
                "passages": [_inspector_hit(hit) for hit in result.passages],
                "considered": [{"hit": _inspector_hit(row.hit), "passed": row.passed, "reason": row.reason}
                               for row in result.considered]}


class AcceptUpload(Document):
    title: str = Field(min_length=1, max_length=vault.MAX_NAME-3)
    folder: str = Field(vault.GENERAL, min_length=1, max_length=vault.MAX_NAME)
    source: str | None = Field(None, max_length=256)
    effective: date | None = None


_upload_slots = asyncio.Semaphore(2)


@router.get("/import-check")
@policy(ADMIN)
def import_check(response: Response):
    response.headers["Cache-Control"] = "no-store"
    return import_readiness()


@router.post("/uploads", status_code=201)
@policy(ADMIN)
async def upload(request: Request, filename: str = Query(min_length=1, max_length=vault.MAX_NAME)):
    with errors():
        vault.validate_name(filename)
        if _upload_slots.locked():
            raise HTTPException(429, "Two uploads are in progress. Try again shortly.")
        async with _upload_slots:
            check = await asyncio.to_thread(import_readiness)
            if check["status"] != "ready":
                raise HTTPException(503, check["message"])
            raw = bytearray()
            try:
                async with asyncio.timeout(60):
                    async for chunk in request.stream():
                        if len(raw) + len(chunk) > MAX_UPLOAD:
                            raise HTTPException(413, "This file is too large. Split it into files of about 20 MB or less and upload one at a time.")
                        raw.extend(chunk)
            except TimeoutError:
                raise HTTPException(408, "The upload took too long. Check the connection and try again with a smaller file.") from None
            return await uploads.stage(filename, raw)


@router.get("/uploads/{ident}")
@policy(cap("config.read"))
def upload_preview(ident: str, response: Response):
    response.headers["Cache-Control"] = "no-store"
    with errors(), knowledge_scan.verified_directory():
        return uploads.preview(ident)


@router.post("/uploads/{ident}/accept")
@policy(ADMIN)
def accept_upload(ident: str, document: AcceptUpload, principal=Depends(get_principal)):
    with errors():
        return uploads.accept(ident, **document.model_dump(), actor=actor_from_principal(principal))


@router.delete("/uploads/{ident}", status_code=204)
@policy(ADMIN)
def discard_upload(ident: str):
    with errors():
        uploads.discard(ident)
        return Response(status_code=204)
