# SPDX-License-Identifier: Elastic-2.0
"""Initialize the private local identity and wait for an explicit channel activation."""

import os
import signal
from threading import Event

from .pairing import BotPairing


def run(*, pairing, stop):
    if os.getenv("AVA_BOT_ENABLED", "true").strip().lower() in {"true", "1", "yes", "on"}:
        pairing.ensure()
    stop.wait()


def main():
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())
    run(pairing=BotPairing(), stop=stop)


if __name__ == "__main__":
    main()
