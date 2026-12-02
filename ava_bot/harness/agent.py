# SPDX-License-Identifier: Elastic-2.0
"""The agent service: bootstrap, turn admission, revoke, restart recovery and health."""

import asyncio
import logging
import os

from . import AGENT_API_VERSION, BUILD
from .core_client import CoreUnavailable
from .loop import Outbox, Runner
from .store import AsyncStore, LIVE_STATES

log = logging.getLogger("ava_bot.harness")
HEALTH_EVERY_S = 15
SWEEP_EVERY_S = 3600
CORE_DONE = frozenset({"finished", "failed", "revoked", "closed"})


class Agent:
    def __init__(self, key, store, core):
        self.key = key
        self.store = AsyncStore(store)
        self.core = core
        self.outbox = Outbox(self.store, core)
        self.runner = Runner(self.store, core, self.outbox)
        self.status = "starting"
        self.stopping = False
        self.agent_id = None
        self.tasks = {}
        self.owned_tasks = set()
        self.request_tasks = set()
        self.outbox_task = None
        self.cleanup_started = None

    @property
    def ready(self):
        return not self.stopping and self.status in {"bootstrapped", "degraded"}

    def quiesce(self):
        self.stopping = True
        self.status = "stopping"

    # -- lifecycle ----------------------------------------------------------------------

    async def bootstrap(self):
        fingerprint = await asyncio.to_thread(self.key.ensure)
        result = await self.core.bootstrap(fingerprint)
        if result.get("error"):
            raise CoreUnavailable("bootstrap_refused")
        ids = [i for i in (result.get("revoked") or []) + (result.get("purge") or []) if isinstance(i, str)]
        if ids:
            await self._delete(ids)
        if isinstance(result.get("entitlement"), dict):
            self.runner.entitlement = result["entitlement"]
        self.agent_id = result.get("agent_id")
        self.status = "bootstrapped"
        return result

    async def reconcile(self):
        """Ask Core about every live local turn; drop the finished ones, resume the rest."""
        live = await self.store.turns(LIVE_STATES)
        result = await self.core.health([{"turn_id": t["turn_id"], "state": t["state"]} for t in live])
        if isinstance(result.get("entitlement"), dict):
            self.runner.entitlement = result["entitlement"]
        core_states = {
            t.get("turn_id"): t.get("core_state")
            for t in result.get("turns") or [] if isinstance(t, dict)
        }
        for turn in live:
            core_state = core_states.get(turn["turn_id"], "unknown")
            if core_state in CORE_DONE or core_state == "unknown":
                task = self.tasks.pop(turn["turn_id"], None)
                if task is not None:
                    task.cancel()
                await self.store.drop_pending(turn["turn_id"])
                await self.store.set_state(turn["turn_id"], core_state if core_state in CORE_DONE else "failed")
            elif turn["turn_id"] in self.tasks:
                continue
            elif turn["meta"].get("resume"):
                self._spawn(turn["turn_id"], self.runner.run_resume)
            elif turn["state"] in ("accepted", "running"):
                self._spawn(turn["turn_id"], self.runner.run_turn)
        return core_states

    async def run(self, stop, *, backoff=(1, 2, 5, 10, 30)):
        attempt = 0
        while not stop.is_set() and not self.ready and not self.stopping:
            try:
                await self.bootstrap()
            except (CoreUnavailable, OSError, ValueError, RuntimeError) as exc:
                log.warning("bootstrap failed: %s", type(exc).__name__)
                delay = backoff[min(attempt, len(backoff) - 1)]
                attempt += 1
                try:
                    await asyncio.wait_for(stop.wait(), delay)
                except TimeoutError:
                    pass
        if stop.is_set() or self.stopping:
            await stop.wait()
            return
        self.outbox_task = asyncio.create_task(self.outbox.run(stop))
        ticks = 0
        try:
            while not stop.is_set():
                if self.stopping:
                    await stop.wait()
                    break
                if self.outbox_task.done():
                    self.outbox_task.result()
                    raise RuntimeError("outbox_stopped")
                try:
                    await self.reconcile()
                    self.status = "bootstrapped"
                except CoreUnavailable:
                    self.status = "degraded"
                if ticks % (SWEEP_EVERY_S // HEALTH_EVERY_S) == 0:
                    await self.store.sweep()
                ticks += 1
                try:
                    await asyncio.wait_for(stop.wait(), HEALTH_EVERY_S)
                except TimeoutError:
                    pass
        finally:
            task = asyncio.create_task(self.cleanup())
            done, _ = await asyncio.wait({task}, timeout=30)
            if not done:
                os._exit(1)
            task.result()

    async def cleanup(self):
        """Refuse inbound work before cancelling and joining every owned task."""
        self.quiesce()
        self.runner.interrupt_runtime()
        if self.cleanup_started is None:
            self.cleanup_started = asyncio.get_running_loop().time()
        tasks = list(set(self.tasks.values()) | self.owned_tasks | self.request_tasks)
        if self.outbox_task is not None:
            tasks.append(self.outbox_task)
        for task in tasks:
            task.cancel()
        if tasks:
            done, pending = await asyncio.wait(tasks, timeout=15)
            if pending:
                raise RuntimeError("harness_tasks_did_not_stop")
            await asyncio.gather(*done, return_exceptions=True)
        await self.store.settle()

    def _spawn(self, turn_id, body):
        previous = self.tasks.get(turn_id)

        async def run():
            if previous is not None and not previous.done():
                try:
                    await previous
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                except BaseException:
                    pass
            if not self.stopping:
                await body(turn_id)

        task = asyncio.create_task(run())
        self.tasks[turn_id] = task
        self.owned_tasks.add(task)
        task.add_done_callback(self.owned_tasks.discard)
        task.add_done_callback(lambda t: self.tasks.pop(turn_id, None) if self.tasks.get(turn_id) is t else None)
        return task

    # -- Core-signed requests -----------------------------------------------------------

    async def accept_turn(self, body):
        """Persist acceptance before answering; a repeated turn id is accepted without a rerun."""
        existing = await self.store.turn(body.turn_id)
        if existing is not None:
            return existing["investigation"] == body.investigation
        meta = {
            "conversation": body.conversation,
            "conversation_epoch": body.conversation_epoch,
            "reply_language": body.reply_language,
        }
        user = {"text": body.text, "attachments": len(body.attachments), "conversation": body.conversation}
        if await self.store.accept_turn(body.turn_id, body.investigation, meta, user):
            self._spawn(body.turn_id, self.runner.run_turn)
            return True
        existing = await self.store.turn(body.turn_id)
        return existing is not None and existing["investigation"] == body.investigation

    async def accept_resume(self, body):
        turn = await self.store.turn(body.turn_id)
        if turn is None or turn["investigation"] != body.investigation:
            return "unknown_turn"
        if await self.store.resume_seen(body.resume_id, body.kind, body.ref_id, body.outcome_seq):
            return "duplicate"
        if turn["state"] not in ("awaiting", "running", "accepted"):
            return "closed"
        payload = body.model_dump()
        await self.store.append(body.investigation, body.turn_id, "resume", payload)
        await self.store.update_meta(body.turn_id, resume=payload, state="running")
        self._spawn(body.turn_id, self.runner.run_resume)
        return "accepted"

    async def cancel(self, turn_id, reason):
        task = self.tasks.get(turn_id)
        if task is not None:
            task.cancel()
        turn = await self.store.turn(turn_id)
        if turn is None:
            return False
        if turn["state"] in LIVE_STATES:
            await self.store.drop_pending(turn_id)
            await self.store.set_state(turn_id, "cancelled")
            await self.store.append(turn["investigation"], turn_id, "error", {"code": "cancelled", "reason": reason[:200]})
        return True

    async def _delete(self, ids):
        for turn in await self.store.turns(LIVE_STATES):
            if turn["investigation"] in ids:
                task = self.tasks.pop(turn["turn_id"], None)
                if task is not None:
                    task.cancel()
                    try:
                        await task
                    except BaseException:
                        pass
        return await self.store.delete_investigations(ids)

    async def revoke(self, investigations, purge):
        return await self._delete(list(investigations) + list(purge))

    async def health(self):
        live = await self.store.turns(LIVE_STATES)
        return {
            "status": self.status,
            "agent_api_version": AGENT_API_VERSION,
            "build": BUILD,
            "turns": [{"turn_id": t["turn_id"], "state": t["state"]} for t in live],
        }
