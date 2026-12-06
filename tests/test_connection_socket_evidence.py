"""Observe only sockets belonging to this engine; healthy idle RTP has no bound media socket."""
from types import SimpleNamespace as NS
import json
from unittest.mock import Mock
import pytest


def test_bound_udp_and_idle_pool_are_distinct_and_value_free():
    from src.core.connection_sockets import engine_evidence
    session = NS(socket=Mock(getsockname=lambda: ("192.0.2.35", 19002)))
    cfg = NS(audio_transport="externalmedia")
    engine = NS(config=cfg, _health_runner=NS(addresses=[("0.0.0.0", 15001)]),
                rtp_server=NS(running=True, port_range=(19000, 19003), sessions={}))
    idle = engine_evidence(engine)
    assert idle["bind_health"] == "all" and idle["ports"]["health"] == (15001, None)
    assert "rtp_listening" not in idle and "bind_rtp" not in idle
    engine.rtp_server.sessions["private-call"] = session
    live = engine_evidence(engine)
    assert live["rtp_listening"] is True and live["bind_rtp"] == "specific"
    assert live["ports"]["rtp"] == (19000, 19003)
    assert "private-call" not in json.dumps(live) and "192.0.2.35" not in json.dumps(live)
    engine.rtp_server.sessions["private-call"].socket.getsockname = lambda: ("192.0.2.35", 27000)
    assert "rtp_listening" not in engine_evidence(engine)


@pytest.mark.asyncio
async def test_real_health_handler_authorizes_before_projecting():
    from src.engine import Engine
    request = NS(query={"section": "connection"})
    engine = NS(_is_request_authorized=lambda request: False, config=NS(audio_transport="audiosocket"))
    assert (await Engine._health_handler(engine, request)).status == 403
    engine._is_request_authorized = lambda request: True
    engine.audio_socket_server = NS(_server=NS(is_serving=lambda:True,
                                      sockets=[Mock(getsockname=lambda: ("127.0.0.1", 8099))]))
    got = json.loads((await Engine._health_handler(engine, request)).text)
    assert got["audiosocket_listening"] is True and got["bind_audiosocket"] == "loopback"
    assert got["ports"]["audiosocket"] == [8099, None]


def test_local_server_releases_only_bound_interface_class_and_port(monkeypatch):
    from pathlib import Path
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "local_ai_server"))
    from status_builder import listener_observation
    assert listener_observation(None) == {}
    listener = NS(sockets=[Mock(getsockname=lambda: ("192.0.2.10", 8768)),
                           Mock(getsockname=lambda: ("::", 8768, 0, 0))])
    assert listener_observation(listener) == {"scope":"all", "port":8768}


def test_connection_endpoint_observes_history_only_after_authorization(monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace
    from unittest.mock import Mock
    from src.core import call_history_mount
    from src.engine import Engine

    observe = Mock(return_value={"state": "missing"})
    monkeypatch.setattr(call_history_mount, "observe", observe)
    request = SimpleNamespace(query={"section": "connection"})
    engine = SimpleNamespace(config=SimpleNamespace(), _is_request_authorized=lambda _: False)
    denied = asyncio.run(Engine._health_handler(engine, request))
    assert denied.status == 403
    observe.assert_not_called()
    engine._is_request_authorized = lambda _: True
    allowed = asyncio.run(Engine._health_handler(engine, request))
    assert json.loads(allowed.body)["call_history_store"] == {"state": "missing"}
    observe.assert_called_once_with()
