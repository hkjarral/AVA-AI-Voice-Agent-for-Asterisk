"""Start the optional knowledge scanner only after the Admin's data mount is usable."""
import asyncio
import logging
from contextlib import asynccontextmanager

from services import knowledge_writes as writes
from services.knowledge_scan import scanner
from services import knowledge_uploads
from src.knowledge import mount




def prepare():
    from services.knowledge_identity import VaultIdentityError, health
    data = writes._layout().root.parent
    try:
        mounts = mount.MOUNTINFO.read_text()
    except OSError:
        return {"state": "not_mounted"}
    observation = mount.observe_mount("admin", data_dir=data, mountinfo=mounts, write_probe=True)
    observation = health(writes._layout(), observation)
    if observation["state"] in {"ready", "missing"}:
        try:
            writes.ensure_layout()
        except writes.ConditionalRenameUnavailable:
            return {"state":"rename_unavailable"}
        except VaultIdentityError:
            return {"state":"vault_changed"}
        except (ValueError, OSError):
            return {"state": "unavailable"}
        if observation["state"] == "missing":
            return mount.observe_mount("admin", data_dir=data, mountinfo=mounts, write_probe=True)
    return observation


@asynccontextmanager
async def background(*, interval=5):
    stop = asyncio.Event()

    async def run():
        while not stop.is_set():
            if (await asyncio.to_thread(prepare))["state"] == "ready":
                async with scanner():
                    while not stop.is_set():
                        try:
                            await asyncio.to_thread(knowledge_uploads.expire)
                        except (OSError, ValueError, RuntimeError):
                            logging.getLogger(__name__).warning("Pending upload cleanup is unavailable; it will retry.")
                        try:
                            await asyncio.wait_for(stop.wait(), 3600)
                        except TimeoutError:
                            pass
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


def admin_observation():
    from services.knowledge_identity import health
    location = writes._layout()
    observation = mount.observe_mount("admin", data_dir=location.root.parent)
    observation = health(location, observation)
    if observation["state"] == "ready":
        try:
            writes._require_rename(location.vault)
        except writes.ConditionalRenameUnavailable:
            return {"state":"rename_unavailable"}
        except (OSError, ValueError):
            return {"state":"unavailable"}
    return observation
