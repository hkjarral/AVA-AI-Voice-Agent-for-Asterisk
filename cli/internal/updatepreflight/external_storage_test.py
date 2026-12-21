"""Native external-containerd policy: no caller supplied storage paths."""
import importlib.util
from pathlib import Path
import copy
import pytest

spec = importlib.util.spec_from_file_location("storage_probe", Path(__file__).with_name("probe.py"))
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)

REPORT = """Type: io.containerd.content.v1
ID: content
Exports:
  root /stores/content

Type: io.containerd.snapshotter.v1
ID: overlayfs
Exports:
  root /stores/overlay

Type: io.containerd.metadata.v1
ID: bolt
Exports:
  path /stores/metadata/meta.db
"""


def test_live_plugin_paths_are_not_assumed_from_docker_root():
    assert p.external_plugin_paths(REPORT) == [
        "/stores/content", "/stores/content/blobs", "/stores/overlay",
        "/stores/overlay/snapshots", "/stores/metadata",
    ]


@pytest.mark.parametrize("report", [
    REPORT + REPORT,
    REPORT.replace("Exports:\n  root /stores/overlay", "Error:\n  Message: failed\nExports:\n  root /stores/overlay"),
    REPORT.replace("/stores/content", "../content"),
    REPORT.replace("root /stores/overlay", "root /"),
    REPORT.replace("path /stores/metadata/meta.db", "path /stores/meta.db\n  path /elsewhere/meta.db"),
    REPORT.replace("ID: overlayfs", "ID: custom"),
])
def test_unverifiable_plugin_roots_refuse(report):
    with pytest.raises(p.Refusal):
        p.external_plugin_paths(report)


def test_storage_capacity_groups_real_devices_and_adds_backup_once():
    measured = {"docker_free": 100*p.G, "project_free": 100*p.G,
                "snapshot_required": 3*p.G, "same_filesystem": False,
                "project_device": 8, "docker_device": 7,
                "external_stores": [{"device": 8, "free": 20*p.G}, {"device": 8, "free": 20*p.G}, {"device": 9, "free": 10*p.G}]}
    p.assess(p.requirements(["ai_engine"]), measured)
    # The engine plus build headroom needs 5 GiB. Only the project
    # device also needs the 3 GiB backup, even with two store entries.
    measured["external_stores"][0]["free"] = 8*p.G
    measured["external_stores"][2]["free"] = 5*p.G
    p.assess(p.requirements(["ai_engine"]), measured)
    measured["external_stores"][0]["free"] -= 1
    with pytest.raises(p.Refusal, match="external containerd"):
        p.assess(p.requirements(["ai_engine"]), measured)
    measured["external_stores"][0]["free"] = 20*p.G
    measured["external_stores"][2]["free"] -= 1
    with pytest.raises(p.Refusal, match="external containerd"):
        p.assess(p.requirements(["ai_engine"]), measured)


def test_evidence_rejects_identity_replay_and_writable_or_unknown_records():
    for value in [{}, {"version": 1}, {"version": 999}]:
        with pytest.raises(p.Refusal):
            p.validate_external_evidence(value, {"ID": "engine", "DockerRootDir": "/docker", "Containerd": {"Address": "/run/containerd.sock"}})


def runtime_fixture(tmp_path, monkeypatch):
    from types import SimpleNamespace
    prefix = tmp_path / "runtime"
    prefix.mkdir()
    boot = "12345678-1234-1234-1234-123456789abc"
    (prefix / "boot").write_text(boot)
    roots = ["/content", "/content/blobs", "/overlay", "/overlay/snapshots", "/metadata"]
    topology = b"1 0 8:1 / / rw - ext4 /dev/test rw\n"
    (prefix / "mountinfo").write_bytes(topology)
    evidence = {"version": 1, "engine_id": "engine", "docker_root": "/docker",
                "address": "/run/containerd.sock", "boot": boot,
                "mounts": p.storage_mounts(topology, roots), "stores": []}
    for name, pid in [("dockerd", 100), ("containerd", 200)]:
        directory = prefix / name
        directory.mkdir()
        (directory / "stat").write_bytes(str(pid).encode() + b" (" + name.encode() + b") " + b" ".join([b"S"] + [b"0"]*18 + [b"1234"] + [b"0"]*10))
        (directory / "cmdline").write_bytes(name.encode() + b"\0")
        (directory / "exe").write_bytes(b"binary")
        (directory / "net").mkdir()
        (directory / "net/unix").write_text("Num RefCount Protocol Flags Type St Inode Path\n0: 2 0 00010000 0001 01 987 /run/" + name + ".sock\n")
        (directory / "fdinfo").write_text("ino:\t987\n")
        st = (directory / "exe").stat()
        evidence[name] = {"pid": pid, "start": "1234", "cmdline": p.hashlib.sha256((directory / "cmdline").read_bytes()).hexdigest(), "exe_device": st.st_dev, "exe_inode": st.st_ino, "exe_path": "/usr/bin/" + name, "socket": {"path": "/run/" + name + ".sock", "inode": "987", "fd": 3}}
    for i, root in enumerate(roots):
        path = prefix / ("store" + str(i))
        path.write_bytes(b"")
        st = path.stat()
        evidence["stores"].append({"path": root, "device": st.st_dev, "inode": st.st_ino})
    marker = prefix / "marker"
    marker.write_bytes(b"")
    st = marker.stat()
    evidence["marker"] = {"path": "/var/lib/aava-update-storage/" + p.hashlib.sha256(b"engine").hexdigest() + ".capacity", "device": st.st_dev, "inode": st.st_ino}
    original = p.os.stat
    def root_stat(path, *a, **kw):
        st = original(path, *a, **kw)
        if str(path).startswith(str(prefix)):
            return SimpleNamespace(st_uid=0, st_mode=st.st_mode & ~0o022, st_size=st.st_size, st_dev=st.st_dev, st_ino=st.st_ino)
        return st
    monkeypatch.setattr(p.os, "stat", root_stat)
    return prefix, evidence


def test_runtime_reads_current_capacity_not_evidence_claim(tmp_path, monkeypatch):
    prefix, evidence = runtime_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(p, "free", lambda path: 77*p.G)
    result = p.verify_external_runtime(evidence, str(prefix))
    assert len(result) == len(evidence["stores"]) > 0
    assert all(item["free"] == 77*p.G for item in result)
    rows = p.capacity_report(p.requirements([]), {
        "external_stores": result, "docker_free": 77*p.G, "project_free": 77*p.G,
    })["filesystems"]
    assert sum(row["kind"] == "containerd" for row in rows) == 1
    assert "free" not in str(evidence)


@pytest.mark.parametrize("change", ["boot", "stat", "cmdline", "exe", "mount", "store", "deep_mount", "socket_path"])
def test_runtime_refuses_restarts_replacement_or_mount_drift(tmp_path, monkeypatch, change):
    prefix, evidence = runtime_fixture(tmp_path, monkeypatch)
    if change == "boot":
        (prefix / "boot").write_text("other-boot")
    elif change in {"stat", "cmdline"}:
        (prefix / "containerd" / change).write_text("changed")
    elif change == "exe":
        evidence["containerd"]["exe_inode"] += 1
    elif change == "socket_path":
        (prefix / "containerd" / "net/unix").write_text("Num RefCount Protocol Flags Type St Inode Path\n0: 2 0 00010000 0001 01 988 /run/containerd.sock\n")
    elif change == "mount":
        (prefix / "mountinfo").write_bytes(b"1 0 8:2 / / rw - ext4 /dev/other rw\n")
    elif change == "deep_mount":
        with (prefix / "mountinfo").open("ab") as stream:
            stream.write(b"2 1 8:2 / /content/blobs/sha256 rw - ext4 /dev/other rw\n")
    else:
        evidence["marker"]["inode"] += 1
    with pytest.raises((p.Refusal, IndexError)):
        p.verify_external_runtime(evidence, str(prefix))


def test_unrecognized_deep_mount_refuses_even_during_preparation():
    with pytest.raises(p.Refusal):
        p.storage_mounts(b"1 0 8:1 / / rw - ext4 /dev/test rw\n2 1 8:2 / /content/blobs/sha256 rw - ext4 /dev/other rw\n", ["/content", "/content/blobs"])


def test_normal_nonroot_host_falls_back_to_installed_admin_helper(monkeypatch):
    info = {"Driver": "overlayfs", "DriverStatus": [["driver-type", "io.containerd.snapshotter.v1"]], "Containerd": {"Address": "/run/containerd.sock"}}
    monkeypatch.delenv("AAVA_PREFLIGHT_WEB", raising=False)
    monkeypatch.setattr(p, "check_builder", lambda: None)
    monkeypatch.setattr(p, "command", lambda *a: p.json.dumps(info))
    monkeypatch.setattr(p, "measure_local", lambda *a: (_ for _ in ()).throw(p.LocalExternalEvidenceUnavailable()))
    called = []
    exists = p.os.path.exists
    monkeypatch.setattr(p.os.path, "exists", lambda path: path != "/.dockerenv" and exists(path))
    measured = {"docker_free": 20*p.G, "project_free": 20*p.G,
                "external_stores": [{"device": 8, "free": 20*p.G}]}
    monkeypatch.setattr(p, "measure_external_host", lambda *a: called.append(a) or measured)
    monkeypatch.setattr(p, "check_spool", lambda *a: None)
    assert p.run("/install", [])["capacity"]["external_verified"] is True
    assert called == [(info, "/install")]


@pytest.mark.parametrize("failure", [None, "leaf", "unavailable", "identity"])
def test_775_admin_image_receives_candidate_source_and_scoped_metadata_binds(tmp_path, monkeypatch, failure):
    prefix, evidence = runtime_fixture(tmp_path, monkeypatch)
    info = {"ID": "engine", "DockerRootDir": "/docker", "Containerd": {"Address": "/run/containerd.sock"}, "ServerVersion": "29.0.0"}
    image = "sha256:" + "a"*64
    injected = "# candidate preflight, independent of installed 7.7.5 source"
    monkeypatch.setattr(p, "EMBEDDED_SOURCE", injected, raising=False)
    monkeypatch.setattr(p.os, "getuid", lambda: 1000)
    calls = []
    def command(args, **kwargs):
        if args[:2] == ["docker", "inspect"]:
            return p.json.dumps([{"Image": image, "Config": {"Labels": {"com.docker.compose.service": "admin_ui"}}, "Mounts": [{"Source": "/install", "Destination": "/app/project"}]}])
        calls.append(args)
        assert kwargs["input"] == injected
        assert image in args and "--pull=never" in args and "--cap-drop=ALL" in args
        mode = args[args.index("--helper")+1]
        assert ("--memory=64m" in args) == (mode != "measure")
        if mode == "storage-discover":
            return p.json.dumps({"evidence": evidence, "digest": "a"*64})
        if mode == "measure":
            mounts = [arg for arg in args if arg.startswith("type=bind")]
            assert all(arg.endswith(",readonly") for arg in mounts)
            if len(calls) == 2:
                assert "type=bind,src=/proc/100/net/unix,dst=/external/dockerd/net/unix,readonly" in mounts
                if failure == "identity":
                    raise p.Refusal("Evidence mismatch")
                if failure:
                    raise p.NetworkTableMountError("Cannot mount socket table")
            else:
                assert len(calls) == 3
                assert [arg for arg in mounts if "/net" in arg] == [
                    "type=bind,src=/proc/100/net,dst=/external/dockerd/net,bind-recursive=disabled,readonly",
                    "type=bind,src=/proc/200/net,dst=/external/containerd/net,bind-recursive=disabled,readonly",
                ]
                assert [a for a in args if "/net" not in a] == [a for a in calls[1] if "/net" not in a]
                if failure == "unavailable":
                    raise p.NetworkTableMountError("Cannot mount directory")
            assert not any("sock,dst=" in arg or "src=/proc,dst=" in arg or "src=/,dst=" in arg for arg in mounts)
            assert not any("src=/content" in arg or "src=/overlay" in arg or "src=/metadata" in arg for arg in mounts)
            assert any("dst=/external/marker,readonly" in arg for arg in mounts)
            assert not any("fdinfo" in arg or (arg.startswith("type=bind,src=/proc/") and "/exe,dst=" in arg) for arg in mounts)
            assert any("src=/usr/bin/containerd,dst=/external/containerd/exe,readonly" in arg for arg in mounts)
            return p.json.dumps({"project_uid": 1000, "project_gid": 1000, "project_inode": 42,
                                 "project_device": 1, "spool_exists": False, "docker_free": 40*p.G,
                                 "project_free": 40*p.G, "external_stores": [{"device": 2, "free": 40*p.G}]})
        return p.json.dumps({"snapshot_required": 2*p.G} if mode == "spool" else {})
    monkeypatch.setattr(p, "command", command)
    if failure in ("unavailable", "identity"):
        with pytest.raises(p.ExternalEvidenceUnavailable):
            p.measure_web(info, "/install")
        assert len(calls) == (2 if failure == "identity" else 3)
        return
    result = p.measure_web(info, "/install")
    assert result["external_stores"][0]["free"] == 40*p.G
    assert len(calls) == (5 if failure else 4)


def test_remote_external_daemon_never_uses_local_checkout_capacity(monkeypatch):
    monkeypatch.setenv("DOCKER_HOST", "tcp://remote.example:2376")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    called = []
    monkeypatch.setattr(p, "measure_web", lambda *a: called.append(a))
    with pytest.raises(p.Refusal):
        p.measure_external_host({"Containerd": {"Address": "/run/containerd.sock"}}, "/install")
    assert not called


def test_nonroot_native_socket_activated_host_checks_local_process_and_checkout(tmp_path, monkeypatch):
    prefix, evidence = runtime_fixture(tmp_path, monkeypatch)
    evidence["dockerd"]["socket"]["path"] = "/run/docker.sock"
    (prefix / "dockerd" / "net/unix").write_text("Num RefCount Protocol Flags Type St Inode Path\n0: 2 0 00010000 0001 01 987 /run/docker.sock\n")
    info = {"ID": "engine", "DockerRootDir": "/docker", "Containerd": {"Address": "/run/containerd.sock"}}
    project = tmp_path / "install"
    project.mkdir()
    st = project.stat()
    measured = {"_external_identity": evidence, "project_device": st.st_dev, "project_inode": st.st_ino}
    monkeypatch.setattr(p, "docker_endpoint", lambda: "/run/docker.sock")
    monkeypatch.setattr(p, "measure_web", lambda *a: copy.deepcopy(measured))
    class Peer:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def settimeout(self, value): pass
        def connect(self, path): assert path == "/run/docker.sock"
        def getsockopt(self, *args): return p.struct.pack("3i", 1, 0, 0)
    monkeypatch.setattr(p.socket, "SO_PEERCRED", 17, raising=False)
    monkeypatch.setattr(p.socket, "socket", lambda *a: Peer())
    read = p.bounded_read
    def local_read(path, limit=65536):
        if path == "/proc/1/comm": return b"systemd\n"
        if path == "/proc/sys/kernel/random/boot_id": return read(prefix / "boot", limit)
        for name in ("dockerd", "containerd"):
            base = "/proc/" + str(evidence[name]["pid"]) + "/"
            if str(path).startswith(base):
                tail = str(path)[len(base):]
                return read(prefix / name / tail, limit)
        return read(path, limit)
    monkeypatch.setattr(p, "bounded_read", local_read)
    assert p.measure_external_host(info, str(project))["project_inode"] == st.st_ino
    measured["project_inode"] += 1
    with pytest.raises(p.Refusal):
        p.measure_external_host(info, str(project))


@pytest.mark.parametrize("code,detail,eligible", [
    (127, 'no such file or directory', True),
    (127, 'permission denied', False),
    (125, 'no such file or directory', False),
])
def test_proc_table_retry_only_for_specific_startup_failure(monkeypatch, code, detail, eligible):
    from types import SimpleNamespace
    error = ('runc create failed: error mounting "/proc/100/net/unix" to rootfs at '
             '"/external/dockerd/net/unix": mount src=/proc/100/net/unix: ' + detail)
    monkeypatch.setattr(p.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=code, stderr=error))
    for role in ("measure", "spool", "storage-discover"):
        with pytest.raises(p.Refusal) as caught:
            p.command(["docker", "run", "--helper", role])
        assert isinstance(caught.value, p.NetworkTableMountError) == (eligible and role == "measure")
