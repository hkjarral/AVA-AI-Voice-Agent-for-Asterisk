"""The consented host network fix job: helper launch shape, job state and the API."""
import json
import time

import pytest

from services import host_network_check as hnc, host_network_fix as fix


class FakeContainers:
    def __init__(self, error=None):
        self.error, self.runs, self.removed = error, [], []

    def run(self, image, **kwargs):
        if self.error:
            raise self.error
        self.runs.append((image, kwargs))

    def get(self, name):
        removed = self.removed
        return type("C", (), {"remove": lambda self, force: removed.append(name)})()


class FakeClient:
    def __init__(self, error=None):
        self.containers = FakeContainers(error)


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "fixture-project")
    monkeypatch.setattr(hnc, "_host_root", lambda: "/srv/ava")
    return tmp_path


def test_start_runs_the_versioned_script_on_the_host_through_the_helper_image(project):
    client = FakeClient()
    started = fix.start("ava-bot", client=client, image="aava-updater:fixture")
    job = started["job_id"]
    image, kwargs = client.containers.runs[0]
    assert image == "aava-updater:fixture" and started["status"] == "starting"
    assert kwargs["privileged"] is True and kwargs["pid_mode"] == "host" and kwargs["detach"] is True
    assert kwargs["command"] == ['exec nsenter -t 1 -m -u -i -n -p -- bash "$PROJECT_ROOT/scripts/host-network-fix.sh" --job "$AAVA_JOB_ID"']
    assert kwargs["environment"]["PROJECT_ROOT"] == "/srv/ava" and kwargs["environment"]["AAVA_JOB_ID"] == job
    assert kwargs["environment"]["COMPOSE_PROJECT_NAME"] == "fixture-project"
    assert "volumes" not in kwargs  # the script runs in the host's own namespaces
    assert json.loads((project / ".agent/host-network" / f"{job}.json").read_text())["status"] == "starting"


def test_only_one_fix_runs_at_a_time_and_stale_jobs_do_not_block(project):
    fix.start("ava-bot", client=FakeClient(), image="img")
    with pytest.raises(fix.Busy):
        fix.start("ava-bot", client=FakeClient(), image="img")
    for path in (project / ".agent/host-network").glob("*.json"):
        value = json.loads(path.read_text())
        path.write_text(json.dumps({**value, "started_at": time.time() - fix.STALE_AFTER - 1}))
    assert fix.start("ava-bot", client=FakeClient(), image="img")["status"] == "starting"


def test_helper_that_cannot_start_returns_the_fallback_command(project):
    with pytest.raises(fix.HelperUnavailable) as raised:
        fix.start("ava-bot", client=FakeClient(RuntimeError("no such image")), image="img")
    assert raised.value.fallback_command == "cd /srv/ava && sudo bash scripts/host-network-fix.sh"
    # The failed attempt does not block the next one.
    assert fix.start("ava-bot", client=FakeClient(), image="img")["status"] == "starting"


def test_status_reads_the_job_log_redacts_and_removes_the_finished_helper(project):
    client = FakeClient()
    job = fix.start("ava-bot", client=client, image="img")["job_id"]
    directory = project / ".agent/host-network"
    (directory / f"{job}.log").write_text("[host-network] Step 1/4: FreePBX firewall\ntoken=abcdefsecret\n")
    running = fix.status(job, client=client)
    assert running["status"] == "starting" and client.containers.removed == []
    (directory / f"{job}.json").write_text(json.dumps({"status": "succeeded", "exit": 0}))
    done = fix.status(job, client=client)
    assert done["status"] == "succeeded" and done["log"][0].endswith("FreePBX firewall")
    assert "abcdefsecret" not in "\n".join(done["log"])
    assert client.containers.removed == [f"aava-host-network-{job}"]


def test_status_rejects_unknown_and_malformed_jobs():
    with pytest.raises(ValueError):
        fix.status("../../etc/passwd")
    with pytest.raises(LookupError):
        fix.status("0123456789abcdef")


def test_api_requires_confirmation_and_maps_failures(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api import host_network

    app = FastAPI()
    app.include_router(host_network.router, prefix="/api/system")
    http = TestClient(app)
    monkeypatch.setattr(host_network.host_network_check, "check", lambda profile, use_cache: {"profile": profile, "ok": True})
    assert http.get("/api/system/host-network?profile=ava-bot").json() == {"profile": "ava-bot", "ok": True}
    assert http.get("/api/system/host-network?profile=other").status_code == 422
    assert http.post("/api/system/host-network/fix", json={"profile": "ava-bot"}).status_code == 422
    assert http.post("/api/system/host-network/fix", json={"profile": "ava-bot", "confirm": False}).status_code == 422

    def unavailable(profile):
        raise fix.HelperUnavailable("cd /srv/ava && sudo bash scripts/host-network-fix.sh")
    monkeypatch.setattr(host_network.host_network_fix, "start", unavailable)
    response = http.post("/api/system/host-network/fix", json={"profile": "ava-bot", "confirm": True})
    assert response.status_code == 503
    assert response.json()["detail"]["fallback_command"] == "cd /srv/ava && sudo bash scripts/host-network-fix.sh"

    def busy(profile):
        raise fix.Busy()
    monkeypatch.setattr(host_network.host_network_fix, "start", busy)
    assert http.post("/api/system/host-network/fix", json={"confirm": True}).status_code == 409
    assert http.get("/api/system/host-network/fix/not-a-job").status_code == 404


def test_routes_declare_admin_and_session_approval_policies():
    from api import host_network
    from services.route_policy import ADMIN, SESSION_APPROVAL, policy_of
    policies = {route.path: policy_of(route) for route in host_network.router.routes}
    assert policies["/host-network"] == ADMIN
    assert policies["/host-network/fix"] == SESSION_APPROVAL
    assert policies["/host-network/fix/{job_id}"] == ADMIN
