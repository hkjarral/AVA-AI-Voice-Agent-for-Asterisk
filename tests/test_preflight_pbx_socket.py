"""Disposable evidence only: never inspect or change a host PBX."""

import importlib.util
from pathlib import Path
from dataclasses import replace
import pytest

PATH = Path(__file__).resolve().parents[1] / "scripts/pbx_socket_readiness.py"
spec = importlib.util.spec_from_file_location("pbx_socket_readiness", PATH)
module = importlib.util.module_from_spec(spec)
import sys

sys.modules[spec.name] = module
spec.loader.exec_module(module)


class Fixture:
    def __init__(self, **changes):
        self.current = module.Evidence(
            socket_device=1,
            socket_inode=10,
            uid=100,
            gid=100,
            mode=0o555,
            pid=123,
            start="42",
            executable_device=1,
            executable_inode=20,
        )
        self.current = replace(self.current, **changes)
        self.writes = []
        self.reads = 0
        self.changed = False
        self.privileged = True

    def evidence(self):
        self.reads += 1
        return (
            replace(self.current, socket_inode=99)
            if self.changed and self.reads > 1
            else self.current
        )

    def owner_write(self, evidence):
        self.writes.append(evidence.mode | 0o200)
        self.current = replace(self.current, mode=evidence.mode | 0o200)

    def owner_access(self, evidence):
        return True

    def is_privileged(self):
        return self.privileged


def test_check_only_reports_action_without_mutation():
    f = Fixture()
    assert module.assess(f, apply=False)["status"] == "needs_owner_write"
    assert f.writes == []


def test_only_owner_write_is_added_and_repeat_is_noop():
    f = Fixture(mode=0o1555)
    assert module.assess(f, apply=True)["status"] == "corrected"
    assert f.writes == [0o1755]
    assert module.assess(f, apply=True)["status"] == "ready"
    assert f.writes == [0o1755]


def test_existing_owner_write_never_changes_mode():
    f = Fixture(mode=0o755)
    assert module.assess(f, apply=True)["status"] == "ready"
    assert not f.writes


@pytest.mark.parametrize("field,value", [("uid", 0), ("pid", 0)])
def test_root_or_missing_daemon_is_not_eligible(field, value):
    f = Fixture(**{field: value})
    assert module.assess(f, apply=True)["status"] == "unverified"
    assert not f.writes


def test_unprivileged_apply_and_changed_identity_fail_closed():
    f = Fixture()
    f.privileged = False
    assert module.assess(f, apply=True)["status"] == "needs_privilege"
    assert not f.writes
    f = Fixture()
    f.changed = True
    assert module.assess(f, apply=True)["status"] == "changed"
    assert not f.writes


@pytest.mark.parametrize(
    "error", [OSError("private detail"), module.Unverified("private detail")]
)
def test_failed_proof_is_fixed_guidance_with_no_private_error(error):
    f = Fixture()

    def fail():
        raise error

    f.evidence = fail
    result = module.assess(f, apply=True)
    assert result["status"] == "unverified" and "private detail" not in str(result)
    assert not f.writes


def test_shell_wires_only_canonical_local_preflight_path():
    text = (PATH.parents[1] / "preflight.sh").read_text()
    assert "check_pbx_socket_readiness" in text
    block = text.split("check_pbx_socket_readiness() {", 1)[1].split("\n}", 1)[0]
    assert "ASTERISK_FOUND" in block and "APPLY_FIXES" in block
    assert "pbx_socket_readiness.py" in block
    assert "--apply-fixes" in block
    assert "chmod" not in block and "chown" not in block


def test_installer_already_delegates_to_privileged_preflight():
    text = (PATH.parents[1] / "install.sh").read_text()
    assert "${SUDO} ./preflight.sh --apply-fixes" in text


def test_descriptor_walk_refuses_symlink_leaf_and_parent(tmp_path):
    import os

    folder = tmp_path / "real"
    folder.mkdir()
    (folder / "leaf").write_text("fixture")
    (tmp_path / "alias").symlink_to(folder, target_is_directory=True)
    (folder / "link").symlink_to(folder / "leaf")
    for path in (tmp_path / "alias" / "leaf", folder / "link"):
        with pytest.raises(OSError):
            module._open_chain(str(path), os.O_RDONLY)
    fd, dirs = module._open_chain(str(folder / "leaf"), os.O_RDONLY)
    try:
        assert os.read(fd, 7) == b"fixture"
    finally:
        os.close(fd)
        for parent in dirs:
            os.close(parent)


def test_bound_chmod_cannot_follow_a_replacement_path(tmp_path, monkeypatch):
    import os, stat

    path = tmp_path / "socket-standin"
    path.write_text("old")
    path.chmod(0o400)
    fd = os.open(path, os.O_RDONLY)
    replacement = tmp_path / "new"
    replacement.write_text("new")
    replacement.chmod(0o400)
    replacement.replace(path)
    system = module.LocalSystem()
    system.fd = fd
    evidence = Fixture(mode=0o400).current
    monkeypatch.setattr(system, "evidence", lambda: evidence)
    monkeypatch.setattr(system, "is_privileged", lambda: True)
    monkeypatch.setattr(module, "_host", lambda: None)
    writes = []
    monkeypatch.setattr(
        module.os, "chmod", lambda target, mode: writes.append((target, mode))
    )
    try:
        system.owner_write(evidence)
        assert writes == [("/proc/self/fd/" + str(fd), 0o600)]
        assert stat.S_IMODE(path.stat().st_mode) == 0o400
    finally:
        system.close()


def test_main_disallows_any_target_override(monkeypatch):
    monkeypatch.setattr(module.sys, "argv", ["readiness", "--path", "/tmp/untrusted"])
    with pytest.raises(SystemExit) as exc:
        module.main()
    assert exc.value.code == 2


def test_unknown_platform_refuses_without_opening_socket(monkeypatch):
    system = module.LocalSystem()
    monkeypatch.setattr(module.sys, "platform", "darwin")
    assert module.assess(system, apply=True)["status"] == "unverified"
    assert system.fd is None


def test_owner_bit_alone_does_not_prove_live_access():
    f = Fixture(mode=0o755)
    f.owner_access = lambda evidence: False
    assert module.assess(f, apply=True)["status"] == "unverified"
    assert not f.writes


@pytest.fixture
def local_proof(monkeypatch):
    """Every kernel/process/socket observation is synthetic; no host reads."""
    from types import SimpleNamespace
    import io, stat

    monkeypatch.setattr(module, "os", SimpleNamespace(**vars(module.os)))
    module.os.path = SimpleNamespace(**vars(module.os.path))
    monkeypatch.setattr(module, "socket", SimpleNamespace(**vars(module.socket)))
    monkeypatch.setattr(module, "select", SimpleNamespace(**vars(module.select)))
    state = {
        "uid": 100,
        "gid": 100,
        "pid": 123,
        "exe": "/usr/sbin/asterisk",
        "dead": False,
        "namespace": "same",
        "container": False,
        "socket_uid": 100,
        "symlink": False,
    }
    socket_info = SimpleNamespace(
        st_dev=1, st_ino=10, st_uid=100, st_gid=100, st_mode=stat.S_IFSOCK | 0o555
    )
    binary = SimpleNamespace(
        st_dev=1, st_ino=20, st_uid=0, st_gid=0, st_mode=stat.S_IFREG | 0o755
    )
    parent = SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o755)
    monkeypatch.setattr(module.sys, "platform", "linux")
    monkeypatch.setattr(module, "_host", lambda: None)
    monkeypatch.setattr(
        module.os, "O_PATH", getattr(module.os, "O_PATH", 0x200000), raising=False
    )
    monkeypatch.setattr(module.os, "pidfd_open", lambda pid: 4, raising=False)
    monkeypatch.setattr(module.os.path, "exists", lambda path: state["container"])

    def fstat(fd):
        if fd == 1:
            return replace_info(socket_info, st_uid=state["socket_uid"])
        return binary if fd == 2 else parent

    def replace_info(info, **kw):
        return SimpleNamespace(**{**vars(info), **kw})

    monkeypatch.setattr(module.os, "fstat", fstat)
    monkeypatch.setattr(module.os, "close", lambda fd: None)
    monkeypatch.setattr(
        module,
        "_open_chain",
        lambda path, flags: (1, [3]) if path == module.SOCKET else (2, [3]),
    )
    monkeypatch.setattr(
        module.os,
        "readlink",
        lambda path: (
            state["exe"]
            if path.endswith("/exe")
            else state["namespace"] if "/123/" in path else "same"
        ),
    )
    monkeypatch.setattr(
        module.os,
        "stat",
        lambda path, **kw: binary if path.endswith("/exe") else fstat(1),
    )

    def read(path, *args, **kwargs):
        if path.endswith("/cgroup"):
            return io.StringIO("0::/\n")
        if path.endswith("/status"):
            return io.StringIO(
                "Uid:\t"
                + ("\t".join([str(state["uid"])] * 4))
                + "\nGid:\t"
                + ("\t".join([str(state["gid"])] * 4))
                + "\n"
            )
        if path.endswith("/stat"):
            return io.StringIO("123 (asterisk) " + " ".join(["0"] * 19 + ["42"]))
        raise AssertionError("unexpected host read: " + path)

    monkeypatch.setattr(module, "open", read, raising=False)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def settimeout(self, value):
            assert value <= 1

        def connect(self, path):
            assert path == "/proc/self/fd/1"

        def getsockopt(self, *args):
            return module.struct.pack("3i", state["pid"], state["uid"], state["gid"])

    monkeypatch.setattr(module.socket, "SO_PEERCRED", 17, raising=False)
    monkeypatch.setattr(module.socket, "socket", lambda *args: Client())
    monkeypatch.setattr(
        module.select, "select", lambda *args: ([4] if state["dead"] else [], [], [])
    )
    return state


def test_local_kernel_proof_accepts_only_bound_peer(local_proof):
    system = module.LocalSystem()
    evidence = system.evidence()
    assert (evidence.uid, evidence.pid, evidence.start) == (100, 123, "42")
    system.close()


@pytest.mark.parametrize(
    "change",
    [
        {"uid": 0},
        {"socket_uid": 101},
        {"gid": 101},
        {"pid": 0},
        {"exe": "/tmp/asterisk"},
        {"dead": True},
        {"namespace": "other"},
        {"container": True},
    ],
)
def test_local_kernel_proof_refuses_ambiguous_or_untrusted_context(local_proof, change):
    local_proof.update(change)
    system = module.LocalSystem()
    try:
        with pytest.raises(module.Unverified):
            system.evidence()
    finally:
        system.close()


def test_update_does_not_automatically_escalate_host_permissions():
    text = (PATH.parents[1] / "cli/cmd/agent/update.go").read_text()
    assert "Host PBX socket preparation is separate" in text
    assert "sudo ./preflight.sh --apply-fixes" in text
    assert 'exec.Command("sudo", "./preflight.sh"' not in text


def test_owner_probe_reaps_child_without_killing_reused_pid(local_proof, monkeypatch):
    system = module.LocalSystem()
    system.fd = 1
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module.os, "fork", lambda: 77)
    monkeypatch.setattr(module.os, "waitpid", lambda pid, flags: (77, 0))
    monkeypatch.setattr(
        module.os, "kill", lambda *args: pytest.fail("must not signal a reaped PID")
    )
    assert system.owner_access(Fixture().current)


def test_owner_probe_timeout_kills_and_reaps_only_its_synthetic_child(
    local_proof, monkeypatch
):
    from types import SimpleNamespace

    system = module.LocalSystem()
    system.fd = 1
    monkeypatch.setattr(module.os, "geteuid", lambda: 0)
    monkeypatch.setattr(module.os, "fork", lambda: 77)
    calls = []
    monkeypatch.setattr(
        module.os,
        "waitpid",
        lambda pid, flags: calls.append(("wait", pid, flags)) or (pid, 0),
    )
    monkeypatch.setattr(
        module.os, "kill", lambda pid, sig: calls.append(("kill", pid, sig))
    )
    ticks = iter([0, 3])
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    assert not system.owner_access(Fixture().current)
    assert calls == [("kill", 77, module.signal.SIGKILL), ("wait", 77, 0)]


@pytest.mark.parametrize(
    "code,out,err,accepted",
    [
        (1, b"none\n", b"", True),
        (0, b"docker\n", b"", False),
        (1, b"", b"", False),
        (2, b"none\n", b"", False),
        (1, b"none\n", b"warning", False),
    ],
)
def test_positive_host_probe_is_bounded_and_rejects_ambiguous_results(
    monkeypatch, code, out, err, accepted
):
    from types import SimpleNamespace
    import stat

    monkeypatch.setattr(module, "os", SimpleNamespace(**vars(module.os)))
    monkeypatch.setattr(module, "_open_chain", lambda *args: (100, []))
    monkeypatch.setattr(
        module.os,
        "fstat",
        lambda fd: SimpleNamespace(st_mode=stat.S_IFREG | 0o755, st_uid=0),
    )
    monkeypatch.setattr(module.os, "close", lambda fd: None)

    def run(args, **kwargs):
        assert args == ["/proc/self/fd/100", "--container"]
        assert kwargs["timeout"] == 2 and kwargs["pass_fds"] == (100,)
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)

    monkeypatch.setattr(module.subprocess, "run", run)
    if accepted:
        module._host()
    else:
        with pytest.raises(module.Unverified):
            module._host()


def test_strong_host_proof_is_required_only_at_mutation_boundary(
    local_proof, monkeypatch
):
    system = module.LocalSystem()
    evidence = system.evidence()

    def unavailable():
        raise module.Unverified()

    monkeypatch.setattr(module, "_host", unavailable)
    assert system.evidence() == evidence
    monkeypatch.setattr(system, "is_privileged", lambda: True)
    monkeypatch.setattr(
        module.os, "chmod", lambda *args: pytest.fail("unproven host must never chmod")
    )
    with pytest.raises(module.Unverified):
        system.owner_write(evidence)
    system.close()


def test_zero_socket_gid_refuses_both_probe_and_permission_change():
    system = Fixture(gid=0)
    assert module.assess(system, apply=True)["status"] == "unverified"
    assert not system.writes


def test_reports_permission_change_if_subsequent_access_probe_fails():
    system = Fixture()
    system.owner_access = lambda _: False
    result = module.assess(system, apply=True)
    assert result["status"] == "changed_unverified"
    assert system.writes == [0o755]
