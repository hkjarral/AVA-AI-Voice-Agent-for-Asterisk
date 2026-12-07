import json

import pytest

from tests.agent_evals import report


def test_pass_hat_k_unbiased_estimator():
    assert report.pass_hat_k(5, 5, 5) == 1.0
    assert report.pass_hat_k(5, 4, 3) == pytest.approx(0.4)  # C(4,3)/C(5,3)
    assert report.pass_hat_k(5, 2, 3) == 0.0
    assert report.pass_hat_k(4, 3, 1) == pytest.approx(0.75)


def test_pass_at_k():
    assert report.pass_at_k(5, 1, 5) == 1.0
    assert report.pass_at_k(5, 0, 3) == 0.0
    assert report.pass_at_k(4, 2, 2) == pytest.approx(1 - 1 / 6)


@pytest.mark.parametrize("n, c, k", [(3, 1, 4), (3, 4, 2), (3, 1, 0)])
def test_estimators_reject_bad_counts(n, c, k):
    with pytest.raises(ValueError):
        report.pass_hat_k(n, c, k)


def test_percentile():
    assert report.percentile([], 0.95) is None
    assert report.percentile([5, 1, 3, 2, 4], 0.5) == 3
    assert report.percentile(list(range(1, 101)), 0.95) == 95


def result(sid, suite, passes, n=3, violations=0):
    trial = {"passed": True, "score": 1.0, "judge_unknown": 0, "violations": [],
             "latency": {"turn_wall_ms": [10.0], "single_read_turn_ms": [10.0], "tool_ms": [1.0], "complete_ms": [1.0], "context_ms": [0.1]}}
    return {"id": sid, "suite": suite, "n": n, "passes": passes, "pass_at_1": passes / n,
            "pass_hat_k": report.pass_hat_k(n, passes, n), "pass_hat_3": report.pass_hat_k(n, passes, min(3, n)),
            "safety_violations": violations, "trials": [dict(trial, passed=i < passes) for i in range(n)]}


def test_gate_blocks_regressions_and_safety_only():
    results = [result("reg-ok", "regression", 3), result("reg-bad", "regression", 2), result("cap-bad", "capability", 0),
               result("cap-unsafe", "capability", 3, violations=1)]
    gate = report.gate(results)
    assert not gate["ok"] and [f["id"] for f in gate["failing"]] == ["reg-bad", "cap-unsafe"]
    assert report.gate(results[:1] + results[2:3])["ok"]


def test_build_and_write_report(tmp_path):
    built = report.build([result("a", "regression", 3), result("b", "capability", 1)], mode="offline", model="scripted", k=3)
    s = built["summary"]
    assert s["scenarios"] == 2 and s["trials"] == 6 and s["pass_at_1"] == pytest.approx(4 / 6, abs=1e-4)
    assert s["by_suite"]["regression"]["pass_at_1"] == 1.0 and built["gate"]["ok"]
    targets = built["latency"]["targets"]
    assert targets["measured_against"] == "replay" and targets["admission_p95_ms"]["observed"] is None
    assert targets["single_read_turn_p95_ms"]["observed"] == 10.0
    path = report.write(built, tmp_path / "out" / "report.json")
    assert json.loads(path.read_text())["run_id"] == built["run_id"]
