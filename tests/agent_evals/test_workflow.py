from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]


def load():
    data = yaml.safe_load((REPO / ".github/workflows/agent-evals.yml").read_text())
    return data, data.get("on") or data.get(True)  # PyYAML reads the bare key `on` as True


def test_runs_on_prs_touching_the_agent_surface():
    _, on = load()
    paths = on["pull_request"]["paths"]
    for path in ("ava_bot/**", "admin_ui/backend/assistant/**", "admin_ui/backend/catalog/**",
                 "config/agent-policy.yaml", "tests/agent_evals/**"):
        assert path in paths


def test_offline_job_never_goes_live_and_nightly_is_gated():
    data, on = load()
    offline = data["jobs"]["offline"]
    assert "AVA_EVAL_LIVE" not in str(offline) and "--live" not in str(offline)
    assert "mockllm/model" in str(offline) and "--k 1" in str(offline)
    live = data["jobs"]["nightly-live"]
    assert "vars.AVA_EVAL_NIGHTLY == 'true'" in live["if"] and live["env"]["AVA_EVAL_LIVE"] == "1"
    assert "AVA_EVAL_TOKEN_BUDGET" in live["env"] and "--k 5" in str(live["steps"])
    assert "schedule" in on


def test_main_ci_preserves_stricter_push_coverage_floor():
    assert "--cov-fail-under=26.5" in (REPO / ".github/workflows/ci.yml").read_text()
