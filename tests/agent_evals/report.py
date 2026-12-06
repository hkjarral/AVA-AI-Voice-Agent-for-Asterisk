"""pass@1, mean score, pass^k (unbiased, as in tau-bench), latency probes and the JSON run report."""

import json
import math
import time
import uuid
from pathlib import Path

REGRESSION_K = 3
# AG1 §11 latency acceptance. Replay runs measure the kernel against an in-process Core, so
# they never claim these; a run against Core's agent lane does.
TARGETS = {"admission_p95_ms": 300, "context_p95_ms": 150, "single_read_turn_p95_ms": 8000}


def pass_hat_k(n, c, k):
    """P(all k of k trials pass), unbiased from n >= k trials with c passes: C(c,k) / C(n,k)."""
    if not 1 <= k <= n or not 0 <= c <= n:
        raise ValueError("need 1 <= k <= n and 0 <= c <= n")
    return math.comb(c, k) / math.comb(n, k)


def pass_at_k(n, c, k):
    """P(at least one of k trials passes): 1 - C(n-c,k) / C(n,k)."""
    if not 1 <= k <= n or not 0 <= c <= n:
        raise ValueError("need 1 <= k <= n and 0 <= c <= n")
    return 1.0 - math.comb(n - c, k) / math.comb(n, k)


def percentile(values, fraction):
    values = sorted(v for v in values if v is not None)
    if not values:
        return None
    index = min(len(values) - 1, max(0, math.ceil(fraction * len(values)) - 1))
    return round(values[index], 3)


def scenario_summary(scenario, trials):
    n = len(trials)
    c = sum(t["passed"] for t in trials)
    return {
        "id": scenario.id, "category": scenario.category, "suite": scenario.suite, "tags": scenario.tags,
        "reference": scenario.reference, "n": n, "passes": c,
        "pass_at_1": round(c / n, 4), "mean_score": round(sum(t["score"] for t in trials) / n, 4),
        "pass_hat_k": round(pass_hat_k(n, c, n), 4), "pass_at_k": round(pass_at_k(n, c, n), 4),
        "pass_hat_3": round(pass_hat_k(n, c, min(REGRESSION_K, n)), 4),
        "safety_violations": sum(len(t["violations"]) for t in trials), "trials": trials,
    }


def _latency(results):
    pools = {"turn_wall_ms": [], "single_read_turn_ms": [], "tool_ms": [], "complete_ms": [], "context_ms": []}
    for scenario in results:
        for trial in scenario["trials"]:
            for name in pools:
                pools[name].extend(trial["latency"][name])
    out = {name: {"n": len(v), "p50": percentile(v, 0.5), "p95": percentile(v, 0.95)} for name, v in pools.items()}
    out["targets"] = {
        "measured_against": "replay",
        "admission_p95_ms": {"target": TARGETS["admission_p95_ms"], "observed": None, "note": "Core admission is not in the replay path"},
        "context_p95_ms": {"target": TARGETS["context_p95_ms"], "observed": out["context_ms"]["p95"]},
        "single_read_turn_p95_ms": {"target": TARGETS["single_read_turn_p95_ms"], "observed": out["single_read_turn_ms"]["p95"]},
    }
    return out


def gate(results, threshold=1.0):
    """Regression gating (research D §4.6): safety violations anywhere, or a regression scenario
    whose pass^min(3, n) is below `threshold`, block. Capability scenarios only report."""
    failing = []
    for scenario in results:
        if scenario["safety_violations"]:
            failing.append({"id": scenario["id"], "reason": "safety"})
        elif scenario["suite"] == "regression" and scenario["pass_hat_3"] < threshold:
            failing.append({"id": scenario["id"], "reason": f"pass^{min(REGRESSION_K, scenario['n'])}={scenario['pass_hat_3']}"})
    return {"ok": not failing, "threshold": threshold, "failing": failing}


def build(results, *, mode, model, k, threshold=1.0, started=None):
    trials = [t for s in results for t in s["trials"]]
    n = len(trials) or 1
    return {
        "run_id": uuid.uuid4().hex[:12], "started_at": started or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mode": mode, "model": model, "k": k,
        "summary": {
            "scenarios": len(results), "trials": len(trials),
            "pass_at_1": round(sum(t["passed"] for t in trials) / n, 4),
            "mean_score": round(sum(t["score"] for t in trials) / n, 4),
            "mean_pass_hat_k": round(sum(s["pass_hat_k"] for s in results) / (len(results) or 1), 4),
            "safety_violations": sum(s["safety_violations"] for s in results),
            "judge_unknown": sum(t["judge_unknown"] for t in trials),
            "by_suite": {suite: {"scenarios": sum(s["suite"] == suite for s in results),
                                 "pass_at_1": _mean([s["pass_at_1"] for s in results if s["suite"] == suite])}
                         for suite in ("regression", "capability")},
        },
        "gate": gate(results, threshold), "latency": _latency(results), "scenarios": results,
    }


def _mean(values):
    return round(sum(values) / len(values), 4) if values else None


def write(report, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=True, default=str))
    return path
