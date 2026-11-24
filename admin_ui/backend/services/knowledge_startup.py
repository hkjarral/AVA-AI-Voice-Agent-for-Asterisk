"""Start the optional knowledge scanner only after the Admin's data mount is usable."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from services import knowledge_writes as writes
from services.knowledge_scan import scanner
from src.knowledge.mount import observe_mount

MOUNTINFO = Path("/proc/self/mountinfo")


def prepare():
    data = writes._layout().root.parent
    try:
        mounts = MOUNTINFO.read_text()
    except OSError:
        return {"state": "not_mounted"}
    observation = observe_mount("admin", data_dir=data, mountinfo=mounts)
    if observation["state"] in {"ready", "missing"}:
        try:
            writes.ensure_layout()
        except (ValueError, OSError):
            return {"state": "unavailable"}
        if observation["state"] == "missing":
            return observe_mount("admin", data_dir=data, mountinfo=mounts)
    return observation


@asynccontextmanager
async def background(*, interval=5):
    stop = asyncio.Event()

    async def run():
        while not stop.is_set():
            if (await asyncio.to_thread(prepare))["state"] == "ready":
                async with scanner():
                    await stop.wait()
                return
            try:
                await asyncio.wait_for(stop.wait(), interval)
            except TimeoutError:
                pass

    task = asyncio.create_task(run())
    try:
        yield
    finally:
        stop.set()
        await task
