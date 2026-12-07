import json
import os
import re
import stat
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "update-recover.sh"


def _script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _run_bash_harness(
    script: str,
    tmp_path: Path,
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    source = tmp_path / "update-recover-source.sh"
    original = _script()
    patched = original.replace('\nmain "$@"\n', "\n")
    assert patched != original, (
        'failed to strip the `main "$@"` invocation from update-recover.sh; '
        "refusing to source it unpatched"
    )
    source.write_text(patched, encoding="utf-8")
    return subprocess.run(
        ["/bin/bash", "-c", script],
        check=check,
        capture_output=True,
        text=True,
        env={
            "PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin:/usr/sbin:/sbin",
            "SCRIPT": str(SCRIPT),
            "SOURCE": str(source),
        },
    )


def test_update_recover_script_has_valid_bash_syntax() -> None:
    subprocess.run(["bash", "-n", str(SCRIPT)], check=True)


def test_update_recover_help_documents_operator_choices() -> None:
    result = subprocess.run(
        ["bash", str(SCRIPT), "--help"],
        check=True,
        capture_output=True,
        text=True,
    )

    assert "--local-changes POLICY" in result.stdout
    assert "retain     Stash tracked local changes" in result.stdout
    assert "overwrite  Discard tracked source-code edits" in result.stdout
    assert "--plan-only" in result.stdout
    assert "Include untracked files in retain-mode updater stash" in result.stdout
    assert "Git-tracked path" in result.stdout


def test_update_recover_supports_release_and_branch_cli_bootstrap() -> None:
    script = _script()
    installation = (ROOT / "docs" / "INSTALLATION.md").read_text(encoding="utf-8")

    assert "releases/download/${version}" in script
    assert "mktemp -d /tmp/aava-cli-install.XXXXXXXXXX" in script
    assert "SHA256SUMS" in script
    assert "install_branch_cli()" in script
    assert "git clone --quiet --no-local --no-hardlinks --depth 1 --single-branch --branch" in script
    assert "golang:1.26-bookworm" in script
    assert "AAVA_CLI_VERSION=${ref}" in script
    assert "--self-update=false" in script
    assert "pin_branch_cli_output" in script
    assert 'install -m 0755 "${tmp_src}/agent.pinned" "${AGENT_BIN}"' in script
    assert 'install -m 0755 "${tmp_src}/out/agent" "${AGENT_BIN}"' not in script
    assert 'pin_branch_cli_output "${build_out}/agent" "${tmp_src}/agent.pinned"' in script
    assert "append_git_config_value" in script
    assert 'git config --file "${config_file}" --add "${key}" "${value}"' not in script
    assert 'AAVA_RECOVERY_STATUS=$?' in script
    assert '( exit "${AAVA_RECOVERY_STATUS}" )' in script
    assert installation.count('AAVA_RECOVERY_STATUS=$?') == 3
    assert installation.count('( exit "${AAVA_RECOVERY_STATUS}" )') == 3


def test_update_recover_release_bootstrap_fetches_pinned_installer(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "commands.log"
    (fake_bin / "curl").write_text(
        "#!/bin/bash\n"
        "out=''\n"
        "url=''\n"
        "while [ \"$#\" -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    -o) out=\"$2\"; shift 2 ;;\n"
        "    http*) url=\"$1\"; shift ;;\n"
        "    *) shift ;;\n"
        "  esac\n"
        "done\n"
        "printf 'curl %s %s\\n' \"$url\" \"$out\" >>\"$AAVA_TEST_LOG\"\n"
        "case \"$url\" in\n"
        "  */SHA256SUMS) printf 'abc123  agent-linux-amd64\\n' >\"$out\" ;;\n"
        "  *) printf 'binary\\n' >\"$out\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (fake_bin / "sha256sum").write_text(
        "#!/bin/sh\n"
        "printf 'abc123  %s\\n' \"$1\"\n",
        encoding="utf-8",
    )
    (fake_bin / "uname").write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  -s) printf 'Linux\\n' ;;\n"
        "  -m) printf 'x86_64\\n' ;;\n"
        "  *) /usr/bin/uname \"$@\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (fake_bin / "curl").chmod(0o755)
    (fake_bin / "sha256sum").chmod(0o755)
    (fake_bin / "uname").chmod(0o755)

    harness = f"""
    set -euo pipefail
    export AAVA_TEST_LOG={log}
    source "$SOURCE"
AGENT_BIN="{tmp_path}/install/agent"
install_release_cli v7.4.2
"""
    _run_bash_harness(harness, tmp_path)

    commands = log.read_text(encoding="utf-8")
    assert "/releases/download/v7.4.2/agent-linux-amd64" in commands
    assert "/releases/download/v7.4.2/SHA256SUMS" in commands
    assert "/main/scripts/install-cli.sh" not in commands
    assert (tmp_path / "install" / "agent").read_text(encoding="utf-8") == "binary\n"


def test_update_recover_release_bootstrap_rejects_checksum_mismatch(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "commands.log"
    (fake_bin / "curl").write_text(
        "#!/bin/bash\n"
        "out=''\n"
        "url=''\n"
        "while [ \"$#\" -gt 0 ]; do\n"
        "  case \"$1\" in\n"
        "    -o) out=\"$2\"; shift 2 ;;\n"
        "    http*) url=\"$1\"; shift ;;\n"
        "    *) shift ;;\n"
        "  esac\n"
        "done\n"
        "printf 'curl %s %s\\n' \"$url\" \"$out\" >>\"$AAVA_TEST_LOG\"\n"
        "case \"$url\" in\n"
        "  */SHA256SUMS) printf 'expected123  agent-linux-amd64\\n' >\"$out\" ;;\n"
        "  *) printf 'tampered\\n' >\"$out\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (fake_bin / "sha256sum").write_text(
        "#!/bin/sh\n"
        "printf 'actual456  %s\\n' \"$1\"\n",
        encoding="utf-8",
    )
    (fake_bin / "uname").write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  -s) printf 'Linux\\n' ;;\n"
        "  -m) printf 'x86_64\\n' ;;\n"
        "  *) /usr/bin/uname \"$@\" ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    (fake_bin / "curl").chmod(0o755)
    (fake_bin / "sha256sum").chmod(0o755)
    (fake_bin / "uname").chmod(0o755)

    harness = f"""
    set -euo pipefail
    export AAVA_TEST_LOG={log}
    source "$SOURCE"
AGENT_BIN="{tmp_path}/install/agent"
install_release_cli v7.4.2
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 2
    assert "checksum mismatch for agent-linux-amd64" in result.stderr
    assert not (tmp_path / "install" / "agent").exists()


def test_update_recover_branch_bootstrap_builds_selected_ref(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    log = tmp_path / "commands.log"
    agent_bin = tmp_path / "agent-bin" / "agent"
    target_home = tmp_path / "home"
    target_home.mkdir()
    (target_home / ".gitconfig").write_text("[credential]\n\thelper = store\n", encoding="utf-8")
    (fake_bin / "git").write_text(
        "#!/bin/bash\n"
        "printf 'git %s\\n' \"$*\" >>\"$AAVA_TEST_LOG\"\n"
        "printf 'git_config_global %s\\n' \"${GIT_CONFIG_GLOBAL:-}\" >>\"$AAVA_TEST_LOG\"\n"
        "if [ -n \"${GIT_CONFIG_GLOBAL:-}\" ] && grep -q '^\\[include\\]' \"$GIT_CONFIG_GLOBAL\"; then\n"
        "  printf 'git_config_has_include yes\\n' >>\"$AAVA_TEST_LOG\"\n"
        "fi\n"
        "if [ -n \"${GIT_CONFIG_GLOBAL:-}\" ] && grep -q '^\\[url ' \"$GIT_CONFIG_GLOBAL\"; then\n"
        "  printf 'git_config_has_rewrite yes\\n' >>\"$AAVA_TEST_LOG\"\n"
        "fi\n"
        "if [ -n \"${GIT_CONFIG_GLOBAL:-}\" ] && grep -q 'localtoken' \"$GIT_CONFIG_GLOBAL\"; then\n"
        "  printf 'git_config_has_auth yes\\n' >>\"$AAVA_TEST_LOG\"\n"
        "fi\n"
        "if [ -n \"${GIT_CONFIG_GLOBAL:-}\" ] && grep -q 'proxy.invalid:8080' \"$GIT_CONFIG_GLOBAL\"; then\n"
        "  printf 'git_config_has_http_proxy yes\\n' >>\"$AAVA_TEST_LOG\"\n"
        "fi\n"
        "if [ -n \"${GIT_CONFIG_GLOBAL:-}\" ] && grep -q '/home/owner/.git-credentials' \"$GIT_CONFIG_GLOBAL\"; then\n"
        "  printf 'git_config_has_credential yes\\n' >>\"$AAVA_TEST_LOG\"\n"
        "fi\n"
        "if [ \"$1\" = ls-remote ]; then\n"
        "  printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\trefs/heads/codex/update-recovery-script\\n'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = clone ]; then\n"
        "  dest=\"${@: -1}\"\n"
        "  mkdir -p \"$dest/cli\"\n"
        "  printf 'module x\\n' >\"$dest/cli/go.mod\"\n"
        "  exit 0\n"
        "fi\n"
        "if true; then\n"
        "  repo=\"$PWD\"\n"
        "  case \"$1\" in\n"
        "    rev-parse) printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\n' ;;\n"
        "    fsck) exit 0 ;;\n"
        "    archive)\n"
        "      out=''\n"
        "      for arg in \"$@\"; do case \"$arg\" in --output=*) out=\"${arg#--output=}\" ;; esac; done\n"
        "      /usr/bin/tar -C \"$repo\" -cf \"$out\" .\n"
        "      ;;\n"
        "  esac\n"
        "fi\n",
        encoding="utf-8",
    )
    (fake_bin / "docker").write_text(
        "#!/bin/bash\n"
        "printf 'docker %s\\n' \"$*\" >>\"$AAVA_TEST_LOG\"\n"
        "for arg in \"$@\"; do\n"
        "  case \"$arg\" in\n"
        "    *:/out) out=\"${arg%:/out}\" ;;\n"
        "    *:/out:*) out=\"${arg%%:/out:*}\" ;;\n"
        "  esac\n"
        "done\n"
        "mkdir -p \"$out\"\n"
        "printf '#!/bin/sh\\n' >\"$out/agent\"\n",
        encoding="utf-8",
    )
    (fake_bin / "chown").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake_bin / "git").chmod(0o755)
    (fake_bin / "docker").chmod(0o755)
    (fake_bin / "chown").chmod(0o755)

    harness = f"""
set -euo pipefail
export AAVA_TEST_LOG={log}
source "$SOURCE"
git_repo() {{
  case "$*" in
    "ls-remote --get-url origin")
      printf 'https://example.invalid/fork.git\\n'
      ;;
    "config --name-only --get-regexp "*)
      printf 'http.https://example.invalid/.extraHeader\\n'
      printf 'http.proxy\\n'
      printf 'credential.helper\\n'
      printf 'core.fsmonitor\\n'
      ;;
    "config --get-all http.https://example.invalid/.extraHeader")
      printf 'AUTHORIZATION: bearer localtoken\\n'
      ;;
    "config --get-all http.proxy")
      printf 'http://proxy.invalid:8080\\n'
      ;;
    "config --get-all credential.helper")
      printf 'store --file=/home/owner/.git-credentials\\n'
      ;;
    "config --get-all core.fsmonitor")
      printf 'unsafe-helper\\n'
      ;;
  esac
}}
TARGET_UID=0
TARGET_GID=0
TARGET_GROUPS=0
TARGET_HOME="{target_home}"
REMOTE=origin
AGENT_BIN="{agent_bin}"
install_branch_cli codex/update-recovery-script
"""
    _run_bash_harness(harness, tmp_path)

    commands = log.read_text(encoding="utf-8")
    assert "--branch codex/update-recovery-script" in commands
    assert "aava-recovery-origin:" in commands
    assert "https://example.invalid/fork.git" not in commands
    assert re.search(r"git_config_global \S", commands)
    assert "git_config_has_include yes" in commands
    assert "git_config_has_rewrite yes" in commands
    assert "git_config_has_auth yes" in commands
    assert "git_config_has_http_proxy yes" in commands
    assert "git_config_has_credential yes" in commands
    assert "AUTHORIZATION: bearer localtoken" not in commands
    assert "--add http.https://example.invalid/.extraHeader" not in commands
    assert "--add credential.helper" not in commands
    assert "unsafe-helper" not in commands
    assert "golang:1.26-bookworm" in commands
    assert "AAVA_CLI_VERSION=codex/update-recovery-script" in commands
    assert "git ls-remote -- aava-recovery-origin:" in commands
    assert " clone --quiet --no-local --no-hardlinks --depth 1 --single-branch --branch codex/update-recovery-script" in commands
    assert " clone --quiet --no-local --no-hardlinks -- " in commands
    assert "git -C " not in commands
    assert "git rev-parse --verify HEAD^{commit}" in commands
    assert "git fsck --no-progress" in commands
    assert " archive --format=tar --output=" in commands
    assert "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa^{commit}" in commands
    assert ":/src:ro,Z" in commands
    assert ":/out:Z" in commands
    assert agent_bin.exists()


def test_update_recover_branch_bootstrap_does_not_hand_root_temp_to_owner() -> None:
    script = _script()
    start = script.index("install_branch_cli() {")
    end = script.index("\ninstall_target_cli() {", start)
    install_branch = script[start:end]

    assert 'chown "${TARGET_UID}:${TARGET_GID}" "${tmp_src}"' not in install_branch
    assert 'chmod 0711 "${tmp_src}"' in install_branch
    assert 'owner_clone="${tmp_src}/owner-clone"' in install_branch
    assert 'verified_clone="${tmp_src}/verified-clone"' in install_branch
    assert 'build_repo="${tmp_src}/repo"' in install_branch
    assert 'build_out="${tmp_src}/out"' in install_branch
    assert 'mkdir -m 0700 -- "${owner_clone}" "${build_repo}" "${build_out}"' in install_branch
    assert 'chmod 0700 "${tmp_src}/repo" "${tmp_src}/out"' not in install_branch
    assert 'chown "${TARGET_UID}:${TARGET_GID}" "${owner_clone}"' in install_branch
    assert 'chown "${TARGET_UID}:${TARGET_GID}" "${tmp_src}/repo" "${tmp_src}/out"' not in install_branch
    assert 'chown -R 0:0 "${owner_clone}"' not in install_branch
    assert 'chmod -R u+rwX,go-rwx "${owner_clone}"' not in install_branch
    assert 'git -C "${owner_clone}" diff --quiet HEAD --' not in install_branch
    assert 'git ls-remote -- "${clone_url}"' in install_branch
    assert 'git clone --quiet --no-local --no-hardlinks --depth 1 --single-branch --branch "${ref}" -- "${clone_url}" "${owner_clone}"' in install_branch
    assert 'git clone --quiet --no-local --no-hardlinks -- "${owner_clone}" "${verified_clone}"' in install_branch
    assert 'actual_oid="$(git_at "${verified_clone}" rev-parse --verify HEAD^{commit})"' in install_branch
    assert 'git_at "${verified_clone}" fsck --no-progress' in install_branch
    assert 'git_at "${verified_clone}" archive --format=tar --output="${source_tar}" "${expected_oid}^{commit}"' in install_branch
    assert 'git -C "${owner_clone}" archive --format=tar --output="${source_tar}"' not in install_branch
    assert 'git -C "${owner_clone}" archive --format=tar --output="${source_tar}" HEAD' not in install_branch
    assert 'tar -C "${build_repo}" -xf "${source_tar}"' in install_branch
    assert 'cp -a -- "${owner_clone}/." "${build_repo}/"' not in install_branch
    assert 'chmod -R u+rwX,go-rwx "${build_repo}" "${build_out}"' in install_branch
    assert 'chmod 0400 "${tmp_src}/gitconfig"' in install_branch
    assert ': >"${clone_err}"' in install_branch
    assert 'chmod 0600 "${clone_err}"' in install_branch
    assert 'pin_branch_cli_output "${build_out}/agent" "${tmp_src}/agent.pinned"' in install_branch


def test_update_recover_canonicalizes_relative_branch_cli_remote(tmp_path: Path) -> None:
    repo = tmp_path / "checkout"
    repo.mkdir()
    origin = tmp_path / "aava-origin.git"

    harness = f"""
set -euo pipefail
source "$SOURCE"
REPO="{repo}"
canonicalize_standalone_remote_url ../aava-origin.git
canonicalize_standalone_remote_url https://example.invalid/repo.git
canonicalize_standalone_remote_url git@example.invalid:repo.git
"""
    result = _run_bash_harness(harness, tmp_path)

    lines = result.stdout.splitlines()
    assert lines == [
        str(origin),
        "https://example.invalid/repo.git",
        "git@example.invalid:repo.git",
    ]


def test_update_recover_repair_is_bounded() -> None:
    script = _script()

    assert "refusing symlinked recovery state" in script
    assert 'mktemp -d "${recovery_base}/aava-update-recovery-${ts}.XXXXXX"' in script
    assert "refusing automatic repair for linked, symlinked, or missing .git metadata" in script
    assert 'safe_chown_tree "${expected_git_dir}"' in script
    assert 'safe_chown_tree "${REPO}/.agent"' in script
    assert "git_repo ls-files -z" in script
    assert 'safe_chown_tracked_paths "${tracked_list}"' in script
    assert "TEMP_BRANCH_CLI_DIR" in script
    assert not re.search(r"chown\s+-R[^\n]*\"\$\{REPO\}\"", script)
    assert "rm -rf -- \"${REPO}\"" not in script


def test_update_recover_tracked_repair_preserves_runtime_parent_ownership(tmp_path: Path) -> None:
    script = _script()
    start = script.index("safe_chown_tracked_paths() {")
    heredoc_start = script.index("<<'PY'\n", start) + len("<<'PY'\n")
    heredoc_end = script.index("\nPY\n}", heredoc_start)
    python_source = script[heredoc_start:heredoc_end]
    instrumented_source = python_source.replace(
        "import os\n",
        "import os\n"
        "import json\n"
        "import sys\n"
        "def _fd_name(fd):\n"
        "    target = os.fstat(fd)\n"
        "    for parent, dirs, files in os.walk(sys.argv[1]):\n"
        "        for path in [parent] + [os.path.join(parent, n) for n in files]:\n"
        "            value = os.stat(path)\n"
        "            if (value.st_dev, value.st_ino) == (target.st_dev, target.st_ino):\n"
        "                return os.path.basename(path)\n"
        "    raise AssertionError('unknown fixture descriptor')\n"
        "_chown_calls = []\n"
        "def _record_chown(name, uid, gid, *, dir_fd=None, follow_symlinks=True):\n"
        "    _chown_calls.append(os.fsdecode(name))\n"
        "os.fchown = lambda fd, uid, gid: _chown_calls.append(_fd_name(fd))\n",
        1,
    )
    instrumented_source += "\nprint(json.dumps(_chown_calls))\n"

    repo = tmp_path / "repo"
    for path in (
        repo / "src",
        repo / "data",
        repo / "models",
        repo / "secrets",
    ):
        path.mkdir(parents=True)
    for path in (
        repo / "src" / "engine.py",
        repo / "data" / ".gitkeep",
        repo / "models" / "registry.json",
        repo / "secrets" / ".gitkeep",
    ):
        path.write_text("", encoding="utf-8")
    for path in (repo / "data", repo / "models", repo / "secrets"):
        path.chmod(0o777)

    tracked_list = tmp_path / "tracked.z"
    tracked_list.write_bytes(
        b"src/engine.py\0data/.gitkeep\0models/registry.json\0secrets/.gitkeep\0"
    )

    result = subprocess.run(
        [
            "python3",
            "-c",
            instrumented_source,
            str(repo),
            "1234",
            "2345",
            "2345",
            str(tracked_list),
            "",
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    chown_calls = json.loads(result.stdout)
    assert "src" in chown_calls
    assert "engine.py" in chown_calls
    assert ".gitkeep" in chown_calls
    assert "registry.json" in chown_calls
    assert "data" not in chown_calls
    assert "models" not in chown_calls
    assert "secrets" not in chown_calls


def test_update_recover_grants_and_records_protected_root_access(tmp_path: Path) -> None:
    script = _script()
    start = script.index("safe_chown_tracked_paths() {")
    heredoc_start = script.index("<<'PY'\n", start) + len("<<'PY'\n")
    heredoc_end = script.index("\nPY\n}", heredoc_start)
    python_source = script[heredoc_start:heredoc_end]
    instrumented_source = python_source.replace(
        "import os\n",
        "import os\n"
        "import json\n"
        "import sys\n"
        "def _fd_name(fd):\n"
        "    target = os.fstat(fd)\n"
        "    for parent, dirs, files in os.walk(sys.argv[1]):\n"
        "        for path in [parent] + [os.path.join(parent, n) for n in files]:\n"
        "            value = os.stat(path)\n"
        "            if (value.st_dev, value.st_ino) == (target.st_dev, target.st_ino):\n"
        "                return os.path.basename(path)\n"
        "    raise AssertionError('unknown fixture descriptor')\n"
        "_chmod_calls = []\n"
        "_real_fchmod = os.fchmod\n"
        "def _ignore_chown(name, uid, gid, *, dir_fd=None, follow_symlinks=True):\n"
        "    return None\n"
        "def _record_fchmod(fd, mode):\n"
        "    _chmod_calls.append([_fd_name(fd), mode])\n"
        "    _real_fchmod(fd, mode)\n"
        "os.fchown = lambda fd, uid, gid: None\n"
        "os.fchmod = _record_fchmod\n",
        1,
    )
    instrumented_source += "\nprint(json.dumps(_chmod_calls))\n"

    repo = tmp_path / "repo"
    (repo / "data").mkdir(parents=True, mode=0o700)
    (repo / "data" / "call_history.db").write_text("", encoding="utf-8")
    (repo / "data").chmod(0o700)
    data_stat = (repo / "data").stat()
    synthetic_uid = 1 if data_stat.st_uid != 1 else 2
    synthetic_gid = data_stat.st_gid
    tracked_list = tmp_path / "tracked.z"
    tracked_list.write_bytes(b"data/call_history.db\0")
    traversal_state = tmp_path / "restore.tsv"

    result = subprocess.run(
        [
            "python3",
            "-c",
            instrumented_source,
            str(repo),
            str(synthetic_uid),
            str(synthetic_gid),
            str(synthetic_gid),
            str(tracked_list),
            str(traversal_state),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    chmod_calls = json.loads(result.stdout)
    assert ["data", 0o770] in chmod_calls
    assert traversal_state.read_text(encoding="utf-8") == f"700\t{repo / 'data'}\n"


def test_update_recover_respects_permission_class_precedence(tmp_path: Path) -> None:
    script = _script()
    start = script.index("safe_chown_tracked_paths() {")
    heredoc_start = script.index("<<'PY'\n", start) + len("<<'PY'\n")
    heredoc_end = script.index("\nPY\n}", heredoc_start)
    python_source = script[heredoc_start:heredoc_end]
    instrumented_source = python_source.replace(
        "import os\n",
        "import os\n"
        "import json\n"
        "import sys\n"
        "def _fd_name(fd):\n"
        "    target = os.fstat(fd)\n"
        "    for parent, dirs, files in os.walk(sys.argv[1]):\n"
        "        for path in [parent] + [os.path.join(parent, n) for n in files]:\n"
        "            value = os.stat(path)\n"
        "            if (value.st_dev, value.st_ino) == (target.st_dev, target.st_ino):\n"
        "                return os.path.basename(path)\n"
        "    raise AssertionError('unknown fixture descriptor')\n"
        "_chmod_calls = []\n"
        "_real_fchmod = os.fchmod\n"
        "def _ignore_chown(name, uid, gid, *, dir_fd=None, follow_symlinks=True):\n"
        "    return None\n"
        "def _record_fchmod(fd, mode):\n"
        "    _chmod_calls.append([_fd_name(fd), mode])\n"
        "    _real_fchmod(fd, mode)\n"
        "os.fchown = lambda fd, uid, gid: None\n"
        "os.fchmod = _record_fchmod\n",
        1,
    )
    instrumented_source += "\nprint(json.dumps(_chmod_calls))\n"

    repo = tmp_path / "repo"
    (repo / "models").mkdir(parents=True)
    (repo / "models" / "registry.json").write_text("", encoding="utf-8")
    (repo / "models").chmod(0o700)
    models_stat = (repo / "models").stat()
    synthetic_uid = 1 if models_stat.st_uid != 1 else 2
    synthetic_gid = models_stat.st_gid
    tracked_list = tmp_path / "tracked.z"
    tracked_list.write_bytes(b"models/registry.json\0")
    traversal_state = tmp_path / "restore.tsv"

    result = subprocess.run(
        [
            "python3",
            "-c",
            instrumented_source,
            str(repo),
            str(synthetic_uid),
            str(synthetic_gid),
            str(synthetic_gid),
            str(tracked_list),
            str(traversal_state),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    chmod_calls = json.loads(result.stdout)
    assert ["models", 0o770] in chmod_calls
    assert traversal_state.read_text(encoding="utf-8") == f"700\t{repo / 'models'}\n"


def test_update_recover_uses_acl_instead_of_world_access_for_foreign_protected_roots(tmp_path: Path) -> None:
    script = _script()
    start = script.index("safe_chown_tracked_paths() {")
    heredoc_start = script.index("<<'PY'\n", start) + len("<<'PY'\n")
    heredoc_end = script.index("\nPY\n}", heredoc_start)
    python_source = script[heredoc_start:heredoc_end]
    instrumented_source = python_source.replace(
        "import os\n",
        "import os\n"
        "import json\n"
        "import sys\n"
        "def _fd_name(fd):\n"
        "    target = os.fstat(fd)\n"
        "    for parent, dirs, files in os.walk(sys.argv[1]):\n"
        "        for path in [parent] + [os.path.join(parent, n) for n in files]:\n"
        "            value = os.stat(path)\n"
        "            if (value.st_dev, value.st_ino) == (target.st_dev, target.st_ino):\n"
        "                return os.path.basename(path)\n"
        "    raise AssertionError('unknown fixture descriptor')\n"
        "_run_calls = []\n"
        "def _fake_which(name):\n"
        "    return '/usr/bin/' + name\n"
        "def _fake_run(args, stdout=None, check=False, pass_fds=()):\n"
        "    _run_calls.append({'args': args, 'pass_fds': list(pass_fds)})\n"
        "    if stdout is not None:\n"
        "        stdout.write(b'# file: fake\\n')\n"
        "    return None\n"
        "def _ignore_chown(name, uid, gid, *, dir_fd=None, follow_symlinks=True):\n"
        "    return None\n"
        "os.fchown = lambda fd, uid, gid: None\n"
        "_real_exists = os.path.exists\n"
        "def _fake_exists(path):\n"
        "    if os.fsdecode(path).startswith('/proc/self/fd/'):\n"
        "        return True\n"
        "    return _real_exists(path)\n"
        "os.path.exists = _fake_exists\n",
        1,
    )
    instrumented_source = instrumented_source.replace(
        "import shutil\n",
        "import shutil\nshutil.which = _fake_which\n",
        1,
    )
    instrumented_source = instrumented_source.replace(
        "import subprocess\n",
        "import subprocess\nsubprocess.run = _fake_run\n",
        1,
    )
    instrumented_source += "\nprint(json.dumps(_run_calls))\n"

    repo = tmp_path / "repo"
    (repo / "secrets").mkdir(parents=True)
    (repo / "secrets" / ".gitkeep").write_text("", encoding="utf-8")
    (repo / "secrets").chmod(0o770)
    secrets_stat = (repo / "secrets").stat()
    synthetic_uid = 1 if secrets_stat.st_uid != 1 else 2
    synthetic_gid = secrets_stat.st_gid + 1
    tracked_list = tmp_path / "tracked.z"
    tracked_list.write_bytes(b"secrets/.gitkeep\0")
    traversal_state = tmp_path / "restore.tsv"

    result = subprocess.run(
        [
            "python3",
            "-c",
            instrumented_source,
            str(repo),
            str(synthetic_uid),
            str(synthetic_gid),
            str(synthetic_gid),
            str(tracked_list),
            str(traversal_state),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    run_calls = json.loads(result.stdout)
    getfacl_calls = [call for call in run_calls if call["args"][:2] == ["getfacl", "--omit-header"]]
    setfacl_calls = [call for call in run_calls if call["args"][:3] == ["setfacl", "-m", f"u:{synthetic_uid}:rwx"]]
    assert getfacl_calls and getfacl_calls[0]["args"][2].startswith("/proc/self/fd/")
    assert setfacl_calls and setfacl_calls[0]["args"][3].startswith("/proc/self/fd/")
    assert getfacl_calls[0]["pass_fds"]
    assert setfacl_calls[0]["pass_fds"] == getfacl_calls[0]["pass_fds"]
    acl_fields = traversal_state.read_text(encoding="utf-8").strip().split("\t")
    assert acl_fields[:2] == ["acl", str(repo / "secrets")]
    assert acl_fields[2].startswith(str(traversal_state) + ".acl.")
    assert acl_fields[3].isdigit()
    assert acl_fields[4].isdigit()
    assert stat.S_IMODE((repo / "secrets").stat().st_mode) & 0o005 == 0


def test_update_recover_cleanup_preserves_signal_and_restore_failures() -> None:
    script = _script()

    assert "signal_exit()" in script
    assert "trap cleanup EXIT" in script
    assert "trap 'signal_exit 130' INT" in script
    assert "trap 'signal_exit 143' TERM" in script
    assert "trap 'signal_exit 129' HUP" in script
    assert "restore_traversal_modes()" in script
    assert 'getattr(os, "O_NOFOLLOW", 0)' in script
    assert "os.fchmod(fd, mode)" in script
    assert 'subprocess.run(["setfacl", "--set-file", acl_snapshot, fd_path], check=True, pass_fds=(fd,))' in script
    assert '"protected directory changed before ACL restore"' in script
    assert "failed to restore traversal permissions" in script
    assert 'state file retained at ${TRAVERSAL_STATE}' in script
    assert 'elif [ "${status}" -eq 0 ]; then' in script
    assert "status=2" in script


def test_update_recover_restore_traversal_modes_does_not_follow_symlinks(tmp_path: Path) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real_dir.chmod(0o755)
    link = tmp_path / "link"
    link.symlink_to(real_dir, target_is_directory=True)
    state = tmp_path / "restore.tsv"
    state.write_text(f"700\t{link}\n", encoding="utf-8")

    harness = f"""
set -euo pipefail
source "$SOURCE"
TRAVERSAL_STATE="{state}"
restore_traversal_modes
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 1
    assert "failed to restore traversal permissions from '700" in result.stderr
    assert oct(real_dir.stat().st_mode & 0o777) == "0o755"


def test_update_recover_preflights_runtime_dependencies() -> None:
    script = _script()

    main = script.split("main() {", 1)[1]
    for command in ("bash", "git", "stat", "mktemp", "chown", "chmod", "install", "date", "awk", "sed", "tr", "tee", "cp"):
        assert f"need_cmd {command}" in main
    assert "need_python3" in main
    assert "Python 3.6 or newer with the sqlite3 module" in script
    assert "need_cmd find" not in main
    assert "need_cmd sort" not in main
    assert "need_cmd xargs" not in main
    assert "command -v realpath >/dev/null 2>&1 || need_cmd readlink" in main


def test_update_recover_hands_new_metadata_to_checkout_owner_with_no_repair(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    uid = os.getuid()
    gid = os.getgid()

    private = repo / ".agent" / "update-backups" / "private-fixture"
    private.parent.mkdir(parents=True)
    private.write_text("private fixture")
    private.chmod(0o600)
    def private_state():
        info=private.stat()
        return (info.st_ino,info.st_uid,info.st_gid,info.st_mode,info.st_mtime_ns,info.st_ctime_ns,private.read_bytes())
    before = private_state()
    harness = f"""
set -euo pipefail
source "$SOURCE"
REPO="{repo}"
TARGET_UID={uid}
TARGET_GID={gid}
SKIP_REPAIR=true
prepare_updater_state_dirs
"""
    _run_bash_harness(harness, tmp_path)

    assert before == private_state()
    for path in (repo / ".agent", repo / ".agent" / "updates", repo / ".agent" / "updates" / "jobs", repo / ".agent" / "update-backups"):
        st = path.stat()
        assert stat.S_IMODE(st.st_mode) == 0o750
        assert st.st_uid == uid
        assert st.st_gid == gid


def test_update_recover_rejects_symlinked_updater_state(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".agent").mkdir()
    (repo / ".agent" / "update-backups").symlink_to(tmp_path)

    harness = f"""
set -euo pipefail
source "$SOURCE"
REPO="{repo}"
TARGET_UID={os.getuid()}
TARGET_GID={os.getgid()}
prepare_updater_state_dirs
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 2
    assert "refusing symlinked recovery state" in result.stderr


def test_update_recover_creates_updater_state_children_through_pinned_dir() -> None:
    script = _script()
    start = script.index("prepare_updater_state_tree() {")
    end = script.index("\ncleanup() {", start)
    prepare_tree = script[start:end]

    assert 'os.open(repo, os.O_RDONLY | os.O_DIRECTORY | no_follow)' in prepare_tree
    assert 'os.mkdir(".agent", 0o750, dir_fd=repo_fd)' in prepare_tree
    assert 'os.mkdir(child, 0o750, dir_fd=agent_fd)' in prepare_tree
    assert 'mkdir -p -- "${updates_dir}" "${backups_dir}"' not in script
    assert "secure_updater_state_dirs" not in script


def test_update_recover_redacts_credentials_from_remote_diagnostics(tmp_path: Path) -> None:
    recovery = tmp_path / "recovery"
    recovery.mkdir()

    harness = f"""
set -euo pipefail
source "$SOURCE"
RECOVERY_DIR="{recovery}"
    git_repo() {{
  if [ "$1" = remote ] && [ "$2" = -v ]; then
    printf 'origin\\thttps://user:token@example.invalid/repo.git (fetch)\\n'
    printf 'origin\\thttps://example.invalid/repo.git?access_token=secret123&foo=bar (fetch)\\n'
    printf 'origin\\thttps://example.invalid/repo.git?foo=bar&private-token=secret456 (fetch)\\n'
    printf 'origin\\thttps://example.invalid/repo.git?ACCESS_TOKEN=secret789&foo=bar (fetch)\\n'
    printf 'origin\\tssh://user:token@example.invalid/repo.git (fetch)\\n'
    printf 'origin\\thttps://user:token@example.invalid/repo.git (push)\\n'
  fi
}}
capture_git_remotes
"""
    _run_bash_harness(harness, tmp_path)

    remotes = (recovery / "remotes.log").read_text(encoding="utf-8")
    assert "user:token" not in remotes
    assert "secret123" not in remotes
    assert "secret456" not in remotes
    assert "secret789" not in remotes
    assert "https://[redacted]@example.invalid/repo.git" in remotes
    assert "ssh://[redacted]@example.invalid/repo.git" in remotes
    assert "access_token=[redacted]" in remotes
    assert "private-token=[redacted]" in remotes
    assert "ACCESS_TOKEN=[redacted]" in remotes


def test_update_recover_branch_clone_failure_redacts_remote_query(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "git").write_text(
        "#!/bin/bash\n"
        "if [ \"$1\" = ls-remote ]; then\n"
        "  printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\trefs/heads/feature/ref\\n'\n"
        "  exit 0\n"
        "fi\n"
        "if [ \"$1\" = clone ]; then\n"
        "  cat \"$GIT_CONFIG_GLOBAL\" >&2\n"
        "  exit 1\n"
        "fi\n",
        encoding="utf-8",
    )
    (fake_bin / "docker").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake_bin / "chown").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (fake_bin / "git").chmod(0o755)
    (fake_bin / "docker").chmod(0o755)
    (fake_bin / "chown").chmod(0o755)
    agent_bin = tmp_path / "agent-bin" / "agent"

    harness = f"""
set -euo pipefail
source "$SOURCE"
git_repo() {{ printf 'https://example.invalid/repo.git?access_token=secret123&foo=bar\\n'; }}
TARGET_UID=0
TARGET_GID=0
TARGET_GROUPS=0
TARGET_HOME=/tmp
REMOTE=origin
AGENT_BIN="{agent_bin}"
install_branch_cli feature/ref
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 2
    assert "secret123" not in result.stderr
    assert "access_token=[redacted]" in result.stderr
    assert not agent_bin.exists()


def test_update_recover_preserves_state_before_overwrite_can_run() -> None:
    script = _script()
    main = script.split("main() {", 1)[1]

    owner = main.index("prepare_owner_execution")
    git_repair = main.index("repair_git_metadata_ownership")
    tracked_repair = main.index("repair_tracked_paths_ownership")
    updater_state = main.index("prepare_updater_state_dirs")
    diagnostics = main.index("capture_diagnostics")
    prompt = main.index("prompt_local_changes_if_needed")
    preserve = main.index("capture_preupdate_artifacts")
    install = main.index("install_target_cli")
    agent_repair = main.index("repair_agent_state_ownership")
    docker_check = main.index("check_owner_docker_access")
    plan = main.index("run_plan")
    confirm = main.index("confirm_update")
    refresh = main.index("refresh_overwrite_artifacts_before_update")
    update = main.index("run_update")

    assert owner < git_repair < tracked_repair < diagnostics < prompt < preserve < install
    assert install < agent_repair < updater_state < plan < docker_check < confirm < refresh < update
    assert "staged-tracked.patch" in script
    assert "unstaged-tracked.patch" in script
    assert "pre-update-files" in script
    assert "Tracked source-code edits will be discarded" in script
    assert "copy_unmerged_files" in script
    assert "Retain is disabled for this checkout" in script
    assert "git_repo_preserve_diff" in script
    assert "-u GIT_EXTERNAL_DIFF -u GIT_DIFF_OPTS git" in script
    assert "--no-ext-diff --no-textconv" in script
    assert "Overwrite is unavailable with --stash-untracked" in script
    assert 'if [ "${LOCAL_CHANGES}" != "overwrite" ]; then' in script
    assert 'UNMERGED_COPIED="false"' in script
    assert "backup_sqlite_snapshot" in script
    assert "src.backup(dst, pages=256, progress=progress, sleep=0.01)" in script
    assert 'run_as_checkout_owner_home python3 - "${REPO}" "${rel}" "${owner_snapshot}"' in script
    assert 'python3 - "${owner_snapshot}" "${dest}"' in script
    assert "flags |= os.O_NOFOLLOW" in script
    assert "st = os.fstat(fd)" in script
    assert 'with os.fdopen(fd, "rb", closefd=False) as src' in script
    assert 'install -m 0600 "${owner_snapshot}" "${dest}"' not in script
    assert "open_pinned_sqlite" not in script
    assert "verify_pinned_source" not in script
    assert "copy_pinned_source" not in script
    assert 'os.link(fd_path, target, follow_symlinks=True)' not in script
    assert 'sqlite3.connect(uri, uri=True, timeout=30)' in script
    assert "automatic recovery cannot continue without coherent preservation" in script
    assert "data/operator/agents.db-wal" not in script


def test_update_recover_plan_and_update_pass_owner_args_in_order(tmp_path: Path) -> None:
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    log = tmp_path / "owner.log"
    harness = f"""
set -euo pipefail
source "$SOURCE"
run_as_owner() {{
  printf 'CALL\\n' >>"{log}"
  printf '<%s>\\n' "$@" >>"{log}"
}}
RECOVERY_DIR="{recovery}"
AGENT_BIN=/usr/local/bin/agent
REMOTE=origin
REF=v7.4.2
CHECKOUT_MODE=auto
INCLUDE_UI=true
LOCAL_CHANGES=retain
SKIP_CHECK=true
STASH_UNTRACKED=true
run_plan
run_update
"""
    _run_bash_harness(harness, tmp_path)

    sections = log.read_text(encoding="utf-8").split("CALL\n")
    calls = [
        [line[1:-1] for line in section.splitlines() if line.startswith("<")]
        for section in sections
        if section.strip()
    ]
    assert len(calls) == 2
    assert calls[0][:4] == ["/usr/local/bin/agent", "update", "--self-update=false", "--plan"]
    assert "--plan-json" in calls[0]
    assert "--ref=v7.4.2" in calls[0]
    assert "--checkout=false" in calls[0]
    assert "--include-ui=true" in calls[0]
    assert "--local-changes=retain" in calls[0]
    assert calls[0][-2:] == ["--skip-check", "--stash-untracked"]
    assert calls[1][:3] == ["/usr/local/bin/agent", "update", "--self-update=false"]
    assert "--remote=origin" in calls[1]
    assert "--plan-json" not in calls[1]
    assert "--stash-untracked" in calls[1]


def test_update_recover_redacts_failed_plan_output_and_artifact(tmp_path: Path) -> None:
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    harness = f"""
set -euo pipefail
source "$SOURCE"
run_as_owner() {{
  printf 'fatal: unable to access https://example.invalid/repo.git?access_token=secret123&x=1\\n' >&2
  return 9
}}
RECOVERY_DIR="{recovery}"
AGENT_BIN=/usr/local/bin/agent
REMOTE=origin
REF=v7.4.2
CHECKOUT_MODE=auto
INCLUDE_UI=true
LOCAL_CHANGES=retain
SKIP_CHECK=false
STASH_UNTRACKED=false
run_plan
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 2
    assert "secret123" not in result.stderr
    assert "access_token=[redacted]" in result.stderr
    assert not (recovery / "update-plan.err.raw").exists()
    plan_err = (recovery / "update-plan.err").read_text(encoding="utf-8")
    assert "secret123" not in plan_err
    assert "access_token=[redacted]" in plan_err


def test_update_recover_redacts_update_output_and_log(tmp_path: Path) -> None:
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    harness = f"""
set -euo pipefail
source "$SOURCE"
run_as_owner() {{
  printf 'fatal: unable to access https://example.invalid/repo.git?private-token=secret456&x=1\\n'
  return 7
}}
RECOVERY_DIR="{recovery}"
TARGET_UID="$(id -u)"
TARGET_GID="$(id -g)"
AGENT_BIN=/usr/local/bin/agent
REMOTE=origin
REF=v7.4.2
CHECKOUT_MODE=auto
INCLUDE_UI=true
LOCAL_CHANGES=retain
SKIP_CHECK=false
STASH_UNTRACKED=false
run_update
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 2
    assert "secret456" not in result.stdout
    assert "private-token=[redacted]" in result.stdout
    update_log = (recovery / "agent-update.log").read_text(encoding="utf-8")
    assert "secret456" not in update_log
    assert "private-token=[redacted]" in update_log


def test_update_recover_validates_installed_cli_as_checkout_owner() -> None:
    script = _script()
    install_target_cli = script.split("install_target_cli() {", 1)[1].split("\n}", 1)[0]

    assert 'run_as_checkout_owner_home "${AGENT_BIN}" version' in install_target_cli
    assert not re.search(r'^\s*"\$\{AGENT_BIN\}" version', install_target_cli, re.MULTILINE)


def test_update_recover_runs_as_checkout_owner_without_adding_docker_socket_group() -> None:
    script = _script()

    assert "setpriv is required to inspect and update checkout as owner" in script
    assert '--reuid="${TARGET_UID}" --regid="${TARGET_GID}" --groups="${TARGET_GROUPS}"' in script
    assert "UPDATER_GROUPS" not in script
    assert 'docker_gid="$(stat -c' not in script
    assert "check_owner_docker_access" in script
    assert 'root_fd = os.open(repo, os.O_RDONLY | os.O_DIRECTORY | no_follow)' in script
    assert "refusing changed checkout root" in script
    assert 'HOME=${update_home}' in script
    assert 'make_dir_traversable_for_owner "${parent}"' in script
    assert 'chmod a+x -- "${parent}"' not in script
    assert "new_mode = mode | 0o001" not in script
    assert 'subprocess.run(["setfacl", "-m", f"u:{uid}:x", fd_path], check=True, pass_fds=(fd,))' in script
    assert 'os.fchmod(fd, mode)' in script
    assert 'os.fchmod(fd, new_mode)' in script


def test_update_recover_fails_fast_when_owner_cannot_access_docker_socket(tmp_path: Path) -> None:
    sock_path = Path("/tmp") / f"aava-test-docker-{os.getpid()}.sock"
    subprocess.run(
        [
            "python3",
            "-c",
            (
                "import socket, sys; "
                "sock = socket.socket(socket.AF_UNIX); "
                "sock.bind(sys.argv[1]); "
                "sock.close()"
            ),
            str(sock_path),
        ],
        check=True,
    )

    try:
        harness = f"""
set -euo pipefail
source "$SOURCE"
TARGET_UID=1234
TARGET_GID=2345
DOCKER_SOCK="{sock_path}"
run_as_checkout_owner_home() {{ return 1; }}
check_owner_docker_access
"""
        result = _run_bash_harness(harness, tmp_path, check=False)

        assert result.returncode == 2
        assert f"checkout owner UID 1234 cannot access {sock_path}" in result.stderr
    finally:
        sock_path.unlink(missing_ok=True)


def test_update_recover_uses_checkout_home_for_updates() -> None:
    script = _script()
    run_as_owner = script.split("run_as_owner() {", 1)[1].split("\n}", 1)[0]

    assert 'run_as_checkout_owner_home /usr/bin/env "GIT_CONFIG_GLOBAL=${tmp_src}/gitconfig"' in script
    assert "aava-recovery-origin:" in script
    assert '[include]\\n\\tpath = "%s"\\n' in script
    assert "owner_execution_home()" in script
    assert 'update_home="$(owner_execution_home)"' in run_as_owner
    assert 'TARGET_HOME="/tmp"' not in script
    assert 'if ! is_release_ref "${REF}"' not in run_as_owner


def test_update_recover_uses_private_home_when_owner_home_is_missing() -> None:
    script = _script()
    ensure_owner = script.split("ensure_owner_context() {", 1)[1].split("\n}", 1)[0]
    owner_home = script.split("owner_execution_home() {", 1)[1].split("\n}", 1)[0]
    install_branch = script.split("install_branch_cli() {", 1)[1].split("\n}", 1)[0]

    assert 'TARGET_HOME=""' in ensure_owner
    assert 'printf \'%s\\n\' "${TEMP_HOME}"' in owner_home
    assert 'die "temporary owner HOME is not prepared"' in owner_home
    assert 'if [ -n "${TARGET_HOME}" ] && [ -d "${TARGET_HOME}" ]; then' in install_branch


def test_update_recover_keeps_recovery_artifacts_owner_only() -> None:
    script = _script()

    assert "secure_recovery_artifacts()" in script
    assert 'name == "pre-update-files"' in script
    assert "backup_fd = os.open" in script
    assert "os.fchmod(dirfd, 0o700)" in script
    assert "os.fchmod(fd, 0o600)" in script
    assert "chmod 0750 -- \"${RECOVERY_DIR}\"" not in script
    assert "chown -R --no-dereference \"${TARGET_UID}:${TARGET_GID}\" \"${RECOVERY_DIR}\"" not in script


def test_update_recover_can_pass_untracked_stash_when_requested() -> None:
    script = _script()

    assert 'STASH_UNTRACKED="false"' in script
    assert "--stash-untracked" in script
    assert 'if [ "${STASH_UNTRACKED}" = "true" ]; then' in script
    assert "args+=(--stash-untracked)" in script


def test_update_recover_rejects_untracked_stash_without_retain(tmp_path: Path) -> None:
    harness = """
set -euo pipefail
source "$SOURCE"
LOCAL_CHANGES=ask
STASH_UNTRACKED=true
validate_args
"""
    result = _run_bash_harness(harness, tmp_path, check=False)

    assert result.returncode == 2
    assert "--stash-untracked requires --local-changes=retain" in result.stderr


def test_recovery_help_requires_the_corrected_release_stage() -> None:
    usage = _script().split("usage() {", 1)[1].split("\nOptions:", 1)[0]
    assert "verified corrected 7.7.x or 8.x release or RC tag" in usage
    from src import __version__
    assert f"AAVA_RECOVERY_REF=v{__version__}" in usage
    assert "Choose 7.7.7 for the first hop" in usage
    assert "Do not use the v7.7.5 script or substitute main" in usage
    assert "AAVA_RECOVERY_REF=v7.7.5" not in usage


def test_source_fallback_requires_target_bootstrap_and_preserves_uncertain_job_guard():
    guide = (ROOT / 'docs/UPGRADE_7_7_6.md').read_text()
    fallback = guide.split('## Source 7.7.5 CLI fallback', 1)[1].split('### Before the 7.7.6 tag', 1)[0]
    assert 'target-versioned' in fallback
    assert 'on-disk 7.7.5' in fallback
    assert 'agent update --ref release/7.7' not in fallback
    assert 'first-hop-776' in fallback
    assert 'unreadable-update-record' in fallback
    assert 'qualified Admin preparation identity' in fallback
    ui = (ROOT / 'admin_ui/frontend/src/pages/System/UpdatesPage.tsx').read_text()
    section = ui.split('const Source775Fallback', 1)[1].split('const ROLLBACK_ELIGIBLE', 1)[0]
    assert 'ownershipRecoveryTemplate' in section
    assert 'agent update --ref release/7.7' not in section
    assert 'target-versioned' in section


def _recovery_admin_group_probe():
    import ast
    start=_script().index('prepare_updater_state_tree() {')
    begin=_script().index("<<'PY'\n",start)+len("<<'PY'\n")
    end=_script().index('\nPY\n}',begin)
    tree=ast.parse(_script()[begin:end])
    function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='admin_writer_group')
    namespace={}
    exec('import os,json,subprocess,re,time,sys',namespace)
    exec(compile(ast.Module(body=[function],type_ignores=[]),'<actual-recovery-group-probe>','exec'),namespace)
    return namespace


def test_update_recover_shares_only_bound_live_admin_checkout_group(monkeypatch):
    from types import SimpleNamespace
    namespace=_recovery_admin_group_probe()
    row={'Id':'a'*64,'Image':'sha256:'+'b'*64,'RestartCount':0,'State':{'Running':True,'Paused':False,'Restarting':False,'Dead':False,'Pid':123,'StartedAt':'fixture'},
        'Config':{'Labels':{'com.docker.compose.service':'admin_ui','com.docker.compose.project.working_dir':'/fixture'}},
        'Mounts':[{'Type':'bind','Source':'/fixture','Destination':'/app/project','RW':True}]}
    process={'uid':[1000]*4,'gid':[1000]*4,'groups':[1000,999],'uid_map':'0 0 4294967295','gid_map':'0 0 4294967295'}
    calls=[]
    def invoke(argv,**kwargs):
        calls.append(argv);assert 0<kwargs['timeout']<=1.5
        return SimpleNamespace(returncode=0,stdout=json.dumps(process if 'exec' in argv else [row]))
    monkeypatch.setattr(namespace['subprocess'],'run',invoke)
    assert namespace['admin_writer_group']('/fixture',1000)==1000
    assert len(calls)==3 and 'admin_ui' in calls[0] and 'a'*64 in calls[1] and 'admin_ui' in calls[2]
    for kind in ('wrong_group','foreign_root','stopped','root_process','remapped','nested_mount'):
        other=json.loads(json.dumps(row));proc=json.loads(json.dumps(process))
        if kind=='wrong_group':proc['gid']=[2000]*4;proc['groups']=[2000]
        elif kind=='foreign_root':other['Mounts'][0]['Source']='/other'
        elif kind=='stopped':other['State']['Running']=False
        elif kind=='root_process':proc['uid']=[0]*4
        elif kind=='remapped':proc['gid_map']='0 100000 65536'
        else:other['Mounts'].append({'Destination':'/app/project/.agent'})
        monkeypatch.setattr(namespace['subprocess'],'run',lambda argv,**kw:SimpleNamespace(returncode=0,stdout=json.dumps(proc if 'exec' in argv else [other])))
        assert namespace['admin_writer_group']('/fixture',1000) is None


def test_recovery_rig_content_reader_preserves_stale_index_and_detects_real_changes(tmp_path):
    import importlib.util
    import hashlib
    spec=importlib.util.spec_from_file_location('recovery_identity_rig',ROOT/'tests/rigs/update_recover_identity.py')
    rig=importlib.util.module_from_spec(spec);spec.loader.exec_module(rig)
    def git(*args):
        subprocess.run(['git','-C',str(tmp_path),*args],check=True,capture_output=True)
    git('init','-q')
    tracked=tmp_path/'tracked';tracked.write_text('fixture')
    git('add','tracked');git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Fixture')
    index=tmp_path/'.git/index'
    def identity():
        info=index.stat()
        return (hashlib.sha256(index.read_bytes()).hexdigest(),info.st_ino,info.st_uid,info.st_gid,info.st_mode)
    before=identity()
    tracked.chmod(0o664)  # Same tracked content/mode; stale stat cache.
    os.utime(tracked,(946684800,946684800))  # Avoid same-clock-tick/racy-clean variance.
    subprocess.run(['git','-C',str(tmp_path),'diff','--quiet','HEAD','--'],
                   env={**os.environ,'GIT_OPTIONAL_LOCKS':'0'},check=True,capture_output=True)
    assert identity()!=before,'Regression must expose quiet-diff index refresh'
    before=identity();tracked.chmod(0o644)
    os.utime(tracked,(946684801,946684801))
    assert rig.checkout_contents_clean(tmp_path)
    assert identity()==before
    tracked.write_text('real content change')
    assert not rig.checkout_contents_clean(tmp_path)
    assert identity()==before


def test_update_recover_writer_exec_failure_reports_fixed_errno(monkeypatch, capsys):
    namespace = _recovery_admin_group_probe()
    def unavailable(*args, **kwargs):
        raise OSError(7, 'fixture detail must not be exposed')
    monkeypatch.setattr(namespace['subprocess'], 'run', unavailable)
    assert namespace['admin_writer_group']('/fixture', 1000) is None
    assert capsys.readouterr().err == 'Web writer qualification: inspect_oserror_7\n'


def test_update_recover_writer_mount_order_is_not_identity(monkeypatch):
    from types import SimpleNamespace
    namespace = _recovery_admin_group_probe()
    row = {'Id':'a'*64,'Image':'sha256:'+'b'*64,'RestartCount':0,
        'State':{'Running':True,'Paused':False,'Restarting':False,'Dead':False,'Pid':123,'StartedAt':'fixture'},
        'Config':{'Labels':{'com.docker.compose.service':'admin_ui','com.docker.compose.project.working_dir':'/fixture'}},
        'Mounts':[{'Type':'bind','Source':'/fixture','Destination':'/app/project','RW':True},
                  {'Type':'bind','Source':'/fixture/data','Destination':'/app/data','RW':True}]}
    process = {'uid':[1000]*4,'gid':[1000]*4,'groups':[1000],
        'uid_map':'0 0 4294967295','gid_map':'0 0 4294967295'}
    calls = []
    def invoke(argv, **kwargs):
        calls.append(argv)
        if 'exec' in argv:
            value = process
        else:
            row['Mounts'].reverse()
            value = [row]
        return SimpleNamespace(returncode=0, stdout=json.dumps(value))
    monkeypatch.setattr(namespace['subprocess'], 'run', invoke)
    assert namespace['admin_writer_group']('/fixture',1000) == 1000
    assert len(calls) == 3


def test_update_recover_shared_group_output_is_named_numeric_and_escaped(capsys):
    import ast
    from types import SimpleNamespace
    script = _script()
    begin = script.index("<<'PY'\n", script.index('prepare_updater_state_tree() {')) + len("<<'PY'\n")
    end = script.index('\nPY\n}', begin)
    tree = ast.parse(script[begin:end])
    output = next(node for node in ast.walk(tree) if isinstance(node, ast.If)
        and isinstance(node.test, ast.Compare) and ast.unparse(node.test) == 'shared_gid is not None')
    namespace = {'shared_gid':1000, 'json':json,
        'grp':SimpleNamespace(getgrgid=lambda gid:SimpleNamespace(gr_name='operators\n\x1b[31m'))}
    exec(compile(ast.Module(body=[output],type_ignores=[]),'<actual-group-output>','exec'),namespace)
    message = capsys.readouterr().out
    assert '"operators\\n\\u001b[31m" (GID 1000)' in message
    assert message.count('\n') == 1 and '\x1b' not in message
    def missing(gid):
        raise KeyError(gid)
    namespace['grp'] = SimpleNamespace(getgrgid=missing)
    exec(compile(ast.Module(body=[output],type_ignores=[]),'<actual-group-output>','exec'),namespace)
    assert '(unresolved name) (GID 1000)' in capsys.readouterr().out
    assert "0o3770 if child=='updates'" in script
    assert '0o3770 if shared_gid is not None else 0o750' in script


def test_update_recover_jobs_owner_is_only_the_verified_shared_admin():
    import ast
    script = _script()
    begin = script.index("<<'PY'\n", script.index('prepare_updater_state_tree() {')) + len("<<'PY'\n")
    end = script.index('\nPY\n}', begin)
    tree = ast.parse(script[begin:end])
    ownership = next(node for node in ast.walk(tree) if isinstance(node,ast.Call)
        and ast.unparse(node.func)=='os.fchown' and ast.unparse(node.args[0])=='jobs_fd')
    expression = compile(ast.Expression(ownership.args[1]),'<actual-jobs-owner>','eval')
    assert eval(expression,{'shared_gid':1000,'uid':0}) == 1000
    assert eval(expression,{'shared_gid':None,'uid':0}) == 0
    assert eval(expression,{'shared_gid':None,'uid':1000}) == 1000


def test_python_prerequisite_refuses_before_mutation(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    python = fake_bin / "python3"
    python.write_text("#!/bin/sh\nprintf '3.5.10\\n'\nexit 1\n")
    python.chmod(0o755)
    result = _run_bash_harness(
        'source "$SOURCE"; need_python3; touch "' + str(tmp_path / "mutation") + '"',
        tmp_path, check=False,
    )
    assert result.returncode == 2
    assert "Python 3.5.10 detected" in result.stderr
    assert "Python 3.6 or newer with the sqlite3 module" in result.stderr
    assert not (tmp_path / "mutation").exists()


def test_python_prerequisite_precedes_recovery_mutations() -> None:
    main = _script().split("main() {", 1)[1]
    assert main.index("need_python3") < main.index("detect_repo")
    assert main.index("need_python3") < main.index("trap cleanup")


def test_python_prerequisite_does_not_require_sqlite_backup(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    python = fake_bin / "python3"
    python.write_text(
        '#!/usr/bin/python3\n'
        'import sys, types\n'
        'sys.modules["sqlite3"] = types.SimpleNamespace(Connection=type("Connection", (), {}))\n'
        'exec(sys.argv[-1])\n'
    )
    python.chmod(0o755)
    result = _run_bash_harness('source "$SOURCE"; need_python3', tmp_path, check=False)
    assert result.returncode == 0
    assert "ERROR:" not in result.stderr
    assert "Traceback" not in result.stderr


def test_recovery_launchers_share_early_python_prerequisite() -> None:
    script = _script()
    guard = script.split("need_python3() {", 1)[1].split("\n}\n", 1)[0]
    for name in ("ava-upgrade-backup.sh", "ava-restore-7x.sh"):
        launcher = (ROOT / "scripts" / name).read_text()
        actual = launcher.split("need_python3() {", 1)[1].split("\n}\n", 1)[0]
        assert actual.replace("prerequisite_error ", "die ") == guard
        assert launcher.index("\nneed_python3\n") < launcher.index("/upgrade_recovery")
        assert "python3 -I -S -B" in launcher


def test_python_prerequisite_broken_interpreter_refuses_cleanly(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    python = fake_bin / "python3"
    python.write_text('#!/bin/sh\nexit 126\n')
    python.chmod(0o755)
    result = _run_bash_harness('source "$SOURCE"; need_python3', tmp_path, check=False)
    assert result.returncode == 2
    assert result.stdout == ""
    assert result.stderr == (
        "ERROR: Python unknown detected; recovery requires Python 3.6 or newer with "
        "the sqlite3 module. Install a supported interpreter as python3, "
        "then rerun recovery.\n"
    )


def test_recovery_host_git_does_not_require_dash_c(tmp_path: Path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake = fake_bin / "git"
    fake.write_text('#!/bin/sh\n[ "$1" != "-C" ] || exit 99\nprintf "%s" "$PWD"\n')
    fake.chmod(0o755)
    result = _run_bash_harness('source "$SOURCE"; git_at "' + str(tmp_path) + '" rev-parse HEAD', tmp_path)
    assert result.stdout == str(tmp_path.resolve())
    assert "git -C" not in _script()


def test_online_snapshot_prerequisite_is_scoped_and_before_state(tmp_path: Path):
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    python = fake_bin / 'python3'
    python.write_text('#!/usr/bin/python3\nimport sys, types\nsys.modules["sqlite3"] = types.SimpleNamespace(Connection=type("Connection", (), {}))\ncode = sys.argv[-2]\nsys.argv = [sys.argv[0], sys.argv[-1]]\nexec(code)\n')
    python.chmod(0o755)
    repo = tmp_path / 'repo'
    repo.mkdir()
    harness = 'source "$SOURCE"; REPO="' + str(repo) + '"; check_online_sqlite_prerequisite'
    assert _run_bash_harness(harness, tmp_path, check=False).returncode == 0
    database = repo / 'data/operator/agents.db'
    database.parent.mkdir(parents=True)
    database.write_bytes(b'fixture')
    before = database.stat()
    result = _run_bash_harness(harness, tmp_path, check=False)
    assert result.returncode == 2
    assert 'online SQLite snapshot: data/operator/agents.db' in result.stderr
    assert 'manual upgrade route with coherent snapshots' in result.stderr
    assert database.stat().st_mtime_ns == before.st_mtime_ns
    assert not (repo / '.agent').exists()
    main = _script().split('main() {', 1)[1]
    assert main.index('check_online_sqlite_prerequisite') < main.index('trap cleanup')


def test_online_snapshot_prerequisite_observes_configured_journal(tmp_path: Path):
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    python = fake_bin / 'python3'
    python.write_text('#!/usr/bin/python3\nimport sys, types\nsys.modules["sqlite3"] = types.SimpleNamespace(Connection=type("Connection", (), {}))\ncode = sys.argv[-2]\nsys.argv = [sys.argv[0], sys.argv[-1]]\nexec(code)\n')
    python.chmod(0o755)
    (tmp_path / 'custom.db').write_bytes(b'fixture')
    (tmp_path / '.env').write_text('CALENDLY_DB_PATH=/app/project/custom.db\n')
    result = _run_bash_harness('source "$SOURCE"; REPO="' + str(tmp_path) + '"; check_online_sqlite_prerequisite', tmp_path, check=False)
    assert result.returncode == 2
    assert 'online SQLite snapshot: custom.db' in result.stderr


def test_online_snapshot_prerequisite_rejects_checkout_as_journal(tmp_path: Path):
    fake_bin = tmp_path / 'bin'
    fake_bin.mkdir()
    python = fake_bin / 'python3'
    python.write_text('#!/usr/bin/python3\nimport sys, types\nsys.modules["sqlite3"] = types.SimpleNamespace(Connection=type("Connection", (), {}))\ncode = sys.argv[-2]\nsys.argv = [sys.argv[0], sys.argv[-1]]\nexec(code)\n')
    python.chmod(0o755)
    (tmp_path / '.env').write_text('CALENDLY_DB_PATH=.\n')
    result = _run_bash_harness('source "$SOURCE"; REPO="' + str(tmp_path) + '"; check_online_sqlite_prerequisite', tmp_path, check=False)
    assert result.returncode == 2
    assert 'Cannot safely rule out online SQLite snapshot inputs' in result.stderr
    assert 'Traceback' not in result.stderr


def test_failed_existing_sqlite_snapshot_stops_before_update(tmp_path):
    """Exercise the actual caller's failure branch, not just a return-code assertion."""
    repo = tmp_path / "repo"
    (repo / "data/operator").mkdir(parents=True)
    (repo / "data/operator/agents.db").write_bytes(b"not a sqlite database")
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    marker = tmp_path / "update-was-run"
    result = _run_bash_harness(f'''
source "$SOURCE"
REPO="{repo}"
RECOVERY_DIR="{recovery}"
TARGET_UID=$(id -u)
TARGET_GID=$(id -g)
check_online_sqlite_prerequisite() {{ :; }}
chown() {{ :; }}
chmod() {{ command chmod "$1" "$3"; }}
git_repo() {{ :; }}
git_repo_preserve_diff() {{ :; }}
run_as_checkout_owner_home() {{ "$@"; }}
backup_integration_state() {{ :; }}
capture_preupdate_artifacts
printf updated > "{marker}"
''', tmp_path, check=False)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "failed to create coherent SQLite snapshot for data/operator/agents.db" in result.stderr
    assert not marker.exists()
    assert not (recovery / "pre-update-files/data/operator/agents.db").exists()


def test_absent_optional_sqlite_snapshot_does_not_block_recovery(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    recovery = tmp_path / "recovery"
    recovery.mkdir()
    result = _run_bash_harness(f'''
source "$SOURCE"
REPO="{repo}"
TARGET_UID=$(id -u)
TARGET_GID=$(id -g)
check_online_sqlite_prerequisite() {{ :; }}
chown() {{ :; }}
chmod() {{ command chmod "$1" "$3"; }}
run_as_checkout_owner_home() {{ "$@"; }}
backup_sqlite_snapshot data/operator/agents.db "{recovery}"
''', tmp_path, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (recovery / "data/operator/agents.db").exists()


def _main_sqlite_snapshot_python():
    function = _script().split('backup_sqlite_snapshot() {', 1)[1]
    return function.split("<<'PY'\n", 1)[1].split('\nPY\n', 1)[0]


def test_locked_sqlite_snapshot_deadline_never_publishes_partial_copy(tmp_path, monkeypatch):
    """Real SQLITE_BUSY backup callback with an injected clock, without waiting 30s."""
    import sqlite3
    import sys
    import time
    import pytest

    source = tmp_path / 'agents.db'
    destination = tmp_path / 'snapshot.db'
    locker = sqlite3.connect(source)
    locker.execute('create table state(value text)')
    locker.commit()
    locker.execute('begin exclusive')
    # The first monotonic call establishes the deadline; the real backup's
    # SQLITE_BUSY progress callback observes expiry on its first iteration.
    ticks = iter([0.0, 31.0])
    monkeypatch.setattr(time, 'monotonic', lambda: next(ticks, 31.0))
    monkeypatch.setattr(sys, 'argv', ['snapshot', str(tmp_path), source.name, str(destination)])
    connect = sqlite3.connect
    def immediate_busy(*args, **kwargs):
        kwargs['timeout'] = 0
        return connect(*args, **kwargs)
    monkeypatch.setattr(sqlite3, 'connect', immediate_busy)
    try:
        with pytest.raises(TimeoutError, match='snapshot deadline'):
            exec(compile(_main_sqlite_snapshot_python(), str(SCRIPT), 'exec'), {})
    finally:
        locker.rollback()
        locker.close()
    assert not destination.exists()
    assert not destination.with_name(destination.name + '.tmp').exists()


def test_sqlite_snapshot_validates_and_publishes_private_copy(tmp_path, monkeypatch):
    import sqlite3
    import sys
    source = tmp_path / 'history.db'
    destination = tmp_path / 'snapshot.db'
    with sqlite3.connect(source) as db:
        db.execute('create table state(value text)')
        db.execute("insert into state values ('preserved')")
    monkeypatch.setattr(sys, 'argv', ['snapshot', str(tmp_path), source.name, str(destination)])
    exec(compile(_main_sqlite_snapshot_python(), str(SCRIPT), 'exec'), {})
    with sqlite3.connect(destination) as db:
        assert db.execute('PRAGMA integrity_check').fetchone() == ('ok',)
        assert db.execute('select value from state').fetchone() == ('preserved',)
    assert not destination.with_name(destination.name + '.tmp').exists()
