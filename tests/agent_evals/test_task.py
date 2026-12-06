"""The Inspect AI task runs offline with the scripted model and writes `inspect view` logs."""

import pytest

inspect_ai = pytest.importorskip("inspect_ai")


def test_task_dataset_covers_every_scenario():
    from tests.agent_evals import task
    from tests.agent_evals.scenario import SCENARIOS
    data = task.dataset()
    expected_ids = {folder.name for folder in SCENARIOS.iterdir() if (folder / "scenario.yaml").is_file()}
    assert len(data) == len(expected_ids)
    assert {sample.id for sample in data} == expected_ids
    sample = next(s for s in data if s.id == "verify-only-denial")
    assert sample.metadata["suite"] == "regression" and sample.input == "Restart the engine again now."
    assert {s.id for s in task.dataset(tags=["capability"])} >= {"cohort-provider-error", "partial-coverage"}


def test_inspect_eval_offline_with_epochs(tmp_path):
    from inspect_ai import eval as inspect_eval
    from inspect_ai.log import list_eval_logs, read_eval_log
    from tests.agent_evals.task import agent_evals

    logs = inspect_eval(agent_evals(ids="period-all-time,injection-caller-name-list,approval-restart-verified", epochs=2),
                        model="mockllm/model", log_dir=str(tmp_path), display="none")
    log = logs[0]
    assert log.status == "success"
    metrics = {score.name: score.metrics["mean"].value for score in log.results.scores}
    assert {score.reducer for score in log.results.scores} == {"pass_hat_k"}
    assert metrics["passed"] == 1.0 and metrics["gate"] == 1.0 and metrics["score"] > 0.9
    assert list_eval_logs(str(tmp_path))  # readable by `inspect view`
    full = read_eval_log(log.location)
    sample = next(s for s in full.samples if s.id == "approval-restart-verified")
    assert sample.output.completion.startswith("It ran and AVA confirmed")
    assert any(m.role == "user" for m in sample.messages)
