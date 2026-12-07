import asyncio
from contextlib import asynccontextmanager
from unittest.mock import Mock

import pytest

from services import knowledge_startup as startup, knowledge_writes as writes
from src.knowledge import vault, mount


def test_initialization_only_creates_fixed_areas_on_expected_writable_mount(tmp_path, monkeypatch):
    data = tmp_path/"data"
    data.mkdir()
    table = tmp_path/"mountinfo"
    monkeypatch.setattr(mount, "MOUNTINFO", table)
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    table.write_text("")
    assert startup.prepare()["state"] == "not_mounted" and not list(data.iterdir())
    table.write_text(f"21 1 8:1 /fixture {data} ro,relatime - ext4 /dev/fixture rw\n")
    assert startup.prepare()["state"] == "read_only" and not list(data.iterdir())
    table.write_text(f"21 1 8:1 /fixture {data} rw,relatime - ext4 /dev/fixture rw\n")
    assert startup.prepare()["state"] == "ready"
    assert {p.name for p in (data/"knowledge").iterdir()} == {"history","pending","vault"}


@pytest.mark.asyncio
async def test_knowledge_can_become_ready_after_admin_started(monkeypatch):
    ready = asyncio.Event()
    closed = []
    @asynccontextmanager
    async def scan():
        ready.set()
        try:
            yield
        finally:
            closed.append(1)
    monkeypatch.setattr(startup, "prepare", Mock(side_effect=[{"state":"not_mounted"},{"state":"ready"}]))
    monkeypatch.setattr(startup, "scanner", scan)
    async with startup.background(interval=0.01):
        await asyncio.wait_for(ready.wait(),1)
    assert closed == [1]
