"""query_metrics reads only allowlisted series from a bounded 60-sample ring."""
from services import metrics_sampler
from services.metrics_sampler import ALLOWLIST, RING, Sampler, parse

TEXT = """# HELP ai_agent_turn_response_seconds x
ai_agent_turn_response_seconds_bucket{le="0.5",pipeline="p1",provider="openai_realtime"} 3
ai_agent_turn_response_seconds_sum{pipeline="p1",provider="openai_realtime"} 4.5
ai_agent_turn_response_seconds_count{pipeline="p1",provider="openai_realtime"} %d
ai_agent_streaming_active %d
python_gc_objects_collected_total{generation="0"} 99
ai_agent_secret_total 7
"""


def test_parse_keeps_only_allowlisted_sum_count_and_gauges():
    samples = parse(TEXT % (5, 1))
    assert set(samples) == {
        "ai_agent_turn_response_seconds_sum{pipeline=p1,provider=openai_realtime}",
        "ai_agent_turn_response_seconds_count{pipeline=p1,provider=openai_realtime}",
        "ai_agent_streaming_active"}
    assert 15 <= len(ALLOWLIST) <= 25


def test_display_id_rule_masks_phone_like_labels():
    samples = parse('ai_agent_call_duration_seconds_count{pipeline="+15551234567",provider="x"} 1\n')
    assert all("15551234567" not in key for key in samples)


def test_ring_deltas_resets_staleness_and_refusals():
    now = [1000.0]
    sampler = Sampler(clock=lambda: now[0])
    assert sampler.query(["nope"])["error"] == "unknown_metric"
    assert sampler.query(["ai_agent_streaming_active"])["stale"] is True
    for count in (5, 9, 2):
        sampler.add(TEXT % (count, 1))
        now[0] += 5
    result = sampler.query(["ai_agent_turn_response_seconds"], window_s=10)
    delta = {e["series"].split("{")[0]: e.get("delta") for e in result["series"]}
    assert delta["ai_agent_turn_response_seconds_count"] == 2, "a counter that drops is a reset"
    for _ in range(RING + 5):
        sampler.add(TEXT % (1, 1))
    assert len(sampler.ring) == RING
    now[0] += metrics_sampler.STALE_SECONDS + 1
    assert sampler.query(["ai_agent_streaming_active"])["stale"] is True


def test_read_returns_the_query_metrics_rows():
    import pytest
    sampler = Sampler(clock=lambda: 1000.0)
    sampler.add(TEXT % (5, 1))
    rows = metrics_sampler.read(["ai_agent_streaming_active"], 60, sampler=sampler)
    assert rows == [{"metric": "ai_agent_streaming_active", "labels": {}, "current": 1.0, "delta": None,
                     "samples": 1, "stale": False}]
    with pytest.raises(ValueError):
        metrics_sampler.read(["unknown"], 60, sampler=sampler)
