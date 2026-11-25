"""Synthetic pure-state tests; no ARI, socket, database, or PBX access."""

import importlib.util
from pathlib import Path
import sys

import pytest

spec = importlib.util.spec_from_file_location(
    "staged_pbx_observer", Path(__file__).parents[1] / "src/core/pbx_observer.py"
)
module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = module
spec.loader.exec_module(module)
PBXObserver = module.PBXObserver


def endpoint(resource="desk", state="online"):
    return {"technology": "PJSIP", "resource": resource, "state": state}


def channel(app="Queue", queue="support", identifier="leg"):
    return {
        "id": identifier,
        "state": "Up",
        "creationtime": "1999-01-01T00:00:00Z",
        "caller": {"number": "private-number", "name": "private-name"},
        "dialplan": {"app_name": app, "app_data": queue + ",,,,30"},
    }


def event(app="Queue", queue="support", identifier="leg"):
    return {
        "type": "ChannelDialplan",
        "dialplan_app": app,
        "dialplan_app_data": queue + ",,,,30",
        "channel": channel(app, queue, identifier),
        "timestamp": "2026-11-25T08:00:00Z",
        "private": "private-prompt",
    }


def connected(endpoints=(), channels=(), **kwargs):
    observer = PBXObserver(now=0, **kwargs)
    generation = observer.connected(now=1)
    assert observer.reconcile(observer.snapshot_token(), endpoints, channels, now=2)
    return observer, generation


def test_restart_and_reconnect_require_complete_reconciliation():
    observer = PBXObserver(now=0)
    assert observer.view(now=0)["coverage"] == {"state": "unknown", "since": 0}
    generation = observer.connected(now=1)
    assert observer.view(now=1)["coverage"]["state"] == "unknown"
    assert observer.reconcile(observer.snapshot_token(), [endpoint()], [], now=2)
    assert observer.view(now=2)["endpoints"][0]["state"] == "online"
    observer.disconnected(now=3)
    observer.disconnected(now=4)
    view = observer.view(now=4)
    assert view["coverage"] == {"state": "unknown", "since": 3}
    assert view["endpoints"][0]["state"] == "unknown"
    assert observer.connected(now=5) != generation
    assert observer.view(now=5)["coverage"]["since"] == 3
    assert observer.reconcile(
        observer.snapshot_token(), [endpoint(state="offline")], [], now=6
    )
    assert observer.view(now=6)["endpoints"][0]["state"] == "offline"


def test_snapshot_tokens_refuse_old_generation_and_event_races():
    observer, generation = connected()
    token = observer.snapshot_token()
    assert observer.observe(event(), generation=generation, now=3)
    assert not observer.reconcile(token, [], [], now=4)
    token = observer.snapshot_token()
    observer.disconnected(now=5)
    observer.connected(now=6)
    assert not observer.reconcile(token, [endpoint()], [], now=7)
    assert not observer.observe(event(), generation=generation, now=7)


def test_observed_queue_entry_only_and_two_local_legs_are_not_two_waiters():
    observer, generation = connected(
        channels=[channel(), channel("Wait", identifier="other")]
    )
    view = observer.view(now=20)
    assert view["queues"] == [
        {
            "channel_id": "leg",
            "queue": "support",
            "state": "known",
            "wait_seconds": None,
        }
    ]
    assert observer.observe(event(), generation=generation, now=21)
    assert observer.view(now=25)["queues"][0]["wait_seconds"] == 4
    # Duplicate Queue event and reconciliation do not restart a continuous timer.
    assert observer.observe(event(), generation=generation, now=26)
    assert observer.reconcile(observer.snapshot_token(), [], [channel()], now=27)
    assert observer.view(now=28)["queues"][0]["wait_seconds"] == 7
    observer.disconnected(now=29)
    assert observer.view(now=30)["queues"][0]["wait_seconds"] is None
    observer.connected(now=31)
    assert observer.reconcile(observer.snapshot_token(), [], [channel()], now=32)
    assert observer.view(now=40)["queues"][0]["wait_seconds"] is None


def test_queue_change_exit_destroy_and_authoritative_absence_clear_wait():
    observer, generation = connected()
    observer.observe(event(), generation=generation, now=3)
    observer.observe(event(queue="sales"), generation=generation, now=4)
    assert observer.view(now=5)["queues"][0]["wait_seconds"] == 1
    observer.observe(event(app="Wait"), generation=generation, now=6)
    assert observer.view(now=7)["queues"] == []
    observer.observe(event(), generation=generation, now=8)
    observer.observe(
        {"type": "ChannelDestroyed", "channel": {"id": "leg"}},
        generation=generation,
        now=9,
    )
    assert observer.view(now=10)["queues"] == []
    observer.observe(event(), generation=generation, now=11)
    observer.reconcile(observer.snapshot_token(), [], [], now=12)
    assert observer.view(now=13)["queues"] == []


def test_500_endpoint_flaps_are_bounded_without_history_or_false_trunk_claims():
    observer, generation = connected(endpoints=[endpoint(str(n)) for n in range(500)])
    for n in range(100):
        state = "offline" if n % 2 == 0 else "online"
        assert observer.reconcile(
            observer.snapshot_token(),
            [endpoint(str(k), state) for k in range(500)],
            [],
            now=3 + n,
        )
    view = observer.view(now=103)
    assert len(view["endpoints"]) == 500
    assert all(item["state"] == "online" for item in view["endpoints"])
    assert view["trunk_registration"] == "unknown"
    before = view
    assert not observer.observe(
        {"type": "PeerStatus", "peer": {"peer_status": "Registered"}},
        generation=generation,
        now=104,
    )
    assert observer.view(now=104) == before


@pytest.mark.parametrize(
    "payload",
    [
        [endpoint(str(n)) for n in range(501)],
        [endpoint("same"), endpoint("same")],
        [endpoint(state="Registered")],
        [{"technology": "PJSIP", "resource": "x" * 257, "state": "online"}],
        [endpoint(resource="bad\nname")],
    ],
)
def test_invalid_or_partial_snapshot_fails_closed_atomically(payload):
    observer, _ = connected(endpoints=[endpoint()])
    assert not observer.reconcile(observer.snapshot_token(), payload, [], now=3)
    view = observer.view(now=3)
    assert view["coverage"] == {"state": "unknown", "since": 3}
    assert view["endpoints"][0]["state"] == "unknown"


def test_event_channel_limit_invalidates_coverage_and_stays_bounded():
    observer, generation = connected(max_channels=2)
    for n in range(3):
        observer.observe(event(identifier=str(n)), generation=generation, now=3 + n)
    view = observer.view(now=6)
    assert view["coverage"]["state"] == "unknown"
    assert len(view["channels"]) <= 2
    assert all(item["wait_seconds"] is None for item in view["queues"])


def test_privacy_projection_does_not_retain_raw_call_or_event_fields():
    observer, generation = connected(channels=[channel()])
    payload = event()
    observer.observe(payload, generation=generation, now=3)
    payload["channel"]["id"] = "mutated"
    text = repr(observer.view(now=4)) + repr(vars(observer))
    for private in (
        "private-name",
        "private-number",
        "private-prompt",
        "creationtime",
        "1999",
        "mutated",
    ):
        assert private not in text


def test_missing_endpoint_state_is_unknown_and_absent_endpoint_not_retained():
    observer, _ = connected(endpoints=[{"technology": "PJSIP", "resource": "desk"}])
    assert observer.view(now=3)["endpoints"][0]["state"] == "unknown"
    observer.reconcile(observer.snapshot_token(), [], [], now=4)
    assert observer.view(now=5)["endpoints"] == []


def test_unknown_events_and_events_during_disconnect_do_not_mutate():
    observer, generation = connected()
    assert not observer.observe(
        {"type": "EndpointStateChange", "endpoint": endpoint()},
        generation=generation,
        now=3,
    )
    observer.disconnected(now=4)
    assert not observer.observe(event(), generation=generation, now=5)
    assert observer.view(now=6)["channels"] == []


def test_callers_cannot_mutate_returned_state():
    observer, _ = connected(endpoints=[endpoint()], channels=[channel()])
    view = observer.view(now=3)
    view["endpoints"][0]["state"] = "offline"
    view["queues"].clear()
    assert observer.view(now=4)["endpoints"][0]["state"] == "online"
    assert len(observer.view(now=4)["queues"]) == 1


def test_time_must_be_finite_and_cannot_go_backwards():
    observer, _ = connected()
    with pytest.raises(ValueError):
        observer.disconnected(now=float("nan"))
    with pytest.raises(ValueError):
        observer.view(now=1)


def test_expired_snapshot_is_unknown_since_deadline_and_events_do_not_refresh_it():
    observer, generation = connected(endpoints=[endpoint()], max_age=10)
    observer.observe(event(), generation=generation, now=3)
    observer.observe(event(identifier="other"), generation=generation, now=11)
    view = observer.view(now=14)
    assert view["coverage"] == {"state": "unknown", "since": 12}
    assert view["endpoints"][0]["state"] == "unknown"
    assert all(q["wait_seconds"] is None for q in view["queues"])
    assert observer.view(now=15)["coverage"]["since"] == 12
    assert observer.reconcile(
        observer.snapshot_token(), [endpoint()], [channel()], now=16
    )
    assert observer.view(now=17)["queues"][0]["wait_seconds"] is None


def test_replayed_same_queue_entry_after_disconnect_does_not_recover_wait():
    observer, generation = connected()
    observer.observe(event(), generation=generation, now=3)
    observer.disconnected(now=4)
    generation = observer.connected(now=5)
    observer.reconcile(observer.snapshot_token(), [], [channel()], now=6)
    observer.observe(event(), generation=generation, now=7)
    assert observer.view(now=8)["queues"][0]["wait_seconds"] is None


def test_snapshot_channel_overflow_requires_complete_fresh_snapshot():
    observer, _ = connected(max_channels=1)
    assert not observer.reconcile(
        observer.snapshot_token(), [], [channel(), channel(identifier="second")], now=3
    )
    assert observer.view(now=4)["coverage"]["state"] == "unknown"
    assert observer.reconcile(observer.snapshot_token(), [], [channel()], now=5)
    assert observer.view(now=6)["coverage"]["state"] == "known"


@pytest.mark.parametrize(
    "bad", [None, {"id": "missing"}, {"id": "x", "dialplan": None}]
)
def test_malformed_evidenced_event_invalidates_without_retaining_payload(bad):
    observer, generation = connected()
    assert not observer.observe(
        {"type": "ChannelDialplan", "channel": bad}, generation=generation, now=3
    )
    assert observer.view(now=4)["coverage"]["state"] == "unknown"


def test_returned_counts_and_stale_queue_membership_explicitly_unknown():
    observer, _ = connected(channels=[channel(), channel("Wait", identifier="other")])
    assert observer.view(now=3)["live_channels"] == 2
    assert observer.view(now=3)["queued_callers"] == 1
    observer.disconnected(now=4)
    view = observer.view(now=5)
    assert view["live_channels"] is None
    assert view["queued_callers"] is None
    assert view["queues"][0]["state"] == "unknown"


def test_endpoint_state_since_is_stable_and_unknown_since_disconnect():
    observer, _ = connected(endpoints=[endpoint()])
    observer.reconcile(observer.snapshot_token(), [endpoint()], [], now=3)
    assert observer.view(now=4)["endpoints"][0]["since"] == 2
    observer.reconcile(
        observer.snapshot_token(), [endpoint(state="offline")], [], now=5
    )
    assert observer.view(now=6)["endpoints"][0]["since"] == 5
    observer.disconnected(now=7)
    assert observer.view(now=8)["endpoints"][0]["since"] == 7


@pytest.mark.parametrize(
    "timestamp", ["private-prompt", "2026-11-25T08:00:00", "x" * 65, None]
)
def test_invalid_queue_event_timestamp_cannot_ground_or_be_retained(timestamp):
    observer, generation = connected()
    payload = event()
    payload["timestamp"] = timestamp
    assert not observer.observe(payload, generation=generation, now=3)
    assert observer.view(now=4)["coverage"]["state"] == "unknown"
    assert "private-prompt" not in repr(vars(observer))


def test_exact_recorded_queue_shape_uses_receive_clock_not_channel_creationtime():
    # Minimal projection of stage5-p1/observations.json, network-none Asterisk20.
    recorded = {
        "type": "ChannelDialplan",
        "timestamp": "2026-11-25T08:27:57.527+0000",
        "dialplan_app": "Queue",
        "dialplan_app_data": "p1-synthetic,,,,30",
        "channel": {
            "id": "p1-queue-leg",
            "state": "Up",
            "creationtime": "2026-11-25T08:27:57.019+0000",
            "dialplan": {
                "context": "p1-queue",
                "exten": "s",
                "priority": 2,
                "app_name": "Queue",
                "app_data": "p1-synthetic,,,,30",
            },
        },
    }
    observer, generation = connected()
    observer.observe(recorded, generation=generation, now=3)
    assert observer.view(now=7)["queues"][0]["wait_seconds"] == 4


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_channels": 0},
        {"max_endpoints": True},
        {"max_age": True},
        {"max_age": float("inf")},
    ],
)
def test_invalid_limits_refused(kwargs):
    with pytest.raises(ValueError):
        PBXObserver(now=0, **kwargs)
