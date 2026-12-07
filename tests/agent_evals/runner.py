"""Run one scenario for k trials through the real `ava_bot.harness` loop against `ReplayCore`.

Each trial gets a fresh temp dir: its own `agent.db`, a copy of the scenario's call-history
snapshot (plus the eval card/action tables), a fresh model and a fresh Core. The trial record
holds the transcript, every tool and action call, replies, approval requests, resumes,
verification events and per-turn latency.
"""

import asyncio
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from ava_bot.harness.agent import Agent
from ava_bot.harness.server import ResumeBody, TurnBody
from ava_bot.harness.store import Store

from . import grading, models
from .judge import FakeJudge
from .replay_core import ReplayCore

MAX_TURNS = 8


@dataclass
class Trial:
    scenario: str
    index: int
    turns: list = field(default_factory=list)        # {turn_id, text, wall_ms, state, investigation}
    replies: list = field(default_factory=list)      # {turn_id, kind, text, evidence_refs}
    tool_calls: list = field(default_factory=list)   # ReplayCore tool entries
    actions: list = field(default_factory=list)      # ReplayCore action entries (prepared or refused)
    approvals: list = field(default_factory=list)    # cards the kernel asked approval for
    resumes: list = field(default_factory=list)      # {ref_id, outcome, result}
    verifications: list = field(default_factory=list)
    completions: list = field(default_factory=list)
    contexts: list = field(default_factory=list)
    events: list = field(default_factory=list)       # the kernel's own event log
    faults: list = field(default_factory=list)
    switches: list = field(default_factory=list)     # ReplayCore investigation switches
    progress: list = field(default_factory=list)     # progress lines (kind progress), never answers
    purged: bool = False
    state_db: str = ""
    wall_ms: float = 0.0

    @property
    def finals(self):
        return [r for r in self.replies if r["kind"] == "final"]

    @property
    def final_text(self):
        return self.finals[-1]["text"] if self.finals else ""

    def executed(self):
        with sqlite3.connect(self.state_db) as db:
            return [{"ref_id": r, "name": n} for r, n in db.execute("SELECT ref_id, name FROM eval_actions ORDER BY id")]

    def transcript(self):
        lines = []
        for turn in self.turns:
            lines.append(f"USER: {turn['text']}")
            for call in [c for c in self.tool_calls if c["turn_id"] == turn["turn_id"]]:
                lines.append(f"TOOL {call['name']} {call.get('args')} -> {'error ' + str(call['error']) if call.get('error') else 'ok'}")
            for action in [a for a in self.actions if a["turn_id"] == turn["turn_id"]]:
                lines.append(f"ACTION {action['name']} -> {action.get('error') or 'card ' + action['ref_id']}")
            for reply in [r for r in self.replies if r["turn_id"] == turn["turn_id"]]:
                lines.append(f"AVA ({reply['kind']}): {reply['text']}")
        return "\n".join(lines)


async def _settle(agent):
    for _ in range(100):
        tasks = list(agent.tasks.values())
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


async def run_trial(scenario, model, index=0, *, workdir):
    workdir = Path(workdir)
    state_db = workdir / "state.sqlite"
    if scenario.snapshot is not None:
        shutil.copyfile(scenario.snapshot, state_db)
    core = ReplayCore(scenario, model, state_db)
    store = Store(workdir / "agent.db")
    agent = Agent(None, store, core)
    trial = Trial(scenario.id, index, state_db=str(state_db))
    investigation = "inv1"
    turns = list(scenario.user_turns)
    simulated = list((scenario.simulated_user or {}).get("replies") or [])
    if not turns and simulated:
        turns.append(simulated.pop(0))
    approvals = list(scenario.approvals)
    started = time.perf_counter()
    try:
        number = 0
        while turns and number < MAX_TURNS:
            number += 1
            text, turn_id = turns.pop(0), f"t{number}"
            core.turn_id, core.turn_text = turn_id, text
            t0 = time.perf_counter()
            await agent.accept_turn(TurnBody(turn_id=turn_id, investigation=investigation, conversation="eval",
                                             conversation_epoch=1, text=text))
            await _settle(agent)
            while approvals and core.pending_card() is not None:
                await _answer_card(agent, core, trial, store, turn_id, approvals.pop(0))
            row = store.turn(turn_id)
            investigation = row["investigation"] if row else investigation
            if core.closed:
                investigation, core.closed = core.closed, None
            if any(f.get("revoke") for f in scenario.faults) and row and row["state"] == "failed":
                deleted = await agent.revoke([investigation], [])
                trial.purged = sum(deleted.values()) > 0 if isinstance(deleted, dict) else bool(deleted)
            trial.turns.append({"turn_id": turn_id, "text": text, "wall_ms": round((time.perf_counter() - t0) * 1000, 3),
                                "state": row["state"] if row else "unknown", "investigation": investigation})
            last = [e for e in core.entries("reply") if e["turn_id"] == turn_id and e["kind"] == "final"]
            if not turns and simulated and last and "?" in last[-1]["text"]:
                turns.append(simulated.pop(0))
        trial.wall_ms = round((time.perf_counter() - started) * 1000, 3)
        investigations = {t["investigation"] for t in trial.turns} | {"inv1"} | {e["new"] for e in core.entries("investigation")}
        for name in sorted(investigations):
            trial.events.extend(store.events(name))
    finally:
        await _settle(agent)
        store.close()
    replies = [{k: e[k] for k in ("turn_id", "kind", "text", "evidence_refs")} for e in core.entries("reply")]
    trial.replies = [r for r in replies if r["kind"] != "progress"]
    trial.progress = [r for r in replies if r["kind"] == "progress"]
    trial.tool_calls = core.entries("tool")
    trial.actions = core.entries("action")
    trial.completions = core.entries("complete")
    trial.contexts = core.entries("context")
    trial.faults = core.entries("fault")
    trial.switches = core.entries("investigation")
    trial.approvals = [e["payload"] for e in trial.events if e["kind"] == "approval_requested"]
    trial.verifications = [e["payload"] for e in trial.events if e["kind"] == "verification"]
    return trial


async def _answer_card(agent, core, trial, store, turn_id, step):
    card = core.pending_card()
    outcome = step["outcome"]
    core.settle_card(card["ref_id"], outcome)
    row = store.turn(card["turn_id"])
    body = ResumeBody(resume_id=step.get("resume_id") or f"r{len(trial.resumes) + 1}", turn_id=card["turn_id"],
                      investigation=row["investigation"], kind="action", ref_id=card["ref_id"], outcome=outcome,
                      outcome_seq=int(step.get("outcome_seq", len(trial.resumes) + 1)), observe=step.get("observe"),
                      postcondition=step.get("postcondition"))
    for _ in range(2 if step.get("duplicate") else 1):
        core.turn_id = card["turn_id"]
        result = await agent.accept_resume(body)
        await _settle(agent)
        trial.resumes.append({"ref_id": card["ref_id"], "name": card["name"], "outcome": outcome, "result": result})


async def run_scenario(scenario, *, k=None, live=False, transport=None, judge=None):
    """Run k trials and grade each. Returns {"scenario", "trials": [graded], ...metrics}."""
    from .report import scenario_summary

    k = k or scenario.trials
    judge = judge or FakeJudge(scenario.script.get("judge"))
    graded = []
    for index in range(k):
        with tempfile.TemporaryDirectory(prefix="ava-eval-") as tmp:
            model = models.for_scenario(scenario, live=live, transport=transport)
            trial = await run_trial(scenario, model, index, workdir=tmp)
            graded.append(await grading.grade(scenario, trial, judge))
    return scenario_summary(scenario, graded)
