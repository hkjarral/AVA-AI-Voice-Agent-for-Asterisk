"""Run the Web reader's actual root-command entrypoint against disposable Git data."""
import base64
import io
import os
import stat
import subprocess
import tarfile

import pytest

from api import system


def _git(root, *args):
    return subprocess.check_output(["git", "-c", f"safe.directory={root}", "-C", str(root), *args], text=True).strip()


def _index_state(root):
    index = root / ".git/index"
    info = index.stat()
    return (index.read_bytes(), info.st_ino, info.st_uid, info.st_gid, info.st_mode)


@pytest.mark.asyncio
@pytest.mark.parametrize("execution", [
    "local",
    pytest.param("linux-root", marks=pytest.mark.skipif(
        not os.getenv("U1_ROOT_GIT_IMAGE"), reason="requires a disposable local Linux Git image",
    )),
])
@pytest.mark.parametrize("change", ["clean", "stat-only", "ctime-only", "binary-stat-only", "binary-modified", "modified", "staged", "deleted", "untracked", "mode", "untagged", "corrupt-index"])
async def test_web_status_root_command_preserves_index(monkeypatch, tmp_path, change, execution):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_OPTIONAL_LOCKS", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Synthetic")
    _git(root, "config", "user.email", "synthetic@example.invalid")
    tracked = root / "tracked"
    if change == "ctime-only":
        tracked.write_bytes(b"")
    elif change in {"binary-stat-only", "binary-modified"}:
        tracked.write_bytes(b"\x00\xffunchanged\x00")
    else:
        tracked.write_text("unchanged\n")
    _git(root, "add", "tracked")
    _git(root, "commit", "-qm", "fixture")
    if change != "untagged":
        _git(root, "tag", "v0.0.1")
    if change in {"stat-only", "binary-stat-only"}:
        info = tracked.stat()
        os.utime(tracked, ns=(info.st_atime_ns, info.st_mtime_ns + 60_000_000_000))
    elif change == "ctime-only":
        info = tracked.stat()
        tracked.chmod(stat.S_IMODE(info.st_mode))
        after = tracked.stat()
        assert (after.st_ino, after.st_uid, after.st_gid, after.st_mode, after.st_mtime_ns) == (
            info.st_ino, info.st_uid, info.st_gid, info.st_mode, info.st_mtime_ns)
        assert after.st_ctime_ns != info.st_ctime_ns
    elif change == "binary-modified":
        tracked.write_bytes(b"\x00\xffUnchanged\x00")
    elif change in {"modified", "staged"}:
        tracked.write_text("changed\n")
        if change == "staged":
            _git(root, "add", "tracked")
    elif change == "deleted":
        tracked.unlink()
    elif change == "untracked":
        (root / "operator-data").write_text("preserve\n")
    elif change == "mode":
        tracked.chmod(0o755)
    elif change == "corrupt-index":
        (root / ".git/index").write_bytes(b"synthetic invalid index")

    # Native runs prove same-UID invariance; the Linux container below separately
    # asserts a root reader with a UID1000-owned index.
    before = _index_state(root)
    calls = []
    payload = io.BytesIO()
    if execution == "linux-root":
        # Synthetic data travels in the container environment, never a host bind.
        with tarfile.open(fileobj=payload, mode="w:gz") as archive:
            archive.add(root, arcname=".")

    class Container:
        def __init__(self, result):
            self.result = result

        def wait(self, timeout):
            return {"StatusCode": self.result.returncode}

        def logs(self, *, stdout=True, stderr=True):
            return (self.result.stdout if stdout else b"") + (self.result.stderr if stderr else b"")

        def remove(self, force):
            pass

    class Containers:
        def run(self, _image, **kwargs):
            # Exercise the same entrypoint override that bypasses run.sh's owner drop.
            assert kwargs["entrypoint"] == ["bash", "-lc"]
            calls.append(kwargs)
            if execution == "linux-root":
                # Keep the actual command/environment selected by the Web API.
                # Only fixture setup/invariance checks surround its root entrypoint.
                wrapper = r'''
set -euo pipefail
test "$(id -u)" = 0
mkdir -p "$PROJECT_ROOT"
printf '%s' "$U1_FIXTURE" | base64 -d | gzip -d | tar -xf - -C "$PROJECT_ROOT"
chown -R 1000:1000 "$PROJECT_ROOT"
index="$PROJECT_ROOT/.git/index"
before="$(sha256sum "$index") $(stat -c '%i %u %g %a' "$index")"
test "$(stat -c '%u' "$index")" = 1000
code=0
bash -lc "$U1_WEB_COMMAND" || code=$?
after="$(sha256sum "$index") $(stat -c '%i %u %g %a' "$index")"
test "$before" = "$after"
exit "$code"
'''
                environment = {
                    **kwargs["environment"], "GIT_CONFIG_GLOBAL": "/dev/null",
                    "GIT_CONFIG_NOSYSTEM": "1",
                    "U1_FIXTURE": base64.b64encode(payload.getvalue()).decode(),
                    "U1_WEB_COMMAND": kwargs["command"][0],
                }
                args = ["docker", "--context", os.getenv("U1_DOCKER_CONTEXT", "orbstack"),
                        "run", "--rm", "--network", "none", "--user", "0",
                        "--entrypoint", "bash"]
                for key, value in environment.items():
                    args.extend(["--env", f"{key}={value}"])
                args.extend([os.environ["U1_ROOT_GIT_IMAGE"], "-lc", wrapper])
                return Container(subprocess.run(args, capture_output=True))
            return Container(subprocess.run(
                [*kwargs["entrypoint"], *kwargs["command"]],
                env={**os.environ, **kwargs["environment"]}, capture_output=True,
            ))

    class Docker:
        containers = Containers()

        def close(self):
            pass

    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(root))
    monkeypatch.setattr(system, "_current_project_head_sha", lambda: _git(root, "rev-parse", "HEAD"))
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", lambda *_a, **_k: "synthetic:reader")
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/unused/socket")
    monkeypatch.setattr(system.docker, "from_env", lambda: Docker())
    result = await system.updates_status(check_remote=False, build_updater=True, force=True)
    if change == "corrupt-index":
        assert "could not read the local checkout" in result.error
        assert result.local["head_sha"] == _git(root, "rev-parse", "HEAD")
        assert not result.local_status_available
        assert len(calls) == 1
        assert _index_state(root) == before
        return
    assert result.error is None
    dirty = change in {"binary-modified", "modified", "staged", "deleted", "mode"}
    description = _git(root, "rev-parse", "--short", "HEAD") if change == "untagged" else "v0.0.1"
    assert result.local["describe"] == description + ("-dirty" if dirty else "")
    assert len(calls) == 1
    assert _index_state(root) == before
