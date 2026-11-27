"""Opt-in local Linux proof for the complete Check updates Git lifecycle."""
import base64
import io
import os
from pathlib import Path
import shlex
import subprocess
import tarfile
import uuid

import pytest

from api import system


def _git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def test_owner_command_quotes_script_and_project_path(tmp_path):
    root = tmp_path / "project with ' quote $value"
    root.mkdir()
    literal = "synthetic ' $HOME $(not-a-command)"
    command = system._checkout_owner_command("printf '%s' " + shlex.quote(literal))
    result = subprocess.run(["bash", "-c", command], env={**os.environ, "PROJECT_ROOT": str(root)},
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == literal


@pytest.mark.parametrize("path_kind", ["relative", "missing", "file", "symlink"])
def test_owner_command_rejects_unverified_project_path(tmp_path, path_kind):
    marker = tmp_path / "must-not-run"
    path = tmp_path / path_kind
    if path_kind == "file":
        path.write_text("not a checkout")
    elif path_kind == "symlink":
        path.symlink_to(tmp_path, target_is_directory=True)
    selected = "relative" if path_kind == "relative" else str(path)
    command = system._checkout_owner_command("touch " + shlex.quote(str(marker)))
    result = subprocess.run(["bash", "-c", command], env={**os.environ, "PROJECT_ROOT": selected},
                            capture_output=True, text=True)
    assert result.returncode == 2
    assert not marker.exists()


@pytest.mark.asyncio
@pytest.mark.skipif(not os.getenv("U1_OWNER_GIT_IMAGE"), reason="requires a disposable local Linux owner-drop image")
@pytest.mark.parametrize("owner", [0, 1000])
async def test_remote_status_and_changelog_preserve_git_ownership(monkeypatch, tmp_path, owner):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "project"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "Synthetic")
    _git(root, "config", "user.email", "synthetic@example.invalid")
    (root / "tracked").write_text("unchanged\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "baseline")
    _git(root, "tag", "v0.0.1")
    _git(root, "clone", "--bare", "--no-hardlinks", str(root), str(root / "origin.git"))
    source = tmp_path / "source"
    _git(root, "clone", str(root / "origin.git"), str(source))
    _git(source, "config", "user.name", "Synthetic")
    _git(source, "config", "user.email", "synthetic@example.invalid")
    (source / "CHANGELOG.md").write_text("## [0.0.2] - 2000-01-01\n\n### Fixed\n\n- Synthetic update.\n")
    _git(source, "add", "CHANGELOG.md")
    _git(source, "commit", "-qm", "release")
    _git(source, "tag", "v0.0.2")
    _git(source, "push", "origin", "HEAD", "refs/tags/v0.0.2")
    _git(root, "remote", "add", "origin", str(root / "origin.git"))
    payload = io.BytesIO()

    def owned(info):
        info.uid = info.gid = owner
        info.uname = info.gname = ""
        return info

    with tarfile.open(fileobj=payload, mode="w:gz") as archive:
        archive.add(root, arcname=".", filter=owned)

    image = os.environ["U1_OWNER_GIT_IMAGE"]
    docker = ["docker", "--context", os.getenv("U1_DOCKER_CONTEXT", "orbstack")]
    volume = "ava-u1-owner-" + uuid.uuid4().hex
    calls = []

    def run(script, environment=None, user="0"):
        if owner == 0:
            script = ("export PATH=/usr/bin:/bin:/usr/sbin:/sbin; "
                      "if command -v gosu >/dev/null; then exit 97; fi; " + script)
        args = [*docker, "run", "--rm", "--network", "none", "--user", user,
                "--volume", f"{volume}:{root}", "--entrypoint", "bash"]
        for key, value in {"PROJECT_ROOT": str(root), "GIT_CONFIG_GLOBAL": "/dev/null",
                           "GIT_CONFIG_NOSYSTEM": "1", "GIT_ALLOW_PROTOCOL": "file",
                           # An already-correct root owner does not need gosu.
                           **({"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"} if owner == 0 else {}),
                           **(environment or {})}.items():
            args.extend(["--env", f"{key}={value}"])
        return subprocess.run([*args, image, "-lc", script], capture_output=True, timeout=60)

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
            assert kwargs["entrypoint"] == ["bash", "-lc"]
            calls.append(kwargs["command"][0])
            # Synthetic named volume replaces both production binds; no host
            # data, credentials or Docker socket enter this test container.
            return Container(run(kwargs["command"][0], kwargs["environment"]))

    class Docker:
        containers = Containers()

        def close(self):
            pass

    subprocess.run([*docker, "volume", "create", volume], check=True, capture_output=True)
    try:
        prepared = run('printf "%s" "$FIXTURE" | base64 -d | gzip -d | tar -xpf - -C "$PROJECT_ROOT"',
                       {"FIXTURE": base64.b64encode(payload.getvalue()).decode()})
        assert prepared.returncode == 0, prepared.stderr.decode()
        snapshot = 'sha256sum "$PROJECT_ROOT/.git/index"; stat -c "%i %u %g %a" "$PROJECT_ROOT/.git/index"'
        before = run(snapshot)
        assert before.returncode == 0
        monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(root))
        monkeypatch.setattr(system, "_current_project_head_sha", lambda: _git(root, "rev-parse", "HEAD"))
        monkeypatch.setattr(system, "_ensure_updater_image_for_ref", lambda *_a, **_k: image)
        monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/unused/socket")
        monkeypatch.setattr(system, "_UPDATES_STATUS_CACHE", {})
        monkeypatch.setattr(system.docker, "from_env", lambda: Docker())
        result = await system.updates_status(check_remote=True, build_updater=True, force=True)
        assert result.error is None
        assert result.update_available is True
        assert result.remote["latest_tag"] == "v0.0.2"
        assert "Synthetic update." in result.changelog_latest
        assert len(calls) == 4  # local read, remote tags, relation fetch, changelog fetch
        after = run(snapshot)
        assert after.returncode == 0 and after.stdout == before.stdout
        ownership = run(f'find "$PROJECT_ROOT/.git" \\( ! -uid {owner} -o ! -gid {owner} \\) -print')
        assert ownership.returncode == 0 and not ownership.stdout
        # Exercise the next real runner's ownership checks and owner re-exec.
        # A tiny baked-agent stand-in ends plan mode before any Docker work.
        runner = (Path(__file__).resolve().parents[3] / "updater/run.sh").read_bytes()
        checked = run(r'''
set -euo pipefail
printf '%s' "$RUNNER" | base64 -d > /tmp/u1-next-runner
printf '#!/bin/sh\necho "owner=$(id -u)"\n' > /usr/local/bin/agent
chmod 0755 /tmp/u1-next-runner /usr/local/bin/agent
AAVA_UPDATE_MODE=plan /tmp/u1-next-runner
''', {"RUNNER": base64.b64encode(runner).decode()})
        assert checked.returncode == 0, checked.stderr.decode()
        assert f"owner={owner}" in checked.stdout.decode()
        blocked = run(system._checkout_owner_command("printf wrong-user-ran"), user="1001")
        assert blocked.returncode == 2 and not blocked.stdout
        if owner == 1000:
            wrong_group = run(system._checkout_owner_command("printf wrong-group-ran"), user="1000:1001")
            assert wrong_group.returncode == 2 and not wrong_group.stdout
    finally:
        subprocess.run([*docker, "volume", "rm", volume], check=True, capture_output=True)
