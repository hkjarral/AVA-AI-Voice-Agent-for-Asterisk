"""Restart actions exercise only isolated probes and mocked Admin execution."""
import sys
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from services import chat_service_restart as restart
from services.chat_action_dispatch import Defer, Refuse


@pytest.fixture(autouse=True)
def private_state(tmp_path, monkeypatch):
    path = tmp_path / "restart-private"
    path.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(path))


@pytest.fixture
def bound(monkeypatch):
    monkeypatch.setattr(restart, "_container", lambda service: {
        "id": "prior", "started": "2026-11-24T10:00:00Z", "running": True, "healthy": True})
    monkeypatch.setattr(restart, "_calls", lambda: {"active_calls": 0})
    return restart.prepare(None, restart.RestartInput(service="admin_ui"))


@pytest.mark.parametrize("service", ["ai_engine", "admin_ui", "local_ai_server"])
def test_all_services_wait_for_calls(monkeypatch, bound, service):
    value = bound.model_copy(update={"service": service})
    monkeypatch.setattr(restart, "_calls", lambda: {"active_calls": 1})
    assert isinstance(restart.precheck(None, value), Defer)


@pytest.mark.parametrize("stats", [None, {}, {"active_calls": False}, {"active_calls": -1},
                                   {"active_calls": 0, "reachable": False}, {"active_calls": 0, "error": "unavailable"},
                                   {"active_calls": 0, "active_sessions": 1}])
def test_unknown_or_inconsistent_counts_refuse(monkeypatch, bound, stats):
    monkeypatch.setattr(restart, "_calls", lambda: stats)
    assert isinstance(restart.precheck(None, bound), Refuse)


def test_changed_container_refuses(monkeypatch, bound):
    monkeypatch.setattr(restart, "_container", lambda service: {
        "id": "replacement", "started": bound.started, "running": True, "healthy": True})
    assert isinstance(restart.precheck(None, bound), Refuse)


def test_observe_requires_new_start_and_health(monkeypatch, bound):
    assert restart.observe(bound) is None
    state = {"id": "prior", "started": "2026-11-24T10:01:00Z", "running": True, "healthy": False}
    monkeypatch.setattr(restart, "_container", lambda service: state)
    monkeypatch.setattr(restart, "_ready", lambda service, state: state["healthy"])
    assert restart.observe(bound) is None
    state["healthy"] = True
    assert "verified" in restart.observe(bound).lower()


def test_execute_uses_admin_route_unforced(monkeypatch, bound):
    from api import system
    from services.chat_action_dispatch import AwaitingEvidence
    route = Mock(return_value={"status": "success"})
    monkeypatch.setattr(system, "_restart_via_sdk", route)
    assert isinstance(restart.execute(None, bound), AwaitingEvidence)
    assert route.call_args.args == ("admin_ui",)
    assert route.call_args.kwargs["expected_identity"] == (bound.container_id, bound.started)
    route.call_args.kwargs["before_restart"]()


def test_busy_execute_never_reaches_route(monkeypatch, bound):
    from api import system
    route = Mock()
    monkeypatch.setattr(system, "_restart_via_sdk", route)
    monkeypatch.setattr(restart, "_calls", lambda: {"active_calls": 2})
    result = restart.execute(None, bound)
    assert isinstance(result, Refuse)
    assert "nothing was restarted" in result.text.lower() and "active calls" in result.text.lower()
    route.assert_not_called()


def test_untrusted_container_identity_is_rejected():
    with pytest.raises(ValueError):
        restart.RestartInput(service="admin_ui", container_id="attacker")


def test_admin_scheduling_survives_dispatch_loop_close(monkeypatch):
    from api import system
    from unittest.mock import MagicMock
    timers = []

    class Timer:
        def __init__(self, delay, callback):
            self.callback = callback
            self.daemon = False
            timers.append(self)

        def start(self):
            pass

    docker = MagicMock()
    monkeypatch.setattr(system.threading, "Timer", Timer)
    monkeypatch.setattr(system, "docker", docker)
    result = asyncio.run(system.restart_container("admin_ui"))
    assert result["status"] == "success"
    docker.from_env.assert_not_called()
    assert timers[0].daemon
    # Dispatch's temporary event loop has already closed. This is a mocked
    # callback only: no thread, Docker connection or actual restart is created.
    timers[0].callback()
    docker.from_env.assert_called_once_with(timeout=15)
    docker.from_env.return_value.containers.get.return_value.restart.assert_called_once_with(timeout=10)


def test_shared_sdk_refuses_changed_identity(monkeypatch):
    from api import system
    from unittest.mock import MagicMock
    docker = MagicMock()
    container = docker.from_env.return_value.containers.get.return_value
    container.id = "replaced"
    container.attrs = {"State": {"StartedAt": "new", "Running": True}}
    monkeypatch.setattr(system, "docker", docker)
    with pytest.raises(ValueError):
        system._restart_via_sdk("ai_engine", expected_identity=("prior", "old"))
    container.restart.assert_not_called()


def test_admin_rechecks_idle_in_delayed_callback(monkeypatch, bound):
    from api import system
    from unittest.mock import MagicMock
    timers = []
    class Timer:
        def __init__(self, delay, callback):
            timers.append(callback)
        def start(self):
            pass
    docker = MagicMock()
    containers = [docker.from_env.return_value.containers.get.return_value,
                  docker.from_env.return_value.__enter__.return_value.containers.get.return_value]
    for container in containers:
        container.id = bound.container_id
        container.attrs = {"State": {"StartedAt": bound.started, "Running": True}}
    monkeypatch.setattr(system, "docker", docker)
    monkeypatch.setattr(system.threading, "Timer", Timer)
    refusals = []
    restart.execute(None, bound, on_refusal=refusals.append)
    monkeypatch.setattr(restart, "_calls", lambda: {"active_calls": 1})
    timers[0]()
    assert len(refusals) == 1 and "nothing was restarted" in refusals[0].lower()
    for container in containers:
        container.restart.assert_not_called()


def test_prepare_reports_unknown_telemetry(monkeypatch, bound):
    monkeypatch.setattr(restart, "_calls", lambda: None)
    assert isinstance(restart.prepare(None, restart.RestartInput(service="admin_ui")), Refuse)


def test_two_admin_intents_cannot_queue_or_dispatch_same_incarnation(monkeypatch, bound):
    from api import system
    from unittest.mock import MagicMock
    callbacks = []
    class Timer:
        def __init__(self, delay, callback):
            callbacks.append(callback)
        def start(self):
            pass
    docker = MagicMock()
    containers = [docker.from_env.return_value.containers.get.return_value,
                  docker.from_env.return_value.__enter__.return_value.containers.get.return_value]
    for container in containers:
        container.id = bound.container_id
        container.attrs = {"State": {"StartedAt": bound.started, "Running": True}}
    monkeypatch.setattr(system, "docker", docker)
    monkeypatch.setattr(system.threading, "Timer", Timer)
    args = {"expected_identity": (bound.container_id, bound.started)}
    system._restart_via_sdk("admin_ui", **args)
    with pytest.raises(system.RestartRefused, match="already in progress"):
        system._restart_via_sdk("admin_ui", **args)
    assert len(callbacks) == 1
    callbacks[0]()
    containers[0].restart.assert_called_once_with(timeout=10)
    # Even if a stale Docker inspection repeats the old identity, the durable
    # dispatch marker prevents another intent from issuing that restart again.
    with pytest.raises(ValueError, match="already"):
        system._restart_via_sdk("admin_ui", **args)
    assert len(callbacks) == 1


@pytest.mark.parametrize("failure,expected", [("inspect", Refuse), ("dispatch", RuntimeError)])
def test_restart_only_claims_refusal_before_docker_command(monkeypatch, bound, failure, expected):
    from api import system
    from unittest.mock import MagicMock
    value = bound.model_copy(update={"service": "local_ai_server"})
    client = MagicMock()
    container = client.containers.get.return_value
    container.id = value.container_id
    container.attrs = {"State": {"StartedAt": value.started, "Running": True}}
    failing = container.reload if failure == "inspect" else container.restart
    failing.side_effect = RuntimeError("synthetic Docker transport failure")
    monkeypatch.setattr(system.docker, "from_env", lambda **kwargs: client)
    if expected is Refuse:
        result = restart.execute(None, value)
        assert isinstance(result, Refuse) and "nothing was restarted" in result.text.lower()
        container.restart.assert_not_called()
    else:
        # The dispatcher persists unknown when the transport may have accepted it.
        with pytest.raises(expected):
            restart.execute(None, value)
        container.restart.assert_called_once()


class _PlainDockerClient:
    """docker 7.x: DockerClient is not a context manager; the lookup must not rely on one."""

    def __init__(self):
        self.closed = False
        container = Mock(id="abc123", attrs={"State": {"Running": True, "StartedAt": "2026-11-24T10:00:00.123456789Z"}})
        self.containers = Mock(get=Mock(return_value=container))

    def close(self):
        self.closed = True


def test_container_lookup_works_with_a_plain_docker_client(monkeypatch):
    client = _PlainDockerClient()
    monkeypatch.setattr(restart, "docker", Mock(from_env=Mock(return_value=client)))
    state = restart._container("admin_ui")
    assert state["id"] == "abc123" and state["running"] is True and state["started"].endswith("Z")
    assert client.closed


def test_docker_client_is_never_used_as_a_context_manager():
    backend = Path(__file__).resolve().parents[2]
    offenders = [
        str(path.relative_to(backend))
        for folder in ("api", "services")
        for path in (backend / folder).rglob("*.py")
        if "with docker.from_env" in path.read_text()
    ]
    assert offenders == []


@pytest.mark.parametrize("port", [None, "4010"])
def test_admin_readiness_probes_the_port_the_server_listens_on(monkeypatch, port):
    if port:
        monkeypatch.setenv("UVICORN_PORT", port)
    else:
        monkeypatch.delenv("UVICORN_PORT", raising=False)
    seen = []

    class Client:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url):
            seen.append(url)
            return Mock(status_code=200, json=lambda: {"status": "healthy"})

    monkeypatch.setattr(restart.httpx, "Client", Client)
    assert restart._ready("admin_ui", {"health_present": False}) is True
    assert seen == [f"http://127.0.0.1:{port or '3003'}/health"]
