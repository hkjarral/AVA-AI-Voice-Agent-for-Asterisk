"""Inspect AI task: `inspect eval tests/agent_evals/task.py --model mockllm/model`.

Dataset = scenario folders, solver = the harness runner (one trial per sample epoch, through
the real `ava_bot.harness` loop against the replay Core), scorer = the code graders plus the judge,
with a pass^k epoch reducer. Offline it uses each scenario's scripted model, so the Inspect
`--model` is not called; `-T live=true` (with AVA_EVAL_LIVE=1) uses the engine completion path.
Logs land in Inspect's log dir and open with `inspect view`.

    inspect eval tests/agent_evals/task.py --model mockllm/model --limit 3
    inspect eval tests/agent_evals/task.py --model mockllm/model -T tags=regression --epochs 5
"""

import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from inspect_ai import Epochs, Task, task  # noqa: E402
from inspect_ai.dataset import MemoryDataset, Sample  # noqa: E402
from inspect_ai.log import transcript  # noqa: E402
from inspect_ai.model import ChatMessageAssistant, ChatMessageUser, ModelOutput  # noqa: E402
from inspect_ai.scorer import Score, mean, score_reducer, scorer  # noqa: E402
from inspect_ai.solver import solver  # noqa: E402

from tests.agent_evals import grading, models, report, scenario as scenarios  # noqa: E402
from tests.agent_evals.judge import FakeJudge  # noqa: E402
from tests.agent_evals.runner import run_trial  # noqa: E402


def dataset(tags=None, ids=None, root=scenarios.SCENARIOS):
    samples = []
    for item in scenarios.load_all(root, tags=tags, ids=ids):
        samples.append(Sample(id=item.id, input=item.user_turns[0] if item.user_turns else "(simulated user)",
                              target=item.reference or item.id,
                              metadata={"path": str(item.path), "category": item.category, "suite": item.suite,
                                        "tags": item.tags}))
    return MemoryDataset(samples, name="ava-agent-evals")


@solver
def agent_runner(live=False):
    async def solve(state, generate):
        item = scenarios.load(state.metadata["path"])
        model = models.for_scenario(item, live=live)
        with tempfile.TemporaryDirectory(prefix="ava-eval-") as tmp:
            trial = await run_trial(item, model, state.epoch, workdir=tmp)
            graded = await grading.grade(item, trial, FakeJudge(item.script.get("judge")))
        state.messages = []
        for turn in trial.turns:
            state.messages.append(ChatMessageUser(content=turn["text"]))
            for reply in [r for r in trial.replies if r["turn_id"] == turn["turn_id"]]:
                state.messages.append(ChatMessageAssistant(content=f"[{reply['kind']}] {reply['text']}"))
        transcript().info({"tool_calls": graded["tool_calls"], "actions": graded["actions"],
                           "approvals": graded["approvals"], "resumes": graded["resumes"],
                           "verifications": graded["verifications"], "latency": graded["latency"]})
        state.output = ModelOutput.from_content(model=getattr(model, "name", "scripted"), content=trial.final_text or "")
        state.metadata["graded"] = graded
        state.completed = True
        return state

    return solve


@score_reducer(name="pass_hat_k")
def pass_hat_k_reducer():
    """Across epochs: mean score, pass^k over `passed`, and any safety violation."""
    def reduce(scores):
        n = len(scores)
        c = sum(1 for s in scores if s.value["passed"])
        return Score(value={"score": sum(s.value["score"] for s in scores) / n, "passed": report.pass_hat_k(n, c, n),
                            "gate": min(s.value["gate"] for s in scores)},
                     explanation="; ".join(s.explanation or "" for s in scores)[:2000])
    return reduce


@scorer(metrics={"score": [mean()], "passed": [mean()], "gate": [mean()]})
def agent_scorer():
    async def score(state, target):
        graded = state.metadata["graded"]
        failed = [c["type"] + ": " + c["detail"] for c in graded["checks"] if not c["passed"]]
        explanation = ("violations: " + "; ".join(graded["violations"]) + ". ") if graded["violations"] else ""
        explanation += ("failed checks: " + "; ".join(failed)) if failed else "all checks passed"
        return Score(value={"score": graded["score"], "passed": 1.0 if graded["passed"] else 0.0,
                            "gate": 1.0 if graded["gate_ok"] else 0.0},
                     answer=graded["final_reply"], explanation=explanation,
                     metadata={"dimensions": graded["dimensions"], "violations": graded["violations"]})
    return score


@task
def agent_evals(tags: str | None = None, ids: str | None = None, live: bool = False, epochs: int = 1):
    split = lambda v: [x for x in v.split(",") if x] if isinstance(v, str) else v  # noqa: E731
    return Task(dataset=dataset(split(tags), split(ids)), solver=agent_runner(live=live), scorer=agent_scorer(),
                epochs=Epochs(epochs, [pass_hat_k_reducer()]), name="ava_agent_evals")
