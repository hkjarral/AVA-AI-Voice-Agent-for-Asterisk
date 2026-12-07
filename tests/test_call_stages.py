import json
from pathlib import Path

import pytest

from src.core.call_stages import STAGES, compute_stages, explain


CASES = sorted((Path(__file__).parent / "fixtures" / "call_stage_cases").glob("*.json"))


@pytest.mark.parametrize("path", CASES, ids=lambda path: path.stem)
def test_stage_evidence(path):
    case = json.loads(path.read_text())
    stages = compute_stages(case["record"])
    assert tuple(s.name for s in stages) == STAGES
    assert [{"name": s.name, "status": s.status} for s in stages] == case["expected_stages"]
    report = explain(case["record"])
    assert report["failing_stage"] == case["expected_failing_stage"]
    assert report["next_step"]
    assert isinstance(report["evidence"], list)
    assert isinstance(report["not_observed"], list)


@pytest.mark.parametrize("record", [{}, {"call_id": "test", "diagnostics_snapshot": "bad"},
                                   {"call_id": "test", "diagnostics_snapshot": {"stage_events": []}},
                                   {"call_id": "test", "diagnostics_snapshot": {"stage_events": {"v": 99}}}])
def test_unreadable_records_have_no_supported_stages(record):
    assert [s.status for s in compute_stages(record)] == ["unknown"] * 9


def test_legacy_handoff_never_claims_answer():
    case = json.loads(next(p for p in CASES if p.stem == "legacy-transfer-accepted").read_text())
    assert compute_stages(case["record"])[7].detail == "handed to the PBX, answer not verified"
    assert explain(case["record"])["legacy"]


def test_redacted_actionable_explanation_distinguishes_setup_from_speech():
    case = json.loads(next(p for p in CASES if p.stem == "key-full-rtp").read_text())
    report = explain(case["record"])
    assert "key" in report["next_step"].lower()
    assert any("setup" in evidence for evidence in report["evidence"])
    assert "speech_recognised" in report["not_observed"]


def test_incomplete_calls_explain_the_missing_evidence():
    case = json.loads(next(p for p in CASES if p.stem == "later-event-with-gap").read_text())
    report = explain(case["record"])
    assert "insufficient" in report["next_step"].lower()
    assert "greeting" in report["next_step"].lower()


def test_unrecognized_error_detail_and_hangup_cause_stay_out_of_shared_reports():
    case = json.loads(next(p for p in CASES if p.stem == "key-full-rtp").read_text())
    block = case["record"]["diagnostics_snapshot"]["stage_events"]
    block["errors"]["provider_setup"]["error_class"] = "private provider payload"
    block["hangup"] = {"source": "asterisk", "at_ms": 200, "side": "pbx", "cause": "private carrier message"}
    assert "private" not in str(explain(case["record"]))


def test_a_later_success_does_not_turn_missing_earlier_evidence_into_a_failure():
    case = json.loads(next(p for p in CASES if p.stem == "later-event-with-gap").read_text())
    block = case["record"]["diagnostics_snapshot"]["stage_events"]
    block["errors"] = {"provider_setup": {"source": "provider", "at_ms": 1, "error_class": "timeout"}}
    stages = compute_stages(case["record"])
    assert stages[1].status == "unknown"
    assert stages[3].status == "ok"
    assert explain(case["record"])["failing_stage"] is None


def test_deep_json_cannot_escape_stages_or_shared_explanation():
    malformed = {"diagnostics_snapshot": "[" * 2000 + "]" * 2000}
    assert all(stage.status == "unknown" for stage in compute_stages(malformed))
    assert not explain(malformed)["legacy"]
