"""Acceptance skeleton for #996, message-save lifecycle contract v1.

One case per row of docs/contributing/references/ISSUE_996_ACCEPTANCE_MATRIX.md. Rows that need an
interface which does not exist yet are skipped with "#996 pending: <interface>"; live-only rows are
skipped here and qualified on real endpoints/calls. Covered rows check that their evidence exists.
When an interface lands, replace the row's skip with a real test and set its status in both places.
"""

import re
from pathlib import Path

import pytest

import tests.test_pipeline_message_recovery as message_recovery
from src.engine import Engine

ROOT = Path(__file__).resolve().parents[1]
MATRIX_DOC = ROOT / "docs/contributing/references/ISSUE_996_ACCEPTANCE_MATRIX.md"

PENDING, COVERED, LIVE = "pending", "covered", "live-only"

# (row id, status, interface for pending rows / evidence file or live gate otherwise)
MATRIX = [
    # Section 4: lifecycle transitions.
    ("L-01", PENDING, "MessageOperationStore lifecycle"),
    ("L-02", PENDING, "MessageOperationStore lifecycle"),
    ("L-03", PENDING, "claim_ready/record_attempt"),
    ("L-04", PENDING, "claim_ready/record_attempt"),
    ("L-05", PENDING, "reconcile"),
    # Section 4: outcomes, receipts and retry.
    ("O-01", PENDING, "receipt classification + status templates"),
    ("O-02", PENDING, "receipt classification + reconcile"),
    ("O-03", PENDING, "receipt classification"),
    ("O-04", PENDING, "receipt classification"),
    ("O-05", PENDING, "dispatch_detached timeout classification"),
    ("O-06", PENDING, "MessageDecision cancel_message + fences"),
    ("O-07", PENDING, "deadline scheduler"),
    ("O-08", PENDING, "dispatch_detached pre-I/O revalidation"),
    ("O-09", PENDING, "admit + status templates"),
    ("O-10", PENDING, "reconcile lookup attempts"),
    ("O-11", PENDING, "MessageSaveCapability retry_mode=never"),
    ("O-12", PENDING, "MessageSaveCapability retry_mode=dedup_lookup"),
    ("O-13", PENDING, "admit limits"),
    ("O-14", PENDING, "claim_ready lease/fence"),
    ("O-15", PENDING, "record_attempt fences"),
    ("O-16", PENDING, "status templates"),
    ("O-17", PENDING, "dispatch_detached limits"),
    ("O-18", PENDING, "admit limits"),
    ("RX-01", COVERED, "tests/test_message_save_receiver.py"),
    ("RX-02", COVERED, "tests/test_message_save_receiver.py"),
    # Section 5: failure boundaries.
    ("F-01", PENDING, "admit"),
    ("F-02", PENDING, "claim_ready"),
    ("F-03", PENDING, "reconcile"),
    ("F-04", PENDING, "reconcile"),
    ("F-05", PENDING, "project_status"),
    ("F-06", PENDING, "claim_ready lease/fence"),
    ("F-07", PENDING, "MessageDecision cancel/update + fences"),
    ("F-08", PENDING, "MessageDecision cancel/update + fences"),
    ("F-09", PENDING, "privacy erase in shared store"),
    ("F-10", PENDING, "restore marker"),
    ("F-11", PENDING, "engine hangup integration"),
    ("F-12", PENDING, "dispatch_detached pre-I/O revalidation"),
    ("F-13", PENDING, "credential binding proof"),
    ("F-14", PENDING, "tools.message_recovery.mode"),
    ("F-15", PENDING, "startup reconciliation scan"),
    ("F-16", PENDING, "operation schema compatibility gate"),
    ("F-17", PENDING, "PreparedMessage credential references"),
    ("F-18", PENDING, "receiver fingerprint"),
    # Section 6: decision gate and truthful speech.
    ("G-01", PENDING, "decide_turn"),
    ("G-02", PENDING, "decide_turn"),
    ("G-03", PENDING, "decide_turn"),
    ("G-04", PENDING, "decide_turn"),
    ("G-05", PENDING, "decide_turn"),
    ("G-06", PENDING, "decide_turn"),
    ("G-07", COVERED, "tests/test_probe_message_save_capability.py"),
    ("G-08", PENDING, "decide_turn"),
    ("G-09", PENDING, "decide_turn"),
    ("G-10", PENDING, "status templates"),
    ("G-11", PENDING, "decide_turn prose suppression"),
    ("G-12", PENDING, "tools.message_recovery.mode"),
    ("G-13", PENDING, "localized status templates"),
    ("G-14", LIVE, "probe + live TTFA qualification"),
    ("G-15", PENDING, "MessageDecision references"),
    ("G-16", LIVE, "probe run per endpoint/model"),
    ("G-17", LIVE, "real-model regression qualification"),
    # Section 8: exit requirements.
    ("X-01", COVERED, "tests/test_pipeline_message_recovery.py"),
    ("X-02", COVERED, "tests/test_pipeline_transfer_recovery.py"),
    ("X-03", COVERED, "tests/test_conversation_completion.py, tests/test_vicidial_integration.py"),
    ("X-04", COVERED, "tests/test_record_callback_request.py"),
    ("X-05", COVERED, "tests/test_runtime_state_cleanup.py"),
    ("X-06", PENDING, "tools.message_recovery.mode"),
    ("X-07", PENDING, "message_operations migration"),
    ("X-08", PENDING, "project_status + call export"),
    ("X-09", PENDING, "privacy erase in shared store"),
    ("X-10", PENDING, "Agent policy message_recovery scope"),
    ("X-11", PENDING, "two-worker fault injection harness"),
    ("X-12", PENDING, "claim_ready lease/fence"),
    ("X-13", PENDING, "MessageDecision update_message"),
    ("X-14", PENDING, "MessageDecision update_message"),
    ("X-15", PENDING, "record_attempt late evidence"),
    ("X-16", PENDING, "MessageOperationStore with history off"),
    ("X-17", PENDING, "retention in shared store"),
    ("X-18", PENDING, "dispatch_detached pre-I/O revalidation"),
    ("X-19", PENDING, "restore marker"),
    ("P-01", PENDING, "payload purge in shared store"),
    ("P-02", PENDING, "log/export redaction"),
    ("P-03", PENDING, "SQLite snapshot/restore paths"),
    ("LQ-01", LIVE, "cloud and local model qualification"),
    ("LQ-02", LIVE, "qualified dedup and nonidempotent receivers"),
    ("LQ-03", LIVE, "real PBX call: normal save"),
    ("LQ-04", LIVE, "real PBX call: sequential messages"),
    ("LQ-05", LIVE, "real PBX call: correction"),
    ("LQ-06", LIVE, "real PBX call: interruption"),
    ("LQ-07", LIVE, "real PBX call: hangup continuation"),
    ("LQ-08", LIVE, "real PBX call: honest uncertain speech"),
    ("LQ-09", LIVE, "real PBX call: restart reconciliation"),
]


def _case(row_id, status, ref):
    if status == PENDING:
        marks = pytest.mark.skip(reason=f"#996 pending: {ref}")
    elif status == LIVE:
        marks = pytest.mark.skip(reason=f"#996 live-only: {ref}")
    else:
        marks = ()
    return pytest.param(status, ref, id=row_id, marks=marks)


@pytest.mark.parametrize("status, ref", [_case(*row) for row in MATRIX])
def test_matrix_row(status, ref):
    # Covered rows: every evidence file must exist. Pending/live rows never reach here (skipped).
    assert status == COVERED
    for path in ref.split(", "):
        assert (ROOT / path).is_file(), path


def caller_request_cases():
    """The #976 caller-request rows, by import.

    #976 hoists them into CALLER_REQUEST_CASES; until it merges, main keeps them inline on
    test_caller_message_request's parametrize mark, so read them from there.
    """
    cases = getattr(message_recovery, "CALLER_REQUEST_CASES", None)
    if cases is None:
        (mark,) = [m for m in message_recovery.test_caller_message_request.pytestmark if m.name == "parametrize"]
        cases = mark.args[1]
    return list(cases)


def test_x01_reuses_the_existing_caller_request_rows():
    cases = caller_request_cases()
    assert cases, "no caller-request rows found"
    for turns, index in cases:
        assert isinstance(turns, list) and (index is None or 0 <= index < len(turns))
    assert hasattr(Engine, "_caller_message_request_index")


def test_matrix_document_lists_the_same_rows_and_statuses():
    rows = dict(re.findall(r"^\| `([A-Z]+-\d+)` \|.*\| (pending|covered|live-only) \|", MATRIX_DOC.read_text(), re.M))
    assert rows == {row_id: status for row_id, status, _ref in MATRIX}
