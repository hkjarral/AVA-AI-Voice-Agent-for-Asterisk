"""Read accepted references for the current call's immutable Agent grant."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import threading

from src.knowledge.grants import existing_folders
from src.knowledge.projection import NO_MATCH, model_passage, model_payload
from src.knowledge.vault import current_note

# Engine source is bind-mounted. Until an existing image is rebuilt, let
# ordinary calls and the other tools run with Knowledge disabled.
try:
    from src.knowledge.search import search
except ModuleNotFoundError as exc:
    if exc.name != "snowballstemmer":
        raise
    search = None
from src.tools.base import Tool, ToolCategory, ToolDefinition, ToolParameter

logger = logging.getLogger(__name__)
TOOL_NAME = "search_knowledge"
_BUDGET = 0.7
_READERS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="knowledge-read")
_SLOTS = threading.BoundedSemaphore(4)


async def _read(function, *args):
    # Timed-out SQLite or filesystem operations may still be running. A slot
    # remains occupied until the actual worker exits, including after cancellation.
    if not _SLOTS.acquire(blocking=False):
        raise TimeoutError
    try:
        future = _READERS.submit(function, *args)
    except BaseException:
        _SLOTS.release()
        raise
    future.add_done_callback(lambda _: _SLOTS.release())
    return await asyncio.wait_for(asyncio.wrap_future(future), timeout=_BUDGET)


async def folders_for_call(names):
    if not names or search is None:
        return []
    try:
        return await _read(existing_folders, names)
    except (OSError, ValueError, TimeoutError):
        logger.warning("Knowledge search unavailable: folder_check_unavailable")
        return []


def references_unavailable(registry):
    tool = knowledge_tool_for(registry)
    return bool(tool and tool.references_unavailable)


def knowledge_tool_for(registry):
    lookup = getattr(registry, "get", None)
    tool = lookup(TOOL_NAME) if callable(lookup) else None
    return tool if isinstance(tool, SearchKnowledgeTool) else None


def without_knowledge(registry, *, hosted_prompt_unavailable=False):
    restricted = registry.clone()
    restricted.register_instance(
        SearchKnowledgeTool(hosted_prompt_unavailable=hosted_prompt_unavailable)
    )
    return restricted


def provider_registry(registry, kind, local_prompt):
    """A dashboard-owned ElevenLabs persona cannot receive an additive instruction."""
    from src.knowledge.grants import needs_hosted_prompt

    if not needs_hosted_prompt(kind, local_prompt):
        return registry
    tool = knowledge_tool_for(registry)
    if not tool or not tool.is_enabled:
        return registry
    return without_knowledge(registry, hosted_prompt_unavailable=True)


class SearchKnowledgeTool(Tool):
    def __init__(self, folders=(), *, data_dir=None, hosted_prompt_unavailable=False, granted=False):
        self.hosted_prompt_unavailable = hosted_prompt_unavailable
        self.granted = bool(granted or folders)
        self.folders = tuple(folders)
        self.data_dir = data_dir

    @property
    def references_unavailable(self):
        return self.granted and search is None

    @property
    def is_enabled(self):
        return bool(self.folders) and search is not None

    @property
    def definition(self):
        return ToolDefinition(
            name=TOOL_NAME,
            description="Look up a business fact in the Agent's assigned reference folders. Use two to five key words. After no_match, try different wording, up to three lookups per question.",
            category=ToolCategory.BUSINESS,
            is_global=self.is_enabled,
            parameters=[
                ToolParameter(
                    name="query",
                    type="string",
                    description="Two to five key words describing the business question.",
                    required=True,
                )
            ],
        )

    def _search(self, query):
        folders = existing_folders(self.folders, data_dir=self.data_dir)
        if not folders:
            return dict(NO_MATCH)
        if self.data_dir is None:
            found = search(query, folders, include_considered=False)
        else:
            from src.knowledge.fts import FTSBackend
            from src.knowledge.vault import layout

            paths = layout(data_dir=self.data_dir)
            found = search(
                query,
                folders,
                include_considered=False,
                backend=FTSBackend(paths.index),
                folder_order_path=paths.folder_order,
            )
        if found.status == "unavailable":
            reason = (
                found.reason
                if found.reason in {"folder_order_unavailable", "index_unavailable"}
                else "unavailable"
            )
            logger.warning("Knowledge search unavailable: %s", reason)
            return dict(NO_MATCH)
        if found.status != "ok":
            return dict(NO_MATCH)
        live = set(existing_folders(folders, data_dir=self.data_dir))
        return model_payload(
            {
                "status": "ok",
                "passages": [
                    model_passage(h) for h in found.passages
                    if h.folder in live and current_note(h.note_path, h.folder, data_dir=self.data_dir)
                ],
            }
        )

    async def execute(self, parameters, context):
        if (
            not self.is_enabled
            or not isinstance(parameters, dict)
            or parameters.keys() != {"query"}
        ):
            return dict(NO_MATCH)
        query = parameters["query"]
        if not isinstance(query, str) or not query.strip() or len(query) > 4000:
            return dict(NO_MATCH)
        try:
            return await _read(self._search, query)
        except TimeoutError:
            logger.warning("Knowledge search unavailable: read_timeout")
        except Exception:
            logger.warning("Knowledge search unavailable: read_failed")
        return dict(NO_MATCH)
