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

HOSTILE_TAGS = [
    "v999.0.0.$(touch${IFS}injected)",
    "v999.0.0.;touch${IFS}injected",
    "v999.0.0.|printf${IFS}injected",
    "v999.0.0.&printf${IFS}injected",
    "v999.0.0.`touch${IFS}injected`",
    "v999.0.0.'quoted'",
    'v999.0.0."quoted"',
    "v999.0.0.4",
]


@pytest.mark.parametrize("tag", HOSTILE_TAGS)
def test_release_selection_ignores_entire_nonstable_refname(tag):
    subprocess.run(["git", "check-ref-format", "refs/tags/" + tag], check=True, capture_output=True)
    stable = "a" * 40 + "\trefs/tags/v1.0.0\n"
    hostile = "b" * 40 + "\trefs/tags/" + tag + "\n"
    hostile += "c" * 40 + "\trefs/tags/" + tag + "^{}\n"
    assert system._select_latest_v_tag(stable + hostile) == {"tag": "v1.0.0", "sha": "a" * 40}
    assert system._select_latest_v_tag(hostile) is None


@pytest.mark.parametrize("peeled_first", [False, True])
def test_release_selection_keeps_valid_numeric_order_and_annotated_tag(peeled_first):
    object_ref = "b" * 40 + "\trefs/tags/v1.10.0\n"
    peeled_ref = "c" * 40 + "\trefs/tags/v1.10.0^{}\n"
    text = "a" * 40 + "\trefs/tags/v1.9.9\n"
    text += peeled_ref + object_ref if peeled_first else object_ref + peeled_ref
    assert system._select_latest_v_tag(text) == {"tag": "v1.10.0", "sha": "c" * 40}


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["head", "target", "tag"])
async def test_status_release_contract_rejects_injected_values_before_shell(monkeypatch, tmp_path, field):
    root = tmp_path / "project"
    root.mkdir()
    binary = tmp_path / "bin"
    binary.mkdir()
    git = binary / "git"
    git.write_text("#!/bin/sh\nfor arg do\ncase \"$arg\" in\n"
                   "cat-file) exit 1;;\n"
                   "show) printf '## [0.0.2] - 2000-01-01\\n'; exit 0;;\n"
                   "esac\ndone\nexit 0\n")
    git.chmod(0o755)
    head = "x';touch${IFS}injected;#" if field == "head" else "a" * 40
    target = "x';touch${IFS}injected;#" if field == "target" else "b" * 40
    calls = []
    shell_calls = []

    def helper(_root, *, command=None, release_tag_read=None, **_kwargs):
        calls.append(command)
        if release_tag_read is not None:
            command=system._release_tag_command(release_tag_read)
        if len(calls) == 1:
            return 0, f"main\n{head}\nv0.0.1\nv0.0.1\n"
        if len(calls) == 2:
            return 0, f"{target}\trefs/tags/v0.0.2\n"
        shell_calls.append(command)
        result = subprocess.run(["bash", "-c", command], cwd=root, capture_output=True, text=True,
                                env={**os.environ, "PROJECT_ROOT": str(root),
                                     "PATH": str(binary) + os.pathsep + os.environ["PATH"]})
        return result.returncode, result.stdout + result.stderr

    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(root))
    monkeypatch.setattr(system, "_run_updater_ephemeral", helper)
    monkeypatch.setattr(system, "_UPDATES_STATUS_CACHE", {})
    if field == "tag":
        # Even a broken selector cannot pass an opaque tag to the release reader.
        monkeypatch.setattr(system, "_select_latest_v_tag", lambda _text: {"tag": HOSTILE_TAGS[0], "sha": target})
    with pytest.raises(ValueError, match='^Release comparison requires an exact stable tag and commit identities$'):
        await system.updates_status(check_remote=True, build_updater=True, force=True)
    # Local status and tag discovery are synthetic replies. The comparison
    # rejects its data before constructing/executing any shell command, and
    # neither a changelog request nor an offline cache entry hides the error.
    assert len(calls) == 3
    assert calls[-1] is None
    assert shell_calls == []
    assert not system._UPDATES_STATUS_CACHE
    assert not (root / "injected").exists()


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
    _git(source, "tag", HOSTILE_TAGS[0])
    _git(source, "push", "origin", "HEAD", "refs/tags/v0.0.2", "refs/tags/" + HOSTILE_TAGS[0])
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

        def logs(self, *, stdout=True, stderr=True, stream=False, follow=False):
            raw=(self.result.stdout if stdout else b"") + (self.result.stderr if stderr else b"")
            return iter([raw]) if stream else raw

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

        def info(self):
            return {"OSType":"linux","OperatingSystem":"Debian"}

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
        monkeypatch.setattr(system.docker, "from_env", lambda **kwargs: Docker())
        result = await system.updates_status(check_remote=True, build_updater=True, force=True)
        assert run('test ! -e "$PROJECT_ROOT/injected"').returncode == 0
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
