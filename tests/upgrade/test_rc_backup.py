"""Offline contracts for the standalone, stopped-install recovery-copy tool."""

import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess

import pytest

from scripts.upgrade_recovery import common, backup


def test_paths_refuse_relative_overlap_symlinks_and_existing_backup(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    target = tmp_path / "backup"
    assert common.checked_paths(str(install), str(target)) == (install, target)
    for a, b in [
        ("relative", str(target)),
        (str(install), str(install / "copy")),
        (str(install), str(tmp_path)),
        (str(install), str(install)),
    ]:
        with pytest.raises(common.Refused):
            common.checked_paths(a, b)
    target.mkdir()
    with pytest.raises(common.Refused):
        common.checked_paths(str(install), str(target))
    target.rmdir()
    alias = tmp_path / "alias"
    alias.symlink_to(install, target_is_directory=True)
    with pytest.raises(common.Refused):
        common.checked_paths(str(alias), str(target))


def test_inventory_covers_hidden_private_files_modes_links_and_sqlite_sidecars(
    tmp_path,
):
    root = tmp_path / "install"
    root.mkdir(mode=0o700)
    (root / ".env").write_text("SYNTHETIC_ONLY=yes\n")
    (root / ".env").chmod(0o600)
    (root / "data").mkdir(mode=0o750)
    (root / "data/calls.db-wal").write_bytes(b"invented sidecar")
    (root / "data/calls.db-shm").write_bytes(b"invented sidecar")
    (root / "link").symlink_to(".env")
    entries = common.tree_inventory(root)
    by_path = {x["path"]: x for x in entries}
    assert {".env", "data", "data/calls.db-wal", "data/calls.db-shm", "link"} <= set(
        by_path
    )
    assert by_path[".env"]["mode"] == 0o600
    assert by_path["link"]["target"] == ".env"
    assert (
        by_path["data/calls.db-wal"]["sha256"]
        == hashlib.sha256(b"invented sidecar").hexdigest()
    )
    common.verify_tree(root, entries)
    (root / ".env").write_text("changed")
    with pytest.raises(common.Refused):
        common.verify_tree(root, entries)


def test_local_git_validation_preserves_private_changes_and_rejects_shared_metadata(
    tmp_path,
):
    install = tmp_path / "install"
    install.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=install, check=True)
    subprocess.run(["git", "config", "user.name", "Synthetic"], cwd=install, check=True)
    subprocess.run(
        ["git", "config", "user.email", "synthetic@example.invalid"],
        cwd=install,
        check=True,
    )
    (install / "tracked").write_text("base")
    subprocess.run(["git", "add", "."], cwd=install, check=True)
    subprocess.run(["git", "commit", "-qm", "synthetic"], cwd=install, check=True)
    (install / "tracked").write_text("local synthetic edit")
    before = (install / "tracked").read_bytes()
    result = common.git_identity(install)
    assert len(result["sha"]) == 40 and result["branch"]
    assert (install / "tracked").read_bytes() == before
    (install / ".git/objects/info/alternates").write_text("/outside/not-allowed")
    with pytest.raises(common.Refused):
        common.git_identity(install)


def test_invalid_sqlite_is_refused_without_mutating_original(tmp_path):
    root = tmp_path / "copy"
    root.mkdir()
    db = root / "history.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE facts(value)")
        conn.execute("INSERT INTO facts VALUES('synthetic')")
    before = common.tree_inventory(root)
    checked = common.check_sqlite(root)
    assert checked == [{"path": "history.db", "integrity": "ok"}]
    assert common.tree_inventory(root) == before
    db.write_bytes(b"SQLite format 3\x00broken")
    with pytest.raises(common.Refused):
        common.check_sqlite(root)


def test_launcher_refuses_stdin_and_is_standalone(tmp_path):
    launcher = Path(__file__).resolve().parents[2] / "scripts/ava-upgrade-backup.sh"
    result = subprocess.run(["bash"], input=launcher.read_bytes(), capture_output=True)
    assert result.returncode != 0
    assert b"file" in result.stderr.lower() or b"standalone" in result.stderr.lower()


class Runtime:
    """A local fixture observation/mutation adapter; never a Docker connection."""

    def __init__(self, install, fail_copy=False, refuse_stopped=False):
        self.install = install
        self.calls = []
        self.fail_copy = fail_copy
        self.refuse_stopped = refuse_stopped
        self.running = {"admin_ui", "ai_engine"}
        self.config_bytes = b'{"rootfs":{"type":"layers","diff_ids":[]}}'
        self.image = "sha256:" + hashlib.sha256(self.config_bytes).hexdigest()

    def observe(self, install):
        assert install == self.install
        return {
            "schema_version": 1,
            "installation": {
                "path": str(install),
                "source_sha": common.git_identity(install)["sha"],
                "branch": common.git_identity(install)["branch"],
                "project": "asterisk-ai-voice-agent",
                "compose_files": ["docker-compose.yml"],
                "compose_environment": {},
                "docker_host": "unix:///synthetic.sock",
                "daemon_id": "synthetic-local",
            },
            "services": [
                {
                    "name": name,
                    "container_id": hashlib.sha256(name.encode()).hexdigest(),
                    "image_id": self.image,
                    "image_name": "synthetic-" + name + ":latest",
                    "running": name in self.running,
                }
                for name in ["admin_ui", "ai_engine", "local_ai_server"]
            ],
            "volumes": [],
            "helper_image_id": self.image,
            "prior_running": ["admin_ui", "ai_engine"],
            "source_copy": "install",
            "image_archive": "images.tar",
            "inventory": "inventory.json",
        }

    def assert_idle(self, plan):
        self.calls.append("idle")

    def stop(self, plan):
        self.calls.append("stop")
        self.running.clear()

    def verify_stopped(self, plan):
        self.calls.append("verify_stopped")
        if self.refuse_stopped:
            raise common.Refused("Still running")
        assert not self.running

    def copy_install(self, source, target):
        self.calls.append("copy")
        if self.fail_copy:
            raise common.Refused("Synthetic disk failure")
        import shutil

        shutil.copytree(source, target, symlinks=True, copy_function=shutil.copy2)

    def save_images(self, plan, target):
        self.calls.append("images")
        import io
        import tarfile

        manifest = json.dumps(
            [{"Config": "config.json", "RepoTags": None, "Layers": []}]
        ).encode()
        with tarfile.open(target, "w") as archive:
            for name, content in [
                ("config.json", self.config_bytes),
                ("manifest.json", manifest),
            ]:
                member = tarfile.TarInfo(name)
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))

    def save_volumes(self, plan, target):
        self.calls.append("volumes")
        assert not plan["volumes"]

    def resume(self, plan):
        self.calls.append("resume")
        self.running = set(plan["prior_running"])

    def verify_resumed(self, plan):
        self.calls.append("verify_resumed")
        assert self.running == set(plan["prior_running"])


def installation(tmp_path):
    install = tmp_path / "install"
    install.mkdir(mode=0o700)
    (install / ".env").write_text("SYNTHETIC_ONLY=yes\n")
    (install / "docker-compose.yml").write_text("services: {}\n")
    (install / "data").mkdir()
    with sqlite3.connect(install / "data/history.db") as db:
        db.execute("CREATE TABLE facts(value)")
        db.execute("INSERT INTO facts VALUES('synthetic')")
    subprocess.run(["git", "init", "-q"], cwd=install, check=True)
    subprocess.run(["git", "config", "user.name", "Synthetic"], cwd=install, check=True)
    subprocess.run(
        ["git", "config", "user.email", "synthetic@example.invalid"],
        cwd=install,
        check=True,
    )
    subprocess.run(["git", "add", "."], cwd=install, check=True)
    subprocess.run(["git", "commit", "-qm", "synthetic"], cwd=install, check=True)
    return install


def test_dry_run_creates_no_backup_or_mutations(tmp_path):
    install = installation(tmp_path)
    target = tmp_path / "backup"
    runtime = Runtime(install)
    before = common.tree_inventory(tmp_path)
    result = backup.run(str(install), str(target), runtime=runtime)
    assert result["dry_run"] is True
    assert common.tree_inventory(tmp_path) == before
    assert runtime.calls == []
    assert not target.exists()


def test_apply_needs_interactive_routing_and_exact_path_consent_before_stop(tmp_path):
    install = installation(tmp_path)
    target = tmp_path / "backup"
    runtime = Runtime(install)
    with pytest.raises(common.Refused):
        backup.run(
            str(install),
            str(target),
            apply=True,
            runtime=runtime,
            prompt=lambda text: "no",
            interactive=True,
        )
    assert runtime.calls == [] and not target.exists()
    with pytest.raises(common.Refused):
        backup.run(
            str(install),
            str(target),
            apply=True,
            runtime=runtime,
            prompt=lambda text: str(install),
            interactive=False,
        )
    assert runtime.calls == [] and not target.exists()


@pytest.mark.parametrize("failure", ["copy", "stopped"])
def test_failure_after_stop_resumes_exact_prior_services(tmp_path, failure):
    install = installation(tmp_path)
    target = tmp_path / "backup"
    runtime = Runtime(
        install, fail_copy=failure == "copy", refuse_stopped=failure == "stopped"
    )
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    with pytest.raises(common.Refused):
        backup.run(
            str(install),
            str(target),
            apply=True,
            runtime=runtime,
            prompt=lambda text: next(replies),
            interactive=True,
        )
    assert runtime.running == {"admin_ui", "ai_engine"}
    assert runtime.calls[-2:] == ["resume", "verify_resumed"]
    assert not (target / "recovery.json").exists()


def test_complete_backup_generates_hashed_metadata_and_preserves_optional_stopped_service(
    tmp_path,
):
    install = installation(tmp_path)
    target = tmp_path / "backup"
    runtime = Runtime(install)
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    result = backup.run(
        str(install),
        str(target),
        apply=True,
        runtime=runtime,
        prompt=lambda text: next(replies),
        interactive=True,
    )
    assert result["complete"] is True
    assert runtime.calls == [
        "idle",
        "stop",
        "verify_stopped",
        "copy",
        "volumes",
        "images",
        "verify_stopped",
        "resume",
        "verify_resumed",
    ]
    assert runtime.running == {"admin_ui", "ai_engine"}
    manifest = common.verify_snapshot(target)
    assert manifest["prior_running"] == ["admin_ui", "ai_engine"]
    assert manifest["volumes"] == []
    assert manifest["helper_image_id"] == runtime.image
    assert manifest["services"][0]["image_name"] == "synthetic-admin_ui:latest"
    assert (target.stat().st_mode & 0o777) == 0o700
    (target / "install/.env").write_text("corrupt")
    with pytest.raises(common.Refused):
        common.verify_snapshot(target)


def test_updater_locks_never_create_through_agent_symlink(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (install / ".agent").symlink_to(outside, target_is_directory=True)
    with pytest.raises(common.Refused):
        with common.updater_locks(install):
            pytest.fail("Followed a linked control directory")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "change", ["running", "duplicate", "helper", "path", "image", "volume"]
)
def test_manifest_rejects_unbound_service_or_path_metadata_before_any_restore(
    tmp_path, change
):
    install = installation(tmp_path)
    target = tmp_path / "saved"
    target.mkdir(mode=0o700)
    value = Runtime(install).observe(install)
    value.update(complete=True)
    if change == "running":
        value["prior_running"] = ["not-a-service"]
    elif change == "duplicate":
        value["services"].append(copy.deepcopy(value["services"][0]))
    elif change == "helper":
        value["helper_image_id"] = "sha256:" + "b" * 64
    elif change == "path":
        value["installation"]["path"] = "relative"
    elif change == "image":
        value["services"][0]["image_id"] = "not-an-image"
    else:
        value["volumes"] = [
            {
                "logical": "state",
                "original_name": "state",
                "archive": "../escape",
                "sha256": "a" * 64,
            }
        ]
    common.write_json(target / "recovery.json", value)
    with pytest.raises(common.Refused):
        common.read_manifest(target)


def test_apply_rechecks_stable_identity_but_refreshes_measurement_estimates(tmp_path):
    install = installation(tmp_path)
    target = tmp_path / "saved"

    class GrowingRuntime(Runtime):
        def __init__(self, *args):
            super().__init__(*args)
            self.observations = 0

        def observe(self, install):
            self.observations += 1
            result = super().observe(install)
            result["required_bytes"] = self.observations
            result["observed_at"] = str(self.observations)
            return result

    runtime = GrowingRuntime(install)
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    result = backup.run(
        str(install),
        str(target),
        apply=True,
        runtime=runtime,
        prompt=lambda text: next(replies),
        interactive=True,
    )
    assert result["complete"] and result["required_bytes"] == 2


def test_explicit_dry_run_is_accepted_and_cannot_combine_with_apply(
    tmp_path, monkeypatch, capsys
):
    install = installation(tmp_path)
    target = tmp_path / "saved"
    calls = []
    monkeypatch.setattr(
        backup,
        "run",
        lambda a, b, apply=False: calls.append(apply) or {"dry_run": True},
    )
    assert (
        backup.main(["--install", str(install), "--backup", str(target), "--dry-run"])
        == 0
    )
    assert calls == [False]
    with pytest.raises(SystemExit):
        backup.main(
            ["--install", str(install), "--backup", str(target), "--dry-run", "--apply"]
        )


def test_sourced_launcher_returns_without_changing_shell_or_replacing_it():
    launcher = Path(__file__).resolve().parents[2] / "scripts/ava-upgrade-backup.sh"
    result = subprocess.run(
        [
            "bash",
            "-c",
            'set +u; source "$1"; code=$?; test "$code" = 2; test "${-#*u}" = "$-"; echo survived',
            "synthetic",
            str(launcher),
        ],
        capture_output=True,
    )
    assert result.returncode == 0 and result.stdout.strip() == b"survived"


class NativeFixture(backup.Runtime):
    """Production observe path with only Docker/mount observations synthetic."""

    def __init__(self, install):
        super().__init__()
        self.install = install
        self.commands = []
        names = ["admin_ui", "ai_engine", "local_ai_server", "ari_fixture"]
        self.containers = []
        self.config = {"name": "asterisk-ai-voice-agent", "services": {}}
        for name in names:
            image = "synthetic-" + name + ":latest"
            if name == "ari_fixture":
                image = "registry.invalid/fixture@sha256:" + "b" * 64
            self.config["services"][name] = {"image": image}
            self.containers.append(
                {
                    "Id": hashlib.sha256(name.encode()).hexdigest(),
                    "Image": "sha256:"
                    + hashlib.sha256(("image-" + name).encode()).hexdigest(),
                    "Config": {
                        "Image": image,
                        "Labels": {
                            "com.docker.compose.service": name,
                            "com.docker.compose.project": "asterisk-ai-voice-agent",
                            "com.docker.compose.project.working_dir": str(install),
                            "com.docker.compose.project.config_files": str(
                                install / "docker-compose.yml"
                            ),
                        },
                    },
                    "State": {
                        "Status": "exited" if name == "local_ai_server" else "running",
                        "Running": name != "local_ai_server",
                    },
                    "Mounts": [],
                }
            )

    def local_daemon(self):
        self.host = "unix:///synthetic-local.sock"
        return self.host, "synthetic-native-daemon"

    def docker_json(self, *args):
        self.commands.append(args)
        if args[0] == "compose":
            return copy.deepcopy(self.config)
        if args[0] == "inspect":
            return [copy.deepcopy(c) for c in self.containers if c["Id"] in args[1:]]
        if args[:2] == ("image", "inspect"):
            return [{"Id": c["Image"], "Size": 1024} for c in self.containers]
        raise AssertionError(args)

    def docker(self, *args, timeout=120):
        self.commands.append(args)
        if args[0] == "ps" or "ps" in args:
            return "\n".join(c["Id"] for c in self.containers).encode()
        if "--images" in args:
            service = args[-1]
            names = [self.config["services"][service]["image"]]
            if service != "ari_fixture":
                names.append(self.config["services"]["ari_fixture"]["image"])
            return "\n".join(names).encode()
        raise AssertionError(args)


def test_resolved_explicit_service_images_do_not_include_network_namespace_dependencies(
    tmp_path, monkeypatch
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = NativeFixture(install)
    result = runtime.observe(install)
    assert len(result["services"]) == 4
    refs = {s["name"]: s["image_name"] for s in result["services"]}
    assert refs["admin_ui"] == "synthetic-admin_ui:latest"
    assert refs["ari_fixture"].startswith("registry.invalid/fixture@sha256:")
    assert not any("--images" in cmd for cmd in runtime.commands)


@pytest.mark.parametrize(
    "values",
    [
        None,
        {},
        {"active_calls": 0, "active_playbacks": 0, "provider_sessions": True},
        {"active_calls": -1, "active_playbacks": 0, "provider_sessions": 0},
    ],
)
def test_engine_idle_counts_refuse_unknown_or_untyped_observations(values):
    services = [{"name": "ai_engine", "running": True, "container_id": "a" * 64}]
    with pytest.raises(common.Refused):
        common.engine_idle_counts(lambda *args: json.dumps(values).encode(), services)


def test_idle_probe_is_bound_loopback_bounded_without_redirect_or_proxy():
    calls = []

    def docker(*args):
        calls.append(args)
        return b'{"active_calls":0,"active_playbacks":0,"provider_sessions":0}'

    values = common.engine_idle_counts(
        docker, [{"name": "ai_engine", "running": True, "container_id": "a" * 64}]
    )
    assert values == {"active_calls": 0, "active_playbacks": 0, "provider_sessions": 0}
    assert calls[0][:3] == ("exec", "a" * 64, "python3")
    code = calls[0][-1]
    assert "http://127.0.0.1:15000/sessions/stats" in code
    assert (
        "ProxyHandler({})" in code
        and "HTTPRedirectHandler" in code
        and "read(65537)" in code
    )


def test_fresh_busy_call_guard_prevents_stop_even_after_operator_confirmation(tmp_path):
    install = installation(tmp_path)
    target = tmp_path / "saved"

    class Busy(Runtime):
        def assert_idle(self, plan):
            raise common.Refused("Calls are active")

    runtime = Busy(install)
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    with pytest.raises(common.Refused):
        backup.run(
            str(install),
            str(target),
            apply=True,
            runtime=runtime,
            prompt=lambda text: next(replies),
            interactive=True,
        )
    assert "stop" not in runtime.calls and not target.exists()


def test_preview_shows_exact_safe_images_and_space_without_environment(tmp_path):
    install = installation(tmp_path)
    result = backup.run(str(install), str(tmp_path / "saved"), runtime=Runtime(install))
    assert result["services"][0]["image_id"] == Runtime(install).image
    assert result["services"][0]["image_name"] == "synthetic-admin_ui:latest"
    assert result["required_bytes"] >= 0 and result["available_bytes"] > 0
    assert "compose_environment" not in result["installation"]


def test_sqlite_summary_uses_counts_only_for_known_tables(tmp_path):
    path = tmp_path / "known.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE agents(secret)")
        db.execute("INSERT INTO agents VALUES('synthetic-private-text')")
        db.execute("CREATE TABLE call_records(secret)")
        db.execute("INSERT INTO call_records VALUES('synthetic-other-private-text')")
    result = common.check_sqlite(tmp_path)
    assert result == [
        {
            "path": "known.db",
            "integrity": "ok",
            "counts": {"agents": 1, "call_records": 1},
        }
    ]
    assert "synthetic-private-text" not in json.dumps(result)


def test_new_update_control_paths_preserve_trusted_parent_writer_modes(
    tmp_path, monkeypatch
):
    install = tmp_path / "install"
    install.mkdir(mode=0o750)
    agent = install / ".agent"
    agent.mkdir(mode=0o770)
    agent.chmod(0o2770)
    assignments = []
    real_chown = os.fchown
    monkeypatch.setattr(common.os, "geteuid", lambda: 0)

    def chown(fd, uid, gid):
        assignments.append((uid, gid))
        real_chown(fd, uid, gid)

    monkeypatch.setattr(common.os, "fchown", chown)
    with common.updater_locks(install):
        directory = agent / "updates"
        assert directory.stat().st_uid == agent.stat().st_uid
        assert directory.stat().st_gid == agent.stat().st_gid
        assert directory.stat().st_mode & 0o2777 == agent.stat().st_mode & 0o2777
        for name in ("control.lock", "update.lock"):
            assert (directory / name).stat().st_mode & 0o777 == 0o660
    assert len(assignments) == 3
    # An existing deliberately private control file is not loosened to group writable.
    (directory / "control.lock").chmod(0o600)
    with common.updater_locks(install):
        assert (directory / "control.lock").stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(
    os.geteuid() != 0,
    reason="Actual different-owner creation requires isolated native root fixture",
)
def test_actual_root_backup_lock_creation_keeps_nonroot_checkout_owner(tmp_path):
    install = tmp_path / "install"
    install.mkdir(mode=0o750)
    os.chown(str(install), 1000, 1001)
    with common.updater_locks(install):
        for path in (
            install / ".agent",
            install / ".agent/updates",
            install / ".agent/updates/control.lock",
            install / ".agent/updates/update.lock",
        ):
            assert (path.stat().st_uid, path.stat().st_gid) == (1000, 1001)


class StartingFixture(NativeFixture):
    def __init__(self, install, fail_namespace=False, independent_running=False):
        super().__init__(install)
        self.fail_namespace = fail_namespace
        self.started = []
        for name in ("admin_ui", "ai_engine"):
            self.config["services"][name]["network_mode"] = "service:ari_fixture"
        if independent_running:
            next(
                c
                for c in self.containers
                if c["Config"]["Labels"]["com.docker.compose.service"]
                == "local_ai_server"
            )["State"] = {"Status": "running", "Running": True}

    def docker(self, *args, timeout=120):
        if args[0] == "start":
            for identifier in args[1:]:
                row = next(c for c in self.containers if c["Id"] == identifier)
                name = row["Config"]["Labels"]["com.docker.compose.service"]
                self.started.append(name)
                if name == "ari_fixture" and self.fail_namespace:
                    raise common.Refused("Synthetic dependency start failure")
                dependency = self.config["services"][name].get("network_mode", "")
                if dependency.startswith("service:"):
                    owner = next(
                        c
                        for c in self.containers
                        if c["Config"]["Labels"]["com.docker.compose.service"]
                        == dependency.partition(":")[2]
                    )
                    if not owner["State"]["Running"]:
                        raise common.Refused("Cannot join a stopped namespace")
                row["State"] = {"Status": "running", "Running": True}
            return b""
        return super().docker(*args, timeout=timeout)


def test_resume_starts_namespace_dependencies_before_unordered_service_names(
    tmp_path, monkeypatch
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = StartingFixture(install)
    plan = runtime.observe(install)
    for row in runtime.containers:
        row["State"] = {"Status": "exited", "Running": False}
    runtime.resume(plan)
    runtime.verify_resumed(plan)
    assert runtime.started.index("ari_fixture") < runtime.started.index("admin_ui")
    assert runtime.started.index("ari_fixture") < runtime.started.index("ai_engine")
    assert "local_ai_server" not in runtime.started


def test_resume_partial_dependency_failure_still_attempts_independent_prior_services(
    tmp_path, monkeypatch
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = StartingFixture(install, fail_namespace=True, independent_running=True)
    plan = runtime.observe(install)
    for row in runtime.containers:
        row["State"] = {"Status": "exited", "Running": False}
    with pytest.raises(common.Refused):
        runtime.resume(plan)
    assert "local_ai_server" in runtime.started
    assert "admin_ui" not in runtime.started and "ai_engine" not in runtime.started
    assert next(
        c
        for c in runtime.containers
        if c["Config"]["Labels"]["com.docker.compose.service"] == "local_ai_server"
    )["State"]["Running"]


def test_named_volume_archive_is_verified_before_and_after_export(tmp_path):
    from scripts.upgrade_recovery import volumes
    import tarfile

    source = tmp_path / "volume-source"
    source.mkdir(mode=0o700)
    (source / "state.db").write_bytes(b"not a valid database")

    class VolumeRuntime:
        changed = False

        def volume_inventory(self, volume, helper):
            return {"schema_version": 1, "entries": common.tree_inventory(source)}

        def volume_export(self, volume, helper, target):
            with tarfile.open(target, "w", format=tarfile.PAX_FORMAT) as archive:
                archive.add(source, arcname=".")

    destination = tmp_path / "backup"
    destination.mkdir(mode=0o700)
    plan = {
        "helper_image_id": "sha256:" + "a" * 64,
        "volumes": [
            {
                "logical": "admin_state",
                "original_name": "synthetic_admin_state",
                "archive": "volumes/admin_state.tar",
            }
        ],
    }
    with pytest.raises(common.Refused):
        volumes.save(VolumeRuntime(), plan, destination)
    (source / "state.db").unlink()
    with sqlite3.connect(source / "state.db") as db:
        db.execute("CREATE TABLE agents(text)")
        db.execute("INSERT INTO agents VALUES('synthetic private content')")
    second = tmp_path / "second"
    second.mkdir(mode=0o700)
    volumes.save(VolumeRuntime(), plan, second)
    result = plan["volumes"][0]
    assert result["sha256"] == common.digest(second / result["archive"])
    assert result["inventory"] == "volumes/admin_state.inventory.json"
    assert result["sqlite"][0]["counts"]["agents"] == 1
    volumes.verify(second, result)
    assert "synthetic private content" not in json.dumps(result)


def test_volume_archive_rejects_unsafe_or_unowned_entries(tmp_path):
    from scripts.upgrade_recovery import volumes
    import io
    import tarfile

    for name, kind in [
        ("../escape", tarfile.REGTYPE),
        ("safe-link", tarfile.SYMTYPE),
        ("socket", tarfile.FIFOTYPE),
        ("suid", tarfile.REGTYPE),
    ]:
        target = tmp_path / (kind.decode() + name.replace("/", "_") + ".tar")
        with tarfile.open(target, "w") as archive:
            member = tarfile.TarInfo(name)
            member.type = kind
            member.mode = 0o4755 if name == "suid" else 0o600
            member.size = 0
            archive.addfile(member, io.BytesIO(b""))
        with pytest.raises(common.Refused):
            volumes.archive_inventory(target)


def test_invalid_image_archive_never_gets_a_complete_recovery_marker(tmp_path):
    install = installation(tmp_path)
    target = tmp_path / "saved"

    class BadImages(Runtime):
        def save_images(self, plan, target):
            target.write_bytes(b"invalid image archive")

    runtime = BadImages(install)
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    with pytest.raises(common.Refused):
        backup.run(
            str(install),
            str(target),
            apply=True,
            runtime=runtime,
            prompt=lambda text: next(replies),
            interactive=True,
        )
    assert runtime.running == {"admin_ui", "ai_engine"}
    assert not (target / "recovery.json").exists()


def test_volume_helpers_use_no_log_driver_and_only_readonly_named_volume():
    from scripts.upgrade_recovery import volumes

    args = volumes.helper_args(
        {"original_name": "synthetic_state"}, "sha256:" + "a" * 64, "archive"
    )
    assert args[args.index("--log-driver") + 1] == "none"
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--pull") + 1] == "never"
    assert (
        args[args.index("--mount") + 1]
        == "type=volume,src=synthetic_state,dst=/saved,readonly"
    )
    assert "--privileged" not in args and "--volume" not in args


def test_changed_volume_inventory_refuses_a_complete_snapshot(tmp_path):
    from scripts.upgrade_recovery import volumes
    import tarfile

    source = tmp_path / "source"
    source.mkdir(mode=0o700)
    (source / "private-key").write_bytes(b"synthetic only")

    class Changing:
        counter = 0

        def volume_inventory(self, volume, helper):
            self.counter += 1
            result = {"schema_version": 1, "entries": common.tree_inventory(source)}
            if self.counter == 2:
                result["entries"][-1]["mode"] ^= 0o040
            return result

        def volume_export(self, volume, helper, target):
            with tarfile.open(target, "w") as archive:
                archive.add(source, arcname=".")

    destination = tmp_path / "saved"
    destination.mkdir(mode=0o700)
    plan = {
        "helper_image_id": "sha256:" + "a" * 64,
        "volumes": [
            {
                "logical": "state",
                "original_name": "synthetic_state",
                "archive": "volumes/state.tar",
            }
        ],
    }
    with pytest.raises(common.Refused):
        volumes.save(Changing(), plan, destination)
    assert "sha256" not in plan["volumes"][0]
    assert (source / "private-key").read_bytes() == b"synthetic only"


@pytest.mark.parametrize("changed_scope", [False, True])
def test_helper_cleanup_removes_only_its_verified_readonly_container(changed_scope):
    from scripts.upgrade_recovery import volumes

    cid = "c" * 64
    image = "sha256:" + "a" * 64

    class Helper:
        def __init__(self):
            self.nonce = None
            self.removed = []

        def docker(self, *args):
            if args[0] == "ps":
                self.nonce = args[-1].split("=", 2)[-1]
                return cid.encode()
            assert args[:2] == ("rm", "--force")
            self.removed.append(args[-1])
            return b""

        def docker_json(self, *args):
            return [
                {
                    "Id": cid,
                    "Image": image,
                    "Config": {
                        "Labels": {
                            "org.ava.upgrade-recovery.nonce": self.nonce,
                            "org.ava.upgrade-recovery": "volume-backup-read",
                        }
                    },
                    "HostConfig": {"NetworkMode": "none"},
                    "Mounts": [
                        {
                            "Type": "volume",
                            "Name": "synthetic_state",
                            "Destination": "/saved",
                            "RW": changed_scope,
                        }
                    ],
                }
            ]

    helper = Helper()
    if changed_scope:
        with pytest.raises(common.Refused):
            with volumes.helper_scope(
                helper, {"original_name": "synthetic_state"}, image
            ):
                pass
        assert helper.removed == []
    else:
        with volumes.helper_scope(helper, {"original_name": "synthetic_state"}, image):
            pass
        assert helper.removed == [cid]


def test_launcher_requires_the_entire_standalone_helper_bundle(tmp_path):
    launcher = Path(__file__).resolve().parents[2] / "scripts/ava-upgrade-backup.sh"
    copied = tmp_path / "ava-upgrade-backup.sh"
    copied.write_bytes(launcher.read_bytes())
    helpers = tmp_path / "upgrade_recovery"
    helpers.mkdir()
    (helpers / "backup.py").write_text('print("must not execute partial bundle")\n')
    (helpers / "common.py").write_text("")
    result = subprocess.run(["bash", str(copied), "--help"], capture_output=True)
    assert result.returncode == 2
    assert b"complete verified" in result.stderr
    assert b"must not execute" not in result.stdout


def test_volume_owned_by_another_project_requires_separate_recovery_mapping(tmp_path):
    class OtherProject:
        def docker_json(self, *args):
            return [
                {
                    "Driver": "local",
                    "Options": {},
                    "Labels": {
                        "com.docker.compose.volume": "state",
                        "com.docker.compose.project": "another-project",
                    },
                }
            ]

    container = {
        "Config": {"Labels": {"com.docker.compose.project": "our-project"}},
        "Mounts": [
            {
                "Type": "volume",
                "Name": "other_state",
                "Destination": "/state",
                "RW": True,
            }
        ],
    }
    with pytest.raises(common.Refused):
        backup.inspect_mounts(
            OtherProject(), tmp_path, container, {}, "unix:///synthetic.sock"
        )


class PreservedFixture(NativeFixture):
    """A restored old model with one deliberately retained, stopped newer service."""

    def __init__(self, install):
        super().__init__(install)
        self.orphan = {
            "Id": hashlib.sha256(b"preserved-bot").hexdigest(),
            "Image": "sha256:" + hashlib.sha256(b"preserved-image").hexdigest(),
            "Config": {
                "Image": "synthetic-bot:latest",
                "Labels": {
                    "com.docker.compose.service": "ava_bot",
                    "com.docker.compose.project": self.config["name"],
                    "com.docker.compose.project.working_dir": str(install),
                    "com.docker.compose.project.config_files": str(
                        install / "docker-compose.yml"
                    ),
                },
            },
            "State": {
                "Status": "exited",
                "Running": False,
                "Paused": False,
                "Restarting": False,
                "Dead": False,
                "StartedAt": "2026-01-01T00:00:00Z",
                "FinishedAt": "2026-01-01T00:01:00Z",
            },
            "HostConfig": {
                "RestartPolicy": {"Name": "unless-stopped", "MaximumRetryCount": 0},
                "AutoRemove": False,
            },
            "Mounts": [],
        }
        self.containers.append(self.orphan)

    def docker_json(self, *args):
        if args[:2] == ("image", "inspect"):
            return [
                {"Id": c["Image"], "Size": 1024}
                for c in self.containers
                if c["Image"] in args[2:]
            ]
        return super().docker_json(*args)


def successful_preservation(install, runtime):
    import shutil

    work = install.parent / ".ava-restore-synthetic"
    work.mkdir(mode=0o700)
    post = work / "post-upgrade"
    shutil.copytree(install, post, symlinks=True)
    (post / "synthetic-newer-code").write_text("invented newer source")
    subprocess.run(["git", "add", "."], cwd=post, check=True)
    subprocess.run(["git", "commit", "-qm", "synthetic newer"], cwd=post, check=True)
    current = common.git_identity(install)["sha"]
    original = runtime.orphan
    binding = {
        "installation": {
            "path": str(install),
            "project": runtime.config["name"],
            "docker_host": "unix:///synthetic-local.sock",
            "daemon_id": "synthetic-native-daemon",
        },
        "source_sha": common.git_identity(post)["sha"],
        "services": [
            {
                "name": "ava_bot",
                "container_id": original["Id"],
                "image_id": original["Image"],
                "image_name": original["Config"]["Image"],
                "running": True,
                "volume_mounts": {},
            }
        ],
    }
    common.write_json(
        work / "transaction.json",
        {
            "source_sha": current,
            "installation": str(install),
            "preserved_post_upgrade": str(post),
            "post_upgrade_binding": binding,
            "phase": "prepared",
            "new_volumes": [],
        },
    )
    common.write_json(
        work / "result.json",
        {
            "state": "restored",
            "source_sha": current,
            "writes_performed": True,
            "preserved_post_upgrade": str(post),
            "recovery_directory": str(work),
        },
    )
    return work


def test_successfully_preserved_stopped_newer_service_is_separate_from_fresh_backup(
    tmp_path, monkeypatch
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = PreservedFixture(install)
    work = successful_preservation(install, runtime)
    plan = runtime.observe(install)
    assert {s["name"] for s in plan["services"]} == {
        "admin_ui",
        "ai_engine",
        "local_ai_server",
        "ari_fixture",
    }
    assert plan["preserved_stopped"][0]["name"] == "ava_bot"
    assert plan["preserved_stopped"][0]["container_id"] == runtime.orphan["Id"]
    assert "ava_bot" not in plan["prior_running"]
    assert plan["preserved_stopped"][0]["restore_proofs"][0]["transaction"] == str(
        work / "transaction.json"
    )
    runtime.verify_identity(plan)
    assert runtime.orphan["State"]["Running"] is False


@pytest.mark.parametrize(
    "fault",
    [
        "no_record",
        "failed_restore",
        "wrong_source",
        "wrong_daemon",
        "wrong_id",
        "wrong_image",
        "running",
        "paused",
        "restarting",
        "restart_policy",
        "foreign_project",
        "foreign_root",
        "wrong_files",
        "changed_mount",
    ],
)
def test_stopped_unknown_or_changed_preserved_service_is_never_silently_excluded(
    tmp_path, monkeypatch, fault
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = PreservedFixture(install)
    work = successful_preservation(install, runtime) if fault != "no_record" else None
    if fault in ["failed_restore", "wrong_source"]:
        path = work / "result.json"
        value = json.loads(path.read_text())
        value["state" if fault == "failed_restore" else "source_sha"] = (
            "failed" if fault == "failed_restore" else "f" * 40
        )
        path.write_text(json.dumps(value))
    elif fault in ["wrong_daemon", "wrong_id", "wrong_image"]:
        path = work / "transaction.json"
        value = json.loads(path.read_text())
        if fault == "wrong_daemon":
            value["post_upgrade_binding"]["installation"][
                "daemon_id"
            ] = "different-daemon"
        else:
            value["post_upgrade_binding"]["services"][0][
                "container_id" if fault == "wrong_id" else "image_id"
            ] = ("f" * 64 if fault == "wrong_id" else "sha256:" + "f" * 64)
        path.write_text(json.dumps(value))
    elif fault in ["running", "paused", "restarting"]:
        runtime.orphan["State"][
            fault.title() if fault != "running" else "Running"
        ] = True
    elif fault == "restart_policy":
        runtime.orphan["HostConfig"]["RestartPolicy"]["Name"] = "always"
    elif fault == "foreign_project":
        runtime.orphan["Config"]["Labels"]["com.docker.compose.project"] = "other"
    elif fault == "foreign_root":
        runtime.orphan["Config"]["Labels"]["com.docker.compose.project.working_dir"] = (
            str(tmp_path / "other")
        )
    elif fault == "wrong_files":
        other = install / "other.yml"
        other.write_text("services: {}")
        runtime.orphan["Config"]["Labels"][
            "com.docker.compose.project.config_files"
        ] = str(other)
    elif fault == "changed_mount":
        runtime.orphan["Mounts"] = [
            {
                "Type": "volume",
                "Name": "unknown_state",
                "Destination": "/state",
                "RW": True,
            }
        ]
    with pytest.raises(common.Refused):
        runtime.observe(install)


@pytest.mark.parametrize(
    "change", ["starts", "starts_then_stops", "mount", "policy", "new_writer", "record"]
)
def test_preserved_stopped_binding_is_rechecked_through_the_operation(
    tmp_path, monkeypatch, change
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = PreservedFixture(install)
    work = successful_preservation(install, runtime)
    plan = runtime.observe(install)
    if change == "starts":
        runtime.orphan["State"]["Running"] = True
    elif change == "starts_then_stops":
        runtime.orphan["State"]["FinishedAt"] = "2026-01-02T00:01:00Z"
    elif change == "mount":
        runtime.orphan["Mounts"].append(
            {
                "Type": "bind",
                "Source": str(install),
                "Destination": "/extra",
                "RW": True,
            }
        )
    elif change == "policy":
        runtime.orphan["HostConfig"]["RestartPolicy"]["Name"] = "always"
    elif change == "new_writer":
        additional = copy.deepcopy(runtime.orphan)
        additional["Id"] = "f" * 64
        additional["Config"]["Labels"]["com.docker.compose.service"] = "unknown_other"
        runtime.containers.append(additional)
    else:
        (work / "result.json").write_text("{}")
    with pytest.raises(common.Refused):
        runtime.verify_identity(plan)


def test_ordinary_backup_does_not_search_historical_restore_records(
    tmp_path, monkeypatch
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    monkeypatch.setattr(
        backup,
        "preserved_stopped",
        lambda *args: pytest.fail("Unexpected recovery-history lookup"),
    )
    plan = NativeFixture(install).observe(install)
    assert not plan.get("preserved_stopped")


def test_operator_summary_and_independent_restored_check(tmp_path):
    from scripts.upgrade_recovery import restore

    install = installation(tmp_path)
    (install / "config").mkdir()
    login = install / "config/users.json"
    login.write_text(
        json.dumps({"invented-user": {"hashed_password": "invented-secret"}})
    )
    db_path = install / "data/history.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE call_records (id TEXT)")
        db.execute("INSERT INTO call_records VALUES ('private-call-identifier')")
        db.execute("CREATE TABLE agents (id TEXT)")
    retained = install / ".agent/update-backups/earlier/data"
    retained.mkdir(parents=True)
    with sqlite3.connect(retained / "history.db") as db:
        db.execute("CREATE TABLE call_records (id TEXT)")
        db.executemany(
            "INSERT INTO call_records VALUES (?)", [("older",), ("retained",)]
        )
    runtime = Runtime(install)
    target = tmp_path / "backup"
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    manifest = backup.run(
        str(install),
        str(target),
        apply=True,
        runtime=runtime,
        prompt=lambda _: next(replies),
        interactive=True,
    )
    summary_file = target / "operator-summary.json"
    summary = json.loads(summary_file.read_bytes())
    assert manifest["operator_summary_sha256"] == common.digest(summary_file)
    assert summary["legacy_login_count"] == 1
    assert summary["database_counts"] == {
        "data/history.db": {"agents": 0, "call_records": 1}
    }
    assert summary["source_commit"] == manifest["installation"]["source_sha"]
    assert summary["running_service_images"] == {
        "admin_ui": runtime.image,
        "ai_engine": runtime.image,
    }
    assert all(
        value not in summary_file.read_text()
        for value in ["invented-user", "invented-secret", "private-call-identifier"]
    )

    class Reader:
        def assert_platform(self):
            pass

        def snapshot(self, path, saved):
            assert path == install
            return {
                "services": saved["services"],
                "tags": {s["image_name"]: s["image_id"] for s in saved["services"]},
            }

    reader = Reader()
    assert restore.check_restored(install, target, reader)["matches"] is True

    class WrongImage(Reader):
        def snapshot(self, path, saved):
            result = super().snapshot(path, saved)
            result["tags"]["synthetic-ai_engine:latest"] = "sha256:" + "0" * 64
            return result

    with pytest.raises(restore.Refused, match="image tag"):
        restore.check_restored(install, target, WrongImage())
    prior = login.read_text()
    login.write_text("{}")
    with pytest.raises(restore.Refused, match="login"):
        restore.check_restored(install, target, reader)
    login.write_text(prior)
    with sqlite3.connect(db_path) as db:
        db.execute("INSERT INTO call_records VALUES ('later')")
    with pytest.raises(restore.Refused, match="database"):
        restore.check_restored(install, target, reader)
    summary_file.write_text("{}")
    with pytest.raises((restore.Refused, common.Refused)):
        restore.check_restored(install, target, reader)


@pytest.mark.parametrize("signal_name", ["SIGHUP", "SIGTERM", "SIGINT"])
def test_signal_during_stopped_backup_resumes_original_services(tmp_path, signal_name):
    script = """
import os, runpy, signal, sys
from pathlib import Path
ns = runpy.run_path(sys.argv[1])
backup = ns['backup']
root = ns['installation'](Path(sys.argv[2]))
runtime = ns['Runtime'](root)
stop = runtime.stop
def interrupted(plan):
    stop(plan)
    os.kill(os.getpid(), getattr(signal, sys.argv[3]))
runtime.stop = interrupted
resume = runtime.resume
def protected_resume(plan):
    # A terminal signal reaches the whole foreground group, including Docker.
    import subprocess
    proc = subprocess.run([sys.executable, "-B", "-c",
        "import os,signal;os.killpg(os.getpgrp(),signal." + sys.argv[3] + ");print('cleanup child finished')"],
        stdout=subprocess.PIPE)
    assert proc.returncode == 0 and b"cleanup child finished" in proc.stdout
    resume(plan)
runtime.resume = protected_resume
original = backup.run
def inject(install, out, apply):
    prompts = iter(['CALLS BLOCKED AND FINISHED', str(root)])
    return original(install,out,apply,runtime,lambda _:next(prompts),True)
backup.run = inject
assert backup.main(['--install',str(root),'--backup',str(root.parent/'copy'),'--apply']) == 2
assert runtime.running == {'admin_ui','ai_engine'} and 'verify_resumed' in runtime.calls
assert not (root.parent/'copy/recovery.json').exists()
"""
    result = subprocess.run(
        [os.sys.executable, "-B", "-c", script, __file__, str(tmp_path), signal_name],
        cwd=Path(__file__).resolve().parents[2],
        start_new_session=True,
        capture_output=True,
    )
    assert result.returncode == 0, result.stderr.decode()


def test_killed_backup_cannot_certify_partially_stopped_original_set(tmp_path):
    install = installation(tmp_path)
    target = tmp_path / "first"
    script = """
import os, runpy, sys
from pathlib import Path
ns = runpy.run_path(sys.argv[1])
root, target = Path(sys.argv[2]), Path(sys.argv[3])
runtime = ns["Runtime"](root)
runtime.stop = lambda _: os._exit(75)
prompts = iter(["CALLS BLOCKED AND FINISHED", str(root)])
ns["backup"].run(root, target, True, runtime, lambda _: next(prompts), True)
"""
    killed = subprocess.run(
        [os.sys.executable, "-B", "-c", script, __file__, str(install), str(target)],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
    )
    assert killed.returncode == 75, killed.stderr.decode()
    runtime = Runtime(install)
    runtime.running = {"admin_ui"}
    with pytest.raises(common.Refused, match="interrupted backup"):
        backup.run(install, tmp_path / "new", runtime=runtime)
    assert runtime.calls == [] and not (tmp_path / "new").exists()
    runtime.running = {"admin_ui", "ai_engine"}
    assert backup.run(install, tmp_path / "new", runtime=runtime)["dry_run"]


def test_separate_rollback_compose_root_is_refused_before_stop(tmp_path, monkeypatch):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda p: None)
    runtime = NativeFixture(install)
    labels = runtime.containers[1]["Config"]["Labels"]
    labels["com.docker.compose.project.working_dir"] = str(tmp_path / "activation")
    labels["com.docker.compose.project.config_files"] = str(tmp_path / "activation/rollback.json")
    with pytest.raises(common.Refused, match="another installation directory"):
        runtime.observe(install)
    assert all("stop" not in command for command in runtime.commands)
