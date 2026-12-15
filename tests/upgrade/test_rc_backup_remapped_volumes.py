"""Tests for backing up verified remapped Compose volumes after restore (#1027)."""

import hashlib
import json
from pathlib import Path
import sys

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parents[2])
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.upgrade_recovery import backup, common, restore


def _make_git_install(path: Path, sha_seed: str = "commit-1") -> dict:
    """Create a minimal git-like directory structure stubbed via identity."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "docker-compose.yml").write_text("services:\n  admin_ui: {}\n")
    sha = hashlib.sha256(sha_seed.encode()).hexdigest()[:40]
    return {"sha": sha, "branch": "main"}


def _write_private_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _create_restore_record(
    install: Path,
    attempt: str,
    identity: dict,
    *,
    project: str = "ava-proj",
    host: str = "unix:///var/run/docker.sock",
    daemon_id: str = "daemon-1",
    logical: str = "state",
    actual: str | None = None,
    phase: str = "restored",
    result_state: str = "restored",
    writes_performed: bool = True,
    volume_mapping: dict | None = None,
    new_volumes: list | None = None,
    include_result: bool = True,
) -> tuple[Path, str]:
    actual = actual or f"ava-recovery-{attempt}-{logical}"
    work = install.parent / f".ava-restore-{attempt}"
    work.mkdir(mode=0o700, exist_ok=True)
    work.chmod(0o700)
    post = work / "post-upgrade"
    post.mkdir(exist_ok=True)
    transaction = {
        "source_sha": identity["sha"],
        "installation": str(install),
        "preserved_post_upgrade": str(post),
        "post_upgrade_binding": {
            "installation": {
                "path": str(install),
                "project": project,
                "docker_host": host,
                "daemon_id": daemon_id,
            },
            "services": [],
        },
        "phase": phase,
        "new_volumes": [actual] if new_volumes is None else new_volumes,
    }
    _write_private_json(work / "transaction.json", transaction)
    if include_result:
        result = {
            "state": result_state,
            "writes_performed": writes_performed,
            "source_sha": identity["sha"],
            "preserved_post_upgrade": str(post),
            "recovery_directory": str(work),
            "volume_mapping": (
                {logical: actual} if volume_mapping is None else volume_mapping
            ),
        }
        _write_private_json(work / "result.json", result)
    return work, actual


class _VolumeRuntime:
    def __init__(self, inspected: dict):
        self._inspected = inspected

    def docker_json(self, *args):
        assert args[:2] == ("volume", "inspect")
        return [self._inspected]


def _container_with_volume(
    project: str, service: str, actual: str, destination: str = "/state"
) -> dict:
    return {
        "Config": {
            "Labels": {
                "com.docker.compose.project": project,
                "com.docker.compose.service": service,
            }
        },
        "Mounts": [
            {
                "Type": "volume",
                "Name": actual,
                "Destination": destination,
                "RW": True,
            }
        ],
    }


def _compose_config(
    project: str,
    service: str,
    logical: str,
    actual: str,
    destination: str = "/state",
    *,
    external: bool = True,
    extra_vol_keys: dict | None = None,
) -> dict:
    vol_def = {"name": actual, "external": external}
    if extra_vol_keys:
        vol_def.update(extra_vol_keys)
    return {
        "name": project,
        "services": {
            service: {
                "volumes": [
                    {
                        "type": "volume",
                        "source": logical,
                        "target": destination,
                    }
                ]
            }
        },
        "volumes": {logical: vol_def},
    }


def test_standard_compose_volume_still_accepted(tmp_path):
    install = tmp_path / "install"
    identity = _make_git_install(install)
    runtime = _VolumeRuntime(
        {
            "Driver": "local",
            "Options": {},
            "Labels": {
                "com.docker.compose.volume": "state",
                "com.docker.compose.project": "ava-proj",
            },
        }
    )
    container = _container_with_volume("ava-proj", "admin_ui", "ava-proj_state")
    volumes = {}
    backup.inspect_mounts(
        runtime,
        install,
        container,
        volumes,
        "unix:///var/run/docker.sock",
        identity=identity,
        daemon_id="daemon-1",
        project="ava-proj",
    )
    assert volumes == {
        "state": {
            "logical": "state",
            "original_name": "ava-proj_state",
            "archive": "volumes/state.tar",
        }
    }


def test_v801_remapped_recovery_volume_accepted_with_verified_transaction(tmp_path):
    """Volumes created by 8.0.1 only carry ava.recovery=<attempt>."""
    install = tmp_path / "install"
    identity = _make_git_install(install)
    attempt = "abc123_XYZ"
    _, actual = _create_restore_record(install, attempt, identity)
    runtime = _VolumeRuntime(
        {
            "Driver": "local",
            "Options": None,
            "Labels": {"ava.recovery": attempt},
        }
    )
    container = _container_with_volume("ava-proj", "admin_ui", actual)
    config = _compose_config("ava-proj", "admin_ui", "state", actual)
    volumes = {}
    backup.inspect_mounts(
        runtime,
        install,
        container,
        volumes,
        "unix:///var/run/docker.sock",
        identity=identity,
        daemon_id="daemon-1",
        project="ava-proj",
        config=config,
    )
    assert volumes == {
        "state": {
            "logical": "state",
            "original_name": actual,
            "archive": "volumes/state.tar",
        }
    }


def test_refuses_arbitrary_ava_recovery_label_without_restore_record(tmp_path):
    install = tmp_path / "install"
    identity = _make_git_install(install)
    actual = "ava-recovery-forged-state"
    runtime = _VolumeRuntime(
        {
            "Driver": "local",
            "Options": {},
            "Labels": {"ava.recovery": "forged"},
        }
    )
    container = _container_with_volume("ava-proj", "admin_ui", actual)
    config = _compose_config("ava-proj", "admin_ui", "state", actual)
    with pytest.raises(common.Refused, match="Non-local or custom volume storage"):
        backup.inspect_mounts(
            runtime,
            install,
            container,
            {},
            "unix:///var/run/docker.sock",
            identity=identity,
            daemon_id="daemon-1",
            project="ava-proj",
            config=config,
        )


@pytest.mark.parametrize(
    "reason,kwargs",
    [
        ("foreign_project", {"project": "other-proj"}),
        ("foreign_daemon", {"daemon_id": "other-daemon"}),
        ("foreign_host", {"host": "unix:///other/docker.sock"}),
        ("interrupted_phase", {"phase": "starting_services"}),
        ("backed_out_phase", {"phase": "backed_out"}),
        ("failed_result", {"result_state": "failed"}),
        ("no_writes_performed", {"writes_performed": False}),
        ("missing_result", {"include_result": False}),
        ("missing_from_new_volumes", {"new_volumes": []}),
        ("duplicate_volume", {"new_volumes": ["ava-recovery-attempt1-state"] * 2}),
        ("malformed_volume", {"new_volumes": ["ava-recovery-attempt1-state", {}]}),
        ("extra_result_entry", {"volume_mapping": {
            "state": "ava-recovery-attempt1-state", "other": "unrelated"
        }}),
        (
            "ambiguous_mapping",
            {
                "volume_mapping": {
                    "state": "ava-recovery-attempt1-state",
                    "other": "ava-recovery-attempt1-state",
                }
            },
        ),
        (
            "mismatched_logical_mapping",
            {"volume_mapping": {"other": "ava-recovery-attempt1-state"}},
        ),
    ],
)
def test_refuses_invalid_or_incomplete_recovery_evidence(tmp_path, reason, kwargs):
    install = tmp_path / "install"
    identity = _make_git_install(install)
    attempt = "attempt1"
    _, actual = _create_restore_record(install, attempt, identity, **kwargs)
    runtime = _VolumeRuntime(
        {
            "Driver": "local",
            "Options": {},
            "Labels": {"ava.recovery": attempt},
        }
    )
    container = _container_with_volume("ava-proj", "admin_ui", actual)
    config = _compose_config("ava-proj", "admin_ui", "state", actual)
    with pytest.raises(common.Refused, match="Non-local or custom volume storage"):
        backup.inspect_mounts(
            runtime,
            install,
            container,
            {},
            "unix:///var/run/docker.sock",
            identity=identity,
            daemon_id="daemon-1",
            project="ava-proj",
            config=config,
        )


def test_refuses_stale_source_sha_and_tampered_permissions_and_custom_storage(tmp_path):
    install = tmp_path / "install"
    identity = _make_git_install(install, sha_seed="current-sha")
    stale_identity = _make_git_install(install, sha_seed="older-sha")
    attempt = "stale1"
    work, actual = _create_restore_record(install, attempt, stale_identity)
    runtime = _VolumeRuntime(
        {"Driver": "local", "Options": {}, "Labels": {"ava.recovery": attempt}}
    )
    container = _container_with_volume("ava-proj", "admin_ui", actual)
    config = _compose_config("ava-proj", "admin_ui", "state", actual)

    # Stale source_sha refused.
    with pytest.raises(common.Refused):
        backup.inspect_mounts(
            runtime,
            install,
            container,
            {},
            "unix:///var/run/docker.sock",
            identity=identity,
            daemon_id="daemon-1",
            project="ava-proj",
            config=config,
        )

    # Valid record but world-readable directory -> refused.
    work2, actual2 = _create_restore_record(install, "perm1", identity)
    work2.chmod(0o755)
    runtime2 = _VolumeRuntime(
        {"Driver": "local", "Options": {}, "Labels": {"ava.recovery": "perm1"}}
    )
    with pytest.raises(common.Refused):
        backup.inspect_mounts(
            runtime2,
            install,
            _container_with_volume("ava-proj", "admin_ui", actual2),
            {},
            "unix:///var/run/docker.sock",
            identity=identity,
            daemon_id="daemon-1",
            project="ava-proj",
            config=_compose_config("ava-proj", "admin_ui", "state", actual2),
        )

    # Custom driver/options -> refused even with valid restore record.
    _, actual3 = _create_restore_record(install, "custom1", identity)
    runtime3 = _VolumeRuntime(
        {
            "Driver": "nfs",
            "Options": {"device": ":/export"},
            "Labels": {"ava.recovery": "custom1"},
        }
    )
    with pytest.raises(common.Refused):
        backup.inspect_mounts(
            runtime3,
            install,
            _container_with_volume("ava-proj", "admin_ui", actual3),
            {},
            "unix:///var/run/docker.sock",
            identity=identity,
            daemon_id="daemon-1",
            project="ava-proj",
            config=_compose_config("ava-proj", "admin_ui", "state", actual3),
        )


def test_interrupted_restore_refused_then_retry_succeeds(tmp_path):
    install = tmp_path / "install"
    identity = _make_git_install(install)
    # First attempt interrupted before completion.
    _, interrupted_vol = _create_restore_record(
        install,
        "interrupted1",
        identity,
        phase="stopping",
        include_result=False,
    )
    with pytest.raises(common.Refused):
        backup.inspect_mounts(
            _VolumeRuntime(
                {
                    "Driver": "local",
                    "Options": {},
                    "Labels": {"ava.recovery": "interrupted1"},
                }
            ),
            install,
            _container_with_volume("ava-proj", "admin_ui", interrupted_vol),
            {},
            "unix:///var/run/docker.sock",
            identity=identity,
            daemon_id="daemon-1",
            project="ava-proj",
            config=_compose_config("ava-proj", "admin_ui", "state", interrupted_vol),
        )

    # Retry attempt completes cleanly.
    _, retry_vol = _create_restore_record(install, "retry2", identity)
    volumes = {}
    backup.inspect_mounts(
        _VolumeRuntime(
            {"Driver": "local", "Options": {}, "Labels": {"ava.recovery": "retry2"}}
        ),
        install,
        _container_with_volume("ava-proj", "admin_ui", retry_vol),
        volumes,
        "unix:///var/run/docker.sock",
        identity=identity,
        daemon_id="daemon-1",
        project="ava-proj",
        config=_compose_config("ava-proj", "admin_ui", "state", retry_vol),
    )
    assert volumes["state"]["original_name"] == retry_vol


def test_second_restore_updates_override_mapping(tmp_path):
    """Exercise the persistent Compose override independently of Docker data export."""
    install = tmp_path / "install"
    identity = _make_git_install(install)
    attempt1 = "first1"
    _, vol1 = _create_restore_record(install, attempt1, identity)

    # Simulate override written by first restore.
    override_text = restore.persistent_override("", {}, {"state": vol1})
    override_path = install / "docker-compose.override.yml"
    override_path.write_text(override_text, encoding="utf-8")

    # Backup 2 observes the remapped volume and accepts it.
    volumes = {}
    backup.inspect_mounts(
        _VolumeRuntime(
            {"Driver": "local", "Options": {}, "Labels": {"ava.recovery": attempt1}}
        ),
        install,
        _container_with_volume("ava-proj", "admin_ui", vol1),
        volumes,
        "unix:///var/run/docker.sock",
        identity=identity,
        daemon_id="daemon-1",
        project="ava-proj",
        config=_compose_config("ava-proj", "admin_ui", "state", vol1),
    )
    assert volumes["state"]["original_name"] == vol1

    # Second restore splices a new recovery volume into the existing override.
    attempt2 = "second2"
    vol2 = f"ava-recovery-{attempt2}-state"
    override_text2 = restore.persistent_override(
        override_path.read_text(encoding="utf-8"), {}, {"state": vol2}
    )
    parsed = json.loads(override_text2)
    assert parsed["volumes"]["state"] == {"external": True, "name": vol2}


def _make_observe_fixture(
    tmp_path: Path,
    monkeypatch,
    *,
    logical: str,
    actual: str,
    vol_labels: dict,
    external: bool = True,
):
    from test_rc_backup import NativeFixture, installation

    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda _: None)
    runtime = NativeFixture(install)
    runtime.config.setdefault("volumes", {})[logical] = {
        "name": actual,
        "external": external,
    }
    runtime.config["services"]["admin_ui"]["volumes"] = [
        {"type": "volume", "source": logical, "target": "/state"}
    ]
    admin = next(
        c
        for c in runtime.containers
        if c["Config"]["Labels"]["com.docker.compose.service"] == "admin_ui"
    )
    admin["Mounts"].append(
        {"Type": "volume", "Name": actual, "Destination": "/state", "RW": True}
    )

    orig_docker_json = runtime.docker_json

    def docker_json(*args):
        if args[:2] == ("volume", "inspect"):
            return [{"Driver": "local", "Options": {}, "Labels": vol_labels}]
        return orig_docker_json(*args)

    runtime.docker_json = docker_json
    runtime.volume_usage = lambda names: {name: 4096 for name in names}
    return install, runtime


def test_runtime_observe_accepts_verified_restored_external_volume(
    tmp_path, monkeypatch
):
    """Runtime.observe must allow external: true only for a verified restored volume."""
    attempt = "obs1"
    vol = f"ava-recovery-{attempt}-state"
    install, runtime = _make_observe_fixture(
        tmp_path,
        monkeypatch,
        logical="state",
        actual=vol,
        vol_labels={"ava.recovery": attempt},
        external=True,
    )
    identity = common.git_identity(install)
    _create_restore_record(
        install,
        attempt,
        identity,
        project="asterisk-ai-voice-agent",
        host="unix:///synthetic-local.sock",
        daemon_id="synthetic-native-daemon",
        logical="state",
        actual=vol,
    )

    plan = runtime.observe(install)
    assert plan["volumes"] == [
        {"logical": "state", "original_name": vol, "archive": "volumes/state.tar"}
    ]


def test_runtime_observe_still_refuses_unverified_external_volume(
    tmp_path, monkeypatch
):
    """Runtime.observe must continue refusing external volumes that are not verified restores."""
    install, runtime = _make_observe_fixture(
        tmp_path,
        monkeypatch,
        logical="state",
        actual="custom_external_state",
        vol_labels={
            "com.docker.compose.volume": "state",
            "com.docker.compose.project": "asterisk-ai-voice-agent",
        },
        external=True,
    )
    with pytest.raises(common.Refused, match="External volume ownership"):
        runtime.observe(install)


@pytest.mark.parametrize("case", ["binding", "linked", "destination", "foreign_mount"])
def test_observe_rejects_damaged_record_or_unbound_mount(tmp_path, monkeypatch, case):
    attempt = "restore2"
    actual = f"ava-recovery-{attempt}-state"
    install, runtime = _make_observe_fixture(
        tmp_path, monkeypatch, logical="state", actual=actual,
        vol_labels={"ava.recovery": attempt},
    )
    work, _ = _create_restore_record(
        install, attempt, common.git_identity(install),
        project="asterisk-ai-voice-agent", host="unix:///synthetic-local.sock",
        daemon_id="synthetic-native-daemon",
    )
    if case == "binding":
        journal = work / "transaction.json"
        record = json.loads(journal.read_text())
        record["post_upgrade_binding"] = ["invalid"]
        _write_private_json(journal, record)
    elif case == "linked":
        (work / "alias.json").hardlink_to(work / "result.json")
    elif case == "destination":
        next(c for c in runtime.containers if c["Mounts"])["Mounts"][0].pop("Destination")
    else:
        runtime.config["services"]["admin_ui"]["volumes"][0]["source"] = "other"
    with pytest.raises(common.Refused):
        runtime.observe(install)


@pytest.mark.parametrize("invalid_first", [False, True])
def test_shared_recovery_volume_requires_every_mount(tmp_path, monkeypatch, invalid_first):
    project = "asterisk-ai-voice-agent"
    actual = "ava-recovery-shared-state"
    install, runtime = _make_observe_fixture(
        tmp_path, monkeypatch, logical="state", actual=actual,
        vol_labels={
            "ava.recovery": "shared",
            "com.docker.compose.project": project,
            "com.docker.compose.volume": "state",
        },
    )
    _create_restore_record(
        install, "shared", common.git_identity(install), project=project,
        host="unix:///synthetic-local.sock", daemon_id="synthetic-native-daemon",
    )
    engine = next(c for c in runtime.containers
                  if c["Config"]["Labels"]["com.docker.compose.service"] == "ai_engine")
    engine["Mounts"].append(
        {"Type": "volume", "Name": actual, "Destination": "/shared", "RW": True}
    )
    runtime.config["services"]["ai_engine"]["volumes"] = [
        {"type": "volume", "source": "state", "target": "/shared"}
    ]
    assert runtime.observe(install)["volumes"][0]["original_name"] == actual
    service = "admin_ui" if invalid_first else "ai_engine"
    runtime.config["services"][service]["volumes"][0]["target"] = "/unrelated"
    with pytest.raises(common.Refused, match="recovery mount"):
        runtime.observe(install)


def test_two_real_recovery_cycles_with_docker_stubs(tmp_path, monkeypatch):
    """Exercise archive, swap, journal, mapping, restart and subsequent preflight."""
    import tarfile

    from scripts.upgrade_recovery import volumes
    from test_rc_backup import Runtime
    from test_rc_restore import FakeRuntime

    labels = {
        "com.docker.compose.project": "asterisk-ai-voice-agent",
        "com.docker.compose.volume": "state",
    }
    install, native = _make_observe_fixture(
        tmp_path, monkeypatch, logical="state", actual="original", vol_labels=labels,
        external=False,
    )
    directory = tmp_path / "original"
    directory.mkdir()
    mount = next(c["Mounts"][0] for c in native.containers if c["Mounts"])

    class BackupRuntime(Runtime):
        def observe(self, source):
            plan = super().observe(source)
            observed = native.observe(source)
            plan["volumes"] = observed["volumes"]
            for key in ("daemon_id", "docker_host"):
                plan["installation"][key] = observed["installation"][key]
            return plan

        def save_volumes(self, plan, target):
            volumes.save(self, plan, target)

        def volume_inventory(self, volume, helper):
            return {"schema_version": 1, "entries": common.tree_inventory(directory)}

        def volume_export(self, volume, helper, target):
            with tarfile.open(target, "w") as archive:
                archive.add(directory, arcname=".")

    class RestoreRuntime(FakeRuntime):
        def snapshot(self, source, manifest):
            state = engine.observe(source)
            state["tags"] = dict(self.tags)
            return state

        def render_backup(self, *args):
            model = super().render_backup(*args)
            model["services"]["admin_ui"]["volumes"] = native.config["services"]["admin_ui"]["volumes"]
            model["volumes"] = native.config["volumes"]
            return model

        def create_volume(self, name, logical, attempt):
            (tmp_path / name).mkdir()
            self.attempt = attempt

        def restore_volume(self, name, path, image, expected):
            with tarfile.open(path) as archive:
                with archive.extractfile("./record") as stream:
                    (tmp_path / name / "record").write_bytes(stream.read())

        def load_images(self, path):
            assert path.is_file()

        def start(self, state, services):
            self.running = list(services)
            self.images = {row["name"]: self.tags[row["image_name"]] for row in state["services"]}

        def verify(self, state, services):
            assert set(self.running) == {"ai_engine", "admin_ui"}
            assert self.images == {row["name"]: row["image_id"] for row in self.manifest["services"]}

    engine = BackupRuntime(install)
    for value in ("A", "B"):
        target = tmp_path / value
        (directory / "record").write_text(value)
        (install / ".env").write_text(f"STAGE={value}\n")
        prompts = iter(["CALLS BLOCKED AND FINISHED", str(install)])
        manifest = backup.run(install, target, runtime=engine, apply=True,
                              prompt=lambda _: next(prompts), interactive=True)
        assert manifest["volumes"][0]["original_name"] == directory.name
        (directory / "record").write_text("after")
        (install / ".env").write_text("STAGE=after\n")
        adapter = RestoreRuntime(restore, (install, target, manifest, engine.image, engine.image))
        adapter.tags = {row["image_name"]: "sha256:" + "f" * 64 for row in manifest["services"]}
        result = restore.restore(install, target, runtime=adapter, apply=True, confirm=lambda _: True)
        assert result["state"] == "restored"
        assert "local_ai_server" in adapter.images
        adapter.stop(manifest)
        adapter.start(manifest, manifest["prior_running"])
        adapter.verify(manifest, manifest["prior_running"])
        override = json.loads((install / "docker-compose.override.yml").read_text())
        native.config["volumes"] = override["volumes"]
        mount["Name"] = override["volumes"]["state"]["name"]
        labels.clear()
        labels["ava.recovery"] = adapter.attempt
        directory = tmp_path / mount["Name"]
        assert (directory / "record").read_text() == value
        assert (install / ".env").read_text() == f"STAGE={value}\n"
        assert native.observe(install)["volumes"][0]["original_name"] == directory.name
