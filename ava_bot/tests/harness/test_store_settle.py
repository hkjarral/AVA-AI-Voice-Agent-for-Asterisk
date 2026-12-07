# SPDX-License-Identifier: Elastic-2.0
"""AsyncStore.settle: finishes even when a done task's callback has not been dispatched yet."""

import asyncio

from ava_bot.harness.store import AsyncStore


class Sync:
    def read(self, value):
        return value


async def test_settle_returns_for_finished_task_whose_callback_has_not_run():
    store = AsyncStore(Sync())

    async def work():
        return 1

    task = asyncio.create_task(work())
    while not task.done():
        await asyncio.sleep(0)
    # Already finished, never discarded by a done-callback.
    store.pending.add(task)
    await asyncio.wait_for(store.settle(), 2)
    assert store.pending == set()


async def test_settle_waits_for_running_store_calls():
    store = AsyncStore(Sync())
    results = await asyncio.gather(store.read(1), store.read(2))
    call = asyncio.create_task(store.read(3))
    await asyncio.sleep(0)
    await asyncio.wait_for(store.settle(), 2)
    assert results == [1, 2]
    assert call.done() or await call == 3
    assert store.pending == set()
