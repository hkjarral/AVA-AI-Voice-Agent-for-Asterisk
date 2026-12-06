import hashlib, json
from pathlib import Path
import pytest
from services import update_build_retry as retry


@pytest.fixture(autouse=True)
def synthetic_capacity_probe(monkeypatch):
    # U0 resource and spool checks have their own real adapter tests. This
    # suite controls retry binding without contacting Docker or the host.
    from services import update_preflight
    monkeypatch.setattr(update_preflight, "check", lambda *a, **kw: None)
    monkeypatch.setattr(update_preflight, "preview", lambda *a, **kw: {})


def fixture(tmp_path):
    jobs = tmp_path / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    journal = {
        "version": 1,
        "base_sha": "a" * 40,
        "target_sha": "b" * 40,
        "checkout_sha": "",
        "rebuild": ["ai_engine"],
        "restart": [],
        "running": ["ai_engine"],
        "compose_changed": False,
    }
    raw = json.dumps(journal).encode()
    (jobs.parent / "pending-docker.json").write_bytes(raw)
    binding = {
        "source_job_id": "1" * 32,
        "target_sha": "b" * 40,
        "checkout_sha": "b" * 40,
        "pending_sha256": hashlib.sha256(raw).hexdigest(),
        "services_rebuild": ["ai_engine"],
        "services_restart": [],
    }
    job = {
        "job_id": "1" * 32,
        "type": "update",
        "status": "failed",
        "started_at": "2026-01-01T01:00:00Z",
        "ref": "main",
        "include_ui": False,
        "checkout": True,
        "local_changes": "abort",
        "plan": {"new_sha": "b" * 40},
        "build_failure": {
            **{k: v for k, v in binding.items() if k != "source_job_id"},
            "old_services_healthy": True,
            "settings_match": True,
            "target_on_disk": True,
        },
    }
    (jobs / ("1" * 32 + ".json")).write_text(json.dumps(job))
    return jobs, journal, binding, job


def test_exact_failed_build_available_and_validates(tmp_path):
    jobs, journal, binding, job = fixture(tmp_path)
    view = retry.availability(str(tmp_path), "1" * 32, "b" * 40)
    assert view["available"] is True
    assert view["binding"] == binding
    assert (
        retry.validate(str(tmp_path), retry.RetryBinding(**binding), "b" * 40)["ref"]
        == "main"
    )


@pytest.mark.parametrize(
    "change", ["journal", "head", "newer", "stage", "target", "components", "symlink"]
)
def test_changed_or_unproven_failure_refuses(tmp_path, change):
    jobs, journal, binding, job = fixture(tmp_path)
    head = "b" * 40
    if change == "journal":
        (jobs.parent / "pending-docker.json").write_text("{}")
    elif change == "head":
        head = "c" * 40
    elif change == "newer":
        (jobs / ("2" * 32 + ".json")).write_text(
            json.dumps(
                {
                    "job_id": "2" * 32,
                    "started_at": "2026-01-01T01:00:01Z",
                    "status": "failed",
                }
            )
        )
    elif change == "stage":
        job.pop("build_failure")
    elif change == "target":
        job["build_failure"]["target_sha"] = "c" * 40
    elif change == "components":
        job["build_failure"]["services_rebuild"] = ["admin_ui"]
    elif change == "symlink":
        (jobs.parent / "pending-docker.json").unlink()
        (jobs.parent / "pending-docker.json").symlink_to(jobs / ("1" * 32 + ".json"))
    if change in {"stage", "target", "components"}:
        (jobs / ("1" * 32 + ".json")).write_text(json.dumps(job))
    assert retry.availability(str(tmp_path), "1" * 32, head)["available"] is False
    with pytest.raises(retry.Refusal):
        retry.validate(str(tmp_path), retry.RetryBinding(**binding), head)


def test_client_cannot_replace_reviewed_binding(tmp_path):
    jobs, journal, binding, job = fixture(tmp_path)
    binding["pending_sha256"] = "0" * 64
    with pytest.raises(retry.Refusal):
        retry.validate(str(tmp_path), retry.RetryBinding(**binding), "b" * 40)


def plan_for(binding):
    return {
        "old_sha": binding["checkout_sha"],
        "new_sha": binding["target_sha"],
        "services_rebuild": binding["services_rebuild"],
        "services_restart": binding["services_restart"],
        "dirty": False,
        "would_checkout": False,
        "active_calls_reachable": True,
        "active_calls": 0,
    }


@pytest.mark.parametrize(
    "field,value",
    [
        ("new_sha", "c" * 40),
        ("dirty", True),
        ("active_calls", 1),
        ("active_calls_reachable", False),
        ("services_rebuild", ["admin_ui"]),
    ],
)
def test_preview_must_match_exact_target_and_idle(tmp_path, field, value):
    _, _, binding, _ = fixture(tmp_path)
    plan = plan_for(binding)
    plan[field] = value
    with pytest.raises(retry.Refusal):
        retry.validate_plan(retry.RetryBinding(**binding), plan)


@pytest.mark.asyncio
@pytest.mark.parametrize("launch", ["success", "lost-start-reply", "wrong-image"])
async def test_real_run_request_dispatches_same_binding_once_and_cannot_repeat(
    monkeypatch, tmp_path, launch
):
    from api import system
    from types import SimpleNamespace

    jobs, _, binding, _ = fixture(tmp_path)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        system,
        "_docker_sock_host_path_from_admin_ui_container",
        lambda: "/synthetic.sock",
    )
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "b" * 40)

    async def preview(**kwargs):
        assert kwargs["retry_job_id"] == binding["source_job_id"]
        return system.UpdatePlanResponse(
            plan={
                **plan_for(binding),
                "retry_binding": binding,
                "retry_runner_image": "sha256:" + "e" * 64,
            }
        )

    monkeypatch.setattr(system, "updates_plan", preview)
    launches = []
    starts = []

    removed = []

    def start():
        starts.append(True)
        if launch == "lost-start-reply":
            raise OSError("synthetic lost Docker receipt")

    def create(*args, **kwargs):
        launches.append((args, kwargs))
        return SimpleNamespace(
            attrs={"Image": "sha256:" + ("f" if launch == "wrong-image" else "e") * 64},
            start=start, remove=lambda **kwargs: removed.append(True),
        )

    monkeypatch.setattr(
        system.docker,
        "from_env",
        lambda **kwargs: SimpleNamespace(
            info=lambda: {"ID": "synthetic-daemon"},
            containers=SimpleNamespace(
                create=create,
                run=lambda *a, **kw: pytest.fail("retry must not use auto-pulling run"),
            )
        ),
    )
    body = system.UpdateRunRequest(
        ref="main",
        include_ui=False,
        checkout=False,
        local_changes="abort",
        update_cli_host=False,
        retry=binding,
    )
    if launch == "success":
        result = await system.updates_run(body)
        reserved_id = result.job_id
    else:
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as error:
            await system.updates_run(body)
        assert error.value.status_code == (409 if launch == "wrong-image" else 503)
        reserved_id = next(path.stem for path in jobs.glob("*.json") if path.stem != binding["source_job_id"])
        if launch == "lost-start-reply":
            assert reserved_id in error.value.detail
    assert len(launches) == 1
    assert starts == ([] if launch == "wrong-image" else [True])
    assert removed == ([True] if launch == "wrong-image" else [])
    assert (
        json.loads(launches[0][1]["environment"]["AAVA_UPDATE_RETRY_BINDING"])
        == binding
    )
    reserved = json.loads((jobs / (reserved_id + ".json")).read_text())
    assert reserved["status"] == ("failed" if launch == "wrong-image" else "starting")
    assert reserved["runner_daemon_id"] == "synthetic-daemon"
    assert reserved["retry"] == binding
    with pytest.raises(Exception):
        await system.updates_run(body)
    assert len(launches) == 1


@pytest.mark.asyncio
async def test_moved_ref_refuses_before_helper_build_or_reservation(
    monkeypatch, tmp_path
):
    from api import system
    from fastapi import HTTPException

    jobs, _, binding, _ = fixture(tmp_path)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path)
    )
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "b" * 40)
    monkeypatch.setattr(
        retry,
        "require_remote_target",
        lambda *a: (_ for _ in ()).throw(retry.Refusal("The requested ref moved.")),
    )
    monkeypatch.setattr(
        system,
        "_ensure_updater_image_for_sha",
        lambda *a, **kw: pytest.fail("must not build"),
    )
    with pytest.raises(HTTPException) as e:
        await system.updates_plan(
            ref="main",
            include_ui=False,
            checkout=False,
            local_changes="abort",
            retry_job_id="1" * 32,
        )
    assert e.value.status_code == 409
    assert len(list(jobs.glob("*.json"))) == 1


@pytest.mark.parametrize(
    "kind,admin,status",
    [
        ("user", False, 403),
        ("service", False, 403),
        ("token", True, 403),
        ("user", True, 409),
    ],
)
def test_normal_mounted_policy_requires_admin_before_retry(
    monkeypatch, tmp_path, kind, admin, status
):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from services.route_policy import enforce
    from services.principal import Principal, get_principal
    from api import system

    jobs, _, binding, _ = fixture(tmp_path)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        system,
        "_docker_sock_host_path_from_admin_ui_container",
        lambda: "/synthetic.sock",
    )
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "c" * 40)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(system.router, prefix="/api/system")
    app.dependency_overrides[get_principal] = lambda: Principal(
        kind,
        "synthetic",
        "synthetic",
        frozenset({"config.approve", "config.read"}),
        admin,
    )
    response = TestClient(app).post(
        "/api/system/updates/run",
        json={
            "ref": "main",
            "checkout": False,
            "local_changes": "abort",
            "update_cli_host": False,
            "retry": binding,
        },
    )
    assert response.status_code == status
    assert len(list(jobs.glob("*.json"))) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("runner_supported", [True, False])
async def test_preview_pins_helper_to_failed_sha_and_proves_real_guard(
    monkeypatch, tmp_path, runner_supported
):
    from api import system
    from fastapi import HTTPException

    jobs, _, binding, _ = fixture(tmp_path)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    monkeypatch.setattr(
        system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path)
    )
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "b" * 40)
    monkeypatch.setattr(retry, "require_remote_target", lambda *args: None)
    built = []
    calls = []

    def prepare(*args, **kwargs):
        built.append(kwargs)
        return "pinned:synthetic"

    monkeypatch.setattr(system, "_ensure_updater_image_for_sha", prepare)
    monkeypatch.setattr(
        system, "_pin_retry_runner_image", lambda tag: "sha256:" + "e" * 64
    )

    def run(*args, **kwargs):
        calls.append(kwargs)
        assert kwargs["prepared_image"] == "sha256:" + "e" * 64
        assert kwargs["require_local_image"] is True
        assert json.loads(kwargs["env"]["AAVA_UPDATE_RETRY_BINDING"]) == binding
        if kwargs.get("command"):
            assert kwargs["command"].startswith('cd "$PROJECT_ROOT" &&')
            return (0 if runner_supported else 127), "synthetic"
        return 0, json.dumps(plan_for(binding))

    monkeypatch.setattr(system, "_run_updater_ephemeral", run)

    async def idle():
        return {"reachable": True, "active_calls": 0}

    monkeypatch.setattr(system, "_check_active_calls", idle)
    if runner_supported:
        result = await system.updates_plan(
            ref="main",
            include_ui=False,
            checkout=False,
            local_changes="abort",
            retry_job_id="1" * 32,
        )
        assert result.plan["retry_binding"] == binding
        assert len(calls) == 2
    else:
        with pytest.raises(HTTPException) as e:
            await system.updates_plan(
                ref="main",
                include_ui=False,
                checkout=False,
                local_changes="abort",
                retry_job_id="1" * 32,
            )
        assert e.value.status_code == 409
        assert len(calls) == 1
    assert built == [
        {"require_local_source": True, "source_ref": "b" * 40, "source_sha": "b" * 40}
    ]
    assert len(list(jobs.glob("*.json"))) == 1


def test_runner_pin_uses_local_immutable_id_and_closes_client(monkeypatch):
    from api import system
    from types import SimpleNamespace

    calls = []

    def client(**kwargs):
        assert kwargs == {"timeout": 10}
        return SimpleNamespace(
            images=SimpleNamespace(
                get=lambda tag: SimpleNamespace(id="sha256:" + "e" * 64)
            ),
            close=lambda: calls.append("closed"),
        )

    monkeypatch.setattr(system.docker, "from_env", client)
    assert system._pin_retry_runner_image("mutable:tag") == "sha256:" + "e" * 64
    assert calls == ["closed"]


@pytest.mark.parametrize("case", ["missing", "wrong-image"])
def test_retry_helper_create_never_pulls_and_never_starts_wrong_image(
    monkeypatch, case
):
    from api import system
    from types import SimpleNamespace
    from unittest.mock import Mock

    image = "sha256:" + "e" * 64
    start = Mock()
    pull = Mock()
    run = Mock()

    def create(*args, **kwargs):
        if case == "missing":
            raise system.docker.errors.ImageNotFound("synthetic missing")
        return SimpleNamespace(attrs={"Image": "sha256:" + "f" * 64}, start=start)

    fake = SimpleNamespace(
        containers=SimpleNamespace(
            create=create,
            run=run,
            get=lambda name: SimpleNamespace(remove=lambda **kwargs: None),
        ),
        images=SimpleNamespace(pull=pull),
    )
    monkeypatch.setattr(system.docker, "from_env", lambda: fake)
    monkeypatch.setattr(
        system,
        "_docker_sock_host_path_from_admin_ui_container",
        lambda: "/synthetic.sock",
    )
    with pytest.raises(Exception):
        system._run_updater_ephemeral(
            "/synthetic",
            env={},
            command="true",
            prepared_image=image,
            require_local_image=True,
        )
    start.assert_not_called()
    pull.assert_not_called()
    run.assert_not_called()


def test_retry_stops_after_three_failed_descendants(tmp_path):
    jobs, _, binding, job = fixture(tmp_path)
    from copy import deepcopy

    original_id = job["job_id"]
    for n in range(1, 4):
        child = deepcopy(job)
        child_id = str(n + 2) * 32
        child["job_id"] = child_id
        child["started_at"] = f"2026-01-01T01:0{n}:00Z"
        child["retry"] = {**binding, "source_job_id": original_id}
        (jobs / (child_id + ".json")).write_text(json.dumps(child))
        original_id = child_id
    latest = {**binding, "source_job_id": original_id}
    with pytest.raises(retry.Refusal, match="Three failed"):
        retry.validate(str(tmp_path), retry.RetryBinding(**latest), "b" * 40)


def test_changed_or_unhealthy_runtime_cannot_supply_build_retry(tmp_path):
    jobs, _, binding, job = fixture(tmp_path)
    job["build_failure"]["old_services_healthy"] = False
    (jobs / (job["job_id"] + ".json")).write_text(json.dumps(job))
    assert (
        retry.availability(str(tmp_path), job["job_id"], "b" * 40)["available"] is False
    )


@pytest.fixture(autouse=True)
def _verified_same_major_target(monkeypatch):
    from api import system
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'b' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *a: b'app=FastAPI(version="8.0.0")')
    monkeypatch.setattr(upgrade_prep_gate, 'source_version', lambda *a: '8.0.0')
