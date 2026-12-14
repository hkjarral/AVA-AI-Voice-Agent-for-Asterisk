import importlib.util
import subprocess
import sys
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location(
    "probe", Path(__file__).with_name("probe.py")
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
G = 1024**3


def test_selected_set_and_updater_budget():
    assert m.requirements([])["disk"] == 2 * G
    assert m.requirements(["ai_engine"])["disk"] == 5 * G
    assert m.requirements(["ai_engine", "admin_ui"])["disk"] == 9 * G
    assert m.requirements(["local_ai_server"])["disk"] == 18 * G
    assert m.requirements(["ava_agent"])["disk"] == 4 * G
    assert m.requirements(["ava_bot", "ava_agent"])["disk"] == 6 * G
    with pytest.raises(ValueError):
        m.requirements(["supplied"])


M = 1024**2


def _optional(mem_available, services):
    r = m.requirements(services)
    m.assess(r, {"docker_free": r["disk"], "project_free": 2 * G, "mem_total": 2 * G,
                 "mem_available": mem_available, "swap_free": 0})


def test_optional_installs_keep_runtime_headroom_after_their_limits():
    assert m.requirements(["ava_agent"])["runtime"] == 512 * M
    assert m.requirements(["ava_bot", "ava_agent"])["runtime"] == 512 * M
    _optional(512 * M + 768 * M, ["ava_agent"])
    with pytest.raises(m.Refusal, match="768 MiB") as refusal:
        _optional(512 * M + 768 * M - 1, ["ava_agent"])
    assert "Local AI" not in str(refusal.value)
    _optional(768 * M, ["ava_bot"])
    with pytest.raises(m.Refusal, match="768 MiB"):
        _optional(768 * M - 1, ["ava_bot"])


def test_runtime_headroom_is_only_for_optional_installs():
    # Engine and Admin updates keep their existing rules; Local AI keeps its own memory check.
    assert m.requirements(["ai_engine", "admin_ui"])["runtime"] is None
    _optional(M, ["ai_engine", "admin_ui"])
    assert m.requirements(["local_ai_server"])["runtime"] is None


def test_local_ai_measured_capacity_and_final_boundary():
    r = m.requirements(["local_ai_server"])
    m.assess(
        r,
        {
            "docker_free": r["disk"],
            "project_free": 2 * G,
            "mem_total": int(3.8 * G),
            "mem_available": 2 * G,
            "swap_free": 6 * G,
        },
    )
    with pytest.raises(m.Refusal, match="memory"):
        m.assess(
            r,
            {
                "docker_free": r["disk"],
                "project_free": 2 * G,
                "mem_total": int(3.8 * G),
                "mem_available": 2 * G,
                "swap_free": 0,
            },
        )


@pytest.mark.parametrize("disk", ["docker", "project"])
def test_disk_refusal_explains_the_correct_disk_without_automatic_cleanup(disk, monkeypatch):
    monkeypatch.setattr(m, "command", lambda *a: pytest.fail("a capacity refusal ran a command"))
    with pytest.raises(m.Refusal) as refusal:
        m.assess(m.requirements(["admin_ui"]), {
            "docker_free": 6 * G - 1 if disk == "docker" else 6 * G,
            "project_free": G, "snapshot_required": 2 * G + 1,
        })
    message = str(refusal.value)
    assert "docker_free" not in message and "project_free" not in message
    assert "docker system prune" not in message
    if disk == "docker":
        assert "5 GiB free" in message and "needs 6 GiB" in message
        assert "docker system df -v" in message and "docker builder prune --filter until=168h" in message
        assert "reclaimable" in message
    else:
        assert "1 GiB free" in message and "needs 3 GiB" in message
        assert "prune" not in message and "backup" in message.lower()


def test_spool_no_follow_and_probe_cleanup(tmp_path):
    spool = tmp_path / ".agent" / "updates" / "jobs"
    spool.mkdir(parents=True)
    m.check_spool(str(tmp_path))
    assert not list(spool.iterdir())
    spool.rmdir()
    spool.symlink_to(tmp_path)
    with pytest.raises(m.Refusal, match="symlink"):
        m.check_spool(str(tmp_path))


def test_cold_spool_checks_existing_ancestor_without_persistent_state(tmp_path):
    m.check_spool(str(tmp_path))
    assert list(tmp_path.iterdir()) == []


def test_web_mounts_only_sentinel_and_meminfo_and_fixed_project(monkeypatch):
    calls = []

    def fake(args, timeout=12, **kwargs):
        calls.append(args)
        if args[:2] == ["docker", "inspect"]:
            return (
                '[{"Image":"sha256:'
                + "a" * 64
                + '","Config":{"Labels":{"com.docker.compose.service":"admin_ui"}},"Mounts":[{"Source":"/install","Destination":"/app/project"}]}]'
            )
        if "measure" in args:
            return '{"docker_free":99999999999,"project_free":99999999999,"mem_total":99999999999,"mem_available":99999999999,"swap_free":0,"project_uid":1000,"project_gid":1000,"spool_exists":true}'
        return "{}"

    monkeypatch.setenv("HOSTNAME", "current-admin")
    monkeypatch.setenv("PROJECT_ROOT", "/app/project")
    monkeypatch.setattr(m, "command", fake)
    monkeypatch.setattr(m.os, "getuid", lambda: 1000)
    result = m.measure_web({"DockerRootDir": "/var/lib/docker", "ID": "daemon", "ServerVersion": "23.0.0"}, "/install")
    assert result["mem_total"] == 99999999999
    runs = [a for a in calls if a[:2] == ["docker", "run"]]
    assert len(runs) == 3
    for args in runs:
        if "measure" in args:
            assert not any(arg.startswith("--memory") for arg in args)
            assert args[args.index("-c") + 1] == m.MEASURE_BOOTSTRAP
            assert "type=bind,src=/proc/meminfo,dst=/meminfo,readonly" in args
        else:
            assert "--memory=64m" in args
    assert all(
        "--network=none" in a and "--cap-drop=ALL" in a and "--read-only" in a
        for a in runs
    )
    mounts = [a[i + 1] for a in runs for i, x in enumerate(a) if x == "--mount"]
    assert "type=bind,src=/var/lib/docker/engine-id,dst=/sentinel,readonly" in mounts
    assert not any("src=/var/lib/docker," in x for x in mounts)


@pytest.mark.skipif(sys.platform != "linux", reason="Docker helper runs on Linux")
@pytest.mark.parametrize("inherited", [48, 128])
def test_measure_limits_address_space_before_loading_probe(inherited):
    prefix = ("import resource; n = %d * 1024**2; "
              "resource.setrlimit(resource.RLIMIT_AS, (n, n)); ") % inherited
    script = Path(m.__file__).read_text().split('if __name__ == "__main__":')[0]
    output = subprocess.check_output(
        [sys.executable, "-I", "-S", "-c", prefix + m.MEASURE_BOOTSTRAP],
        input=(script + "\nprint(*resource.getrlimit(resource.RLIMIT_AS))").encode(),
    )
    assert list(map(int, output.split())) == [min(64, inherited) * 1024**2] * 2


def test_spool_denied_to_normal_writer(monkeypatch, tmp_path):
    def denied(*args, **kwargs):
        raise PermissionError("synthetic")

    monkeypatch.setattr(m.os, "rename", denied)
    with pytest.raises(m.Refusal, match="normal writer"):
        m.check_spool(str(tmp_path))
    assert not list(tmp_path.iterdir())


def test_custom_worker_is_unknown_not_admin_rootfs(monkeypatch):
    monkeypatch.setenv("BUILDX_BUILDER", "external-worker")
    monkeypatch.setattr(
        m, "command", lambda *a: pytest.fail("must not probe unrelated daemon")
    )
    with pytest.raises(m.Refusal, match="worker"):
        m.check_builder()


def test_wrong_sentinel_never_substitutes_local_root(monkeypatch, tmp_path):
    (tmp_path / "engine-id").write_text("different-daemon")
    monkeypatch.setattr(m, "free", lambda *a: pytest.fail("unverified filesystem"))
    with pytest.raises(m.Refusal, match="identity"):
        m.measure_local(
            {"DockerRootDir": str(tmp_path), "ID": "expected"}, str(tmp_path)
        )


def test_named_set_never_charges_unselected_local_ai():
    r = m.requirements(["ai_engine", "admin_ui"])
    m.assess(
        r,
        {
            "docker_free": r["disk"],
            "project_free": 2 * G,
            "mem_total": G,
            "mem_available": G,
            "swap_free": 0,
        },
    )
    assert r["local_ai"] is False


def test_legacy_rootful_local_daemon_needs_no_helper_image(monkeypatch, tmp_path):
    import builtins, io, socket, struct

    real_open = builtins.open
    real_stat = m.os.stat
    device = real_stat(tmp_path).st_dev

    def opened(path, *args, **kwargs):
        if path == "/proc/1234/comm":
            return io.StringIO("dockerd\n")
        if path in ("/proc/1234/mountinfo", "/proc/self/mountinfo"):
            return io.StringIO(
                f"1 0 {m.os.major(device)}:{m.os.minor(device)} / / rw - ext4 /dev/synthetic rw\n"
            )
        return real_open(path, *args, **kwargs)

    def stated(path, *a, **kw):
        if str(path).startswith("/proc/1234/root"):
            raise PermissionError("rootful process")
        return real_stat(path, *a, **kw)

    class Peer:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def settimeout(self, value):
            assert value == 2

        def connect(self, path):
            assert path == "/synthetic.sock"

        def getsockopt(self, *a):
            return struct.pack("3i", 1234, 0, 0)

    monkeypatch.setenv("DOCKER_HOST", "unix:///synthetic.sock")
    monkeypatch.delenv("DOCKER_CONTEXT", raising=False)
    monkeypatch.setattr(m.socket, "SO_PEERCRED", 17, raising=False)
    monkeypatch.setattr(m.socket, "socket", lambda *a: Peer())
    monkeypatch.setattr(builtins, "open", opened)
    monkeypatch.setattr(m.os, "stat", stated)
    monkeypatch.setattr(
        m,
        "memory",
        lambda path: {"MemTotal": 8 * G, "MemAvailable": 6 * G, "SwapFree": 0},
    )
    measured = m.measure_local(
        {"DockerRootDir": str(tmp_path), "ID": "legacy"}, str(tmp_path)
    )
    assert measured["docker_free"] > 0
    assert measured["same_filesystem"] is True


def test_snapshot_allowance_counts_metadata_and_refuses_links(tmp_path):
    (tmp_path / "config").mkdir()
    with (tmp_path / "config" / "large").open("wb") as stream:
        stream.truncate(2 * G)
    assert m.snapshot_allowance(str(tmp_path)) == 4 * G
    (tmp_path / "config" / "alias").symlink_to(tmp_path)
    with pytest.raises(m.Refusal, match="symlink"):
        m.snapshot_allowance(str(tmp_path))


def test_expected_runner_ownership_refuses_mixed_updater_state(monkeypatch, tmp_path):
    from types import SimpleNamespace

    (tmp_path / ".agent").mkdir()
    normal_stat = m.os.stat
    normal_lstat = m.os.lstat

    def statted(path, *args, **kwargs):
        if str(path) == str(tmp_path):
            return SimpleNamespace(st_uid=1000)
        return normal_stat(path, *args, **kwargs)

    def lstatted(path, *args, **kwargs):
        item = normal_lstat(path, *args, **kwargs)
        return SimpleNamespace(st_uid=2000, st_mode=item.st_mode)

    monkeypatch.setattr(m.os, "stat", statted)
    monkeypatch.setattr(m.os, "lstat", lstatted)
    with pytest.raises(m.Refusal, match="checkout-owner runner"):
        m.check_runner_spool(str(tmp_path))


def test_unknown_storage_backend_is_not_daemon_root_free_space():
    with pytest.raises(m.Refusal, match="storage driver"):
        m.check_storage_shape({"Driver": "zfs"})
    with pytest.raises(m.Refusal, match="external containerd"):
        m.check_storage_shape(
            {
                "Driver": "overlayfs",
                "Containerd": {"Address": "/run/containerd/containerd.sock"},
            }
        )
    m.check_storage_shape(
        {
            "Driver": "overlayfs",
            "Containerd": {
                "Address": "/run/user/501/docker/containerd/containerd.sock"
            },
        }
    )


@pytest.mark.parametrize("report, accepted", [
    ("Name: default\nDriver: docker\nNodes:\nName: default\n", True),
    ("Name: default\nDriver: docker-container\n", False),
    ("Name: default\nNodes:\nDriver: docker\n", False),
    ("Driver: docker\nDriver: remote\nNodes:\n", False),
])
def test_builder_inspection_accepts_only_one_native_driver_header(monkeypatch, report, accepted):
    def inspect(args):
        assert args == ["docker", "buildx", "inspect", "default"]
        return report
    monkeypatch.setattr(m, "command", inspect)
    monkeypatch.delenv("BUILDX_BUILDER", raising=False)
    if accepted:
        m.check_builder()
    else:
        with pytest.raises(m.Refusal):
            m.check_builder()


@pytest.mark.parametrize("total_mib,available_mib,allowed", [
    (49152, 32768, True), (64, 48, False), (49152, 2048, False),
])
def test_lxcfs_guest_memory_still_enforces_capacity(tmp_path, total_mib, available_mib, allowed):
    # Model the values visible to a reader inside a guest, including a real
    # 64 MiB limit. Never substitute the outer node's RAM for guest capacity.
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal: {total_mib * 1024} kB\nMemAvailable: {available_mib * 1024} kB\nSwapFree: 0 kB\n")
    values = m.memory(meminfo)
    req = m.requirements(["local_ai_server"])
    measured = dict(docker_free=req["disk"], project_free=2 * G, mem_total=values["MemTotal"],
                    mem_available=values["MemAvailable"], swap_free=values["SwapFree"])
    if allowed:
        m.assess(req, measured)
    else:
        with pytest.raises(m.Refusal, match="memory"):
            m.assess(req, measured)
