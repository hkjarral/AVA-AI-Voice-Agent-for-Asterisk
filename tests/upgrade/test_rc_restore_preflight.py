"""Offline restoration preconditions; no Docker daemon or installed state."""

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
from scripts.upgrade_recovery import common, restore


@pytest.fixture
def storage(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    backup = tmp_path / "backup"
    (backup / "install").mkdir(parents=True)
    (backup / "install/payload").write_bytes(b"a" * 32)
    (backup / "images.tar").write_bytes(b"b" * 64)
    docker = tmp_path / "docker"
    docker.mkdir()
    manifest = {
        "installation": {"path": str(install), "docker_host": "unix:///fixture.sock"},
        "services": [],
        "volumes": [],
    }
    return install, backup, manifest, {"info": {"DockerRootDir": str(docker)}}, docker


@pytest.mark.parametrize("shared", [True, False])
def test_capacity_sums_allocations_only_on_the_same_device(
    storage, monkeypatch, shared
):
    install, backup, manifest, current, docker = storage
    original = os.stat

    def observed(path, *args, **kwargs):
        if Path(path) in {install.parent, docker}:
            return SimpleNamespace(
                st_dev=1 if shared or Path(path) == install.parent else 2,
                st_mode=stat.S_IFDIR,
            )
        return original(path, *args, **kwargs)

    monkeypatch.setattr(restore.os, "stat", observed)
    monkeypatch.setattr(
        restore.os,
        "statvfs",
        lambda path: SimpleNamespace(f_bavail=2 * 1024**3 + 64, f_frsize=1),
    )
    runtime = restore.Runtime(manifest)
    if shared:
        with pytest.raises(restore.Refused, match="space|storage"):
            runtime.preflight(install, backup, manifest, current)
    else:
        runtime.preflight(install, backup, manifest, current)


def test_printed_command_includes_future_generated_volume_override():
    binding = {
        "path": "/fixture project",
        "docker_host": "unix:///fixture.sock",
        "project": "operator",
        "compose_files": ["docker-compose.yml"],
    }
    command = restore._host_engine_recreate_command(binding, generated_override=True)
    import shlex

    words = shlex.split(command)
    assert words[words.index("-p") + 1] == "operator"
    assert [words[i + 1] for i, value in enumerate(words) if value == "-f"] == [
        "/fixture project/docker-compose.yml",
        "/fixture project/docker-compose.override.yml",
    ]
    assert (
        "--no-deps" in words
        and "--no-build" in words
        and words[words.index("--pull") + 1] == "never"
    )


def test_private_json_is_created_private_even_with_permissive_umask(
    tmp_path, monkeypatch
):
    path = tmp_path / "receipt.json"
    created = []
    original_open = Path.open
    original_os_open = os.open

    def observed_open(self, *args, **kwargs):
        stream = original_open(self, *args, **kwargs)
        if self == path and args and "x" in args[0]:
            created.append(stat.S_IMODE(os.fstat(stream.fileno()).st_mode))
        return stream

    def observed_os_open(name, flags, mode=0o777, *args, **kwargs):
        fd = original_os_open(name, flags, mode, *args, **kwargs)
        if Path(name) == path and flags & os.O_CREAT:
            created.append(stat.S_IMODE(os.fstat(fd).st_mode))
        return fd

    monkeypatch.setattr(Path, "open", observed_open)
    monkeypatch.setattr(os, "open", observed_os_open)
    previous = os.umask(0)
    try:
        common.write_json(path, {"synthetic": "private"})
    finally:
        os.umask(previous)
    assert created and all(mode == 0o600 for mode in created)


@pytest.mark.parametrize(
    "launcher,entry",
    [("ava-upgrade-backup.sh", "backup.py"), ("ava-restore-7x.sh", "restore.py")],
)
def test_launch_ignores_python_environment_and_user_site(tmp_path, launcher, entry):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    bundle = tmp_path / "bundle"
    modules = bundle / "upgrade_recovery"
    modules.mkdir(parents=True)
    shutil.copy2(scripts / launcher, bundle / launcher)
    for name in ["backup.py", "restore.py", "common.py", "volumes.py", "images.py", "host_command.py", "backup_receipt.py"]:
        (modules / name).write_text("pass\n")
    (modules / entry).write_text(
        "import json,sys\nprint(json.dumps([sys.flags.ignore_environment,sys.flags.no_user_site,sys.flags.dont_write_bytecode]))\n"
    )
    injected = tmp_path / "untrusted"
    injected.mkdir()
    marker = tmp_path / "injected"
    (injected / "sitecustomize.py").write_text(
        "from pathlib import Path\nPath(" + repr(str(marker)) + ").touch()\n"
    )
    env = dict(os.environ, PYTHONPATH=str(injected), PYTHONUSERBASE=str(injected))
    result = subprocess.run(
        ["bash", str(bundle / launcher), "--help"],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert not marker.exists()
    assert json.loads(result.stdout) == [1, 1, 1]


@pytest.mark.parametrize("launcher", ["ava-upgrade-backup.sh", "ava-restore-7x.sh"])
@pytest.mark.parametrize("component", ["common.py", "host_command.py", "backup_receipt.py"])
def test_launch_refuses_symlinked_component_before_python(tmp_path, launcher, component):
    scripts = Path(__file__).resolve().parents[2] / "scripts"
    bundle = tmp_path / "bundle"
    modules = bundle / "upgrade_recovery"
    modules.mkdir(parents=True)
    shutil.copy2(scripts / launcher, bundle / launcher)
    marker = tmp_path / "executed"
    for name in ["backup.py", "restore.py", "common.py", "volumes.py", "images.py", "host_command.py", "backup_receipt.py"]:
        (modules / name).write_text(
            "from pathlib import Path\nPath(" + repr(str(marker)) + ").touch()\n"
        )
    external = tmp_path / "external.py"
    external.write_text("pass\n")
    (modules / component).unlink()
    (modules / component).symlink_to(external)
    result = subprocess.run(
        ["bash", str(bundle / launcher)], capture_output=True, text=True
    )
    assert result.returncode != 0 and not marker.exists()


@pytest.fixture
def stale_job(tmp_path):
    import time
    from datetime import datetime, timezone

    install = tmp_path / "install"
    jobs = install / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    job_id = "a" * 32
    job = {
        "job_id": job_id,
        "status": "running",
        "type": "update",
        "repo_root": str(install),
        "pre_update_branch": "main",
        "backup_dir_rel": ".agent/updates/backups/fixture",
        "started_at": datetime.fromtimestamp(
            time.time() - 1200, timezone.utc
        ).isoformat(),
    }
    path = jobs / (job_id + ".json")
    path.write_text(json.dumps(job))
    os.utime(path, (time.time() - 1200, time.time() - 1200))
    manifest = {
        "installation": {
            "path": str(install),
            "docker_host": "unix:///fixture.sock",
            "daemon_id": "fixture-daemon",
        }
    }

    def gateway(*args):
        if args[0] == "info":
            return json.dumps({"ID": "fixture-daemon"}).encode()
        if args[0] == "ps":
            return b""
        raise AssertionError("unexpected native operation " + repr(args))

    return install, path, manifest, job_id, gateway


def test_stale_job_acceptance_is_exact_read_only_and_rechecked_under_real_leases(
    stale_job,
):
    install, path, manifest, job_id, gateway = stale_job
    before = path.read_bytes()
    runtime = restore.Runtime(manifest, accept_stale_job=job_id)
    runtime.docker = gateway
    runtime._check_update_journal(install)
    assert path.read_bytes() == before
    assert not (install / ".agent/updates/update.lock").exists()
    with restore._updater_lock(install, runtime=runtime):
        runtime._check_update_journal(install)
        assert path.read_bytes() == before
    assert json.loads(path.read_text())["status"] == "running"


@pytest.mark.parametrize(
    "fault",
    [
        "no_flag",
        "different_job",
        "recent",
        "foreign_install",
        "foreign_daemon",
        "held_lock",
        "stopped_runner",
        "unknown_docker",
    ],
)
def test_stale_job_bypass_refuses_ambiguous_or_live_evidence(stale_job, fault):
    import time
    import fcntl

    install, path, manifest, job_id, gateway = stale_job
    runtime = restore.Runtime(
        manifest, accept_stale_job=None if fault == "no_flag" else job_id
    )
    runtime.docker = gateway
    held = None
    if fault == "different_job":
        other = json.loads(path.read_text())
        other["job_id"] = "b" * 32
        new = path.with_name("b" * 32 + ".json")
        new.write_text(json.dumps(other))
        os.utime(new, (time.time() - 1200, time.time() - 1200))
    elif fault == "recent":
        os.utime(path, None)
    elif fault in {"foreign_install", "foreign_daemon"}:
        body = json.loads(path.read_text())
        body["repo_root" if fault == "foreign_install" else "runner_daemon_id"] = (
            "/unrelated" if fault == "foreign_install" else "different-daemon"
        )
        path.write_text(json.dumps(body))
        os.utime(path, (time.time() - 1200, time.time() - 1200))
    elif fault == "held_lock":
        held = (install / ".agent/updates/update.lock").open("w")
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    elif fault == "stopped_runner":
        cid = "c" * 64

        def runner(*args):
            if args[0] == "info":
                return json.dumps({"ID": "fixture-daemon"}).encode()
            if args[0] == "ps":
                return cid.encode()
            if args[0] == "inspect":
                return json.dumps(
                    [
                        {
                            "Id": cid,
                            "Name": "/aava-update-" + job_id[:12],
                            "Config": {
                                "Env": [
                                    "AAVA_UPDATE_JOB_ID=" + job_id,
                                    "PROJECT_ROOT=" + str(install),
                                ]
                            },
                            "State": {"Status": "exited"},
                        }
                    ]
                ).encode()
            raise AssertionError(args)

        runtime.docker = runner
    elif fault == "unknown_docker":
        runtime.docker = lambda *args: (_ for _ in ()).throw(
            restore.Refused("Docker unavailable")
        )
    try:
        with pytest.raises(restore.Refused):
            runtime._check_update_journal(install)
    finally:
        if held:
            held.close()


def test_scoped_hash_reuse_binds_identity_metadata_and_fresh_independent_reads(
    tmp_path,
):
    source = tmp_path / "source"
    source.mkdir()
    payload = source / "model.bin"
    payload.write_bytes(b"synthetic-model" * 4096)
    with common.inventory_hash_cache() as metrics:
        original = common.tree_inventory(source)
        for _ in range(3):
            common.verify_tree(source, original)
        assert metrics["hash_reads"] == 1 and metrics["cache_hits"] == 3
        assert metrics["bytes_hashed"] == payload.stat().st_size
        copied = tmp_path / "copied"
        shutil.copytree(source, copied)
        common.verify_tree(copied, original)
        assert metrics["hash_reads"] == 2
        with common.inventory_hash_cache(enabled=False):
            assert common.digest(payload) == common.digest(copied / "model.bin")
        previous = payload.stat()
        payload.write_bytes(b"changed-payload" * 4096)
        os.utime(payload, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        with pytest.raises(common.Refused):
            common.verify_tree(source, original)
        assert metrics["hash_reads"] == 3
    assert common.digest(payload) != original[1]["sha256"]


def test_hash_reuse_never_certifies_a_file_that_changes_during_its_read(
    tmp_path, monkeypatch
):
    path = tmp_path / "model.bin"
    path.write_bytes(b"a" * 4096)
    real = common.hashlib.sha256
    changed = [False]

    class ChangingHash:
        def __init__(self):
            self.value = real()

        def update(self, data):
            self.value.update(data)
            if not changed[0]:
                changed[0] = True
                path.write_bytes(b"b" * 4096)

        def hexdigest(self):
            return self.value.hexdigest()

    monkeypatch.setattr(common.hashlib, "sha256", ChangingHash)
    with common.inventory_hash_cache():
        with pytest.raises(common.Refused):
            common.digest(path)
    assert changed[0]


def test_fifo_update_lock_is_refused_without_blocking(stale_job):
    install, path, manifest, job_id, gateway = stale_job
    os.mkfifo(install / ".agent/updates/update.lock")
    code = """
import json,pathlib,sys
from scripts.upgrade_recovery import restore
manifest=json.loads(sys.argv[1]);root=pathlib.Path(manifest['installation']['path'])
runtime=restore.Runtime(manifest,accept_stale_job=sys.argv[2])
try:runtime._check_update_journal(root)
except restore.Refused:print('REFUSED');raise SystemExit(0)
raise SystemExit(9)
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, json.dumps(manifest), job_id],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=2,
    )
    assert result.returncode == 0 and "REFUSED" in result.stdout


def test_stale_guard_rejects_linked_parent_before_reading_external_journal(
    stale_job, tmp_path, monkeypatch
):
    install, path, manifest, job_id, gateway = stale_job
    external = tmp_path / "external"
    os.rename(install / ".agent/updates", external)
    (install / ".agent/updates").symlink_to(external, target_is_directory=True)
    runtime = restore.Runtime(manifest, accept_stale_job=job_id)
    runtime.docker = gateway
    original_read = Path.read_bytes

    def checked_read(self):
        if self == path:
            raise AssertionError("linked journal must not be read")
        return original_read(self)

    monkeypatch.setattr(Path, "read_bytes", checked_read)
    with pytest.raises(restore.Refused):
        runtime._check_update_journal(install)


def test_stale_guard_never_reuses_an_exited_restore_lease(stale_job):
    import fcntl

    install, path, manifest, job_id, gateway = stale_job
    runtime = restore.Runtime(manifest, accept_stale_job=job_id)
    runtime.docker = gateway
    with restore._updater_lock(install, runtime=runtime):
        runtime._check_update_journal(install)
    assert runtime._stale_lease_owner is None
    with (install / ".agent/updates/update.lock").open("r") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(restore.Refused):
            runtime._check_update_journal(install)


def test_stale_job_changed_during_docker_observation_is_refused(stale_job):
    import time

    install, path, manifest, job_id, gateway = stale_job
    runtime = restore.Runtime(manifest, accept_stale_job=job_id)
    changed = [False]

    def changing(*args):
        if not changed[0]:
            changed[0] = True
            body = json.loads(path.read_text())
            body["status"] = "failed"
            path.write_text(json.dumps(body))
            os.utime(path, (time.time() - 1200, time.time() - 1200))
        return gateway(*args)

    runtime.docker = changing
    with pytest.raises(restore.Refused, match="changed"):
        runtime._check_update_journal(install)
    assert changed[0]


@pytest.mark.parametrize("job_id", ["../../other", "A" * 32, "a" * 31, ""])
def test_stale_job_argument_is_an_exact_lowercase_id(stale_job, job_id):
    with pytest.raises(restore.Refused):
        restore.Runtime(stale_job[2], accept_stale_job=job_id)


def test_cli_stale_flag_is_explicit_and_old_mock_signature_stays_compatible(
    tmp_path, monkeypatch, capsys
):
    calls = []

    def legacy(install, backup):
        calls.append({})
        return {"state": "dry_run"}

    monkeypatch.setattr(restore, "restore", legacy)
    arguments = [
        "--install",
        str(tmp_path / "install"),
        "--backup",
        str(tmp_path / "backup"),
        "--dry-run",
    ]
    assert restore.main(arguments) == 0 and calls == [{}]

    def guarded(install, backup, **kwargs):
        calls.append(kwargs)
        return {"state": "dry_run"}

    monkeypatch.setattr(restore, "restore", guarded)
    assert restore.main(arguments + ["--accept-stale-job", "a" * 32]) == 0
    assert calls[-1] == {"accept_stale_job": "a" * 32}


def test_held_stale_lease_follows_only_the_original_inode_across_rename(
    stale_job, tmp_path
):
    import fcntl

    install, path, manifest, job_id, gateway = stale_job
    runtime = restore.Runtime(manifest, accept_stale_job=job_id)
    runtime.docker = gateway
    moved = tmp_path / "preserved-original"
    with restore._updater_lock(install, runtime=runtime):
        os.rename(install, moved)
        runtime._check_update_journal(moved, authoritative_install=install)
        shutil.copytree(moved, install)
        with (install / ".agent/updates/update.lock").open("r") as other:
            fcntl.flock(other.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with pytest.raises(restore.Refused):
                runtime._check_update_journal(install)
    assert runtime._stale_lease_owner is None


@pytest.fixture
def interrupted_stale(stale_job, tmp_path):
    install, path, manifest, job_id, gateway = stale_job
    manifest = dict(manifest, services=[])
    backup = tmp_path / "backup"
    backup.mkdir(mode=0o700)
    work = tmp_path / ".ava-restore-fixture"
    work.mkdir(mode=0o700)
    original_id = restore._directory_identity(install)
    original_bytes = path.read_bytes()
    os.rename(install, work / "post-upgrade")
    install.mkdir()
    (install / "staged-marker").write_text("synthetic staged")
    state = {
        "installation": manifest["installation"],
        "services": [],
        "prior_running": [],
        "tags": {},
    }
    journal = {
        "installation": str(install),
        "backup": str(backup),
        "manifest_sha256": restore._manifest_identity(manifest),
        "post_upgrade_binding": state,
        "phase": "source_swapped",
        "original_directory_id": original_id,
        "staged_directory_id": restore._directory_identity(install),
        "accepted_stale_job": job_id,
    }
    common.write_json(work / "transaction.json", journal)

    class Gateway(restore.Runtime):
        def stop_partial(self, state):
            pass

        def verify_interrupted_host(self, original, state):
            self._check_update_journal(original, authoritative_install=install)

        def verify(self, state, names):
            self._check_update_journal(install)

    def runtime(selected):
        result = Gateway(manifest, accept_stale_job=selected)
        result.docker = gateway
        return result

    return install, backup, manifest, (work, journal), job_id, runtime, original_bytes


def test_interrupted_stale_restore_can_back_out_with_the_same_explicit_acceptance(
    interrupted_stale,
):
    install, backup, manifest, pending, job_id, runtime, original_bytes = (
        interrupted_stale
    )
    report = restore._recover_pending(
        install,
        backup,
        manifest,
        pending,
        runtime(job_id),
        True,
        lambda phrase: phrase.startswith("BACK OUT "),
    )
    assert report["state"] == "backed_out"
    assert (
        install / ".agent/updates/jobs" / (job_id + ".json")
    ).read_bytes() == original_bytes
    assert not (install / "staged-marker").exists()
    assert (
        json.loads((pending[0] / "transaction.json").read_text())["phase"]
        == "backed_out"
    )


@pytest.mark.parametrize("selected", [None, "b" * 32])
def test_interrupted_stale_restore_needs_original_explicit_job_id(
    interrupted_stale, selected
):
    install, backup, manifest, pending, job_id, runtime, original_bytes = (
        interrupted_stale
    )
    before = (pending[0] / "transaction.json").read_bytes()
    with pytest.raises(restore.Refused):
        restore._recover_pending(
            install, backup, manifest, pending, runtime(selected), True, lambda _: True
        )
    assert (pending[0] / "transaction.json").read_bytes() == before
    assert (install / "staged-marker").is_file()


def test_interrupted_recovery_never_applies_stale_acceptance_to_staged_tree(
    interrupted_stale,
):
    import time

    install, backup, manifest, pending, job_id, runtime, original_bytes = (
        interrupted_stale
    )
    jobs = install / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    staged = jobs / (job_id + ".json")
    staged.write_bytes(original_bytes)
    os.utime(staged, (time.time() - 1200, time.time() - 1200))
    with pytest.raises(restore.Refused):
        restore._recover_pending(
            install, backup, manifest, pending, runtime(job_id), True, lambda _: True
        )
    assert (install / "staged-marker").is_file()
    assert (
        json.loads((pending[0] / "transaction.json").read_text())["phase"]
        == "source_swapped"
    )


@pytest.mark.parametrize("shared_by", ["environment", "writable_mount"])
def test_renamed_original_checks_updaters_against_authoritative_install(
    interrupted_stale, shared_by
):
    install, backup, manifest, pending, job_id, runtime, original_bytes = (
        interrupted_stale
    )
    observed = runtime(job_id)
    cid = "c" * 64

    def docker(*args):
        if args[0] == "info":
            return json.dumps({"ID": "fixture-daemon"}).encode()
        if args[0] == "ps":
            return cid.encode()
        if args[0] == "inspect":
            return json.dumps(
                [
                    {
                        "Id": cid,
                        "Name": "/aava-update-" + ("b" * 12),
                        "Config": {
                            "Env": [
                                "AAVA_UPDATE_JOB_ID=" + ("b" * 32),
                                "PROJECT_ROOT="
                                + (
                                    str(install)
                                    if shared_by == "environment"
                                    else "/different"
                                ),
                            ]
                        },
                        "Mounts": (
                            []
                            if shared_by == "environment"
                            else [
                                {
                                    "Type": "bind",
                                    "RW": True,
                                    "Source": str(install),
                                    "Destination": "/fixture",
                                }
                            ]
                        ),
                        "State": {"Status": "exited"},
                    }
                ]
            ).encode()
        raise AssertionError(args)

    observed.docker = docker
    with pytest.raises(restore.Refused):
        observed._check_update_journal(
            pending[0] / "post-upgrade", authoritative_install=install
        )


def test_new_transaction_records_the_original_explicit_stale_choice(tmp_path):
    import runpy, time, types
    from datetime import datetime, timezone

    namespace = runpy.run_path(str(Path(__file__).with_name("test_rc_restore.py")))
    case = namespace["case"].__wrapped__(tmp_path)
    install = case[0]
    job_id = "a" * 32
    jobs = install / ".agent/updates/jobs"
    jobs.mkdir(parents=True)
    path = jobs / (job_id + ".json")
    path.write_text(
        json.dumps(
            {
                "job_id": job_id,
                "repo_root": str(install),
                "status": "running",
                "type": "update",
                "pre_update_branch": "main",
                "backup_dir_rel": ".agent/updates/backups/fixture",
                "started_at": datetime.fromtimestamp(
                    time.time() - 1200, timezone.utc
                ).isoformat(),
            }
        )
    )
    os.utime(path, (time.time() - 1200, time.time() - 1200))
    original = path.read_bytes()
    runtime = namespace["FakeRuntime"](restore, case)
    runtime.accept_stale_job = job_id
    runtime._stale_lease_owner = None
    for method in [
        "_check_update_journal",
        "_prove_no_updaters",
        "_readonly_update_leases",
    ]:
        setattr(
            runtime, method, types.MethodType(getattr(restore.Runtime, method), runtime)
        )

    def gateway(*args):
        if args[0] == "info":
            return json.dumps({"ID": case[2]["installation"]["daemon_id"]}).encode()
        if args[0] == "ps":
            return b""
        raise AssertionError(args)

    runtime.docker = gateway
    report = namespace["run"](
        restore, case, runtime, apply=True, confirm=lambda _: True
    )
    work = Path(report["recovery_directory"])
    assert (
        json.loads((work / "transaction.json").read_text())["accepted_stale_job"]
        == job_id
    )
    assert (
        work / "post-upgrade/.agent/updates/jobs" / (job_id + ".json")
    ).read_bytes() == original
