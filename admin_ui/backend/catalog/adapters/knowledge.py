"""Knowledge vault card counts and the note tree (titles and paths, never note text)."""
import asyncio

from pydantic import BaseModel

from catalog import adapter
from catalog.adapters import NoParams


class Index(BaseModel):
    status: str
    rebuilt_at: str | None
    chunks: int


class UsedBy(BaseModel):
    agents: int
    folders_in_scope: int | None


class Summary(BaseModel):
    # The route's "notes" key matches the shared secret heuristics, which would mask the count.
    note_total: int | None
    folders: int | None
    imported_docs: int | None
    index: Index | None
    used_by: UsedBy | None


@adapter(policy="cap:config.read", audiences=("direct", "counts"), params=NoParams, result=Summary,
         fields={"note_total": "business", "folders": "business", "imported_docs": "business",
                 **{f"index.{k}": "business" for k in Index.model_fields},
                 **{f"used_by.{k}": "business" for k in UsedBy.model_fields}})
async def summary(actor, params: NoParams):
    from api import knowledge

    body = await asyncio.to_thread(knowledge.summary)
    return Summary.model_validate({**body, "note_total": body.get("notes")})


class Note(BaseModel):
    path: str
    folder: str
    title: str
    size: int
    mtime_ns: int


class Tree(BaseModel):
    folders: list[str]
    entries: list[Note]  # Renamed from the route's "notes" for the same reason as note_total.


def _tree():
    from dataclasses import asdict
    from services import knowledge_scan, knowledge_writes
    from src.knowledge import vault

    with knowledge_scan.verified_directory() as directory:
        available = set(knowledge_scan.available_folders(directory))
        order = [name for name in knowledge_writes.folder_order() if name in available]
        return {"folders": order + sorted(available.difference(order)),
                "entries": [asdict(note) for note in vault.list_notes(root_fd=directory)]}


@adapter(policy="cap:config.read", audiences=("direct",), params=NoParams, result=Tree,
         fields={"folders[]": "business", **{f"entries[].{k}": "business" for k in Note.model_fields}})
async def tree(actor, params: NoParams):
    return Tree.model_validate(await asyncio.to_thread(_tree))
