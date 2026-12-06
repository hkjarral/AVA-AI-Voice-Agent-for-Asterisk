"""Drive scripts/host-network-fix.sh against Docker, FreePBX and systemd shims; never a real host."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]

SHIMS = {
    "id": '#!/bin/bash\n[ "$1" = -u ] && echo "${TEST_UID:-0}" || /usr/bin/id "$@"\n',
    "docker": r'''#!/bin/bash
echo "docker $*" >> "$TEST_LOG"
[ -e "$TEST_STATE/docker_down" ] && exit 1
case "$1 $2" in
  "info ") exit 0 ;;
  "info --format")
    case "$3" in
      '{{json .LiveRestoreEnabled}}') echo "${TEST_LIVE_RESTORE:-true}" ;;
      *) printf '{"Containerd": {"Address": "%s"}}\n' "${TEST_CONTAINERD:-/run/docker/containerd/containerd.sock}" ;;
    esac; exit 0 ;;
  "network create")
    if [ -e "$TEST_STATE/chains_missing" ]; then
      echo "Error response from daemon: Failed to Setup IP tables: iptables: No chain/target/match by that name." >&2; exit 1
    fi; exit 0 ;;
  "network rm") exit 0 ;;
  "network ls") [ -n "${TEST_EXISTING:-}" ] && echo net1; exit 0 ;;
  "network inspect") echo "172.31.248.0/29 "; exit 0 ;;
  "compose config") echo '{"name": "fixture", "networks": {"bot_bridge": {"ipam": {"config": [{"subnet": "172.31.248.0/29"}]}}}}'; exit 0 ;;
esac
exit 0
''',
    "systemctl": '#!/bin/bash\necho "systemctl $*" >> "$TEST_LOG"\n[ "$*" = "restart docker" ] && rm -f "$TEST_STATE/chains_missing"\nexit 0\n',
    "asterisk": '#!/bin/bash\n[ -n "${TEST_ASTERISK_OUT+x}" ] && { printf "%b" "$TEST_ASTERISK_OUT"; exit "${TEST_ASTERISK_EXIT:-0}"; }\necho "${TEST_CALLS:-0} active calls"\n',
    "fwconsole": r'''#!/bin/bash
echo "fwconsole $*" >> "$TEST_LOG"
touch "$TEST_STATE/trusted"
case "$2" in
  list) echo "All entries in zone 'trusted':"; sed 's/^/\t/' "$TEST_STATE/trusted" ;;
  trust) echo "$3" >> "$TEST_STATE/trusted" ;;
  restart) touch "$TEST_STATE/chains_missing" ;;  # the real firewall flushes Docker's chains
esac
''',
}


@pytest.fixture
def host(tmp_path):
    project = tmp_path / "project"
    (project / "scripts").mkdir(parents=True)
    shutil.copy(ROOT / "scripts/host-network-fix.sh", project / "scripts/host-network-fix.sh")
    probe = project / "cli/internal/updatepreflight/probe.py"
    probe.parent.mkdir(parents=True)
    probe.write_text('import os,sys\nopen(os.environ["TEST_LOG"],"a").write("probe "+" ".join(sys.argv[1:])+"\\n")\n')
    bin_dir, state = tmp_path / "bin", tmp_path / "state"
    bin_dir.mkdir(), state.mkdir()
    log = tmp_path / "log"
    log.write_text("")

    def run(*args, freepbx=False, chains_missing=False, no_asterisk=False, engine='{"active_calls": 0}', **env):
        for name, body in SHIMS.items():
            if (name == "fwconsole" and not freepbx) or (name == "asterisk" and no_asterisk):
                (bin_dir / name).unlink(missing_ok=True)
                continue
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        if chains_missing:
            (state / "chains_missing").touch()
        environ = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "TEST_LOG": str(log),
                   "TEST_STATE": str(state), "COMPOSE_PROJECT_NAME": "fixture",
                   # A file URL stands in for the engine's GET /health; None means unreachable.
                   "AAVA_ENGINE_HEALTH_URL": (tmp_path / "health.json").as_uri(), **env}
        health = tmp_path / "health.json"
        health.unlink(missing_ok=True)
        if engine is not None:
            health.write_text(engine)
        result = subprocess.run(["bash", str(project / "scripts/host-network-fix.sh"), *args],
                                env=environ, capture_output=True, text=True, timeout=60)
        return result, log.read_text().splitlines()

    run.project, run.state = project, state
    return run


def test_healthy_plain_docker_host_changes_nothing(host):
    result, calls = host()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Host network: ready." in result.stdout
    assert not any(c.startswith(("systemctl", "fwconsole", "probe")) for c in calls)


def test_check_mode_reports_and_changes_nothing(host):
    result, calls = host("--check", freepbx=True, chains_missing=True)
    assert result.returncode == 10
    assert "Needed: trust 172.31.248.0/29 in the FreePBX firewall" in result.stdout
    assert "Needed: restart Docker to restore its network rules" in result.stdout
    assert not any(c.startswith("systemctl") or " trust " in c or c.endswith("restart") for c in calls)


def test_freepbx_trusts_then_restarts_docker_after_the_firewall_flush(host):
    result, calls = host(freepbx=True, TEST_EXISTING="1", TEST_CONTAINERD="/run/containerd/containerd.sock")
    assert result.returncode == 0, result.stdout + result.stderr
    order = [c for c in calls if c.startswith(("fwconsole firewall trust", "fwconsole firewall restart", "systemctl", "probe"))]
    assert order == ["fwconsole firewall trust 172.31.248.0/29", "fwconsole firewall restart",
                     "systemctl restart docker", "probe --prepare-external-storage"]
    assert (host.project / ".agent/host-network/trusted").read_text() == "172.31.248.0/29\n"
    # Idempotent: a second run finds everything in place and changes nothing.
    again, calls = host(freepbx=True, TEST_EXISTING="1")
    assert again.returncode == 0 and "already trusted" in again.stdout
    assert calls.count("systemctl restart docker") == 1 and calls.count("fwconsole firewall restart") == 1


def test_missing_chains_without_live_restore_are_refused(host):
    result, calls = host(chains_missing=True, TEST_LIVE_RESTORE="false")
    assert result.returncode == 3 and "live-restore is off" in result.stdout
    assert "systemctl restart docker" not in calls


def test_docker_restart_waits_for_no_active_calls(host):
    result, calls = host(chains_missing=True, TEST_CALLS="2")
    assert result.returncode == 3 and "Asterisk reports 2 active calls" in result.stdout
    assert "systemctl restart docker" not in calls


def test_storage_preparation_is_skipped_for_docker_managed_containerd(host):
    result, calls = host(chains_missing=True)
    assert result.returncode == 0 and "not needed on this Docker setup" in result.stdout
    assert "systemctl restart docker" in calls and not any(c.startswith("probe") for c in calls)


def test_job_mode_writes_log_and_status_for_admin(host):
    job = "0123456789abcdef"
    result, _ = host("--job", job, chains_missing=True)
    assert result.returncode == 0
    directory = host.project / ".agent/host-network"
    assert json.loads((directory / f"{job}.json").read_text())["status"] == "succeeded"
    assert "Step 2/4: Docker network rules" in (directory / f"{job}.log").read_text()
    refused, _ = host("--job", job, chains_missing=True, TEST_LIVE_RESTORE="false")
    assert json.loads((directory / f"{job}.json").read_text())["status"] == "refused"


def test_rejects_non_root_and_bad_job_ids(host):
    assert host(TEST_UID="1000")[0].returncode == 3
    assert host("--job", "../../etc")[0].returncode == 2


def test_network_list_matches_the_admin_profiles():
    from importlib import util
    spec = util.spec_from_file_location("hnc", ROOT / "admin_ui/backend/services/host_network_check.py")
    module = util.module_from_spec(spec)
    spec.loader.exec_module(module)
    script = (ROOT / "scripts/host-network-fix.sh").read_text()
    listed = re.search(r'OPTIONAL_NETWORKS="([^"]+)"', script).group(1).split()
    # Profiles may share a network (the agent joins the bot bridge); the script lists each network once.
    assert listed == list(dict.fromkeys(name for names in module.PROFILES.values() for name in names))


@pytest.mark.parametrize("check,answer,noninteractive,applied", [
    (0, "", "0", False), (10, "", "0", True), (10, "n", "0", False), (10, "", "1", False),
])
def test_installer_offers_the_same_fix_before_optional_containers(tmp_path, check, answer, noninteractive, applied):
    source = (ROOT / "install.sh").read_text()
    start = source.index("prepare_host_network() {")
    end = source.index("\n}\n", start) + 3
    (tmp_path / "scripts").mkdir()
    calls = tmp_path / "calls"
    (tmp_path / "scripts/host-network-fix.sh").write_text(
        f'echo "$*" >> {calls}\n[ "$1" = --check ] && {{ echo "[host-network] Needed: restart Docker"; exit {check}; }}\nexit 0\n')
    installer = tmp_path / "install.sh"
    installer.write_text('print_warning() { echo "WARN $1"; }\nprint_info() { echo "INFO $1"; }\nSUDO=""\n'
                         f'cd {tmp_path}\n' + source[start:end] + "prepare_host_network\n")
    result = subprocess.run(["bash", str(installer)], input=answer + "\n", capture_output=True, text=True,
                            env={**os.environ, "INSTALL_NONINTERACTIVE": noninteractive})
    assert result.returncode == 0
    assert calls.read_text().splitlines() == ["--check"] + ([""] if applied else [])
    if check == 10:
        assert "Needed: restart Docker" in result.stdout


FREEPBX_LIST = "All entries in zone 'trusted':\n\t172.31.248.0/29\n  10.0.0.0/8\n"


@pytest.mark.parametrize("listing,subnet,trusted", [
    (FREEPBX_LIST, "172.31.248.0/29", True),   # literal box output: header, tab-indented CIDR
    (FREEPBX_LIST, "10.0.0.0/8", True),        # spaces instead of a tab
    (FREEPBX_LIST, "172.31.248.0/2", False),   # never a prefix match
    ("All entries in zone 'trusted':\n", "172.31.248.0/29", False),  # empty zone: header only
    ("", "172.31.248.0/29", False),            # empty zone: no lines
    ("All entries in zone 'trusted':\n\t10.172.31.248.0/29\n", "172.31.248.0/29", False),
])
def test_trusted_parser_accepts_the_fwconsole_list_shape(tmp_path, listing, subnet, trusted):
    source = (ROOT / "scripts/host-network-fix.sh").read_text()
    start = source.index("trusted() {")
    end = source.index("\n}\n", start) + 3
    (tmp_path / "listing").write_text(listing)
    fwconsole = tmp_path / "fwconsole"
    fwconsole.write_text(f'#!/bin/bash\ncat {tmp_path / "listing"}\n')
    fwconsole.chmod(0o755)
    script = tmp_path / "t.sh"
    script.write_text(source[start:end] + f'trusted "{subnet}"\n')
    result = subprocess.run(["bash", str(script)], env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"})
    assert (result.returncode == 0) == trusted


@pytest.mark.parametrize("output,code", [
    ("", 0),                                              # empty output
    ("Unable to connect to remote asterisk\\n", 0),     # non-numeric output
    ("0 active calls\\n", 1),                           # non-zero exit, even with a count
])
def test_unconfirmed_idle_state_refuses_the_docker_restart(host, output, code):
    result, calls = host(chains_missing=True, TEST_ASTERISK_OUT=output, TEST_ASTERISK_EXIT=str(code))
    assert result.returncode == 3 and "could not confirm the phone system is idle" in result.stdout
    assert "systemctl restart docker" not in calls


def test_one_active_call_is_counted(host):
    result, calls = host(chains_missing=True, TEST_ASTERISK_OUT="1 active call\\n2 calls processed\\n")
    assert result.returncode == 3 and "Asterisk reports 1 active calls" in result.stdout


def test_no_local_asterisk_with_idle_engine_proceeds(host):
    result, calls = host(chains_missing=True, no_asterisk=True)
    assert result.returncode == 0, result.stdout
    assert "systemctl restart docker" in calls


@pytest.mark.parametrize("engine", [None, "not json", '{"status": "ok"}', '{"active_calls": "0"}'])
def test_no_local_asterisk_and_unconfirmed_engine_refuses(host, engine):
    result, calls = host(chains_missing=True, no_asterisk=True, engine=engine)
    assert result.returncode == 3 and "AVA engine health check did not answer" in result.stdout
    assert "systemctl restart docker" not in calls


def test_idle_asterisk_but_busy_engine_refuses(host):
    result, calls = host(chains_missing=True, engine='{"active_calls": 1, "status": "healthy"}')
    assert result.returncode == 3 and "The AVA engine reports 1 active calls" in result.stdout
    assert "systemctl restart docker" not in calls


def test_idle_asterisk_but_unreachable_engine_refuses(host):
    result, calls = host(chains_missing=True, engine=None)
    assert result.returncode == 3 and "AVA engine health check did not answer" in result.stdout
    assert "systemctl restart docker" not in calls
