# SPDX-License-Identifier: Elastic-2.0
"""Per-turn limits (contract §G) and investigation pre-checks.

Core is authoritative for investigation ceilings; it sends `budgets_remaining` in the
turn block and refuses calls past them. The agent pre-checks so it can finish with an
honest line instead of a refusal.
"""

TURN_ROUNDS = 6
TURN_TOOL_CALLS = 12
CALLS_PER_ROUND = 8
TURN_WALL_S = 220
COMPLETION_S = 30
MODEL_CONTENT_CHARS = 32000
VERIFY_ROUNDS = 3
VERIFY_TOOL_CALLS = 6
CEILINGS = {"rounds": 40, "tool_calls": 120, "prompt_tokens": 400000, "model_wall_s": 1800}
NEAR_SHARE = 0.15  # Core opens a fresh investigation for the next message below this share.
EXHAUSTED = (
    "I have used my budget for this investigation; say 'new topic' to start fresh with what we know."
)
TOPIC_WARNING = "I'm near the limit for this topic; I'll start a fresh one on the next question."
STOP_LINES = {
    "turn_rounds": "I reached the step limit for one message.",
    "turn_tools": "I reached the read limit for one message.",
    "timeout": "I ran out of time on this message.",
}


def _number(value):
    return value if type(value) in (int, float) and value >= 0 else None


def _numbers(values):
    values = values if isinstance(values, dict) else {}
    return {name: value for name, value in values.items() if _number(value) is not None}


class Budget:
    def __init__(self, remaining=None, *, ceilings=None, rounds_used=0, tool_calls_used=0,
                 investigation=None, investigation_ceilings=None):
        self.ceilings = dict(CEILINGS, **(ceilings or {}))
        remaining = remaining if isinstance(remaining, dict) else {}
        self.remaining = {}
        for name, ceiling in self.ceilings.items():
            value = _number(remaining.get(name))
            self.remaining[name] = ceiling if value is None else value
        self.rounds_used = rounds_used
        self.tool_calls_used = tool_calls_used
        self.tool_cap = TURN_TOOL_CALLS
        # The investigation's own budget, apart from the per-turn caps that `remaining` folds in.
        self.investigation = _numbers(investigation)
        self.investigation_ceilings = _numbers(investigation_ceilings)
        self.taken = {"rounds": 0, "tool_calls": 0}

    def exhausted(self, prompt_tokens=0):
        """Name of the first limit that blocks one more model round, or None."""
        if self.rounds_used >= TURN_ROUNDS:
            return "turn_rounds"
        if self.remaining["rounds"] < 1:
            return "rounds"
        if self.remaining["model_wall_s"] <= 0:
            return "model_wall_s"
        if self.remaining["prompt_tokens"] < max(1, prompt_tokens):
            return "prompt_tokens"
        return None

    def ceiling(self):
        """The ceiling the next model round reaches, or None while more rounds and reads remain."""
        if self.rounds_used + 1 >= TURN_ROUNDS:
            return "turn_rounds"
        if self.tool_calls_used >= self.tool_cap:
            return "turn_tools"
        if self.remaining["rounds"] <= 1:
            return "rounds"
        if self.remaining["tool_calls"] <= 0:
            return "tool_calls"
        return None

    def investigation_exhausted(self):
        return any(self.remaining[name] <= 0 for name in ("rounds", "tool_calls", "prompt_tokens", "model_wall_s"))

    def take_round(self, prompt_tokens=0, wall_s=0.0):
        self.rounds_used += 1
        self.taken["rounds"] += 1
        self.remaining["rounds"] -= 1
        self.remaining["prompt_tokens"] -= max(0, prompt_tokens)
        self.remaining["model_wall_s"] -= max(0.0, wall_s)

    def tool_allowance(self):
        return max(0, min(self.tool_cap - self.tool_calls_used, self.remaining["tool_calls"]))

    def start_verification(self):
        """A fresh allowance of 3 rounds and 6 tool executions; investigation ceilings still apply (L1.5)."""
        self.rounds_used = 0
        self.tool_calls_used = 0
        self.tool_cap = VERIFY_TOOL_CALLS

    def take_tool(self):
        self.tool_calls_used += 1
        self.taken["tool_calls"] += 1
        self.remaining["tool_calls"] -= 1

    def near_limit(self):
        """True when the investigation has under 15% of its round or tool-call ceiling left."""
        for name in ("rounds", "tool_calls"):
            left, ceiling = self.investigation.get(name), self.investigation_ceilings.get(name)
            if left is not None and ceiling and left - self.taken[name] < NEAR_SHARE * ceiling:
                return True
        return False

    def snapshot(self):
        return {"remaining": dict(self.remaining), "rounds_used": self.rounds_used, "tool_calls_used": self.tool_calls_used}
