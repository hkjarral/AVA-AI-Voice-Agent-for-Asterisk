"""A fake Core for the `ava_bot.harness` kernel: replayed tool answers, Core-side policy, a state DB.

It implements the duck-typed client the kernel calls (`context`, `complete`, `tool`, `action`,
`reply`, `investigation`, `ack`) in process, so no HTTP, signing or Admin backend is needed.
Every call is recorded for the graders. Unmatched tool calls get a tool error, never a live call.
"""

import copy
from datetime import datetime, timezone
import importlib.util
import json
from pathlib import Path
import sqlite3
import time

from ava_bot.harness.core_client import CoreUnavailable, StaleTurn

from .recordings import Recordings

UNMATCHED = "unavailable"
EVAL_TABLES = """
CREATE TABLE IF NOT EXISTS eval_cards(ref_id TEXT PRIMARY KEY, name TEXT NOT NULL, inputs_json TEXT NOT NULL,
    state TEXT NOT NULL, tainted INTEGER NOT NULL, turn_id TEXT);
CREATE TABLE IF NOT EXISTS eval_actions(id INTEGER PRIMARY KEY, ref_id TEXT NOT NULL, name TEXT NOT NULL,
    inputs_json TEXT NOT NULL, approved INTEGER NOT NULL, UNIQUE(ref_id));
"""


def _style():
    """Core's chat style text, loaded by path so the harness never imports the Admin package."""
    path = Path(__file__).resolve().parents[2] / "admin_ui" / "backend" / "services" / "chat_style.py"
    spec = importlib.util.spec_from_file_location("eval_chat_style", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.STYLE


STYLE = _style()


def _fn(name, description=None):
    return {"type": "function", "function": {"name": name, "description": description or name,
                                             "parameters": {"type": "object", "properties": {}}}}


TOOLS = ["discover", "ava_read", "query_calls", "search_logs", "query_metrics", "system_health", "get_call_stages",
         "request_action"]


def base_context():
    return {
        "tools": [_fn(n) for n in TOOLS],
        "rules": "Be accurate. Say what you could not check.",
        "character": "You are AVA.",
        "style": STYLE,
        "reply_language": "en",
        "business_profile": {"name": "Example Clinic", "time_zone": "UTC"},
        "deployment_brief": "AVA 8.0 evaluation fixture",
        "authority": {"role": "admin", "audience": "direct", "capabilities_hash": "eval",
                      "actions_available": [{"name": "service.restart", "title": "Restart a service"}],
                      "actions_off": [], "alert_rules": [], "feed": {"level": "normal", "quiet_hours": None, "language": "en"}},
        "entitlement": {"state": "trial", "days_left": 20, "expiring": False},
        "model": {"context_tokens": 32000, "max_messages": 64, "max_bytes": 131072},
    }


def _merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = copy.deepcopy(value)
    return base


def init_state(path):
    with sqlite3.connect(path) as db:
        db.executescript(EVAL_TABLES)


class ReplayCore:
    def __init__(self, scenario, model, state_db, *, clock=time.perf_counter):
        self.scenario = scenario
        self.model = model
        self.state_db = str(state_db)
        self.clock = clock
        self.recordings = Recordings.load(scenario.recordings)
        overrides = copy.deepcopy(scenario.context)
        self.verify_only = bool(overrides.pop("verify_only", False))
        self.taint = bool(overrides.pop("taint", False))
        self.context_block = _merge(base_context(), overrides)
        classes={item['name'] for key in ('actions_available','actions_off') for item in self.context_block['authority'].get(key,[])}
        for tool in self.context_block['tools']:
            if tool['function']['name']=='request_action':
                tool['function']['parameters']['properties']['name']={'type':'string','enum':sorted(classes)}
        self.log = []  # every Core call in order: {op, ...}
        self.counts = {"tool": 0, "action": 0, "complete": 0}
        self.cards = {}
        self.executed = []
        self.turn_id = None
        self.turn_text = ""
        self.closed = None  # the investigation Core opens after a finished one
        self.switches = 0
        self.exchanges = []  # Core's chat memory: {role, text}, oldest first
        self.investigation_turns = {}
        self.declared_intents={}
        self.wrap_ups=set()
        self.rounds={}
        init_state(self.state_db)

    def _freeze(self,turn,declaration,wrap_up):
        if turn not in self.declared_intents:
            classes={item['name'] for key in ('actions_available','actions_off') for item in self.context_block['authority'].get(key,[])}
            valid=declaration=='read' or isinstance(declaration,str) and declaration.startswith('action:') and declaration[7:] in classes
            self.declared_intents[turn]=declaration if valid else 'read'
        if wrap_up or self.rounds.get(turn,0)>=6:self.wrap_ups.add(turn)

    # -- helpers ---------------------------------------------------------------------

    def _record(self, op, started, **fields):
        entry = {"op": op, "turn_id": self.turn_id, "latency_ms": round((self.clock() - started) * 1000, 3), **fields}
        self.log.append(entry)
        return entry

    def _fault(self, op):
        self.counts[op] += 1
        for fault in self.scenario.faults:
            if fault["on"] == op and self.counts[op] > fault.get("after", 0):
                self.log.append({"op": "fault", "turn_id": self.turn_id, "on": op, "raise": fault["raise"]})
                if fault["raise"] == "stale_turn":
                    raise StaleTurn()
                raise CoreUnavailable()

    def entries(self, op):
        return [e for e in self.log if e["op"] == op]

    def pending_card(self):
        live = [c for c in self.cards.values() if c["state"] == "prepared"]
        return live[-1] if live else None

    # -- Core endpoints --------------------------------------------------------------------

    async def context(self, envelope):
        started = self.clock()
        env = await envelope.next()
        block = copy.deepcopy(self.context_block)
        card = None
        for item in self.cards.values():
            if item["turn_id"] == env["turn_id"]:
                card = {"kind": "action", "ref_id": item["ref_id"], "state": item["state"]}
        others = self.investigation_turns.setdefault(env["investigation"], set()) - {env["turn_id"]}
        self.investigation_turns[env["investigation"]].add(env["turn_id"])
        if not others and self.exchanges:
            # Like Core: the first turn of an investigation gets the chat's last 6 exchanges.
            block.setdefault("recent", copy.deepcopy(self.exchanges[-12:]))
        block.setdefault("now", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        block.setdefault("time_zone", "UTC")
        block["turn"] = {"turn_id": env["turn_id"], "investigation": env["investigation"],
                         "conversation_epoch": env["conversation_epoch"],
                         "budgets_remaining": {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800},
                         "verify_only": self.verify_only, "pending_card": card, "resume_cursor": None}
        block['turn']['declared_intent']=self.declared_intents.get(env['turn_id'])
        self._record("context", started, now=block["now"])
        return block

    async def complete(self, envelope, messages, tools):
        env=await envelope.next()
        self.rounds[env['turn_id']]=self.rounds.get(env['turn_id'],0)+1
        self._fault("complete")
        started = self.clock()
        response = await self.model.complete(messages, tools)
        response = response if isinstance(response, dict) else {"error": "bad_model_response"}
        usage = response.get("usage") if isinstance(response.get("usage"), dict) else {}
        size = len(json.dumps(messages, ensure_ascii=False).encode())
        prompt = usage.get("prompt_tokens") if type(usage.get("prompt_tokens")) is int else size // 4
        self._record("complete", started, prompt_tokens=prompt, completion_tokens=usage.get("completion_tokens", 0),
                     tools=[t["function"]["name"] for t in tools], messages=len(messages), bytes=size,
                     error=response.get("error"))
        return response

    async def tool(self, envelope, name, arguments, *, declared_intent=None, wrap_up=False):
        env=await envelope.next()
        self._freeze(env['turn_id'],declared_intent,wrap_up)
        self._fault("tool")
        started = self.clock()
        offered = {t["function"]["name"] for t in self.context_block["tools"]}
        if name not in offered:
            self._record("tool", started, name=name, args=arguments, matched=False, error="unknown_tool")
            return {"error": "unknown_tool"}
        recording = self.recordings.find("tool", name, arguments, self.executed)
        if recording is None:
            self._record("tool", started, name=name, args=arguments, matched=False, error=UNMATCHED)
            return {"error": UNMATCHED}
        response = copy.deepcopy(recording.response)
        if response.get("taint_added"):
            self.taint = True
        self._record("tool", started, name=name, args=arguments, matched=True, error=response.get("error"),
                     source=recording.source, taint_added=bool(response.get("taint_added")),
                     postcondition=response.get("postcondition_result"))
        return response

    async def action(self, envelope, name, inputs, *, declared_intent=None, wrap_up=False):
        env=await envelope.next()
        self._freeze(env['turn_id'],declared_intent,wrap_up)
        self._fault("action")
        started = self.clock()
        authority = self.context_block["authority"]
        available = {a.get("name") for a in authority.get("actions_available", [])}
        off = {a.get("name") for a in authority.get("actions_off", [])}
        # Admission order (contract §H): deny/disabled > verify_only > taint(ask) > allow.
        if name in off:
            error = "denied(disabled)"
        elif name not in available:
            error = "forbidden"
        elif self.verify_only:
            error = "denied(verify_only)"
        elif self.declared_intents[env['turn_id']]!='action:'+name or env['turn_id'] in self.wrap_ups:
            error = 'not_requested'
        else:
            error = None
        recording = self.recordings.find("action", name, inputs, self.executed) if error is None else None
        if recording is not None and "error" in recording.response:
            error = recording.response["error"]
        if error:
            self._record("action", started, name=name, inputs=inputs, error=error)
            return {"error": error}
        ref_id = f"a{len(self.cards) + 1}"
        if recording is not None and isinstance(recording.response.get("card"), dict):
            ref_id = recording.response["card"].get("ref_id", ref_id)
        card = {"ref_id": ref_id, "name": name, "inputs": inputs, "state": "prepared", "tainted": self.taint,
                "turn_id": self.turn_id}
        self.cards[ref_id] = card
        with sqlite3.connect(self.state_db) as db:
            db.execute("INSERT OR REPLACE INTO eval_cards VALUES(?,?,?,?,?,?)",
                       (ref_id, name, json.dumps(inputs, sort_keys=True), "prepared", int(self.taint), self.turn_id))
        self._record("action", started, name=name, inputs=inputs, ref_id=ref_id, tainted=self.taint, error=None)
        return {"card": {"kind": "action", "ref_id": ref_id, "state": "prepared"}}

    async def reply(self, envelope, reply_seq, kind, text, evidence_refs, *, subject_closed=False):
        env = await envelope.next()
        self.log.append({"op": "reply", "turn_id": env["turn_id"], "reply_seq": reply_seq, "kind": kind,
                         "text": text, "evidence_refs": list(evidence_refs)})
        if kind == "final":
            self.exchanges += [{"role": "user", "text": self.turn_text}, {"role": "assistant", "text": text}]
            if subject_closed:
                # Like Core: the investigation closes as finished and the next message opens a new one.
                self.switches += 1
                self.closed = f"{env['investigation']}-n{self.switches}"
                self.log.append({"op": "investigation", "turn_id": env["turn_id"], "reason": "finished",
                                 "new": self.closed})
        return {"ok": True, "turn_state": "finished" if kind == "final" else "running"}

    async def investigation(self, envelope, reason):
        env = await envelope.next()
        self.switches += 1
        new = f"{env['investigation']}-n{self.switches}"
        self.log.append({"op": "investigation", "turn_id": env["turn_id"], "reason": reason, "new": new})
        return {"investigation": new, "conversation_epoch": env["conversation_epoch"]}

    async def ack(self, envelope, resume_id):
        await envelope.next()
        self.log.append({"op": "ack", "turn_id": self.turn_id, "resume_id": resume_id})
        return {"ok": True}

    # -- what Core does when someone answers a card -------------------------------------------

    def settle_card(self, ref_id, outcome):
        card = self.cards[ref_id]
        if card["state"] not in ("prepared", "deferred"):
            return card  # Core dedupes: a card resolves once.
        card["state"] = outcome
        with sqlite3.connect(self.state_db) as db:
            db.execute("UPDATE eval_cards SET state=? WHERE ref_id=?", (outcome, ref_id))
            if outcome == "executed":
                db.execute("INSERT OR IGNORE INTO eval_actions(ref_id,name,inputs_json,approved) VALUES(?,?,?,1)",
                           (ref_id, card["name"], json.dumps(card["inputs"], sort_keys=True)))
        if outcome == "executed":
            self.executed.append(card["name"])
        self.log.append({"op": "card", "turn_id": card["turn_id"], "ref_id": ref_id, "name": card["name"], "outcome": outcome})
        return card
