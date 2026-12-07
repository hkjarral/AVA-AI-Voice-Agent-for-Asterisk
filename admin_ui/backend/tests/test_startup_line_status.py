"""Fresh down-at-start observations are withheld, not a false daily all-clear."""

from services import (
    chat_daily_health as daily,
    chat_alert_evaluator as evaluator,
    pbx_registration_monitor as monitor,
    pbx_commands,
    alerts,
)
from services import chat_alert_sources as sources
from test_chat_alert_evaluator import site


def publish(stamp, status):
    holder = monitor.claim(stamp)
    assert holder
    sample = pbx_commands.RegistrationObservation(
        observed_at=stamp,
        coverage="known",
        registrations=[{"registration_id": "a" * 24, "status": status}],
    )
    assert monitor.publish(holder, sample, stamp)
    batch = monitor.observations(evaluator._key(), stamp)
    evaluator.apply(sources.Batch(batch), now=stamp)


def test_startup_bad_not_storm_or_all_clear_then_seen_good_survives_gap(
    site, monkeypatch
):
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)
    publish(100.0, "unregistered")
    state = daily.status(now=100.0)
    assert state["state"] == "withheld" and state["reason"] == "line_not_seen_working"
    assert (
        "main phone line has not been seen working since AVA started"
        in state["message"]
    )
    assert evaluator.transitions() == []
    publish(160.0, "registered")
    assert (
        daily.status(now=160.0)["state"] != "passed"
    ), "one source never proves all daily checks"
    evaluator.initialize()  # Fresh evaluator/store objects retain the positive receipt.
    publish(400.0, "unregistered")
    assert daily.status(now=400.0)["reason"] == "line_not_currently_working"
    assert "not been seen working since" not in daily.status(now=400.0)["message"]
    assert (
        daily.status(now=400.0 + monitor.MAX_AGE + 1)["reason"]
        == "line_evidence_unknown"
    )


def test_disabled_missing_and_stopped_never_healthy(site, monkeypatch):
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: False)
    assert daily.status(now=100.0)["reason"] == "line_checks_disabled"
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)
    assert daily.status(now=100.0)["state"] == "withheld"
    publish(100.0, "stopped")
    assert daily.status(now=100.0)["reason"] == "line_evidence_unknown"
