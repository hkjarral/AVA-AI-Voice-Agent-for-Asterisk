"""The offline cross-component fixture always reaps its child process."""
import asyncio

import pytest

from . import native_bot_bridge as bridge

SETUP = {'mode': 'deliver', 'channel': 'telegram',
         'scope': {'channel': 'telegram', 'generation': 4, 'installation_binding': 'e' * 32}}


@pytest.fixture
def children(monkeypatch):
    processes = []
    original = asyncio.create_subprocess_exec

    async def record(*args, **kwargs):
        process = await original(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(bridge.asyncio, 'create_subprocess_exec', record)
    return processes


@pytest.mark.asyncio
async def test_success_reaps_native_fixture(children):
    assert await bridge.run_native_bot({'mode': 'buttons', 'version': 1})
    assert len(children) == 1 and children[0].returncode == 0


@pytest.mark.asyncio
async def test_core_exception_reaps_native_fixture(children):
    async def exchange(body):
        raise RuntimeError('synthetic Core refusal')
    with pytest.raises(RuntimeError, match='synthetic Core refusal'):
        await bridge.run_native_bot(SETUP, exchange)
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.asyncio
async def test_timeout_reaps_native_fixture(children):
    async def exchange(body):
        await asyncio.Event().wait()
    with pytest.raises(TimeoutError):
        await bridge.run_native_bot(SETUP, exchange, timeout=1)
    assert len(children) == 1 and children[0].returncode is not None


@pytest.mark.asyncio
async def test_cancellation_reaps_native_fixture(children):
    entered = asyncio.Event()
    async def exchange(body):
        entered.set()
        await asyncio.Event().wait()
    task = asyncio.create_task(bridge.run_native_bot(SETUP, exchange))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert len(children) == 1 and children[0].returncode is not None
