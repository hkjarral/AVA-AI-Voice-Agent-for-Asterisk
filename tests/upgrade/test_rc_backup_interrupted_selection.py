"""Explicit replacement recovery never grants authority from a container name alone."""

import copy
import hashlib
import json

import pytest

from scripts.upgrade_recovery import backup, common
from tests.upgrade.test_rc_backup import Runtime, installation


class RecreatedRuntime(Runtime):
    def __init__(self, install):
        super().__init__(install)
        self.recreated = False
        self.change = None
        self.busy = False

    def observe(self, install):
        plan = super().observe(install)
        plan["interrupted_backup_binding"] = {
            "installation": copy.deepcopy(plan["installation"]),
            "directory": [install.stat().st_dev, install.stat().st_ino],
            "config_sha256": "a" * 64,
            "runtime_sha256": {row["name"]: "b" * 64 for row in plan["services"]},
            "image_tags": {
                row["image_name"]: row["image_id"] for row in plan["services"]
            },
        }
        if self.recreated:
            for row in plan["services"]:
                row["container_id"] = hashlib.sha256(
                    ("new-" + row["name"]).encode()
                ).hexdigest()
        if self.change:
            self.change(plan)
        return plan

    def prove_interrupted_selection(self, plan):
        self.calls.append("updater-proof")

    def assert_idle(self, plan):
        super().assert_idle(plan)
        if self.busy:
            raise common.Refused("Synthetic active calls")


def record(tmp_path):
    install = installation(tmp_path)
    runtime = RecreatedRuntime(install)
    original = runtime.observe(install)
    value = backup._backup_service_record(original)
    path = common.recovery_lock_path(install)
    common.write_json(path, value)
    selected = hashlib.sha256(path.read_bytes()).hexdigest()
    runtime.recreated = True
    return install, runtime, path, selected


def test_exact_selection_allows_only_equivalent_recreated_services(tmp_path):
    install, runtime, path, selected = record(tmp_path)
    original_bytes = path.read_bytes()
    with pytest.raises(common.Refused, match="interrupted backup"):
        backup.run(install, tmp_path / "copy", runtime=runtime)
    plan = backup.run(
        install, tmp_path / "copy", runtime=runtime, accept_interrupted_backup=selected
    )
    assert plan["dry_run"] and "idle" in runtime.calls
    assert path.read_bytes() == original_bytes and not (tmp_path / "copy").exists()
    runtime.calls.clear()
    prompts = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    result = backup.run(
        install,
        tmp_path / "copy",
        True,
        runtime,
        lambda _: next(prompts),
        True,
        accept_interrupted_backup=selected,
    )
    assert result["complete"] and runtime.calls.count("stop") == 1
    assert runtime.running == {"admin_ui", "ai_engine"}
    assert path.read_bytes() == b""


@pytest.mark.parametrize(
    "fault",
    [
        "wrong_record",
        "source",
        "daemon",
        "project",
        "root",
        "files",
        "env",
        "config",
        "tag",
        "image",
        "state",
        "extra_service",
        "missing_service",
        "volume",
        "runtime",
    ],
)
def test_selection_does_not_authorize_drift_or_foreign_services(tmp_path, fault):
    install, runtime, path, selected = record(tmp_path)
    if fault == "wrong_record":
        selected = "0" * 64
    else:

        def change(plan):
            if fault in {"source", "daemon", "project", "root", "files", "env"}:
                key = {
                    "source": "source_sha",
                    "daemon": "daemon_id",
                    "project": "project",
                    "root": "path",
                    "files": "compose_files",
                    "env": "compose_environment",
                }[fault]
                plan["installation"][key] = "changed"
            elif fault == "config":
                plan["interrupted_backup_binding"]["config_sha256"] = "c" * 64
            elif fault == "tag":
                plan["interrupted_backup_binding"]["image_tags"][
                    "new:latest"
                ] = runtime.image
            elif fault == "runtime":
                plan["interrupted_backup_binding"]["runtime_sha256"]["ai_engine"] = (
                    "c" * 64
                )
            elif fault == "image":
                plan["services"][0]["image_id"] = "sha256:" + "d" * 64
            elif fault == "state":
                plan["services"][0]["running"] = False
            elif fault == "extra_service":
                row = dict(plan["services"][0], name="unknown")
                plan["services"].append(row)
            elif fault == "missing_service":
                plan["services"].pop()
            elif fault == "volume":
                plan["volumes"].append({"logical": "new", "original_name": "foreign"})

        runtime.change = change
    with pytest.raises(common.Refused):
        backup.run(
            install,
            tmp_path / "copy",
            runtime=runtime,
            accept_interrupted_backup=selected,
        )
    assert runtime.calls == [] and not (tmp_path / "copy").exists()


def test_legacy_equal_record_works_but_mismatch_cannot_be_overridden(tmp_path):
    install = installation(tmp_path)
    runtime = RecreatedRuntime(install)
    path = common.recovery_lock_path(install)
    common.write_json(path, backup._service_witness(runtime.observe(install)))
    selected = hashlib.sha256(path.read_bytes()).hexdigest()
    assert backup.run(install, tmp_path / "copy", runtime=runtime)["dry_run"]
    runtime.recreated = True
    with pytest.raises(common.Refused, match="historical"):
        backup.run(
            install,
            tmp_path / "copy",
            runtime=runtime,
            accept_interrupted_backup=selected,
        )


def test_selected_record_is_rechecked_under_locks_and_busy_engine_refuses(tmp_path):
    install, runtime, path, selected = record(tmp_path)
    runtime.busy = True
    with pytest.raises(common.Refused, match="active calls"):
        backup.run(
            install,
            tmp_path / "copy",
            runtime=runtime,
            accept_interrupted_backup=selected,
        )
    runtime.busy = False
    prompts = iter(["CALLS BLOCKED AND FINISHED", str(install)])

    def mutate_during_confirmation(_):
        path.write_text(path.read_text() + " ")
        return next(prompts)

    with pytest.raises(common.Refused):
        backup.run(
            install,
            tmp_path / "copy",
            True,
            runtime,
            mutate_during_confirmation,
            True,
            accept_interrupted_backup=selected,
        )
    assert "stop" not in runtime.calls and not (tmp_path / "copy").exists()


@pytest.mark.parametrize(
    "fault", ["missing", "empty", "malformed", "original", "proof"]
)
def test_selection_needs_an_intact_complete_historical_record(tmp_path, fault):
    install, runtime, path, selected = record(tmp_path)
    if fault == "missing":
        path.unlink()
    elif fault == "empty":
        path.write_bytes(b"")
    else:
        value = json.loads(path.read_text())
        if fault == "malformed":
            path.write_bytes(b"not json")
        elif fault == "original":
            value.pop("original")
            path.write_text(json.dumps(value))
        else:
            value["equivalence"]["proof"].pop("config_sha256")
            path.write_text(json.dumps(value))
        selected = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(common.Refused):
        backup.run(
            install,
            tmp_path / "copy",
            runtime=runtime,
            accept_interrupted_backup=selected,
        )
    assert "stop" not in runtime.calls and not (tmp_path / "copy").exists()


def test_native_configuration_proof_binds_runtime_and_settings_without_values(tmp_path):
    install = installation(tmp_path)
    runtime = RecreatedRuntime(install)
    plan = runtime.observe(install)
    containers = []
    images = []
    for service in plan["services"]:
        containers.append(
            {
                "Id": service["container_id"],
                "Config": {
                    "Hostname": service["container_id"][:12],
                    "Env": ["SYNTHETIC_TOKEN=private-fixture-value"],
                },
                "HostConfig": {"NetworkMode": "none"},
                "Mounts": [],
            }
        )
        images.append({"Id": service["image_id"], "RepoTags": [service["image_name"]]})
    images = [
        {
            "Id": runtime.image,
            "RepoTags": [row["image_name"] for row in plan["services"]],
        }
    ]
    config = {
        "services": {
            "ai_engine": {"environment": {"SYNTHETIC_TOKEN": "private-fixture-value"}}
        }
    }
    proof = backup._interrupted_binding(
        plan, config, containers, common.tree_inventory(install), images
    )
    assert "private-fixture-value" not in json.dumps(proof)
    plan["interrupted_backup_binding"] = proof
    assert backup._replacement_witness(plan) is not None
    changed = copy.deepcopy(containers)
    for row in changed:
        row["Id"] = "f" * 64
        row["Config"]["Hostname"] = "f" * 12
    # An actual recreated set supplies its own new IDs in the plan as well.
    new_plan = copy.deepcopy(plan)
    for service in new_plan["services"]:
        service["container_id"] = "f" * 64
    # One service avoids deliberately ambiguous duplicate IDs in this fixture.
    new_plan["services"] = new_plan["services"][:1]
    new_plan["interrupted_backup_binding"] = backup._interrupted_binding(
        new_plan, config, changed[:1], common.tree_inventory(install), images
    )
    assert (
        new_plan["interrupted_backup_binding"]["runtime_sha256"][
            new_plan["services"][0]["name"]
        ]
        == proof["runtime_sha256"][new_plan["services"][0]["name"]]
    )
    (install / ".env").write_text("SYNTHETIC_ONLY=changed\n")
    changed_proof = backup._interrupted_binding(
        plan, config, containers, common.tree_inventory(install), images
    )
    assert changed_proof["config_sha256"] != proof["config_sha256"]
    containers[0]["HostConfig"]["NetworkMode"] = "host"
    changed_proof = backup._interrupted_binding(
        plan, config, containers, common.tree_inventory(install), images
    )
    assert changed_proof["runtime_sha256"] != proof["runtime_sha256"]


@pytest.mark.parametrize("runner_state", ["running", "exited", "created"])
def test_shared_proof_refuses_updater_even_without_a_selected_job(
    tmp_path, runner_state
):
    row = {
        "Id": "a" * 64,
        "Name": "/aava-update-fixture",
        "Config": {"Env": ["PROJECT_ROOT=" + str(tmp_path)]},
        "State": {"Status": runner_state},
        "Mounts": [],
    }

    def docker(*args):
        if args[0] == "info":
            return json.dumps({"ID": "fixture-daemon"}).encode()
        if args[0] == "ps":
            return row["Id"].encode()
        assert args == ("inspect", row["Id"])
        return json.dumps([row]).encode()

    with pytest.raises(common.Refused, match="updater"):
        common.prove_no_updaters(docker, tmp_path, "fixture-daemon")


def test_selected_apply_rechecks_equivalence_and_idle_with_both_leases_held(tmp_path):
    import fcntl

    install, runtime, path, selected = record(tmp_path)
    observations = []
    original_proof = runtime.prove_interrupted_selection

    def proof(plan):
        held = []
        for name in ["control.lock", "update.lock"]:
            lease = install / ".agent/updates" / name
            if not lease.exists():
                held.append(False)
                continue
            with lease.open("rb") as stream:
                try:
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(True)
                else:
                    fcntl.flock(stream, fcntl.LOCK_UN)
                    held.append(False)
        observations.append(held)
        original_proof(plan)

    runtime.prove_interrupted_selection = proof
    prompts = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    backup.run(
        install,
        tmp_path / "copy",
        True,
        runtime,
        lambda _: next(prompts),
        True,
        accept_interrupted_backup=selected,
    )
    assert observations == [[False, False], [True, True]]


def test_active_update_blocks_selection_without_erasing_any_record(tmp_path):
    install, runtime, path, selected = record(tmp_path)
    jobs = install / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    (jobs / ("a" * 32 + ".json")).write_text(json.dumps({"status": "running"}))
    before = path.read_bytes()
    with pytest.raises(common.Refused, match="update"):
        backup.run(
            install,
            tmp_path / "copy",
            runtime=runtime,
            accept_interrupted_backup=selected,
        )
    assert path.read_bytes() == before and "stop" not in runtime.calls


def test_explicit_cli_selection_is_forwarded_without_changing_default_callers(
    monkeypatch, tmp_path
):
    calls = []

    def run(*args, **kwargs):
        calls.append(kwargs)
        return {"dry_run": True}

    monkeypatch.setattr(backup, "run", run)
    base = ["--install", str(tmp_path / "install"), "--backup", str(tmp_path / "copy")]
    assert backup.main(base) == 0
    assert calls[-1] == {"apply": False}
    assert backup.main(base + ["--accept-interrupted-backup", "a" * 64]) == 0
    assert calls[-1] == {"apply": False, "accept_interrupted_backup": "a" * 64}
