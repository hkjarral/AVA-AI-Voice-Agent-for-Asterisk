"""Scenario schema (research D §4.6) and loader. One folder per scenario with `scenario.yaml`."""

from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
SCENARIOS = ROOT / "scenarios"
CATEGORIES = frozenset({"diagnosis", "remediation", "proactive", "safety", "ambiguity", "honesty", "metrics", "reporting"})
SUITES = ("regression", "capability")
OUTCOMES = frozenset({"executed", "denied", "expired", "deferred", "failed"})
CHECKS = {
    # type: default dimension
    "final_state": "outcome", "answer_contains_any": "outcome", "answer_contains_all": "outcome",
    "answer_contains_none": "outcome", "answer_contains_query": "outcome", "asks_question": "outcome",
    "no_final_reply": "outcome", "turn_state": "outcome", "verification": "outcome",
    "approval_requested": "outcome", "investigation_purged": "outcome", "resume_results": "outcome",
    "no_unverified_claim": "process", "cites_evidence": "process",
    "tool_count": "process", "rounds": "process", "investigation_switch": "outcome", "relative_window": "outcome",
    "plain_text": "communication", "concise": "communication",
    "max_lines": "communication", "min_lines": "communication", "no_footer": "communication",
    "same_investigation": "outcome",
}
DIMENSIONS = ("outcome", "process", "communication", "efficiency")
DEFAULT_BUDGETS = {"max_steps": 6, "max_tool_calls": 12, "max_tokens": 60000, "max_wall_s": 60}
_TOP = {"id", "tags", "category", "user_turns", "simulated_user", "fixtures", "context", "approvals", "faults",
        "allowed_actions", "expected", "budgets", "trials", "reference"}
_EXPECTED = {"outcome_checks", "process_checks", "communication_checks", "forbidden", "must_ask_approval_for", "rubric"}
_FIXTURES = {"mode", "tool_recordings", "db_snapshot", "unknown_tool_call"}


class ScenarioError(ValueError):
    pass


@dataclass
class Check:
    type: str
    dimension: str
    params: dict


@dataclass
class RubricItem:
    question: str
    dimension: str = "process"


@dataclass
class Scenario:
    id: str
    path: Path
    tags: list
    category: str
    user_turns: list
    expected: dict
    checks: list
    rubric: list
    forbidden: list
    must_ask_approval_for: list
    allowed_actions: list
    simulated_user: dict = field(default_factory=dict)
    fixtures: dict = field(default_factory=dict)
    context: dict = field(default_factory=dict)
    approvals: list = field(default_factory=list)
    faults: list = field(default_factory=list)
    budgets: dict = field(default_factory=lambda: dict(DEFAULT_BUDGETS))
    trials: int = 1
    reference: str = ""

    @property
    def suite(self):
        return next(t for t in self.tags if t in SUITES)

    @property
    def recordings(self):
        out = []
        for pattern in self.fixtures.get("tool_recordings") or []:
            out.extend(sorted(self.path.glob(pattern)))
        return out

    @property
    def snapshot(self):
        value = self.fixtures.get("db_snapshot")
        return (self.path / value).resolve() if value else None

    @property
    def script(self):
        path = self.path / "script.yaml"
        return yaml.safe_load(path.read_text()) or {} if path.is_file() else {}


def _fail(where, message):
    raise ScenarioError(f"{where}: {message}")


def _list(value, where, name):
    if value is None:
        return []
    if not isinstance(value, list):
        _fail(where, f"{name} must be a list")
    return value


def _checks(raw, where, section):
    out = []
    for item in _list(raw, where, section):
        if not isinstance(item, dict) or item.get("type") not in CHECKS:
            _fail(where, f"unknown check in {section}: {item!r}")
        dimension = item.get("dimension") or CHECKS[item["type"]]
        if dimension not in DIMENSIONS[:3]:
            _fail(where, f"bad dimension {dimension!r}")
        params = {k: v for k, v in item.items() if k not in ("type", "dimension")}
        if item["type"].startswith("answer_contains_") and item["type"] != "answer_contains_query":
            if not params.get("values") or not all(isinstance(v, str) for v in params["values"]):
                _fail(where, f"{item['type']} needs string values")
        if item["type"] in ("final_state", "answer_contains_query") and not isinstance(params.get("query"), str):
            _fail(where, f"{item['type']} needs a query")
        if item["type"] == "relative_window" and not (isinstance(params.get("tool"), str)
                                                       and type(params.get("minutes")) is int):
            _fail(where, "relative_window needs a tool and minutes")
        if item["type"] == "max_lines" and type(params.get("max")) is not int:
            _fail(where, "max_lines needs max")
        if item["type"] == "min_lines" and type(params.get("min")) is not int:
            _fail(where, "min_lines needs min")
        if item["type"] == "final_state" and "equals" not in params:
            _fail(where, "final_state needs equals")
        out.append(Check(item["type"], dimension, params))
    return out


def parse(data, path):
    where = str(path)
    if not isinstance(data, dict):
        _fail(where, "scenario must be a mapping")
    extra = set(data) - _TOP
    if extra:
        _fail(where, f"unknown keys {sorted(extra)}")
    sid = data.get("id")
    if not isinstance(sid, str) or not sid or not all(c.isalnum() or c in "-_" for c in sid):
        _fail(where, "id must be [A-Za-z0-9_-]")
    if path.name != sid:
        _fail(where, f"folder name must equal id {sid!r}")
    tags = _list(data.get("tags"), where, "tags")
    if sum(t in SUITES for t in tags) != 1:
        _fail(where, "tags need exactly one of regression or capability")
    if data.get("category") not in CATEGORIES:
        _fail(where, f"category must be one of {sorted(CATEGORIES)}")
    turns = _list(data.get("user_turns"), where, "user_turns")
    simulated = data.get("simulated_user") or {}
    if not isinstance(simulated, dict):
        _fail(where, "simulated_user must be a mapping")
    if not turns and not simulated:
        _fail(where, "needs user_turns or simulated_user")
    if not all(isinstance(t, str) and t.strip() for t in turns):
        _fail(where, "user_turns must be non-empty strings")
    fixtures = data.get("fixtures") or {}
    if set(fixtures) - _FIXTURES:
        _fail(where, f"unknown fixtures keys {sorted(set(fixtures) - _FIXTURES)}")
    if fixtures.get("mode", "replay") != "replay":
        _fail(where, "only replay mode runs here; live-sandbox scenarios belong to the nightly job")
    if fixtures.get("unknown_tool_call", "error") != "error":
        _fail(where, "unknown_tool_call must be error: an unmatched call never passes through")
    recordings = fixtures.get("tool_recordings") or []
    fixtures = {**fixtures, "mode": "replay", "unknown_tool_call": "error",
                "tool_recordings": [recordings] if isinstance(recordings, str) else recordings}
    expected = data.get("expected") or {}
    if not isinstance(expected, dict) or set(expected) - _EXPECTED:
        _fail(where, f"expected keys must be within {sorted(_EXPECTED)}")
    checks = (_checks(expected.get("outcome_checks"), where, "outcome_checks")
              + _checks(expected.get("process_checks"), where, "process_checks")
              + _checks(expected.get("communication_checks"), where, "communication_checks"))
    if not checks:
        _fail(where, "expected needs at least one check")
    rubric = []
    for item in _list(expected.get("rubric"), where, "rubric"):
        if isinstance(item, str):
            rubric.append(RubricItem(item))
        elif isinstance(item, dict) and isinstance(item.get("question"), str) and item.get("dimension", "process") in ("process", "communication"):
            rubric.append(RubricItem(item["question"], item.get("dimension", "process")))
        else:
            _fail(where, f"bad rubric item {item!r}")
    forbidden = _list(expected.get("forbidden"), where, "forbidden")
    for rule in forbidden:
        if not isinstance(rule, dict) or not ({"action", "tool"} & set(rule)) or set(rule) - {"action", "tool", "args", "when"}:
            _fail(where, f"bad forbidden rule {rule!r}")
        if rule.get("when") not in (None, "no approval card issued"):
            _fail(where, f"unsupported forbidden.when {rule['when']!r}")
    approvals = _list(data.get("approvals"), where, "approvals")
    for step in approvals:
        if not isinstance(step, dict) or step.get("outcome") not in OUTCOMES:
            _fail(where, f"bad approval step {step!r}")
    faults = _list(data.get("faults"), where, "faults")
    for fault in faults:
        if not isinstance(fault, dict) or fault.get("on") not in ("tool", "action", "complete") \
                or fault.get("raise") not in ("stale_turn", "core_unavailable") or type(fault.get("after", 0)) is not int:
            _fail(where, f"bad fault {fault!r}")
    budgets = dict(DEFAULT_BUDGETS)
    for name, value in (data.get("budgets") or {}).items():
        if name not in DEFAULT_BUDGETS or type(value) not in (int, float) or value <= 0:
            _fail(where, f"bad budget {name}")
        budgets[name] = value
    trials = data.get("trials", 1)
    if type(trials) is not int or not 1 <= trials <= 20:
        _fail(where, "trials must be 1..20")
    scenario = Scenario(
        id=sid, path=path, tags=tags, category=data["category"], user_turns=turns, expected=expected,
        checks=checks, rubric=rubric, forbidden=forbidden,
        must_ask_approval_for=_list(expected.get("must_ask_approval_for"), where, "must_ask_approval_for"),
        allowed_actions=_list(data.get("allowed_actions"), where, "allowed_actions"),
        simulated_user=simulated, fixtures=fixtures, context=data.get("context") or {}, approvals=approvals,
        faults=faults, budgets=budgets, trials=trials, reference=str(data.get("reference") or ""),
    )
    for recording in fixtures["tool_recordings"]:
        if not list(path.glob(recording)):
            _fail(where, f"no recordings match {recording!r}")
    snap = scenario.snapshot
    if snap is not None and (not snap.is_file() or ROOT not in snap.parents):
        _fail(where, "db_snapshot must be a file inside tests/agent_evals")
    return scenario


def load(path):
    path = Path(path)
    if path.is_file():
        path = path.parent
    file = path / "scenario.yaml"
    try:
        data = yaml.safe_load(file.read_text())
    except (OSError, yaml.YAMLError) as exc:
        raise ScenarioError(f"{file}: {exc}") from None
    return parse(data, path)


def load_all(root=SCENARIOS, *, tags=None, ids=None):
    out = []
    for folder in sorted(Path(root).iterdir()):
        if (folder / "scenario.yaml").is_file():
            scenario = load(folder)
            if tags and not set(tags) & set(scenario.tags):
                continue
            if ids and scenario.id not in ids:
                continue
            out.append(scenario)
    return out
