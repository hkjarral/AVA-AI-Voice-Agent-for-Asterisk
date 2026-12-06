# SPDX-License-Identifier: Elastic-2.0
"""Start the paired Core control loop and terminate active channels on shutdown."""

import asyncio
import os
import logging
import signal

from .core_client import CoreClient
from .pairing import BotPairing
from .runtime import Runtime
from .harness.main import run as run_harness
from .startup import harness_startup
from .supervisor import PUBLIC_STATUS, Supervisor


async def run(*, pairing, stop, core_factory=CoreClient, runtime_factory=Runtime,
              on_runtime=None):
    if os.getenv("AVA_BOT_ENABLED", "true").strip().lower() not in {"true", "1", "yes", "on"}:
        await stop.wait()
        return
    await asyncio.to_thread(pairing.ensure)
    core = core_factory(pairing)
    try:
        runtime = runtime_factory(core)
        if on_runtime is not None:
            on_runtime(runtime)
        await runtime.run(stop)
    finally:
        await core.close()


async def run_package(stop, *, pairing=None):
    runtime = agent = None
    disabled = os.getenv("AVA_BOT_ENABLED", "true").strip().lower() not in {"true", "1", "yes", "on"}

    def observe(value):
        nonlocal runtime
        runtime = value

    async def channels(end):
        nonlocal runtime
        runtime = None
        await run(pairing=pairing or BotPairing(), stop=end, on_runtime=observe)

    def healthy():
        return disabled or (runtime is not None and runtime.healthy)

    def observe_agent(value):
        nonlocal agent
        agent = value
        if stop.is_set():
            agent.quiesce()

    async def harness(end):
        nonlocal agent
        agent = None
        await run_harness(end, on_agent=observe_agent)

    def current_install():
        if runtime is None:
            return None
        diagnostic = runtime.signing_status or runtime.clock_status
        return diagnostic.get('install_id') if diagnostic is not None else runtime.clock_install

    supervisor = Supervisor(channels, harness, harness_gate=harness_startup,
                            public_status=PUBLIC_STATUS, channel_install=current_install,
                            channels_healthy=healthy,
                            channel_diagnostic=lambda: runtime.clock_status if runtime is not None else None,
                            channel_signing_diagnostic=lambda: runtime.signing_status if runtime is not None else None,
                            harness_healthy=lambda: agent is not None and agent.status == "bootstrapped",
                            quiesce_harness=lambda: agent.quiesce() if agent is not None else None)
    await supervisor.run(stop)


async def _main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run_package(stop)


def main():
    asyncio.run(_main())


if __name__ == "__main__":
    main()
