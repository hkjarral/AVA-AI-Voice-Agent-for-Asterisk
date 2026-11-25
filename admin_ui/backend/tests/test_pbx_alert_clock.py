"""Real signing, verified engine requests, typed PBX collector and SQLite episodes."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from test_chat_alert_evaluator import site
from services import (
    alerts,
    chat_alert_evaluator as evaluator,
    chat_alert_sources as sources,
)
from services import chat_alert_settings, engine_pairing, pbx_state
from src.core.admin_request_auth import AdminRequestVerifier


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "skew,accepted",
    [(-5.0, True), (0.05, True), (5.0, True), (-15.001, False), (5.001, False)],
)
async def test_signed_clock_boundary_preserves_endpoint_and_queue_episodes(
    site, monkeypatch, skew, accepted
):
    public = site / "trust"
    public.mkdir(mode=0o755)
    monkeypatch.setattr(engine_pairing, "PUBLIC_KEY", public / "admin.pub")
    assert engine_pairing.ensure_pairing() == "paired"
    clock = [1000.0]
    verifier = AdminRequestVerifier(public / "admin.pub", clock=lambda: clock[0])
    monkeypatch.setattr(engine_pairing, "signed_timestamp", lambda: str(clock[0]))
    monkeypatch.setattr(
        pbx_state,
        "model_loopback_targets",
        lambda path: ["http://127.0.0.1:15000" + path],
    )
    monkeypatch.setattr(
        sources, "_client", pbx_state.PBXStateClient(clock=lambda: clock[0])
    )
    policy = chat_alert_settings.defaults()
    policy["selected_extensions"] = ["PJSIP/100"]
    monkeypatch.setattr(chat_alert_settings, "read", lambda: policy)
    real_client = httpx.AsyncClient
    verified = []

    async def transport(request):
        async def chunks(_):
            yield request.content

        req = SimpleNamespace(
            method=request.method,
            raw_path=request.url.path,
            content_length=len(request.content),
            content=SimpleNamespace(iter_chunked=chunks),
            headers=request.headers,
            transport=Mock(get_extra_info=Mock(return_value=("127.0.0.1", 12345))),
        )
        assert await verifier.read(req) == b""
        verified.append(request.headers["X-AVA-Nonce"])
        elapsed = clock[0] - 1000
        offline = 10 <= elapsed <= 70
        data = {
            "schema_version": 1,
            "observed_at": clock[0] + skew,
            "coverage": {"state": "known", "age_seconds": 0.0},
            "live_channels": int(offline),
            "queued_callers": int(offline),
            "endpoints": [
                {
                    "technology": "PJSIP",
                    "resource": "100",
                    "state": "offline" if offline else "online",
                    "since_seconds": 0.0,
                }
            ],
            "queues": (
                [
                    {
                        "channel_id": "fixture-leg",
                        "queue": "fixture-queue",
                        "state": "known",
                        "wait_seconds": float(elapsed - 10),
                    }
                ]
                if offline
                else []
            ),
            "trunk_registration": "unknown",
        }
        return httpx.Response(200, stream=httpx.ByteStream(json.dumps(data).encode()))

    monkeypatch.setattr(
        pbx_state.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(
            **kwargs, transport=httpx.MockTransport(transport)
        ),
    )
    for elapsed in range(0, 141, 10):
        clock[0] = 1000.0 + elapsed
        await evaluator.evaluate(now=clock[0])
    if not accepted:
        with alerts._db() as db:
            assert db.execute("SELECT count(*) FROM alerts").fetchone()[0] == 0
        assert len(verified) == len(set(verified)) == 15
        return
    with alerts._db() as db:
        assert {tuple(r) for r in db.execute("SELECT kind,state FROM alerts")} == {
            ("extension_offline", "resolved"),
            ("caller_waiting", "resolved"),
        }
        assert (
            db.execute(
                "SELECT count(*) FROM chat_alert_transitions WHERE phase='opened'"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM chat_alert_transitions WHERE phase='resolved'"
            ).fetchone()[0]
            == 2
        )
        assert [
            r[0]
            for r in db.execute(
                "SELECT at FROM chat_alert_transitions WHERE phase='opened'"
            )
        ] == [1070.0, 1070.0]
        assert sorted(
            r[0]
            for r in db.execute(
                "SELECT at FROM chat_alert_transitions WHERE phase='resolved'"
            )
        ) == [1080.0, 1140.0]
    assert len(verified) == len(set(verified)) == 15


@pytest.mark.asyncio
async def test_live_cycle_uses_post_read_local_time_for_daily_collection(
    site, monkeypatch
):
    from unittest.mock import AsyncMock
    from services import chat_daily_health

    policy = chat_alert_settings.defaults()
    clock = [1000.0]

    async def read():
        clock[0] = 1001.0
        return pbx_state.PBXState(
            observed_at=1001.0,
            coverage={"state": "known", "since": 1001.0},
            live_channels=0,
            queued_callers=0,
        )

    monkeypatch.setattr(sources.PBXStateClient, "read", lambda self: read())
    daily = AsyncMock(return_value=None)
    monkeypatch.setattr(chat_daily_health, "collect", daily)
    await sources.collect(
        now=1000.0, key=b"x" * 32, policy=policy, clock=lambda: clock[0]
    )
    assert daily.call_args.kwargs["now"] == 1001.0
    assert daily.call_args.kwargs["clock"]() == 1001.0
