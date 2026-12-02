"""Only redirect native network endpoints; execute the production package main."""
import sys
import os
sys.path.insert(0, '/opt/ava')
from ava_bot.channels.telegram import BotAPI
from slack_sdk.web.async_client import AsyncWebClient

_telegram = BotAPI.__init__
_slack = AsyncWebClient.__init__


def telegram(self, token):
    _telegram(self, token)
    self._base = os.getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090') + '/telegram/'


def slack(self, *args, **kwargs):
    kwargs['base_url'] = os.getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090') + '/slack/'
    kwargs['proxy'] = None
    _slack(self, *args, **kwargs)


BotAPI.__init__ = telegram
AsyncWebClient.__init__ = slack
# Pause before lease acquisition to create a real undelivered Core result.
import asyncio
from pathlib import Path
from ava_bot.scheduler import DeliveryScheduler
_pause = Path('/tmp/qualification-pause-delivery')
_pause.unlink(missing_ok=True)
_poll = DeliveryScheduler.poll

async def poll(self, *args, **kwargs):
    while _pause.exists():
        # A pre-claim fixture pause is not an attempted native delivery. Honour
        # the production current predicate when removal closes admission.
        if not kwargs.get('current',lambda:True)():return
        await asyncio.sleep(.1)
    return await _poll(self, *args, **kwargs)

DeliveryScheduler.poll = poll
# Local fault flags are qualification-only. Production startup and cleanup still own
# every resource; the fault enters through the real supervisor exception path.
import importlib.util
from pathlib import Path
if importlib.util.find_spec('ava_bot.harness') is not None:
    from ava_bot.harness.agent import Agent
    from ava_bot.harness import main as harness_main
    _reconcile = Agent.reconcile
    _run_harness = harness_main.run

    async def reconcile(self):
        fault = Path('/tmp/qualification-crash-harness')
        if fault.exists():
            fault.unlink()
            raise RuntimeError('synthetic qualification harness crash')
        return await _reconcile(self)

    async def run_harness(*args, **kwargs):
        if Path('/tmp/qualification-dead-harness').exists():
            raise RuntimeError('synthetic qualification unavailable harness')
        return await _run_harness(*args, **kwargs)

    Agent.reconcile = reconcile
    harness_main.run = run_harness

# Whole-process memory fault (D6): grow inside the production process until the
# container limit is crossed. The flag is consumed first so the restart comes back clean.
import threading
import time


def _memory_fault():
    hog = []
    while True:
        flag = Path('/tmp/qualification-memory-fault')
        if flag.exists():
            flag.unlink()
            while True:
                hog.append(bytearray(16 * 1024 * 1024))
                time.sleep(.05)
        time.sleep(1)


threading.Thread(target=_memory_fault, name='qualification-memory-fault', daemon=True).start()

from ava_bot.main import main
main()
