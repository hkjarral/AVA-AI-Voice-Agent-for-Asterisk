"""A drain interrupted by barge-in must not cancel the task waiting for it."""
import asyncio
from types import SimpleNamespace

from src.core.streaming_playback_manager import StreamingPlaybackManager


def _manager_with_stream() -> tuple[StreamingPlaybackManager, asyncio.Task]:
    manager = StreamingPlaybackManager(SimpleNamespace(), SimpleNamespace(), streaming_config={})
    streaming_task = asyncio.create_task(asyncio.sleep(30))
    manager.active_streams["call"] = {"stream_id": "stream", "streaming_task": streaming_task}
    return manager, streaming_task


async def test_barge_in_during_drain_returns_false_to_waiter():
    manager, streaming_task = _manager_with_stream()
    waiter = asyncio.create_task(manager.stop_streaming_playback("call", drain=True))
    await asyncio.sleep(0)
    streaming_task.cancel()  # what a barge-in stop does to the stream

    assert await waiter is False
    assert not waiter.cancelled()


async def test_cancelling_the_waiter_still_propagates():
    manager, streaming_task = _manager_with_stream()
    waiter = asyncio.create_task(manager.stop_streaming_playback("call", drain=True))
    await asyncio.sleep(0)
    waiter.cancel()  # the call itself is being torn down

    try:
        await waiter
    except asyncio.CancelledError:
        pass
    assert waiter.cancelled()
    assert not streaming_task.done()  # shield keeps the stream running for its own cleanup
    streaming_task.cancel()


async def test_teardown_cancelling_waiter_and_stream_together_still_propagates():
    manager, streaming_task = _manager_with_stream()
    waiter = asyncio.create_task(manager.stop_streaming_playback("call", drain=True))
    await asyncio.sleep(0)
    streaming_task.cancel()
    waiter.cancel()  # both in one tick: the waiter's own cancellation must win

    try:
        await waiter
    except asyncio.CancelledError:
        pass
    assert waiter.cancelled()


async def test_stream_failure_cannot_be_mistaken_for_a_successful_drain():
    manager, task = _manager_with_stream()
    cancelled = manager.stream_completion("call", "stream")
    task.cancel()
    assert await asyncio.wait_for(cancelled, 1) is False

    async def failed():
        raise RuntimeError("transport failed")

    manager.active_streams["call"] = {
        "stream_id": "next", "streaming_task": asyncio.create_task(failed()),
        "pacer_finished": True, "output_finished": True, "end_reason": "end-of-stream",
    }
    assert not await manager.stream_completion("call", "stream")
    assert not await asyncio.wait_for(manager.stream_completion("call", "next"), 1)
