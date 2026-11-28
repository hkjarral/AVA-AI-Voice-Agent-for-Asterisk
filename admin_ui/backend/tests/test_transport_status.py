"""GET /api/system/transport-status (B5): saved vs running, version gate, module probe, secret presence."""
import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import system  # noqa: E402

SECRET = "synthetic-media-password-value"


def _ws_config(**overrides):
    section = {"bind_host": "0.0.0.0", "port": 8787, "control_format": "json", "output_pacing": "legacy"}
    section.update(overrides)
    return {"audio_transport": "websocket", "websocket_media": section}


def _ws_health(**overrides):
    ws = {
        "listening": True, "address": ["0.0.0.0", 8787], "requested_control_format": "json",
        "effective_control_format": "json", "output_pacing": "legacy", "asterisk_version": "20.20.1",
        "module_inventory_available": True, "modules_ready": True, "missing_modules": [], "non_running_modules": [],
    }
    ws.update(overrides)
    return {"audio_transport": "websocket", "websocket_media": ws}


@pytest.fixture
def status(monkeypatch):
    env = {"ASTERISK_MEDIA_WS_PASSWORD": SECRET}
    state = {"config": _ws_config(), "health": _ws_health()}
    monkeypatch.setattr(system, "_read_merged_config_dict_for_system", lambda: state["config"])
    monkeypatch.setattr(system, "_dotenv_value", lambda key: env.get(key))

    async def health():
        return state["health"]
    monkeypatch.setattr(system, "_engine_health_payload", health)

    def run():
        return asyncio.run(system.get_transport_status())
    return state, env, run


def test_route_registered_as_get():
    routes = [r for r in system.router.routes if getattr(r, "path", None) == "/transport-status"]
    assert routes and "GET" in routes[0].methods


def test_websocket_all_checks_pass_and_secret_value_never_returned(status):
    _, _, run = status
    body = run()
    assert body["saved"] == {"transport": "websocket", "listener": "0.0.0.0:8787",
                             "control_format": "json", "output_pacing": "legacy"}
    assert body["running"] == {"transport": "websocket", "listener": "0.0.0.0:8787", "listener_bound": True,
                               "control_format": "json", "output_pacing": "legacy"}
    assert body["saved_matches_running"] is True and body["differences"] == []
    assert body["asterisk"] == {"version": "20.20.1", "media_ws_gate": "passed"}
    assert body["modules"]["probe"] == "ok"
    assert "chan_websocket" in body["modules"]["required"]
    assert body["modules"]["found"] == body["modules"]["required"]
    assert body["secret"] == {"env_var": "ASTERISK_MEDIA_WS_PASSWORD", "present_in_saved_env": True}
    assert body["tls_enabled"] is False
    assert SECRET not in str(body)


def test_saved_port_differs_from_running(status):
    state, _, run = status
    state["config"] = _ws_config(port=8790)
    body = run()
    assert body["saved_matches_running"] is False
    assert body["differences"] == [{"field": "listener_port", "saved": "8790", "running": "8787"}]


def test_failing_checks_old_asterisk_missing_module_and_absent_secret(status):
    state, env, run = status
    env.clear()
    state["health"] = _ws_health(asterisk_version="18.0.0", modules_ready=False,
                                 missing_modules=["chan_websocket"], listening=False)
    body = run()
    assert body["asterisk"]["media_ws_gate"] == "failed"
    assert body["modules"]["probe"] == "failed"
    assert "chan_websocket" not in body["modules"]["found"]
    assert body["running"]["listener_bound"] is False
    assert body["secret"]["present_in_saved_env"] is False


def test_engine_unreachable_leaves_running_and_probe_unknown(status):
    state, _, run = status
    state["health"] = None
    body = run()
    assert body["saved"]["transport"] == "websocket"
    assert body["running"] is None and body["saved_matches_running"] is None
    assert body["differences"] == []
    assert body["asterisk"] == {"version": None, "media_ws_gate": "unknown"}
    assert body["modules"] is None


def test_module_inventory_unavailable_is_unknown_not_ok(status):
    state, _, run = status
    state["health"] = _ws_health(module_inventory_available=False, modules_ready=False)
    assert run()["modules"] is None


def test_audiosocket_has_no_websocket_secret_or_modules(status):
    state, _, run = status
    state["config"] = {"audio_transport": "audiosocket", "audiosocket": {"host": "0.0.0.0", "port": 8090}}
    state["health"] = {"audio_transport": "audiosocket",
                       "audiosocket": {"listening": True, "bind_host": "0.0.0.0", "port": 8090},
                       "websocket_media": {"asterisk_version": "20.20.1"}}
    body = run()
    assert body["saved"] == {"transport": "audiosocket", "listener": "0.0.0.0:8090",
                             "control_format": None, "output_pacing": None}
    assert body["running"]["listener"] == "0.0.0.0:8090" and body["running"]["listener_bound"] is True
    assert body["saved_matches_running"] is True
    assert body["modules"] == {"required": [], "found": [], "probe": "not_applicable"}
    assert body["secret"] == {"env_var": None, "present_in_saved_env": False}


def test_running_transport_differs_from_saved(status):
    state, _, run = status
    state["health"] = {"audio_transport": "externalmedia", "rtp_server_running": True,
                       "external_media": {"bind_host": "127.0.0.1", "rtp_port": 18080},
                       "websocket_media": {"asterisk_version": "20.20.1"}}
    body = run()
    assert body["saved_matches_running"] is False
    assert {"field": "transport", "saved": "websocket", "running": "externalmedia"} in body["differences"]
