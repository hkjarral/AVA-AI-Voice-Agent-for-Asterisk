import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.core.pbx_observation import PBXObservation


def queue_event():
    return {
        "type": "ChannelDialplan",
        "timestamp": "2026-11-25T10:00:00Z",
        "channel": {"id": "synthetic-channel", "state": "Up"},
        "dialplan_app": "Queue",
        "dialplan_app_data": "synthetic-queue",
    }


@pytest.fixture
def observer():
    clock = [100.0]
    fetch = AsyncMock(return_value=[])
    runtime = PBXObservation(
        SimpleNamespace(), fetch=fetch, clock=lambda: clock[0], wall=lambda: 1800000000
    )
    return runtime, clock, fetch


@pytest.mark.asyncio
async def test_paired_snapshot_and_minimal_signed_projection(observer):
    runtime, _, fetch = observer
    runtime.connected(1)
    assert await runtime.reconcile()
    assert [call.args[0] for call in fetch.await_args_list] == ["endpoints", "channels"]
    view = runtime.view()
    assert view["schema_version"] == 1
    assert view["coverage"] == {"state": "known", "age_seconds": 0}
    assert view["live_channels"] == 0 and view["queued_callers"] == 0
    assert "channels" not in view and view["trunk_registration"] == "unknown"


@pytest.mark.asyncio
async def test_busy_pbx_reconciles_without_replaying_events_superseded_by_channel_inventory(observer):
    runtime, clock, fetch = observer
    runtime.connected(1)

    async def inventory(path):
        if path == "endpoints":
            runtime.receive(queue_event(), 1)
            return [{"technology": "PJSIP", "resource": "desk", "state": "online"}]
        # These events race the channel inventory itself. A simultaneous signed
        # state reader also drains them before the REST response is returned.
        runtime.receive({"type": "ChannelDestroyed", "channel": {"id": "gone"}}, 1)
        runtime.receive({"type": "ChannelCreated", "channel": {"id": "new", "state": "Up"}}, 1)
        runtime.view()
        return [{"id": "gone", "state": "Up"}]

    fetch.side_effect = inventory
    for _ in range(8):
        clock[0] += 15
        assert await runtime.reconcile()
        view = runtime.view()
        assert view["coverage"]["state"] == "known"
        assert view["live_channels"] == 1 and view["queued_callers"] == 0
        assert view["endpoints"][0]["state"] == "online"
        assert set(runtime.wait_monitor.channels) == {"new"}


@pytest.mark.asyncio
async def test_replay_overflow_during_a_snapshot_is_a_gap_even_if_readers_drain(observer):
    runtime, _, fetch = observer
    runtime.connected(1)
    assert await runtime.reconcile()
    runtime.capacity = 2

    async def read(path):
        if path == "channels":
            for _ in range(3):
                runtime.receive(queue_event(), 1)
                runtime.view()
        return []

    fetch.side_effect = read
    assert not await runtime.reconcile()
    assert runtime.view()["coverage"]["state"] == "unknown"
    fetch.side_effect = None
    assert await runtime.reconcile()


@pytest.mark.asyncio
async def test_old_failed_fetch_does_not_invalidate_another_connection(observer):
    runtime, _, fetch = observer
    runtime.connected(1)

    async def read(path):
        runtime.disconnected()
        runtime.connected(2)
        runtime.receive(queue_event(), 2)
        raise TimeoutError()

    fetch.side_effect = read
    assert not await runtime.reconcile()
    assert runtime.queue  # next epoch's event survived
    fetch.side_effect = None
    assert await runtime.reconcile()


@pytest.mark.asyncio
async def test_disconnect_and_restart_make_coverage_unknown_immediately(observer):
    runtime, _, _ = observer
    runtime.connected(1)
    await runtime.reconcile()
    runtime.disconnected()
    assert runtime.view()["live_channels"] is None
    runtime.connected(2)
    assert not runtime.receive(queue_event(), 1)
    assert runtime.view()["coverage"]["state"] == "unknown"
    await runtime.reconcile()
    assert runtime.receive(queue_event(), 2)
    runtime.drain()
    assert runtime.view()["queued_callers"] == 1


@pytest.mark.asyncio
async def test_overflow_and_bad_json_are_gaps_and_old_queue_cannot_restore_known(
    observer,
):
    runtime, _, _ = observer
    runtime.connected(1)
    await runtime.reconcile()
    runtime.capacity = 1
    assert runtime.receive(queue_event(), 1)
    assert not runtime.receive(queue_event(), 1)
    runtime.drain()
    assert runtime.view()["coverage"]["state"] == "unknown"
    await runtime.reconcile()
    runtime.gap()
    assert runtime.view()["coverage"]["state"] == "unknown"


@pytest.mark.asyncio
async def test_events_never_extend_inventory_freshness(observer):
    runtime, clock, _ = observer
    runtime.connected(1)
    await runtime.reconcile()
    clock[0] += 59
    runtime.receive(queue_event(), 1)
    runtime.drain()
    clock[0] += 1
    view = runtime.view()
    assert view["live_channels"] is None
    assert view["queues"][0]["wait_seconds"] is None


@pytest.mark.asyncio
async def test_lifecycle_is_bounded_and_closes_pending_snapshot(observer):
    runtime, _, fetch = observer
    started = asyncio.Event()

    async def stuck(path):
        started.set()
        await asyncio.Event().wait()

    fetch.side_effect = stuck
    runtime.connected(1)
    runtime.start()
    await asyncio.wait_for(started.wait(), 1)
    await asyncio.wait_for(runtime.close(), 1)
    assert runtime.task.done() and runtime.view()["coverage"]["state"] == "unknown"


@pytest.mark.asyncio
async def test_signed_read_requires_existing_admin_verifier(observer, tmp_path):
    from src.engine import Engine
    from src.core.admin_request_auth import AdminRequestVerifier
    from tests.test_admin_request_auth import signed, publish, NOW
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    runtime, _, fetch = observer
    engine = Engine.__new__(Engine)
    engine.pbx_observation = runtime
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "admin.pub"
    publish(path, key)
    engine._admin_request_verifier = AdminRequestVerifier(path, clock=lambda: NOW)
    response = await engine._pbx_state_handler(
        signed(key, method="GET", path="/pbx/state", body=b"")
    )
    assert response.status == 200
    assert json.loads(response.body)["coverage"]["state"] == "unknown"
    response = await engine._pbx_state_handler(
        signed(key, method="GET", path="/pbx/state", body=b"", peer="192.0.2.1")
    )
    assert response.status == 401
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_actual_ari_connect_disconnect_hooks(observer, monkeypatch):
    from src.ari_client import ARIClient
    from tests.test_ari_client_module_inventory import _Session, _WebSocket

    runtime, _, _ = observer
    client = ARIClient(
        "synthetic", "synthetic", "http://asterisk:8088/ari", "synthetic"
    )
    client.http_session = _Session([])
    client.http_session.close = AsyncMock()
    client.pbx_observation = runtime
    monkeypatch.setattr(
        "src.ari_client.websockets.connect", AsyncMock(return_value=_WebSocket())
    )
    await client.connect()
    assert runtime._connection == client._connection_generation
    await runtime.reconcile()
    assert runtime.view()["coverage"]["state"] == "known"
    await client.disconnect()
    assert runtime.view()["coverage"]["state"] == "unknown"


@pytest.mark.asyncio
async def test_actual_listener_tags_at_stream_receipt_and_marks_decode_gap(observer):
    from src.ari_client import ARIClient

    runtime, _, _ = observer
    client = ARIClient(
        "synthetic", "synthetic", "http://asterisk:8088/ari", "synthetic"
    )
    client.pbx_observation = runtime
    client.running = client._connected = client._should_reconnect = True
    client._connection_generation = 7
    runtime.connected(7)
    await runtime.reconcile()

    class Stream:
        async def close(self):
            pass

        async def __aiter__(self):
            yield json.dumps(queue_event())
            runtime.drain()
            assert runtime.view()["queued_callers"] == 1
            yield "{"
            assert runtime.view()["coverage"]["state"] == "unknown"
            client._connection_generation = 8
            runtime.connected(8)
            await runtime.reconcile()
            yield json.dumps(queue_event())  # Still belongs to stream generation 7.
            assert not runtime.queue
            client._should_reconnect = False

    client.websocket = Stream()
    await asyncio.wait_for(client._listen_with_reconnect(), timeout=1)
    assert runtime.view()["coverage"]["state"] == "unknown"


@pytest.mark.asyncio
async def test_signed_read_refuses_body_wrong_path_replay_and_plain_loopback(
    observer, tmp_path
):
    from src.engine import Engine
    from src.core.admin_request_auth import AdminRequestVerifier
    from tests.test_admin_request_auth import signed, publish, NOW
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    runtime, _, fetch = observer
    engine = Engine.__new__(Engine)
    engine.pbx_observation = runtime
    key = Ed25519PrivateKey.generate()
    path = tmp_path / "admin.pub"
    publish(path, key)
    engine._admin_request_verifier = AdminRequestVerifier(path, clock=lambda: NOW)
    for body in (b"{}", b"untrusted"):
        response = await engine._pbx_state_handler(
            signed(key, method="GET", path="/pbx/state", body=body)
        )
        assert response.status == 400
    req = signed(key, method="GET", path="/pbx/state", body=b"")
    assert (await engine._pbx_state_handler(req)).status == 200
    assert (await engine._pbx_state_handler(req)).status == 401
    req = signed(key, method="GET", path="/pbx/state", body=b"")
    req.raw_path = "/health"
    assert (await engine._pbx_state_handler(req)).status == 401
    req = signed(key, method="GET", path="/pbx/state", body=b"")
    req.headers = {}
    assert (await engine._pbx_state_handler(req)).status == 401
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_health_route_stays_separate_from_signed_pbx_read(monkeypatch):
    from src.engine import Engine
    from aiohttp import web

    engine = Engine.__new__(Engine)
    engine.config = SimpleNamespace()
    apps = []

    def runner(app):
        apps.append(app)
        return SimpleNamespace(setup=AsyncMock())

    monkeypatch.setattr(web, "AppRunner", runner)
    monkeypatch.setattr(
        web, "TCPSite", lambda *args: SimpleNamespace(start=AsyncMock())
    )
    await engine._start_health_server()
    routes = {
        route.resource.canonical: route.handler for route in apps[0].router.routes()
    }
    assert routes["/pbx/state"] == engine._pbx_state_handler
    assert routes["/health"] == engine._health_handler
    assert routes["/health"] != routes["/pbx/state"]


@pytest.mark.asyncio
async def test_connect_attempt_invalidates_prior_coverage_before_first_http_await(
    observer, monkeypatch
):
    from src.ari_client import ARIClient
    from tests.test_ari_client_module_inventory import _Session, _WebSocket

    runtime, _, _ = observer
    runtime.connected(1)
    await runtime.reconcile()

    class Session(_Session):
        def get(self, url):
            assert runtime.view()["coverage"]["state"] == "unknown"
            return super().get(url)

    client = ARIClient(
        "synthetic", "synthetic", "http://asterisk:8088/ari", "synthetic"
    )
    client.http_session = Session([])
    client.pbx_observation = runtime
    monkeypatch.setattr(
        "src.ari_client.websockets.connect", AsyncMock(return_value=_WebSocket())
    )
    await client.connect()


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["oversize", "partial", "disconnect"])
async def test_snapshot_failure_never_publishes_partial_inventory(observer, fault):
    runtime, _, fetch = observer
    runtime.connected(1)
    await runtime.reconcile()

    async def read(path):
        if path == "endpoints":
            return [{"technology": "PJSIP", "resource": "synthetic", "state": "online"}]
        if fault == "oversize":
            return [{"id": str(i)} for i in range(501)]
        if fault == "partial":
            raise TimeoutError()
        runtime.disconnected()
        return []

    fetch.side_effect = read
    assert not await runtime.reconcile()
    assert runtime.view()["coverage"]["state"] == "unknown"
    assert not any(e["state"] == "online" for e in runtime.view()["endpoints"])


@pytest.mark.asyncio
async def test_queue_retains_only_bounded_operands_and_copies_received_values(observer):
    runtime, _, _ = observer
    runtime.connected(1)
    await runtime.reconcile()
    event = queue_event()
    event["channel"]["caller"] = {"number": "private-synthetic"}
    event["private"] = "private-synthetic"
    assert runtime.receive(event, 1)
    event["channel"]["id"] = "mutated"
    assert "private-synthetic" not in repr(runtime.queue)
    runtime.drain()
    assert runtime.view()["queues"][0]["channel_id"] == "synthetic-channel"
    event["dialplan_app_data"] = "x" * 1025
    assert not runtime.receive(event, 1)
    assert runtime.view()["coverage"]["state"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", [None, "redirect", "bytes", "count", "shape"])
async def test_actual_inventory_reader_is_bounded_get_only(fault):
    calls = []
    data = {
        None: b"[]",
        "redirect": b"[]",
        "bytes": b" " * (256 * 1024 + 1),
        "count": json.dumps([{}] * 501).encode(),
        "shape": b"{}",
    }[fault]

    async def chunks(size):
        assert size == 16384
        for offset in range(0, len(data), size):
            yield data[offset : offset + size]

    class Response:
        status = 302 if fault == "redirect" else 200
        content = SimpleNamespace(iter_chunked=chunks)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Session:
        closed = False

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return Response()

    runtime = PBXObservation(
        SimpleNamespace(http_session=Session(), http_url="http://synthetic.invalid/ari")
    )
    if fault:
        with pytest.raises(ValueError):
            await runtime._inventory("endpoints")
    else:
        assert await runtime._inventory("endpoints") == []
    assert calls[0][0] == "http://synthetic.invalid/ari/endpoints"
    assert calls[0][1]["allow_redirects"] is False
    assert calls[0][1]["timeout"].total == 3
