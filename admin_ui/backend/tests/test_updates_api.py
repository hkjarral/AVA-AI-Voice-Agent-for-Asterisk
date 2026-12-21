import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from api import system  # noqa: E402


def _jobs_dir(root: Path) -> Path:
    jobs = root / ".agent" / "updates" / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    return jobs


def test_cli_install_path_validation_accepts_simple_absolute_path() -> None:
    assert system._validate_cli_install_path("/usr/local/bin/agent") == "/usr/local/bin/agent"
    assert system._validate_cli_install_path("  /opt/aava-agent_1.2/bin/agent  ") == "/opt/aava-agent_1.2/bin/agent"
    assert system._validate_cli_install_path("") is None


@pytest.mark.parametrize("mode", ["ask", "retain", "overwrite", "abort", " RETAIN "])
def test_update_local_changes_validation_accepts_supported_modes(mode: str) -> None:
    assert system._validate_update_local_changes(mode) == mode.strip().lower()


def test_update_local_changes_validation_rejects_unknown_mode() -> None:
    with pytest.raises(HTTPException):
        system._validate_update_local_changes("surprise-me")


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("v7.2.0", "v7.2.0"),
        ("7.2.0", "7.2.0"),
        ("main", None),
        ("codex/UI-Update-Improvements", None),
        ("feature/foo", None),
    ],
)
def test_updater_pull_preference_only_for_release_targets(ref: str, expected: str | None) -> None:
    assert system._updater_prefer_pull_ref_for_update_target(ref) == expected


@pytest.mark.parametrize(
    ("exit_code", "expected"),
    [
        (0, '{"plan":true}'),
        (1, "error: cannot open '.git/FETCH_HEAD': Permission denied\n"),
    ],
)
@pytest.mark.parametrize("builder", ["default", "explicit-custom"])
def test_ephemeral_plan_keeps_success_json_clean_and_surfaces_failure_stderr(
    monkeypatch, tmp_path, exit_code: int, expected: str, builder: str
) -> None:
    class FakeContainer:
        def wait(self, timeout: int):
            assert timeout == 30
            return {"StatusCode": exit_code}

        def logs(self, *, stdout: bool, stderr: bool):
            if stdout and not stderr:
                return b'{"plan":true}' if exit_code == 0 else b""
            if not stdout and stderr:
                return b"error: cannot open '.git/FETCH_HEAD': Permission denied\n"
            return b"unexpected combined logs"

        def remove(self, force: bool):
            assert force is True

    container = FakeContainer()
    monkeypatch.setenv("BUILDX_BUILDER", builder)

    class FakeContainers:
        def run(self, *_args, **kwargs):
            assert kwargs["environment"]["BUILDX_BUILDER"] == builder
            assert "dns" not in kwargs  # retain operator-configured Docker resolvers
            return container

        def get(self, _name: str):
            return container

    class FakeDockerClient:
        containers = FakeContainers()

    monkeypatch.setattr(system, "_current_project_head_sha", lambda: "abcdef123456")
    monkeypatch.setattr(system, "_ensure_updater_image_for_ref", lambda *_args, **_kwargs: "updater:test")
    monkeypatch.setattr(system, "_docker_sock_host_path_from_admin_ui_container", lambda: "/var/run/docker.sock")
    monkeypatch.setattr(system.docker, "from_env", lambda: FakeDockerClient())

    code, output = system._run_updater_ephemeral(
        str(tmp_path),
        env={"AAVA_UPDATE_MODE": "plan", "AAVA_UPDATE_REF": "v7.4.0"},
        capture_stderr=False,
    )

    assert code == exit_code
    assert output == expected


@pytest.mark.parametrize(("reason", "store"), [
    ("Update preflight: external containerd filesystem /private/store has 13 GiB available; "
     "this update needs 22 GiB there. Grow the filesystem.", "external containerd filesystem"),
    ("Docker has 13 GiB free on this server. This update needs 22 GiB.", "Docker storage"),
    ("The disk holding your AVA installation has 13 GiB free. Saving the update backup needs 22 GiB.",
     "AVA backup storage"),
    ("unknown refusal with sensitive diagnostic", None),
])
@pytest.mark.asyncio
async def test_resource_preview_never_offers_git_repair(monkeypatch, tmp_path, reason, store):
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    output = ("\n==> Preparing update\r\nUpdate resource preview refused before checkout: "
              + reason + " sensitive diagnostic\nhttps://private.invalid/")
    monkeypatch.setattr(system, "_run_updater_ephemeral", lambda *_a, **_k: (1, output))
    with pytest.raises(HTTPException) as exc:
        await system.updates_plan(ref="v8.0.2", include_ui=True)
    detail = str(exc.value.detail)
    if store:
        assert f"Insufficient update storage on {store}. 13 GiB available, 22 GiB required." in detail
    else:
        assert detail.startswith("Update resource check failed")
    for fragment in ("private", "sensitive", "origin", "AAVA_REPO", "Recovery (", "sudo"):
        assert fragment not in detail


@pytest.mark.asyncio
async def test_updates_plan_failure_returns_fixed_error_and_cli_recovery(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(system, "_project_host_root_from_admin_ui_container", lambda: str(tmp_path))
    monkeypatch.setattr(
        system,
        "_run_updater_ephemeral",
        lambda *_args, **_kwargs: (1, "mkdir: cannot create directory '/root': Permission denied\n"),
    )

    with pytest.raises(HTTPException) as exc:
        await system.updates_plan(ref="v7.4.0", include_ui=True, checkout=False)

    detail = str(exc.value.detail)
    assert "Updater error:" in detail
    assert "mkdir: cannot create directory" not in detail
    assert "The update source could not be checked." in detail
    assert f"AAVA_REPO={tmp_path}" in detail
    assert "AGENT_VERSION=v7.4.0" in detail
    assert (
        'aava_git status --short '
        '|| { echo "Failed to inspect checkout changes; update not attempted" '
        '>&2; exit 2; }'
    ) in detail
    assert (
        'aava_git diff --binary --cached '
        '| sudo tee "$AAVA_RECOVERY_PATCH" >/dev/null'
    ) in detail
    assert (
        'aava_git diff --binary | sudo tee -a "$AAVA_RECOVERY_PATCH" >/dev/null'
    ) in detail
    assert detail.count("set -o pipefail") == 4
    assert (
        ') || { echo "Failed to preserve staged tracked edits; update not attempted" '
        ">&2; exit 2; }"
    ) in detail
    assert (
        ') || { echo "Failed to preserve unstaged tracked edits; update not attempted" '
        ">&2; exit 2; }"
    ) in detail
    assert (
        ') || { echo "Failed to install requested agent CLI; update not attempted" '
        ">&2; exit 2; }"
    ) in detail
    assert (
        'sudo /usr/local/bin/agent version || { echo "Installed agent CLI is not '
        'runnable; update not attempted" >&2; exit 2; }'
    ) in detail
    assert 'AAVA_RECOVERY_PATCH="$(dirname "$AAVA_REPO")/aava-update-recovery.patch"' in detail
    assert 'cd "$AAVA_REPO"' not in detail
    assert (
        'AAVA_UID="$(sudo stat -c \'%u\' "$AAVA_REPO")" || { '
        'echo "Failed to read checkout owner UID; update not attempted" >&2; exit 2; }'
    ) in detail
    assert (
        'AAVA_GID="$(sudo stat -c \'%g\' "$AAVA_REPO")" || { '
        'echo "Failed to read checkout owner GID; update not attempted" >&2; exit 2; }'
    ) in detail
    assert 'if sudo test -e "$AAVA_REPO/.agent"; then' in detail
    assert 'if sudo test -L "$AAVA_REPO/.agent"; then' in detail
    assert 'if sudo test -L "$AAVA_REPO/.git" || ! sudo test -d "$AAVA_REPO/.git"; then' in detail
    assert 'AAVA_EXPECTED_GIT_DIR="$(sudo realpath -e "$AAVA_REPO/.git")" || exit 2' in detail
    assert 'rev-parse --git-dir' in detail
    assert 'rev-parse --git-common-dir' not in detail
    assert 'rev-parse --absolute-git-dir' not in detail
    assert 'rev-parse --path-format=absolute' not in detail
    assert 'aava_resolve_git_path() {' in detail
    assert 'aava_git() {' in detail
    assert ' --git-dir="$AAVA_REPO/.git" ' in detail
    assert '--work-tree="$AAVA_REPO" "$@"' in detail
    assert ' -C "$AAVA_REPO"' not in detail
    assert (
        'sudo chown -R --no-dereference "$AAVA_UID:$AAVA_GID" '
        '"$AAVA_EXPECTED_GIT_DIR" || exit 2'
    ) in detail
    assert 'if ! sudo test -d "$AAVA_REPO/.agent"; then' in detail
    assert (
        'sudo chown -R --no-dereference "$AAVA_UID:$AAVA_GID" '
        '"$AAVA_REPO/.agent" || { echo "Failed to repair .agent ownership; '
        'update not attempted" >&2; exit 2; }'
    ) in detail
    assert "aava_git ls-files -z" in detail
    assert '[ "${AAVA_REPO%/}" != "$AAVA_REPO" ]' in detail
    assert 'AAVA_REPO="${AAVA_REPO%/}"' in detail
    assert 'case "$AAVA_TRACKED" in' in detail
    assert 'printf \'%s\\0\' "$AAVA_TRACKED_PATH"' in detail
    assert 'sudo test -e "$AAVA_TRACKED_PARENT"' in detail
    assert 'sudo test -L "$AAVA_TRACKED_PARENT"' in detail
    assert 'sort -zu | sudo xargs -0 -r chown --no-dereference' in detail
    assert "Failed to repair tracked checkout ownership; update not attempted" in detail
    assert "find \"$AAVA_REPO\"" not in detail
    assert 'AAVA_TRACKED_PARENT="${AAVA_TRACKED_PATH%/*}"' in detail
    assert 'AAVA_TRACKED_PARENT="${AAVA_TRACKED_PARENT%/*}"' in detail
    assert 'dirname "$AAVA_TRACKED_PATH"' not in detail
    assert "Refusing symlinked tracked parent" in detail
    assert detail.count('AAVA_TRACKED_PARENT="${AAVA_TRACKED_PATH%/*}"') == 2
    assert detail.index('sudo test -L "$AAVA_TRACKED_PARENT"') < detail.index(
        'printf \'%s\\0\' "$AAVA_TRACKED_PATH"'
    )
    assert 'sudo /usr/local/bin/agent update' not in detail
    assert (
        'sudo "$AAVA_SETPRIV" --reuid="$AAVA_UID" --regid="$AAVA_GID" '
        '--groups="$AAVA_GROUPS" /usr/bin/env HOME="$AAVA_HOME" /bin/sh -c '
        '\'cd "$1" && shift && exec "$@"\' sh "$AAVA_REPO" '
        "/usr/local/bin/agent update "
        "--ref v7.4.0 --checkout=false --include-ui=true "
        "--local-changes=retain --self-update=false"
    ) in detail
    assert 'getent passwd "$AAVA_UID"' not in detail
    assert 'sudo find "$AAVA_HOME"' not in detail
    assert 'AAVA_TEMP_HOME="$(sudo mktemp -d /tmp/aava-update-home.XXXXXXXXXX)"' in detail
    assert 'AAVA_TEMP_HOME="$(mktemp -d ' not in detail
    assert 'sudo chown "$AAVA_UID:$AAVA_GID" "$AAVA_TEMP_HOME"' in detail
    assert 'sudo chmod 0700 "$AAVA_TEMP_HOME"' in detail
    assert 'sudo rm -rf -- "$AAVA_TEMP_HOME"' in detail
    assert "AAVA_HOME=/tmp" not in detail
    assert detail.index('sudo chmod 0700 "$AAVA_TEMP_HOME"') < detail.index(
        'sudo chown "$AAVA_UID:$AAVA_GID" "$AAVA_TEMP_HOME"'
    )
    assert "--self-update=true" not in detail


def test_generated_recovery_rejects_symlinked_parent_before_chown(tmp_path) -> None:
    repo = tmp_path / "repo"
    external = tmp_path / "external"
    (external / "nested").mkdir(parents=True)
    (external / "nested" / "file").write_text("outside", encoding="utf-8")
    repo.mkdir()
    (repo / "link").symlink_to(external, target_is_directory=True)

    detail = system._update_plan_failure_detail(
        host_root=str(repo),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )
    recovery = detail.split("Recovery (run these commands in a host SSH shell):\n", 1)[1]
    start = recovery.index("(\n  set -o pipefail\n  aava_git ls-files -z")
    end = recovery.index("\nAAVA_SETPRIV=", start)
    repair = recovery[start:end]

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    marker = tmp_path / "chown-called"
    fake_chown = fake_bin / "chown"
    fake_chown.write_text(
        '#!/bin/sh\n: > "$AAVA_CHOWN_MARKER"\n',
        encoding="utf-8",
    )
    fake_chown.chmod(0o755)
    env = os.environ.copy()
    env.update(
        {
            "AAVA_CHOWN_MARKER": str(marker),
            "AAVA_GID": str(os.getgid()),
            "AAVA_REPO": str(repo),
            "AAVA_UID": str(os.getuid()),
            "PATH": f"{fake_bin}:{env['PATH']}",
        }
    )
    shell = (
        'sudo() { "$@"; }\n'
        "aava_git() { printf 'link/nested/file\\0'; }\n"
        f"{repair}\n"
    )

    result = subprocess.run(
        ["bash", "-c", shell],
        check=False,
        capture_output=True,
        env=env,
        text=True,
    )

    assert result.returncode == 2
    assert "Refusing symlinked tracked parent" in result.stderr
    assert not marker.exists()


def test_update_plan_recovery_stops_before_update_if_patch_capture_fails(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    inspection = 'status --short || { echo "Failed to inspect checkout changes; update not attempted"'
    staged_capture = (
        'aava_git diff --binary --cached '
        '| sudo tee "$AAVA_RECOVERY_PATCH" >/dev/null'
    )
    staged_failure = "Failed to preserve staged tracked edits; update not attempted"
    unstaged_capture = (
        'aava_git diff --binary | sudo tee -a "$AAVA_RECOVERY_PATCH" >/dev/null'
    )
    unstaged_failure = "Failed to preserve unstaged tracked edits; update not attempted"
    installer = "AAVA_CLI_REF=main"
    update = "/usr/local/bin/agent update --ref main"

    assert detail.index(inspection) < detail.index(staged_capture) < detail.index(staged_failure)
    assert detail.index(staged_failure) < detail.index(unstaged_capture)
    assert detail.index(unstaged_capture) < detail.index(unstaged_failure)
    assert detail.index(unstaged_failure) < detail.index(installer) < detail.index(update)


def test_update_plan_recovery_preserves_binary_edits_and_pins_cli(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="v7.4.0",
        include_ui=True,
        checkout=False,
        updater_output="permission denied",
    )

    assert 'diff --binary --cached | sudo tee "$AAVA_RECOVERY_PATCH"' in detail
    assert 'diff --binary | sudo tee -a "$AAVA_RECOVERY_PATCH"' in detail
    assert (
        "/usr/local/bin/agent update --ref v7.4.0 --checkout=false "
        "--include-ui=true --local-changes=retain --self-update=false"
    ) in detail
    assert "--self-update=true" not in detail


def test_update_plan_recovery_bounds_git_metadata_repair(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    metadata_guard = (
        'if sudo test -L "$AAVA_REPO/.git" || ! sudo test -d "$AAVA_REPO/.git"; then'
    )
    expected = 'AAVA_EXPECTED_GIT_DIR="$(sudo realpath -e "$AAVA_REPO/.git")" || exit 2'
    resolved = 'AAVA_GIT_DIR_RAW="$(aava_git rev-parse --git-dir)"'
    boundary = 'if [ "$AAVA_GIT_DIR" != "$AAVA_EXPECTED_GIT_DIR" ]; then'
    refusal = "Refusing Git metadata repair outside %s"
    repair = (
        'sudo chown -R --no-dereference "$AAVA_UID:$AAVA_GID" '
        '"$AAVA_EXPECTED_GIT_DIR" || exit 2'
    )

    assert metadata_guard in detail
    assert boundary in detail
    assert refusal in detail
    assert repair in detail
    assert "AAVA_GIT_COMMON_DIR" not in detail
    assert detail.index(metadata_guard) < detail.index(expected) < detail.index(resolved)
    assert detail.index(resolved) < detail.index(boundary) < detail.index(repair)


def test_update_plan_recovery_stops_before_repair_if_cli_bootstrap_fails(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    bootstrap = "git clone --quiet --depth 1 --single-branch"
    bootstrap_failure = "Failed to fetch selected CLI source; update not attempted"
    version = "sudo /usr/local/bin/agent version"
    version_failure = "Installed agent CLI is not runnable; update not attempted"
    repair = 'AAVA_UID="$(sudo stat'
    update = "/usr/local/bin/agent update --ref main"

    assert detail.index(bootstrap) < detail.index(bootstrap_failure)
    assert detail.index(bootstrap_failure) < detail.index(version)
    assert detail.index(version) < detail.index(version_failure)
    assert detail.index(version_failure) < detail.index(repair) < detail.index(update)


def test_update_plan_branch_recovery_builds_cli_from_exact_selected_ref(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="codex/upgrade-improvements",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    assert "AAVA_CLI_REF=codex/upgrade-improvements" in detail
    assert (
        'AAVA_CLI_REMOTE="$(aava_git ls-remote --get-url origin)"'
    ) in detail
    assert "config --get remote.origin.url" not in detail
    assert '--branch "$AAVA_CLI_REF"' in detail
    assert '-- "$AAVA_CLI_REMOTE" "$AAVA_CLI_SRC/repo"' in detail
    assert '-e AAVA_CLI_VERSION="$AAVA_CLI_REF" golang:1.26-bookworm' in detail
    assert '-o /out/agent ./cmd/agent' in detail
    assert 'sudo install -m 0755 "$AAVA_CLI_SRC/out/agent" /usr/local/bin/agent' in detail
    assert "Failed to fetch selected CLI source; update not attempted" in detail
    assert "Failed to build CLI from selected ref; update not attempted" in detail
    assert "Failed to install selected-ref CLI; update not attempted" in detail
    assert "AGENT_VERSION=latest" not in detail
    assert "scripts/install-cli.sh" not in detail
    assert "https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git" not in detail
    assert detail.index("ls-remote --get-url origin") < detail.index("git clone --quiet")


def test_update_plan_recovery_fails_closed_on_owner_or_agent_repair_errors(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    uid_lookup = 'AAVA_UID="$(sudo stat -c \'%u\' "$AAVA_REPO")"'
    uid_failure = "Failed to read checkout owner UID; update not attempted"
    gid_lookup = 'AAVA_GID="$(sudo stat -c \'%g\' "$AAVA_REPO")"'
    gid_failure = "Failed to read checkout owner GID; update not attempted"
    agent_type_guard = 'if ! sudo test -d "$AAVA_REPO/.agent"; then'
    agent_repair = (
        'sudo chown -R --no-dereference "$AAVA_UID:$AAVA_GID" '
        '"$AAVA_REPO/.agent" || {'
    )
    agent_failure = "Failed to repair .agent ownership; update not attempted"
    update = "/usr/local/bin/agent update --ref main"

    assert detail.index(uid_lookup) < detail.index(uid_failure)
    assert detail.index(uid_failure) < detail.index(gid_lookup) < detail.index(gid_failure)
    assert detail.index(gid_failure) < detail.index(agent_type_guard)
    assert detail.index(agent_type_guard) < detail.index(agent_repair)
    assert detail.index(agent_repair) < detail.index(agent_failure) < detail.index(update)


def test_update_plan_recovery_restores_temporary_parent_traversal(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "private" / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    state = 'AAVA_TRAVERSAL_STATE="$(mktemp)" || exit 2'
    parent_loop = 'while [ "$AAVA_PARENT" != "/" ]; do'
    access_probe = (
        'sudo "$AAVA_SETPRIV" --reuid="$AAVA_UID" --regid="$AAVA_GID" '
        '--groups="$AAVA_GROUPS" test -x "$AAVA_PARENT"'
    )
    grant = 'sudo chmod o+x -- "$AAVA_PARENT" || exit 2'
    restore = 'sudo chmod "$AAVA_MODE" -- "$AAVA_PARENT" || AAVA_RESTORE_STATUS=2'
    update = "/usr/local/bin/agent update --ref main"

    assert state in detail
    assert parent_loop in detail
    assert access_probe in detail
    assert grant in detail
    assert restore in detail
    assert 'trap \'AAVA_EXIT=$?; aava_restore_traversal' in detail
    assert "trap 'exit 129' HUP" in detail
    assert "trap 'exit 130' INT" in detail
    assert "trap 'exit 143' TERM" in detail
    assert detail.index(state) < detail.index(parent_loop)
    assert detail.index(restore) < detail.index(grant) < detail.index(update)


def test_update_plan_recovery_enters_repo_after_parent_traversal(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "private" / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    traversal = 'while [ "$AAVA_PARENT" != "/" ]; do'
    owner_shell = '/bin/sh -c \'cd "$1" && shift && exec "$@"\' sh "$AAVA_REPO"'
    update = "/usr/local/bin/agent update --ref main"

    assert owner_shell in detail
    assert detail.index(traversal) < detail.index(owner_shell) < detail.index(update)


def test_update_plan_recovery_adds_docker_socket_gid_to_target_groups(tmp_path) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path / "aava"),
        ref="main",
        include_ui=True,
        checkout=True,
        updater_output="permission denied",
    )

    setpriv = 'AAVA_SETPRIV="$(command -v setpriv)"'
    target_groups = 'sudo -u "#$AAVA_UID" -g "#$AAVA_GID" id -G'
    socket_gid = 'AAVA_DOCKER_GID="$(sudo stat -c \'%g\' /var/run/docker.sock)"'
    append_socket_gid = 'AAVA_GROUPS="${AAVA_GROUPS},${AAVA_DOCKER_GID}"'
    update = (
        'sudo "$AAVA_SETPRIV" --reuid="$AAVA_UID" --regid="$AAVA_GID" '
        '--groups="$AAVA_GROUPS" /usr/bin/env HOME="$AAVA_HOME" /bin/sh -c '
        '\'cd "$1" && shift && exec "$@"\' sh "$AAVA_REPO" '
        "/usr/local/bin/agent update"
    )

    assert setpriv in detail
    assert target_groups in detail
    assert "if sudo test -S /var/run/docker.sock; then" in detail
    assert socket_gid in detail
    assert append_socket_gid in detail
    assert update in detail
    assert "--preserve-groups" not in detail
    assert detail.index(target_groups) < detail.index(socket_gid) < detail.index(update)


def test_update_plan_failure_omits_private_stderr_and_preserves_explicit_flags(tmp_path) -> None:
    updater_output = "root cause before long diagnostic\n" + ("x" * 5000) + "\nfinal error"

    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path),
        ref="main",
        include_ui=False,
        checkout=True,
        updater_output=updater_output,
    )

    assert updater_output not in detail
    assert "root cause before long diagnostic" not in detail
    assert "The update source could not be checked." in detail
    assert (
        "agent update --ref main --checkout=true --include-ui=false "
        "--local-changes=retain --self-update=false"
    ) in detail


@pytest.mark.parametrize("ref", ["7.4.0", "v7.4.0"])
def test_update_plan_failure_normalizes_recovery_cli_release_tag(tmp_path, ref: str) -> None:
    detail = system._update_plan_failure_detail(
        host_root=str(tmp_path),
        ref=ref,
        include_ui=True,
        checkout=False,
        updater_output="plan failed",
    )

    assert "AGENT_VERSION=v7.4.0 INSTALL_DIR=/usr/local/bin" in detail
    assert f"agent update --ref {ref}" in detail


def test_ai_engine_sessions_stats_urls_use_configured_health_port(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("AI_ENGINE_HEALTH_URL", raising=False)
    monkeypatch.delenv("HEALTH_BIND_PORT", raising=False)
    monkeypatch.setattr(system, "_dotenv_value", lambda key: "18000" if key == "HEALTH_BIND_PORT" else None)

    urls = system._ai_engine_sessions_stats_urls()

    assert "http://127.0.0.1:18000/sessions/stats" in urls
    assert "http://ai_engine:18000/sessions/stats" in urls
    assert "http://ai-engine:18000/sessions/stats" in urls


def test_configured_ai_engine_health_port_reads_yaml(monkeypatch, tmp_path) -> None:
    import settings

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    base = config_dir / "ai-agent.yaml"
    local = config_dir / "ai-agent.local.yaml"
    base.write_text("health:\n  port: 16000\n", encoding="utf-8")
    local.write_text("health:\n  port: 17000\n", encoding="utf-8")

    monkeypatch.delenv("HEALTH_BIND_PORT", raising=False)
    monkeypatch.setattr(system, "_dotenv_value", lambda _key: None)
    monkeypatch.setattr(settings, "CONFIG_PATH", str(base))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(local))

    assert system._configured_ai_engine_health_port() == 17000


def test_ensure_updater_image_for_ref_uses_cached_local_tag(monkeypatch, tmp_path) -> None:
    local_tag = "aava-updater:sha-cached"

    class FakeImages:
        def get(self, tag: str):
            assert tag == local_tag
            return object()

    class FakeDockerClient:
        images = FakeImages()

    monkeypatch.setattr(system.docker, "from_env", lambda: FakeDockerClient())
    monkeypatch.setattr(
        system,
        "_run_docker_with_updater_status",
        lambda *_args, **_kwargs: pytest.fail("cached updater image should not pull"),
    )
    monkeypatch.setattr(
        system,
        "_ensure_updater_image_for_sha",
        lambda *_args, **_kwargs: pytest.fail("cached updater image should not build"),
    )
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))

    got = system._ensure_updater_image_for_ref(
        str(tmp_path),
        local_tag,
        prefer_pull_ref="latest",
        allow_build=False,
    )

    assert got == local_tag


@pytest.mark.parametrize("metadata", ["literal", "imported", "invalid", "missing"])
def test_updater_build_embeds_source_version_in_cli(monkeypatch, tmp_path, metadata) -> None:
    monkeypatch.setattr("services.update_preflight.check", lambda *_args: {})
    monkeypatch.setattr("services.update_preflight.preview", lambda *_args, **_kwargs: {})
    captured: dict[str, object] = {}

    class MissingImages:
        def get(self, _tag: str):
            raise RuntimeError("not cached")

    class FakeDockerClient:
        images = MissingImages()

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return 0, "built"

    monkeypatch.setattr(system.docker, "from_env", lambda: FakeDockerClient())
    monkeypatch.setattr(system, "_run_docker_with_updater_status", fake_run)
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    (tmp_path / "admin_ui/backend").mkdir(parents=True)
    (tmp_path / "admin_ui/backend/main.py").write_text(
        'app=FastAPI(version="7.7.6")' if metadata == "literal" else
        'from src import __version__\napp=FastAPI(version=__version__)')
    if metadata in {"imported", "invalid"}:
        (tmp_path / "src").mkdir()
        (tmp_path / "src/__init__.py").write_text(
            '__version__="7.7.7"\nraise RuntimeError("must not execute")' if metadata == "imported" else '__version__=derive()')
    expected = "7.7.6" if metadata == "literal" else "7.7.7" if metadata == "imported" else "dev"

    tag = system._ensure_updater_image_for_sha(
        str(tmp_path),
        "aava-updater:test",
        require_local_source=True,
        source_sha="abcdef1234567890",
    )

    assert tag == "aava-updater:test"
    args = captured["args"]
    assert isinstance(args, list)
    assert ["--build-arg", f"AAVA_CLI_VERSION={expected}"] == args[
        args.index("--build-arg") : args.index("--build-arg") + 2
    ]
    assert "AAVA_SOURCE_SHA=abcdef1234567890" in args


@pytest.mark.parametrize(
    "value",
    [
        "agent",
        "/opt/agent;rm",
        "/opt/agent $(touch x)",
        "/opt/../agent",
        "/opt/agent name",
        "/opt/agent\x00x",
    ],
)
def test_cli_install_path_validation_rejects_unsafe_paths(value: str) -> None:
    with pytest.raises(HTTPException) as exc:
        system._validate_cli_install_path(value)
    assert exc.value.status_code == 400


def test_read_update_job_marks_running_job_stale(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    job_id = uuid.uuid4().hex
    state = _jobs_dir(tmp_path) / f"{job_id}.json"
    state.write_text(
        '{"job_id":"%s","status":"running","started_at":"2020-01-01T00:00:00Z"}' % job_id,
        encoding="utf-8",
    )
    old = time.time() - system._UPDATE_STALE_AFTER_SEC - 60
    os.utime(state, (old, old))

    job, _state_path, _log_path = system._read_update_job(job_id)

    assert job["status"] == "stale"
    assert job["stale"] is True
    assert "heartbeat" in job["failure_reason"]


def test_find_active_update_job_retains_stale_reservations(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    jobs = _jobs_dir(tmp_path)
    stale_id = uuid.uuid4().hex
    active_id = uuid.uuid4().hex

    active_state = jobs / f"{active_id}.json"
    active_state.write_text('{"job_id":"%s","status":"running"}' % active_id, encoding="utf-8")

    stale_state = jobs / f"{stale_id}.json"
    stale_state.write_text(
        '{"job_id":"%s","status":"running","started_at":"2020-01-01T00:00:00Z"}' % stale_id,
        encoding="utf-8",
    )

    def fake_stale(job: dict, **_kwargs) -> bool:
        return job.get("job_id") == stale_id

    monkeypatch.setattr(system, "_is_update_job_stale", fake_stale)

    active = system._find_active_update_job()

    assert active is not None
    assert active["job_id"] == stale_id
    assert active["status"] == "stale"
    assert active["recorded_status"] == "running"


@pytest.mark.asyncio
async def test_updates_job_log_returns_full_log(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))
    job_id = uuid.uuid4().hex
    log = _jobs_dir(tmp_path) / f"{job_id}.log"
    log.write_text("line 1\nline 2\n", encoding="utf-8")

    response = await system.updates_job_log(job_id)

    assert response.job_id == job_id
    assert response.log == "line 1\nline 2\n"


@pytest.mark.asyncio
async def test_updater_image_status_reads_persisted_progress(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PROJECT_ROOT", str(tmp_path))

    system._write_updater_image_status(
        status="running",
        phase="building",
        image="aava-updater:test",
        message="Building updater image from local source",
        detail_tail=["#1 loading", "#2 building"],
        started_at="2026-01-01T00:00:00Z",
    )

    response = await system.updates_updater_image_status()

    assert response.status["status"] == "running"
    assert response.status["phase"] == "building"
    assert response.status["image"] == "aava-updater:test"
    assert response.status["detail_tail"] == ["#1 loading", "#2 building"]


@pytest.fixture(autouse=True)
def isolated_resource_policy(monkeypatch):
    """Isolate synthetic lifecycle tests from resource probes tested separately."""
    from services import update_preflight
    monkeypatch.setattr(update_preflight, "_probe", lambda *args, **kwargs: {})
    monkeypatch.setattr(update_preflight, "_measurement_key", lambda *args: None)


@pytest.fixture(autouse=True)
def _legacy_update_target_transport(monkeypatch):
    """These lifecycle tests target 7.x; major preparation has separate end-to-end coverage."""
    from api import system
    from services import upgrade_prep_gate
    monkeypatch.setattr(system, '_resolve_update_ref_sha', lambda ref: 'e' * 40)
    monkeypatch.setattr(upgrade_prep_gate, 'read_tree_file', lambda *a: b'app=FastAPI(version="7.7.6")')


@pytest.mark.parametrize('remote',[True,False])
def test_remote_discovery_alone_uses_host_network_and_read_only_checkout(monkeypatch,tmp_path,remote):
    from unittest.mock import Mock
    client = Mock()
    client.info.return_value = {'OSType':'linux','OperatingSystem':'Debian'}
    container = client.containers.run.return_value
    container.wait.return_value = {'StatusCode':0}
    container.logs.side_effect = lambda **kwargs: iter([b'fixture']) if kwargs.get('stream') else b'fixture'
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:client)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'a'*40)
    monkeypatch.setattr(system,'_ensure_updater_image_for_ref',lambda *a,**k:'updater:test')
    monkeypatch.setattr(system,'_docker_sock_host_path_from_admin_ui_container',lambda:'/var/run/docker.sock')
    query = system._checkout_owner_command('set -euo pipefail; cd "$PROJECT_ROOT"; git -c safe.directory="$PROJECT_ROOT" ls-remote --heads origin')
    code,out = system._run_updater_ephemeral(str(tmp_path),env={'PROJECT_ROOT':str(tmp_path)},
        command=query,read_only_remote=remote)
    assert code==0 and out=='fixture'
    kwargs = client.containers.run.call_args.kwargs
    assert kwargs['volumes'][str(tmp_path)]['mode']==('ro' if remote else 'rw')
    assert kwargs.get('network_mode')==('host' if remote else None)
    assert ('/var/run/docker.sock' in kwargs['volumes']) is (not remote)
    client.containers.get.return_value.remove.assert_called_once_with(force=True)


@pytest.mark.parametrize('code,output,reason',[
    (124,'secret://operator:password@private.invalid','timeout'),
    (128,'fatal: unable to access secret://operator:password@private.invalid: Could not resolve host','resolver_unavailable'),
    (128,'Authentication failed for secret://operator:password@private.invalid','authentication_failed'),
    (128,'Failed to connect to private.invalid','connection_unavailable'),
    (1,'private error body','remote_unavailable'),
])
def test_remote_failure_diagnostic_is_fixed_and_never_exposes_source_or_credentials(code,output,reason):
    actual,detail = system._remote_query_failure(code,output)
    assert actual==reason
    assert all(value not in detail for value in ('private.invalid','operator','password','secret://','private error body'))


def test_maintenance_plan_recovery_bootstraps_the_selected_ref_and_current_toolchain():
    detail = system._update_plan_failure_detail(host_root='/synthetic/install',ref='release/7.7',
        include_ui=True,checkout=True,updater_output='synthetic failure')
    assert 'AAVA_CLI_REF=release/7.7' in detail
    assert 'golang:1.26-bookworm' in detail
    assert '--ref release/7.7' in detail and '--self-update=false' in detail
    assert 'AAVA_CLI_REF=main' not in detail


def test_failed_job_interruption_projection_is_bound_and_reconstructs_command(monkeypatch,tmp_path):
    import json
    pending = tmp_path/'.agent/updates/pending-docker.json'
    pending.parent.mkdir(parents=True)
    state = dict(version=1,base_sha='a'*40,target_sha='b'*40,actual_sha='b'*40,
        rebuild=['admin_ui','ai_engine'],restart=[],finish_command='DO NOT TRUST THIS')
    pending.write_text(json.dumps(state));pending.chmod(0o600)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'b'*40)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/synthetic/install')
    job = dict(status='failed',checkout=True,ref='release/7.7',resolved_target_commit='b'*40,repo_root='/synthetic/install')
    value = system._interrupted_update_observation(tmp_path,job)
    assert value['source_before']=='a'*40 and value['source_after']=='b'*40
    assert value['pending_docker']==dict(rebuild=['admin_ui','ai_engine'],restart=[])
    assert 'DO NOT TRUST' not in value['finish_command']
    assert '--self-update=false' in value['finish_command']
    assert '--ref release/7.7' in value['finish_command'] and '--checkout=true' in value['finish_command']
    assert 'AAVA_UPDATE_RESOLVED_SHA='+'b'*40 in value['finish_command']
    assert 'test "$(git --git-dir=.git --work-tree=. rev-parse HEAD)" = '+'b'*40 in value['finish_command']
    for field,bad in [('status','success'),('resolved_target_commit','c'*40),('repo_root','/elsewhere')]:
        assert system._interrupted_update_observation(tmp_path,{**job,field:bad}) is None
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'c'*40)
    assert system._interrupted_update_observation(tmp_path,job) is None


@pytest.mark.parametrize('kind',['symlink','oversized','unknown_service','source_mismatch','malformed'])
def test_interruption_projection_refuses_unverified_journal(monkeypatch,tmp_path,kind):
    import json
    pending = tmp_path/'.agent/updates/pending-docker.json'
    pending.parent.mkdir(parents=True)
    value = dict(version=1,base_sha='a'*40,target_sha='b'*40,actual_sha='b'*40,rebuild=['ai_engine'],restart=[])
    if kind=='unknown_service':value['rebuild']=['synthetic;unsafe']
    elif kind=='source_mismatch':value['actual_sha']='c'*40
    pending.write_text('{' if kind=='malformed' else 'x'*16385 if kind=='oversized' else json.dumps(value))
    pending.chmod(0o600)
    if kind=='symlink':
        pending.rename(pending.with_name('elsewhere'))
        pending.symlink_to(pending.with_name('elsewhere'))
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'b'*40)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/synthetic/install')
    job=dict(status='failed',checkout=True,ref='release/7.7',resolved_target_commit='b'*40,repo_root='/synthetic/install')
    assert system._interrupted_update_observation(tmp_path,job) is None


@pytest.mark.parametrize('actual', ['a'*40,'b'*40])
@pytest.mark.parametrize('checkout', [True,False])
def test_recovery_preserves_original_checkout_authorization_before_and_after_switch(monkeypatch,tmp_path,actual,checkout):
    import json
    pending=tmp_path/'.agent/updates/pending-docker.json'
    pending.parent.mkdir(parents=True)
    pending.write_text(json.dumps(dict(version=1,base_sha='a'*40,target_sha='b'*40,actual_sha=actual,rebuild=['ai_engine'],restart=[])))
    pending.chmod(0o600)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:actual)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/synthetic/install')
    job=dict(status='failed',checkout=checkout,ref='release/7.7',resolved_target_commit='b'*40,repo_root='/synthetic/install')
    value=system._interrupted_update_observation(tmp_path,job)
    assert value['source_after']==actual
    assert '--checkout='+str(checkout).lower() in value['finish_command']
    assert 'AAVA_UPDATE_RESOLVED_SHA='+'b'*40 in value['finish_command']
    assert 'test "$(git --git-dir=.git --work-tree=. rev-parse HEAD)" = '+actual in value['finish_command']


@pytest.mark.parametrize('remote_scope',['discovery','compare','changelog'])
def test_remote_timeout_stops_before_nonfollowing_bounded_log_read_and_cleanup(monkeypatch,tmp_path,remote_scope):
    from unittest.mock import Mock
    client=Mock()
    client.info.return_value={'OSType':'linux','OperatingSystem':'Debian'}
    container=client.containers.run.return_value
    container.wait.side_effect=TimeoutError('synthetic timeout')
    observed=[]
    def logs(**kwargs):
        # Docker's stream=True default follows a live process indefinitely.
        # A timed out query must be stopped before reading non-following logs.
        observed.append((container.kill.called,kwargs.get('follow')))
        return iter([b'query timed out'])
    container.logs.side_effect=logs
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:client)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'a'*40)
    monkeypatch.setattr(system,'_ensure_updater_image_for_ref',lambda *a,**kwargs:'updater:test')
    monkeypatch.setattr(system,'_docker_sock_host_path_from_admin_ui_container',lambda:'/var/run/docker.sock')
    query=system._checkout_owner_command('set -euo pipefail; cd "$PROJECT_ROOT"; git -c safe.directory="$PROJECT_ROOT" ls-remote --heads origin')
    scope = dict(command=query,read_only_remote=True) if remote_scope=='discovery' else dict(
        release_tag_read=dict(operation=remote_scope,tag='v7.7.6',head_sha='a'*40,target_sha='b'*40))
    code,_=system._run_updater_ephemeral(str(tmp_path),env={'PROJECT_ROOT':str(tmp_path)},timeout_sec=1,**scope)
    assert code==124
    assert observed==[(True,False)]
    container.kill.assert_called_once_with()
    client.containers.get.return_value.remove.assert_called_once_with(force=True)


def test_unavailable_interruption_observer_never_hides_the_failed_job(monkeypatch,tmp_path):
    def unavailable():raise RuntimeError('synthetic Docker transport unavailable')
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',unavailable)
    assert system._interrupted_update_observation(tmp_path,{'status':'failed'}) is None


def test_remote_log_transport_failure_is_not_reported_as_an_empty_success(monkeypatch,tmp_path):
    from unittest.mock import Mock
    client=Mock();client.info.return_value={'OSType':'linux','OperatingSystem':'Debian'}
    container=client.containers.run.return_value
    container.wait.return_value={'StatusCode':0}
    container.logs.side_effect=TimeoutError('synthetic log transport failure')
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:client)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'a'*40)
    monkeypatch.setattr(system,'_ensure_updater_image_for_ref',lambda *a,**kwargs:'updater:test')
    monkeypatch.setattr(system,'_docker_sock_host_path_from_admin_ui_container',lambda:'/var/run/docker.sock')
    query=system._checkout_owner_command('set -euo pipefail; cd "$PROJECT_ROOT"; git -c safe.directory="$PROJECT_ROOT" ls-remote --heads origin')
    code,_=system._run_updater_ephemeral(str(tmp_path),env={'PROJECT_ROOT':str(tmp_path)},command=query,read_only_remote=True)
    assert code!=0
    client.containers.get.return_value.remove.assert_called_once_with(force=True)


def test_readable_runner_facts_project_without_opening_private_journal(monkeypatch,tmp_path):
    from services.upgrade_prep_gate import file_identity
    pending=tmp_path/'.agent/updates/pending-docker.json';pending.parent.mkdir(parents=True)
    pending.write_text('private content');pending.chmod(0o600)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'b'*40)
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:'/synthetic/install')
    original=system.os.open
    def forbid_private(path,*args,**kwargs):
        if str(path).endswith('pending-docker.json'):
            raise AssertionError('Admin must not open the root-private journal')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(system.os,'open',forbid_private)
    job=dict(status='failed',checkout=True,ref='release/7.7',resolved_target_commit='b'*40,repo_root='/synthetic/install',
        interrupted_update_facts=dict(schema_version=1,target_commit='b'*40,source_before='a'*40,source_after='b'*40,
            pending_docker=dict(rebuild=['ai_engine'],restart=[]),journal_identity=[str(v) for v in file_identity(pending.stat())]))
    result=system._interrupted_update_observation(tmp_path,job)
    assert result['source_before']=='a'*40 and result['source_after']=='b'*40
    assert result['pending_docker']==dict(rebuild=['ai_engine'],restart=[])
    assert '--checkout=true' in result['finish_command']
    # Successful CLI completion removes the private journal at the same HEAD.
    pending.unlink()
    assert system._interrupted_update_observation(tmp_path,job) is None
    # Replacement or changed journals cannot revive old pending-work claims.
    pending.write_text('private content');pending.chmod(0o600)
    assert system._interrupted_update_observation(tmp_path,job) is None
    job['interrupted_update_facts']['journal_identity']=[str(v) for v in file_identity(pending.stat())]
    assert system._interrupted_update_observation(tmp_path,job) is not None
    pending.write_text('changed private content')
    assert system._interrupted_update_observation(tmp_path,job) is None
    job['interrupted_update_facts']['target_commit']='c'*40
    assert system._interrupted_update_observation(tmp_path,job) is None


def test_existing_runner_publishes_current_facts_without_deferred_actual_sha(tmp_path):
    import json
    import subprocess
    import os
    root=tmp_path
    subprocess.run(['git','init','-q',str(root)],check=True)
    def git(*args):
        return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
    git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (root/'tracked').write_text('before');git('add','tracked');git('commit','-qm','Before')
    before=git('rev-parse','HEAD')
    (root/'tracked').write_text('after');git('commit','-qam','After');after=git('rev-parse','HEAD')
    jobs=root/'.agent/updates/jobs';jobs.mkdir(parents=True)
    journal=root/'.agent/updates/pending-docker.json'
    journal.write_text(json.dumps(dict(version=1,base_sha=before,target_sha=after,rebuild=['ai_engine'],restart=[],finish_command='must stay private')))
    journal.chmod(0o600)
    runner=(Path(__file__).resolve().parents[3]/'updater/run.sh').read_text()
    start=runner.index('read_update_interruption_facts() {\n');end=runner.index('\nrun_plan() {',start)
    script=runner[start:end]+'\nwrite_job_state failed 2\n'
    env={**os.environ,'PROJECT_ROOT':str(root),'JOBS_DIR':str(jobs),'JOB_ID':'f'*32,
        'AAVA_UPDATE_RESOLVED_SHA':after,'INCLUDE_UI':'true'}
    def publish():
        subprocess.run(['bash','-c',script],check=True,env=env,capture_output=True,text=True,timeout=10)
        return json.loads((jobs/('f'*32+'.json')).read_text())['interrupted_update_facts']
    facts=publish()
    assert facts['source_before']==before and facts['source_after']==after
    assert 'must stay private' not in json.dumps(facts)
    assert len(facts['journal_identity'])==9
    (root/'tracked').write_text('unrelated');git('commit','-qam','Unrelated')
    assert publish() is None


def test_journal_identity_survives_double_precision_json_transport(monkeypatch,tmp_path):
    import json
    from services.upgrade_prep_gate import file_identity
    pending=tmp_path/'.agent/updates/pending-docker.json';pending.parent.mkdir(parents=True)
    pending.write_text('fixture');pending.chmod(0o600)
    # Pin a nanosecond stamp that an IEEE double cannot hold exactly. Left to the
    # clock, this test passes only by luck: a whole-second stamp is a multiple of
    # 256 and survives the round trip, so the rounding check below inverts and
    # fails. Microsecond-aligned so filesystems with coarser stamps keep it.
    os.utime(pending,ns=(1764900000000001000,1764900000000001000))
    witness=[str(v) for v in file_identity(pending.stat())]
    # jq 1.6 represents JSON numbers as IEEE doubles; opaque strings must stay
    # byte-exact even for nanoseconds beyond 2**53. No decimal coercion allowed.
    transported=json.loads(json.dumps(witness),parse_int=float)
    assert transported==witness
    assert system._interruption_journal_matches(tmp_path,transported)
    assert not system._interruption_journal_matches(tmp_path,[int(v) for v in witness])
    rounded=[str(int(float(v))) for v in witness]
    assert rounded!=witness and not system._interruption_journal_matches(tmp_path,rounded)


def test_project_head_reader_cannot_be_redirected_by_ambient_git_directory(tmp_path,monkeypatch):
    import subprocess
    def repository(path,value):
        path.mkdir();subprocess.run(['git','init','-q',str(path)],check=True)
        (path/'tracked').write_text(value)
        subprocess.run(['git','-C',str(path),'add','tracked'],check=True)
        subprocess.run(['git','-C',str(path),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm',value],check=True)
        return subprocess.check_output(['git','-C',str(path),'rev-parse','HEAD'],text=True).strip()
    root=tmp_path/'installation';expected=repository(root,'installation')
    other=tmp_path/'other';repository(other,'unrelated')
    monkeypatch.setenv('PROJECT_ROOT',str(root))
    monkeypatch.setenv('GIT_DIR',str(other/'.git'))
    monkeypatch.setenv('GIT_WORK_TREE',str(other))
    assert system._current_project_head_sha()==expected


@pytest.mark.parametrize('operation',['compare','changelog'])
def test_release_fetch_has_narrow_host_network_writable_checkout_without_socket(monkeypatch,tmp_path,operation):
    from unittest.mock import Mock
    client=Mock();client.info.return_value={'OSType':'linux','OperatingSystem':'Debian'}
    container=client.containers.run.return_value;container.wait.return_value={'StatusCode':0}
    container.logs.return_value=iter([b'fixture'])
    monkeypatch.setattr(system.docker,'from_env',lambda **kwargs:client)
    monkeypatch.setattr(system,'_current_project_head_sha',lambda:'a'*40)
    monkeypatch.setattr(system,'_ensure_updater_image_for_ref',lambda *a,**k:'updater:test')
    monkeypatch.setattr(system,'_docker_sock_host_path_from_admin_ui_container',lambda:'/unused/socket')
    operation_data=dict(operation=operation,tag='v7.7.6',head_sha='a'*40,target_sha='b'*40)
    code,out=system._run_updater_ephemeral(str(tmp_path),env={'PROJECT_ROOT':str(tmp_path)},release_tag_read=operation_data)
    assert code==0 and out=='fixture'
    options=client.containers.run.call_args.kwargs
    assert options['network_mode']=='host'
    assert options['volumes']=={str(tmp_path):{'bind':str(tmp_path),'mode':'rw'}}
    assert 'fetch -q origin refs/tags/v7.7.6:refs/tags/v7.7.6' in options['command'][0]
    assert options['environment']['PROJECT_ROOT']==str(tmp_path)
    assert 'AAVA_UPDATE_MODE' not in options['environment']
    client.containers.get.return_value.remove.assert_called_once_with(force=True)


@pytest.mark.parametrize('change',[
    {'operation':'run'}, {'tag':'main'}, {'tag':'v7.7.6;echo unsafe'},
    {'target_sha':'b'*40+';echo unsafe'}, {'head_sha':'HEAD'}, {'extra':True},
])
def test_release_fetch_refuses_nonfixed_operation_before_any_container(monkeypatch,tmp_path,change):
    from unittest.mock import Mock
    client=Mock();monkeypatch.setattr(system.docker,'from_env',client)
    value=dict(operation='compare',tag='v7.7.6',head_sha='a'*40,target_sha='b'*40)
    with pytest.raises(ValueError):
        system._run_updater_ephemeral(str(tmp_path),env={'PROJECT_ROOT':str(tmp_path)},release_tag_read={**value,**change})
    client.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize('ambient_git',[False,True])
async def test_stable_status_fetches_missing_release_objects_and_reads_matching_changelog(tmp_path,monkeypatch,ambient_git):
    import subprocess
    import hashlib
    remote=tmp_path/'remote';remote.mkdir()
    def git(path,*args):
        return subprocess.check_output(['git','-C',str(path),*args],text=True).strip()
    git(remote,'init','-q');git(remote,'config','user.name','Fixture');git(remote,'config','user.email','fixture@example.invalid')
    (remote/'CHANGELOG.md').write_text('## [0.0.1] - 2000-01-01\n\nBefore.\n')
    git(remote,'add','CHANGELOG.md');git(remote,'commit','-qm','Before');git(remote,'tag','v0.0.1')
    root=tmp_path/'installation'
    subprocess.run(['git','clone','-q',str(remote),str(root)],check=True)
    old=git(root,'rev-parse','HEAD')
    index=root/'.git/index';before=(hashlib.sha256(index.read_bytes()).hexdigest(),index.stat().st_ino,index.stat().st_uid)
    (remote/'CHANGELOG.md').write_text('## [0.0.2] - 2000-01-02\n\nFetched release notes.\n\n## [0.0.1] - 2000-01-01\n\nBefore.\n')
    git(remote,'commit','-qam','After');git(remote,'tag','v0.0.2');target=git(remote,'rev-parse','HEAD')
    assert subprocess.run(['git','-C',str(root),'cat-file','-e',target],capture_output=True).returncode!=0
    scopes=[]
    def helper(host,*,env,command=None,release_tag_read=None,**kwargs):
        scopes.append((kwargs.get('read_only_remote',False),release_tag_read))
        if release_tag_read is not None:command=system._release_tag_command(release_tag_read)
        injected=dict(GIT_DIR=str(remote/'.git'),GIT_WORK_TREE=str(remote),GIT_INDEX_FILE=str(tmp_path/'unrelated-index')) if ambient_git and release_tag_read is not None else {}
        result=subprocess.run(['bash','-c',command],env={**os.environ,**env,**injected},capture_output=True,text=True,timeout=10)
        return result.returncode,result.stdout+result.stderr
    monkeypatch.setattr(system,'_project_host_root_from_admin_ui_container',lambda:str(root))
    monkeypatch.setattr(system,'_run_updater_ephemeral',helper)
    monkeypatch.setattr(system,'_UPDATES_STATUS_CACHE',{})
    response=await system.updates_status(check_remote=True,force=True)
    assert response.error is None
    assert response.update_available is True
    assert response.remote=={'latest_tag':'v0.0.2','latest_tag_sha':target}
    assert 'Fetched release notes.' in response.changelog_latest
    assert scopes[1][0] is True and scopes[1][1] is None
    assert [entry[1]['operation'] for entry in scopes[2:]]==['compare','changelog']
    assert git(root,'rev-parse','HEAD')==old
    assert before==(hashlib.sha256(index.read_bytes()).hexdigest(),index.stat().st_ino,index.stat().st_uid)


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', [HTTPException(409, 'Updater is not ready'),
                                     HTTPException(503, 'Docker is unavailable'),
                                     ValueError('Invalid release read contract')])
async def test_release_comparison_only_degrades_expected_http_failures(monkeypatch, tmp_path, failure):
    """An unavailable helper is user-facing; an invalid internal request is a bug."""
    monkeypatch.setattr(system, '_project_host_root_from_admin_ui_container', lambda: str(tmp_path))
    monkeypatch.setattr(system, '_UPDATES_STATUS_CACHE', {})
    calls = []

    def helper(host, *, release_tag_read=None, read_only_remote=False, **kwargs):
        if release_tag_read is not None:
            calls.append(release_tag_read['operation'])
            if release_tag_read['operation'] == 'compare':
                raise failure
            return 0, ''
        if read_only_remote:
            return 0, 'b'*40 + '\trefs/tags/v7.7.6\n'
        return 0, 'main\n' + 'a'*40 + '\nv7.7.5\n'

    monkeypatch.setattr(system, '_run_updater_ephemeral', helper)
    if isinstance(failure, ValueError):
        with pytest.raises(ValueError, match='Invalid release read contract'):
            await system.updates_status(check_remote=True, force=True)
        assert calls == ['compare']
        assert not system._UPDATES_STATUS_CACHE
    else:
        response = await system.updates_status(check_remote=True, force=True)
        assert response.update_available is None
        assert response.remote == {'latest_tag': 'v7.7.6', 'latest_tag_sha': 'b'*40}
        assert response.error.startswith('Comparison needs the release tag fetched')
        assert calls == ['compare', 'changelog']

@pytest.mark.parametrize('failure_stage', ['wait', 'logs'])
def test_ephemeral_transport_failures_do_not_expose_exception_credentials(monkeypatch, tmp_path, failure_stage):
    secret = 'https://user:password-canary@host/path-canary?token=query-canary'
    class Container:
        def wait(self, **kwargs):
            if failure_stage == 'wait':
                raise RuntimeError(secret)
            return {'StatusCode': 0}
        def logs(self, **kwargs):
            if failure_stage == 'logs':
                raise RuntimeError(secret)
            return b'normal action output'
        def remove(self, **kwargs):
            pass
    from types import SimpleNamespace
    container = Container()
    monkeypatch.setattr(system, '_current_project_head_sha', lambda: 'abcdef123456')
    monkeypatch.setattr(system, '_ensure_updater_image_for_ref', lambda *a, **k: 'updater:test')
    monkeypatch.setattr(system, '_docker_sock_host_path_from_admin_ui_container', lambda: '/var/run/docker.sock')
    monkeypatch.setattr(system.docker, 'from_env', lambda: SimpleNamespace(containers=SimpleNamespace(get=lambda *a:container, run=lambda *a,**k:container)))
    code, output = system._run_updater_ephemeral(str(tmp_path), env={})
    assert code == (124 if failure_stage == 'wait' else 0)
    assert 'RuntimeError' in output
    for canary in ['user:', 'password-canary', 'path-canary', 'query-canary']:
        assert canary not in output
    if failure_stage == 'wait':
        assert 'normal action output' in output
