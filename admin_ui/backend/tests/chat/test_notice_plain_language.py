"""Operator wording is scoped to the measured condition and installation clock."""

from datetime import datetime, timezone
import pytest
from services import chat_operator_notices as notices

AT = datetime(2026, 11, 20, 14, 10, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize(
    "kind,restored,next_step",
    [
        ("phone_line_down", "phone line check is passing again", "Asterisk"),
        ("extension_offline", "phone is reachable again", "extension"),
        ("agent_failing", "successful processing step", "Call History"),
        ("caller_waiting", "observed wait ended", "active calls"),
        ("unusual_activity", "below the configured threshold", "Call History"),
    ],
)
def test_local_time_accurate_recovery_and_kind_specific_help(
    monkeypatch, kind, restored, next_step
):
    monkeypatch.setenv("TZ", "America/New_York")
    text = notices.text({"notice": {"alert_kind": kind, "phase": "resolved", "at": AT}})
    assert "09:10 EST" in text and "UTC" not in text
    assert restored in text and next_step in text
    assert "Resolved: Phone line needs checking" not in text
    assert "Open AVA Home to check the evidence" not in text


def test_extension_wording_uses_phone_not_endpoint(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    text = notices.text(
        {"notice": {"alert_kind": "extension_offline", "phase": "opened", "at": AT}}
    )
    assert "phone" in text.lower() and "endpoint" not in text.lower()
    assert "does not show whether a person is available" in text


def test_shared_operator_labels_and_measurements_use_plain_phone_terms():
    from services import alerts, chat_alert_facts as facts

    assert "phone" in alerts._RULES["extension_offline"][1].lower()
    offline = facts.describe(
        {"kind": "wait", "reason": "destination_offline", "seconds": 60},
        "caller_waiting",
        "opened",
    )
    assert "phone" in offline and "endpoint" not in offline
    line = facts.describe(
        {"kind": "line", "seconds": 60}, "phone_line_down", "resolved"
    )
    assert (
        "phone-line" in line and "PBX" not in line and "registration loss" not in line
    )
