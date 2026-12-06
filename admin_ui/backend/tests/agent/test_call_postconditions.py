import pytest

from services.agent_postconditions import INCONCLUSIVE, NOT_VERIFIED, VERIFIED, POSTCONDITIONS, evaluate


ATTEMPT = "a" * 32
HISTORY = ATTEMPT + ":" + "b" * 32


@pytest.mark.parametrize("read,key,observed", [
    ("list_active_calls", "sessions", ATTEMPT),
    ("list_calls", "calls", ATTEMPT),
    ("list_calls", "calls", HISTORY),
])
def test_placed_call_identity(read, key, observed):
    assert evaluate(POSTCONDITIONS["call.place"], {}, {"call_id": ATTEMPT}, read,
                    {key: [{"call_id": observed}]}) == VERIFIED


@pytest.mark.parametrize("observed", [
    "c" * 32 + ":" + "b" * 32,
    "prefix" + HISTORY, HISTORY + "suffix", ATTEMPT + ":", ATTEMPT + ":unrelated",
    HISTORY + ":" + "c" * 32,
])
def test_unrelated_or_malformed_history_is_not_evidence(observed):
    assert evaluate(POSTCONDITIONS["call.place"], {}, {"call_id": ATTEMPT}, "list_calls",
                    {"calls": [{"call_id": observed}]}) == INCONCLUSIVE


def test_history_identity_is_only_accepted_from_history_read():
    assert evaluate(POSTCONDITIONS["call.place"], {}, {"call_id": ATTEMPT}, "list_active_calls",
                    {"sessions": [{"call_id": HISTORY}]}) == INCONCLUSIVE


@pytest.mark.parametrize("outcome", ["failed", "rejected", "error", "busy", "no_answer", "cancelled", "expired"])
def test_failed_attempt_requires_matching_call_evidence(outcome):
    dispatch = {"call_id": ATTEMPT, "outcome": outcome}
    condition = POSTCONDITIONS["call.place"]
    assert evaluate(condition, {}, dispatch, "list_calls", {"calls": []}) == NOT_VERIFIED
    # This condition verifies placement, not successful conversation completion.
    assert evaluate(condition, {}, dispatch, "list_calls", {"calls": [{"call_id": HISTORY}]}) == VERIFIED
