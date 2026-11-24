# SPDX-License-Identifier: Elastic-2.0
"""Start the paired Core control loop and terminate active channels on shutdown."""

import asyncio
import os
import signal

from .core_client import CoreClient
from .pairing import BotPairing
from .runtime import Runtime


async def run(*, pairing, stop, core_factory=CoreClient, runtime_factory=Runtime):
    if os.getenv("AVA_BOT_ENABLED", "true").strip().lower() not in {"true", "1", "yes", "on"}:
        await stop.wait()
        return
    await asyncio.to_thread(pairing.ensure)
    core = core_factory(pairing)
    try:
        await runtime_factory(core).run(stop)
    finally:
        await core.close()


async def _main():
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run(pairing=BotPairing(), stop=stop)


def main():
    asyncio.run(_main())


if __name__ == "__main__":
    main()
