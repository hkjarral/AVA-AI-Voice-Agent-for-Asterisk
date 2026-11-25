import asyncio
import json
import logging
import time
from datetime import date
from types import SimpleNamespace
import pytest

from src.knowledge import grants
from src.knowledge.base import Hit
from src.knowledge.search import SearchResult
from src.tools.business import search_knowledge as tools
from src.tools.runtime_config import dump_agent_tool_configs, ToolConfigPolicyError
from src.tools.execution_history import build_in_call_tool_record, stage_tool_status


def hit(text="Quoted fixture sentence.", link=None):
    return Hit(
        note_path="Desk/ hours.md",
        folder="Desk",
        section="Hours",
        text=text,
        source_label="Desk manual",
        effective=date(2026, 1, 1),
        ordinal=0,
        score=0.89,
        linked_from=link,
    )


@pytest.fixture
def vault(tmp_path):
    root = tmp_path / "knowledge" / "vault"
    (root / "Desk").mkdir(parents=True)
    return tmp_path


def test_saved_agent_grant_and_descriptor_checked_folder_access(vault, tmp_path):
    cfg = {"search_knowledge": {"folders": ["Desk", "General", "Desk", "Deleted"]}}
    serialized = dump_agent_tool_configs(cfg)
    assert grants.agent_folders(serialized) == ["Desk", "General", "Deleted"]
    fake = vault / "knowledge" / "vault" / "Link"
    fake.symlink_to(tmp_path, target_is_directory=True)
    assert grants.existing_folders(
        ["Desk", "General", "Link", "Deleted"], data_dir=vault
    ) == [
        "Desk",
        "General",
    ]
    assert grants.agent_folders({}) == []
    with pytest.raises(ToolConfigPolicyError):
        dump_agent_tool_configs({"search_knowledge": {"folders": ["../other"]}})


@pytest.mark.asyncio
async def test_scoped_worker_result_exact_and_history_value_free(
    vault, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)
    source_note = vault / "knowledge/vault/Desk/ hours.md"
    source_note.write_text("current source")
    samples = (hit("PRIVATE-FIXTURE-A"), hit("PRIVATE-FIXTURE-B", "Desk manual"))
    calls = []

    def search(q, folders, **kwargs):
        calls.append((q, folders, kwargs))
        return SearchResult("ok", samples)

    monkeypatch.setattr(tools, "search", search)
    tool = tools.SearchKnowledgeTool(["Desk", "Missing"], data_dir=vault)
    result = await tool.execute({"query": "hours"}, None)
    assert len(calls) == 1
    query, folders, options = calls[0]
    assert (query, folders, options["include_considered"]) == ("hours", ["Desk"], False)
    assert options["folder_order_path"] == vault / "knowledge" / "folders.json"
    assert options["backend"].path == vault / "knowledge" / "index.db"
    assert result == {
        "status": "ok",
        "passages": [
            {
                "text": v.text,
                "note": v.note_path,
                "source": v.source_label,
                "section": v.section,
                "effective": "2026-01-01",
                **({"linked_from": v.linked_from} if v.linked_from else {}),
            }
            for v in samples
        ],
    }
    rec = build_in_call_tool_record(
        call_id="fixture",
        tool_call_id="fixture-1",
        tool_name="search_knowledge",
        parameters={"query": "hours"},
        result=result,
    )
    assert (
        rec["status"] == "success"
        and stage_tool_status(result, "search_knowledge") == "ok"
    )
    assert "PRIVATE-FIXTURE" not in json.dumps(rec) + caplog.text
    assert (await tool.execute({"query": "hours", "folders": ["Other"]}, None))[
        "status"
    ] == "no_match"
    source_note.unlink()
    (vault / "knowledge" / "vault" / "Desk").rmdir()
    assert await tool.execute({"query": "hours"}, None) == tools.NO_MATCH
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_budget_and_responsiveness(vault, monkeypatch):
    import threading

    started = threading.Event()
    release = threading.Event()

    def slow(*args, **kwargs):
        started.set()
        release.wait(2)
        return SearchResult("ok", (hit(),))

    monkeypatch.setattr(tools, "search", slow)
    tool = tools.SearchKnowledgeTool(["Desk"], data_dir=vault)
    start = time.monotonic()
    work = asyncio.create_task(tool.execute({"query": "hours"}, None))
    try:
        await asyncio.sleep(0.05)
        assert started.is_set() and not work.done()
        assert await work == tools.NO_MATCH and time.monotonic() - start < 1.2
    finally:
        release.set()


@pytest.mark.asyncio
async def test_unavailable_result_only_logs_allowlisted_reason(
    vault, monkeypatch, caplog
):
    for reason in ("index_unavailable", "PRIVATE-UPSTREAM-PROSE"):
        monkeypatch.setattr(
            tools, "search", lambda *a, **k: SearchResult("unavailable", reason=reason)
        )
        assert (
            await tools.SearchKnowledgeTool(["Desk"], data_dir=vault).execute(
                {"query": "PRIVATE-QUESTION"}, None
            )
            == tools.NO_MATCH
        )
    assert "index_unavailable" in caplog.text and "PRIVATE-" not in caplog.text


@pytest.mark.asyncio
async def test_missing_or_exclusively_locked_real_index(vault, monkeypatch):
    import sqlite3
    from functools import partial
    from src.knowledge.fts import FTSBackend
    from src.knowledge.search import search

    path = vault / "knowledge" / "index.db"
    backend = FTSBackend(path)
    monkeypatch.setattr(
        tools,
        "search",
        partial(
            search,
            backend=backend,
            folder_order_path=vault / "knowledge" / "folders.json",
        ),
    )
    tool = tools.SearchKnowledgeTool(["Desk"], data_dir=vault)
    assert await tool.execute({"query": "hours"}, None) == tools.NO_MATCH
    assert not path.exists()
    backend.rebuild([])
    db = sqlite3.connect(path)
    try:
        db.execute("PRAGMA journal_mode=DELETE")
        db.execute("BEGIN EXCLUSIVE")
        start = time.monotonic()
        assert await tool.execute({"query": "hours"}, None) == tools.NO_MATCH
        assert time.monotonic() - start < 1.2
    finally:
        db.close()


@pytest.mark.asyncio
async def test_real_fts_and_call_stage_record_only_the_outcome(vault, monkeypatch):
    from functools import partial
    from unittest.mock import AsyncMock
    from src.core.stage_events import StageRecorder
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split as split_note
    from src.knowledge.search import search
    from src.knowledge.vault import read_note
    from src.tools.execution_history import execute_in_call_tool

    root = vault / "knowledge"
    (root / "vault" / "Desk" / "hours.md").write_text(
        "# Pickup hours\nParcel pickup closes at six."
    )
    (root / "vault" / "Other").mkdir()
    (root / "vault" / "Other" / "hours.md").write_text(
        "# Pickup hours\nPrivate unrelated depot: nine."
    )
    backend = FTSBackend(root / "index.db")
    notes = [
        read_note(name, data_dir=vault) for name in ("Desk/hours.md", "Other/hours.md")
    ]
    backend.rebuild([(note, split_note(note)) for note in notes])
    monkeypatch.setattr(
        tools,
        "search",
        partial(search, backend=backend, folder_order_path=root / "folders.json"),
    )
    stages = StageRecorder()
    ctx = SimpleNamespace(
        tool_call_id="one",
        get_session=AsyncMock(return_value=SimpleNamespace(stage_events=stages)),
    )
    tool = tools.SearchKnowledgeTool(["Desk"], data_dir=vault)
    result = await execute_in_call_tool(
        tool, {"query": "parcel pickup"}, ctx, "search_knowledge"
    )
    assert result["status"] == "ok" and {p["note"] for p in result["passages"]} == {
        "Desk/hours.md"
    }
    assert "six" in result["passages"][0]["text"]
    snapshot = stages.to_dict()
    assert snapshot["tools"][0]["status"] == "ok"
    assert "six" not in json.dumps(snapshot) and "parcel" not in json.dumps(snapshot)
    ctx.tool_call_id = "two"
    assert (
        await execute_in_call_tool(tool, {"query": "sundials"}, ctx, "search_knowledge")
        == tools.NO_MATCH
    )
    assert stages.to_dict()["tools"][1]["status"] == "ok"


def test_engine_binds_only_current_folders_from_saved_agent_policy():
    from types import SimpleNamespace
    from src.core.models import CallSession
    from src.engine import Engine
    from src.tools.registry import ToolRegistry
    from tests.test_engine_agent_hangup_policy import _generation

    engine = Engine.__new__(Engine)
    gen = _generation({"tools": {}})
    gen.registry = ToolRegistry.isolated()
    gen.registry.register(tools.SearchKnowledgeTool)
    engine._tool_generation = gen
    granted = SimpleNamespace(
        tool_configs={"search_knowledge": {"folders": ["Desk", "Removed"]}}
    )
    first = CallSession(call_id="desk", caller_channel_id="desk")
    second = CallSession(call_id="general", caller_channel_id="general")
    Engine._resolve_session_tool_runtime(
        engine, first, granted, knowledge_folders=["Desk", "Private"]
    )
    Engine._resolve_session_tool_runtime(
        engine, second, SimpleNamespace(tool_configs={}), knowledge_folders=["Private"]
    )
    assert first.tool_runtime_registry.get("search_knowledge").folders == ("Desk",)
    assert not second.tool_runtime_registry.get("search_knowledge").is_enabled
    assert not gen.registry.get("search_knowledge").is_enabled


@pytest.mark.asyncio
async def test_explicit_data_directory_scopes_both_the_grant_and_search_index(tmp_path):
    from src.knowledge import vault
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split

    layout = vault.layout(data_dir=tmp_path)
    (layout.vault / "Desk").mkdir(parents=True)
    (layout.vault / "Desk" / "Local.md").write_text("# Widget\nQuartz widget pickup.")
    note = vault.read_note("Desk/Local.md", data_dir=tmp_path)
    FTSBackend(layout.index).index_note(note, split(note))
    tool = tools.SearchKnowledgeTool(["Desk"], data_dir=tmp_path)
    got = await tool.execute({"query": "quartz widget"}, None)
    assert got["status"] == "ok"
    assert [p["note"] for p in got["passages"]] == ["Desk/Local.md"]


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["deleted", "symlink", "fifo"])
async def test_stale_index_cannot_speak_a_removed_or_replaced_note_without_admin(vault, replacement):
    import os
    from src.knowledge.fts import FTSBackend
    from src.knowledge.passages import split
    from src.knowledge.vault import layout, read_note

    paths = layout(data_dir=vault)
    note_file = paths.vault / "Desk/Hours.md"
    note_file.write_text("# Pickup\nQuartz pickup closes at six.")
    note = read_note("Desk/Hours.md", data_dir=vault)
    FTSBackend(paths.index).index_note(note, split(note))
    tool = tools.SearchKnowledgeTool(["Desk"], data_dir=vault)
    assert (await tool.execute({"query": "quartz pickup"}, None))["status"] == "ok"
    note_file.unlink()
    if replacement == "symlink":
        target = vault / "outside"
        target.write_text("private")
        note_file.symlink_to(target)
    elif replacement == "fifo":
        os.mkfifo(note_file)
    assert await tool.execute({"query": "quartz pickup"}, None) == tools.NO_MATCH
