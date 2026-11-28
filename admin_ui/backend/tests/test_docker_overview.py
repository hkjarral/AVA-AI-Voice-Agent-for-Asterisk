"""GET /api/system/docker/overview with a fake Docker client. Never touches a real socket."""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import docker
import pytest
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from api import system  # noqa: E402

RELEASE_AT = "2026-11-20T10:00:00Z"
NEVER = "0001-01-01T00:00:00Z"


class FakeImage:
    def __init__(self, created, calls):
        self._created = created
        self._calls = calls
        self.tags = ["ava/ai_engine:latest"]
        self.short_id = "sha256:abc"

    @property
    def attrs(self):
        self._calls.append(("image.attrs", threading.get_ident()))
        return {"Created": self._created}


class FakeContainer:
    def __init__(self, name, calls, *, status="running", health=None, restart_count=0,
                 exit_code=0, oom=False, finished_at=NEVER, image_created="2026-11-25T08:00:00.123456789Z",
                 stats=None, stats_delay=0.0):
        self.id = f"id-{name}"
        self.name = name
        self.status = status
        self._calls = calls
        self._stats = stats
        self._stats_delay = stats_delay
        self.image = FakeImage(image_created, calls)
        state = {
            "Status": status,
            "StartedAt": "2026-11-27T00:00:00.000000000Z",
            "FinishedAt": finished_at,
            "ExitCode": exit_code,
            "OOMKilled": oom,
        }
        if health:
            state["Health"] = {"Status": health, "Log": [{"Output": "secret probe output"}]}
        self.attrs = {
            "State": state,
            "RestartCount": restart_count,
            "Config": {"Env": ["OPENAI_API_KEY=sk-secret"], "Labels": {"com.docker.compose.project": "ava"},
                       "Image": "ava/ai_engine:latest"},
            "Mounts": [{"Source": "/srv/secret", "Destination": "/app"}],
        }

    def stats(self, stream=True):
        self._calls.append(("stats", threading.get_ident()))
        assert stream is False
        if self._stats_delay:
            time.sleep(self._stats_delay)
        return self._stats or {
            "cpu_stats": {"cpu_usage": {"total_usage": 2_000_000}, "system_cpu_usage": 100_000_000, "online_cpus": 4},
            "precpu_stats": {"cpu_usage": {"total_usage": 1_000_000}, "system_cpu_usage": 0},
            "memory_stats": {"usage": 700, "limit": 4000, "stats": {"inactive_file": 100}},
        }


class FakeClient:
    def __init__(self, containers, calls):
        self._calls = calls
        self.containers = SimpleNamespace(list=self._list)
        self._containers = containers

    def _list(self, all=False):
        self._calls.append(("list", threading.get_ident()))
        assert all is True
        return self._containers


@pytest.fixture
def env(monkeypatch):
    calls = []
    state = {"containers": [], "active": {"active_calls": 2, "reachable": True}}

    def from_env():
        calls.append(("from_env", threading.get_ident()))
        return FakeClient(state["containers"], calls)

    async def active_calls():
        return state["active"]

    monkeypatch.setattr(system.docker, "from_env", from_env)
    monkeypatch.setattr(system, "_check_active_calls", active_calls)
    monkeypatch.setattr(system, "_detect_project_version", lambda root: {"version": "v8.0.0", "source": "git"})
    monkeypatch.setattr(system, "_last_successful_update_at", lambda: RELEASE_AT)
    state["calls"] = calls
    return state


def run(env):
    loop_thread = {}

    async def go():
        loop_thread["id"] = threading.get_ident()
        return await system.get_docker_overview()

    result = asyncio.run(go())
    return result, loop_thread["id"]


def by_name(result, name):
    return next(c for c in result["containers"] if c["name"] == name)


def test_route_registered_as_get():
    routes = [r for r in system.router.routes if getattr(r, "path", None) == "/docker/overview"]
    assert routes and "GET" in routes[0].methods


def test_docker_sdk_calls_run_off_the_event_loop(env):
    env["containers"] = [FakeContainer("ai_engine", env["calls"])]
    result, loop_id = run(env)
    kinds = {kind for kind, _ in env["calls"]}
    assert {"from_env", "list", "stats", "image.attrs"} <= kinds
    assert all(thread != loop_id for _, thread in env["calls"])
    assert result["containers"][0]["stats_available"] is True


def test_oom_killed_container_reports_last_exit_and_restart_count(env):
    env["containers"] = [FakeContainer("ai_engine", env["calls"], status="exited", restart_count=3,
                                       exit_code=137, oom=True, finished_at="2026-11-26T23:00:00.5Z")]
    result, _ = run(env)
    c = by_name(result, "ai_engine")
    assert c["state"] == "exited"
    assert c["restart_count"] == 3
    assert c["last_exit"] == {"code": 137, "oom_killed": True, "finished_at": "2026-11-26T23:00:00.5Z"}
    # Not running: no stats call, no uptime.
    assert c["stats_available"] is False
    assert c["cpu_percent"] is None and c["memory_bytes"] is None
    assert c["uptime_seconds"] is None
    assert "stats" not in [kind for kind, _ in env["calls"]]


def test_container_without_healthcheck_has_null_health_and_never_exited(env):
    env["containers"] = [FakeContainer("admin_ui", env["calls"]),
                         FakeContainer("ai_engine", env["calls"], health="healthy")]
    result, _ = run(env)
    assert by_name(result, "admin_ui")["health"] is None
    assert by_name(result, "admin_ui")["last_exit"] is None
    assert by_name(result, "ai_engine")["health"] == "healthy"


def test_running_container_stats_and_uptime(env):
    env["containers"] = [FakeContainer("ai_engine", env["calls"])]
    result, _ = run(env)
    c = by_name(result, "ai_engine")
    assert c["state"] == "running"
    assert c["cpu_percent"] == 4.0  # 1e6 / 1e8 * 4 cpus * 100
    assert c["memory_bytes"] == 600  # usage minus inactive_file
    assert c["memory_limit_bytes"] == 4000
    assert isinstance(c["uptime_seconds"], int) and c["uptime_seconds"] >= 0
    assert c["started_at"] == "2026-11-27T00:00:00.000000000Z"


def test_stats_timeout_marks_stats_unavailable(env, monkeypatch):
    monkeypatch.setattr(system, "_DOCKER_STATS_TIMEOUT_SEC", 0.05)
    env["containers"] = [FakeContainer("slow", env["calls"], stats_delay=0.5),
                         FakeContainer("fast", env["calls"])]
    result, _ = run(env)
    slow = by_name(result, "slow")
    assert slow["stats_available"] is False
    assert slow["cpu_percent"] is None and slow["memory_bytes"] is None
    assert by_name(result, "fast")["stats_available"] is True


def test_engine_unreachable_reports_unknown_calls(env):
    env["active"] = {"active_calls": 0, "reachable": False}
    result, _ = run(env)
    assert result["calls_in_progress"] is None
    assert result["calls_in_progress_known"] is False


def test_engine_reachable_reports_calls(env):
    result, _ = run(env)
    assert result["calls_in_progress"] == 2
    assert result["calls_in_progress_known"] is True


@pytest.mark.parametrize("image_created,expected", [
    ("2026-11-19T09:00:00.000000001Z", True),
    ("2026-11-21T09:00:00Z", False),
    (None, False),
])
def test_image_older_than_release(env, image_created, expected):
    env["containers"] = [FakeContainer("ai_engine", env["calls"], image_created=image_created)]
    result, _ = run(env)
    c = by_name(result, "ai_engine")
    assert c["image_older_than_release"] is expected
    assert c["image_created_at"] == image_created
    assert result["running_release"] == {"version": "8.0.0", "updated_at": RELEASE_AT}


def test_no_release_time_means_never_older(env, monkeypatch):
    monkeypatch.setattr(system, "_last_successful_update_at", lambda: None)
    env["containers"] = [FakeContainer("ai_engine", env["calls"], image_created="2020-01-01T00:00:00Z")]
    result, _ = run(env)
    assert result["running_release"]["updated_at"] is None
    assert by_name(result, "ai_engine")["image_older_than_release"] is False


def test_docker_socket_unavailable_returns_503(env, monkeypatch):
    def broken():
        raise docker.errors.DockerException("socket missing")
    monkeypatch.setattr(system.docker, "from_env", broken)
    with pytest.raises(HTTPException) as exc:
        run(env)
    assert exc.value.status_code == 503
    assert exc.value.detail == "Docker is not reachable from the Admin UI"


def test_host_metrics_failure_returns_null_host(env, monkeypatch):
    def broken():
        raise RuntimeError("psutil failed")
    monkeypatch.setattr(system, "_collect_system_metrics", broken)
    result, _ = run(env)
    assert result["host"] is None


def test_host_metrics_shape_and_sampled_on_loop_thread(env, monkeypatch):
    seen = {}
    real = system._collect_system_metrics

    def spy():
        seen["thread"] = threading.get_ident()
        return real()
    monkeypatch.setattr(system, "_collect_system_metrics", spy)
    result, loop_id = run(env)
    assert seen["thread"] == loop_id
    assert set(result["host"]) == {
        "cpu_percent", "cpu_count", "memory_total_bytes", "memory_used_bytes", "memory_percent",
        "disk_total_bytes", "disk_used_bytes", "disk_free_bytes", "disk_percent",
    }
    assert isinstance(result["sampled_at"], str)


def test_response_never_leaks_env_mounts_or_labels(env):
    env["containers"] = [FakeContainer("ai_engine", env["calls"], health="unhealthy")]
    result, _ = run(env)
    text = json.dumps(result)
    for secret in ("sk-secret", "OPENAI_API_KEY", "com.docker.compose", "/srv/secret", "secret probe output"):
        assert secret not in text
    assert set(result["containers"][0]) == {
        "id", "name", "image", "image_created_at", "image_older_than_release", "state", "health",
        "started_at", "uptime_seconds", "restart_count", "last_exit", "cpu_percent", "memory_bytes",
        "memory_limit_bytes", "stats_available",
    }


def test_last_successful_update_at_reads_newest_success(tmp_path, monkeypatch):
    jobs = tmp_path / ".agent" / "updates" / "jobs"
    jobs.mkdir(parents=True)
    for job_id, status, finished in [
        ("a" * 32, "success", "2026-11-10T00:00:00Z"),
        ("b" * 32, "success", "2026-11-20T00:00:00Z"),
        ("c" * 32, "error", "2026-11-25T00:00:00Z"),
    ]:
        (jobs / f"{job_id}.json").write_text(json.dumps(
            {"job_id": job_id, "status": status, "started_at": finished, "finished_at": finished}))
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(system, "_is_update_job_stale", lambda *a, **k: False)
    assert system._last_successful_update_at() == "2026-11-20T00:00:00Z"
