# SPDX-License-Identifier: Elastic-2.0
"""Process ownership for independent channel and harness generations.

Only the harness sends signed agent heartbeats. Local status never substitutes
for Core readiness and the Docker probe measures channels alone.
"""
import asyncio
import json
import logging
import os
from pathlib import Path
import time

from .startup import StartupBlocked

log = logging.getLogger(__name__)
ALIVE = Path('/tmp/ava-bot-alive')
STATUS = Path('/tmp/ava-bot-status.json')
BACKOFF = (1, 2, 5, 10, 30, 60)


class Supervisor:
    def __init__(self, channels, harness=None, *, alive=ALIVE, status=STATUS,
                 clock=time.monotonic, backoff=BACKOFF, fatal=os._exit,
                 harness_gate=None, channels_healthy=None, harness_healthy=None, quiesce_harness=None, channel_diagnostic=None, channel_signing_diagnostic=None):
        self.channels, self.harness = channels, harness
        self.alive, self.status = Path(alive), Path(status)
        self.clock, self.backoff, self.fatal = clock, backoff, fatal
        self.harness_gate, self.channels_healthy = harness_gate, channels_healthy
        self.module_health = {"channels": channels_healthy, "harness": harness_healthy}
        self.healthy_since = {"channels": None, "harness": None}
        self.quiesce_harness = quiesce_harness
        self.channel_diagnostic = channel_diagnostic
        self.channel_signing_diagnostic = channel_signing_diagnostic
        self.states = {name: {'state': 'starting', 'restarts': 0}
                       for name in ('channels', 'harness')}
        if harness is None:
            self.states['harness']['state'] = 'off'

    def publish(self):
        signing = self.channel_signing_diagnostic() if self.channel_signing_diagnostic is not None else None
        if signing is not None:
            self.states["channels"]["signing"] = signing
        else:
            self.states["channels"].pop("signing", None)
        clock = self.channel_diagnostic() if self.channel_diagnostic is not None else None
        if clock is not None:
            self.states["channels"]["clock"] = clock
        else:
            self.states["channels"].pop("clock", None)
        tmp = self.status.with_suffix('.tmp')
        tmp.write_text(json.dumps(self.states, sort_keys=True))
        tmp.replace(self.status)

    async def module(self, name, body, stop):
        attempt = 0
        while not stop.is_set() and not self.stop.is_set():
            if name == 'harness' and self.harness_gate is not None:
                try:
                    enabled = await asyncio.to_thread(self.harness_gate)
                except StartupBlocked as exc:
                    reason = str(exc)
                    log.warning('harness blocked: %s', reason)
                    self.states[name].update(state='blocked', reason=reason)
                    self.publish()
                    await stop.wait()
                    break
                if not enabled:
                    self.states[name]['state'] = 'off'
                    self.publish()
                    await stop.wait()
                    break
            if self.stop.is_set():
                break
            self.healthy_since[name] = None
            self.states[name]['state'] = 'running'
            self.publish()
            try:
                await body(stop)
                if not stop.is_set():
                    raise RuntimeError('module_returned')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning('%s stopped: %s', name, type(exc).__name__)
                since = self.healthy_since[name]
                if since is not None and self.clock() - since >= 600:
                    attempt = 0
                self.states[name]['state'] = 'backoff'
                self.states[name]['restarts'] += 1
                self.publish()
                delay = min(60, self.backoff[min(attempt, len(self.backoff)-1)])
                attempt += 1
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except TimeoutError:
                    pass
        self.states[name]['state'] = 'stopped'
        self.publish()

    async def run(self, stop):
        self.stop = stop
        self.alive.unlink(missing_ok=True)
        channel_stop, harness_stop = asyncio.Event(), asyncio.Event()
        channels = asyncio.create_task(self.module('channels', self.channels, channel_stop))
        harness = (asyncio.create_task(self.module('harness', self.harness, harness_stop))
                   if self.harness is not None else None)

        async def pulse():
            while True:
                for name in ('channels', 'harness'):
                    probe = self.module_health[name]
                    if self.states[name]['state'] == 'running' and (probe is None or probe()):
                        if self.healthy_since[name] is None:
                            self.healthy_since[name] = self.clock()
                    else:
                        self.healthy_since[name] = None
                healthy = (self.channels_healthy is None or self.channels_healthy())
                if self.states['channels']['state'] == 'running' and healthy:
                    self.alive.touch()
                else:
                    self.alive.unlink(missing_ok=True)
                self.publish()
                await asyncio.sleep(10)

        pulse_task = asyncio.create_task(pulse())
        waiter = asyncio.create_task(stop.wait())
        try:
            watched = {waiter, channels, pulse_task}
            if harness is not None:
                watched.add(harness)
            done, _ = await asyncio.wait(watched, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            pulse_task.cancel()
            waiter.cancel()
            self.alive.unlink(missing_ok=True)
            # Ordered 15 + 30 seconds. A wedged generation cannot be replaced in
            # this process and must not keep the container alive indefinitely.
            if self.quiesce_harness is not None:
                self.quiesce_harness()
            channel_stop.set()
            done, _ = await asyncio.wait({channels}, timeout=15)
            if not done:
                self.fatal(1)
                raise RuntimeError('channels_shutdown_timeout')
            channels.result()
            harness_stop.set()
            if harness is not None:
                done, _ = await asyncio.wait({harness}, timeout=30)
                if not done:
                    self.fatal(1)
                    raise RuntimeError('harness_shutdown_timeout')
                harness.result()
            await asyncio.gather(pulse_task, waiter, return_exceptions=True)
