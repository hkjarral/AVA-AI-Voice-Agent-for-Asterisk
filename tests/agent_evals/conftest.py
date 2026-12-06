import json
from pathlib import Path

import pytest
import yaml

SNAPSHOT = Path(__file__).with_name("fixtures") / "call_history.sqlite"


def minimal(sid="demo", **overrides):
    data = {
        "id": sid, "tags": ["regression"], "category": "metrics",
        "user_turns": ["How many calls today?"],
        "fixtures": {"mode": "replay", "tool_recordings": ["recordings/*.jsonl"], "db_snapshot": str(SNAPSHOT)},
        "allowed_actions": [],
        "expected": {"outcome_checks": [{"type": "answer_contains_any", "values": ["12"]}]},
        "reference": "Read query_calls and give the count.",
    }
    data.update(overrides)
    return data


@pytest.fixture
def make_scenario(tmp_path):
    """Write a scenario folder: make_scenario(data, script=..., recordings=[...]) -> path."""
    def make(data=None, *, script=None, recordings=None, folder=None):
        data = minimal() if data is None else data
        path = tmp_path / (folder or data.get("id", "demo"))
        (path / "recordings").mkdir(parents=True, exist_ok=True)
        (path / "scenario.yaml").write_text(yaml.safe_dump(data, sort_keys=False))
        if script is not None:
            (path / "script.yaml").write_text(yaml.safe_dump(script, sort_keys=False))
        lines = recordings if recordings is not None else [
            {"tool": "query_calls", "args": {"period": "today"}, "response": {"result": {"status": "ok", "totals": {"calls": 12}}}}]
        (path / "recordings" / "main.jsonl").write_text("".join(json.dumps(l) + "\n" for l in lines))
        return path
    return make


def turn(content="", *calls):
    return {"content": content, "tool_calls": [{"name": n, "arguments": a} for n, a in calls]}
