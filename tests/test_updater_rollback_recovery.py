"""Exercise the complete source rollback runner with explicit CLI/Docker protocols.

The default Linux source-unit lane explicitly models the CLI protocol.
AAVA_UPDATER_TEST_IMAGE retains its separate packaged entrypoint/agent/helper
semantics; it is not a source overlay and is unqualified unless separately run.
"""

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("failure", ["none", "build", "late-call", "remote-local", "remote-compose",
                                     "preflight-refused", "selector-invalid"])
def test_rollback_recovery_preserves_runtime_and_pending_state(tmp_path, failure):
    image = os.getenv("AAVA_UPDATER_TEST_IMAGE")
    if image and failure in {"preflight-refused", "selector-invalid"}:
        pytest.skip("Source CLI protocol controls do not replace the packaged CLI")
    bash = shutil.which("bash")
    if not image and (not bash or subprocess.run([bash, "-c", "type mapfile >/dev/null"], capture_output=True).returncode):
        pytest.skip("rollback runner requires Bash 4+ or AAVA_UPDATER_TEST_IMAGE")
    if not image and (not shutil.which("jq") or not shutil.which("flock")):
        pytest.skip("rollback runner requires jq and flock")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-b", "main")
    git("config", "user.name", "Synthetic updater fixture")
    git("config", "user.email", "fixture@example.invalid")
    (tmp_path / ".gitignore").write_text(".agent/\nbin/\n*.log\nprobes\n.env\n")
    (tmp_path / "payload").write_text("before")
    (tmp_path / "docker-compose.yml").write_text("services:\n  ai_engine: {}\n  local_ai_server: {}\n")
    git("add", ".")
    git("commit", "-m", "baseline")
    before = git("rev-parse", "HEAD")
    git("branch", "baseline")
    (tmp_path / "payload").write_text("after")
    git("commit", "-am", "update")
    after = git("rev-parse", "HEAD")
    state = tmp_path / ".agent/updates"
    jobs = state / "jobs"
    jobs.mkdir(parents=True)
    backup = tmp_path / ".agent/update-backups/failed"
    backup.mkdir(parents=True)
    (backup / ".env").write_text("SYNTHETIC=baseline\n")
    remote = failure.startswith("remote-")
    (jobs / "failed.json").write_text(json.dumps({
        "pre_update_branch": "baseline", "pre_update_sha": before,
        "backup_dir_rel": ".agent/update-backups/failed", "include_ui": False,
        "pre_update_running_services": ["local_ai_server"] if remote else ["ai_engine"],
        # Legacy plans may omit Local AI despite reconciling its running container.
        "plan": {"services_rebuild": (["ai_engine"] if failure == "remote-compose" else
                                       ["local_ai_server"] if remote else ["ai_engine", "local_ai_server"]),
                 "services_restart": [], "compose_changed": failure != "remote-local"},
    }))
    pending = state / "pending-docker.json"
    pending.write_text(json.dumps({"version": 1, "base_sha": before, "target_sha": after,
                                   "rebuild": ["ai_engine", "local_ai_server"], "restart": [], "running": ["ai_engine"]}))
    initial_pending = pending.read_bytes()
    bin_path = tmp_path / "bin"
    bin_path.mkdir()
    location = "/fixture" if image else str(tmp_path)
    if not image:
        agent = bin_path / "agent-protocol"
        agent.write_text('''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
with open(os.environ["TEST_AGENT_COMMANDS"], "a") as log:
    log.write(json.dumps(args) + "\\n")
if args and args[0] == "update-preflight":
    assert len(args) == 1 or (len(args) == 3 and args[1] == "--services"
        and args[2] and set(args[2].split(",")) <= {"ai_engine", "local_ai_server"}), args
    if os.environ["TEST_FAILURE"] == "preflight-refused":
        print("Synthetic preflight refusal", file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps({"ready": True}))
elif args == ["update-compose-args", "--project-root", os.environ["PROJECT_ROOT"]]:
    root = os.environ["PROJECT_ROOT"]
    if os.environ["TEST_FAILURE"] == "selector-invalid":
        root += "/wrong-install"
    print(json.dumps(["compose", "--project-directory", root, "-p", "fixture",
                      "-f", str(Path(os.environ["PROJECT_ROOT"]) / "docker-compose.yml")]))
else:
    print("Unexpected fixture CLI invocation", file=sys.stderr)
    raise SystemExit(64)
''')
        agent.chmod(0o755)
        # Bind only the external CLI installation path. All runner guards and
        # lifecycle code remain byte-for-byte the shipped source.
        runner_source = (ROOT / "updater/run.sh").read_text()
        installed = 'BUILTIN_AGENT="/usr/local/bin/agent"'
        bound = "BUILTIN_AGENT=" + shlex.quote(f"{location}/bin/agent-protocol")
        assert runner_source.count(installed) == 1
        runner_text = runner_source.replace(installed, bound, 1)
        assert runner_text.replace(bound, installed, 1) == runner_source
        runner = bin_path / "source-runner.sh"
        runner.write_text(runner_text)
    docker = bin_path / "docker"
    docker.write_text("""#!/bin/sh
python3 - "$@" <<'PYRAW'
import json, os, sys
with open(os.environ["TEST_DOCKER_RAW_COMMANDS"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
PYRAW
if [ "$1 $2" = 'compose version' ]; then exit 0; fi
if [ "$1 $2" = 'context show' ]; then echo default; exit 0; fi
if [ "$1" = info ]; then echo synthetic; exit 0; fi
if [ "$1 $2" = 'buildx inspect' ]; then printf 'Driver: docker\\nStatus: running\\n'; exit 0; fi
case " $* " in *' --help '*) echo '--print --allow --load'; exit 0;; esac
if [ "$1" = compose ]; then
  [ "$2" = --project-directory ] && [ "$3" = "$PROJECT_ROOT" ] || exit 65
  [ "$4" = -p ] && [ "$5" = fixture ] || exit 65
  [ "$6" = -f ] && [ "$7" = "$PROJECT_ROOT/docker-compose.yml" ] || exit 65
  shift 7
  set -- compose "$@"
fi
printf '%s\\n' "$*" >> "$TEST_COMMANDS"
if [ "$1 $2" = 'compose ps' ]; then
  if [ "$3 $4 $5" = '--all -q ai_engine' ]; then
    case "$TEST_FAILURE" in remote-*) exit 0;; *) echo "$TEST_ENGINE_ID";; esac
  else
    case "$TEST_FAILURE" in remote-*) echo local_ai_server;; *)
      case "$*" in *--all*) printf 'ai_engine\\nlocal_ai_server\\n';; *) echo ai_engine;; esac;; esac
  fi
elif [ "$1" = inspect ]; then
  [ "$2" = --format ] && [ "$4" = "$TEST_ENGINE_ID" ] || exit 65
  [ "$3" = '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{.State.Running}} {{.State.Paused}} {{.State.Restarting}} {{.State.Pid}}' ] || exit 65
  echo 'fixture ai_engine running true false false 123'
elif [ "$1" = exec ]; then
  [ "$2" = -i ] && [ "$3" = "$TEST_ENGINE_ID" ] && [ "$4 $5" = 'python3 -' ] || exit 65
  probe=$(cat)
  case "$probe" in *'/sessions/stats'*'active_calls'*) ;; *) exit 65;; esac
  n=0; [ -f "$TEST_PROBES" ] && n=$(cat "$TEST_PROBES")
  n=$((n + 1)); echo "$n" > "$TEST_PROBES"
  if [ "$TEST_FAILURE" = late-call ] && [ "$n" -gt 1 ]; then echo 2; else echo 0; fi
elif [ "$1 $2 $3" = 'compose build --print' ]; then
  python3 - "$@" <<'PYBAKE'
import json, sys
print(json.dumps({"target": {s: {"network": "host"} for s in sys.argv if s in ("admin_ui", "ai_engine", "local_ai_server")}}))
PYBAKE
elif [ "$1 $2" = 'compose build' ]; then
  echo 'additional privileges requested: pass "--allow=network.host" to grant requested privileges' >&2
  exit 1
elif [ "$1 $2" = 'buildx bake' ]; then
  cat >/dev/null
  [ "$TEST_FAILURE" = build ] && exit 7
else
  exit 0
fi
exit 0
""")
    docker.chmod(0o755)

    def invoke(job, scenario):
        values = {"PROJECT_ROOT": location, "AAVA_UPDATE_MODE": "rollback", "AAVA_UPDATE_JOB_ID": job,
                  "AAVA_UPDATE_ROLLBACK_FROM_JOB": "failed", "AAVA_UPDATE_UPDATE_CLI_HOST": "false",
                  "AAVA_UPDATE_INCLUDE_UI": "false", "AAVA_UPDATE_FORCE_ACTIVE_CALLS": "true" if scenario == "remote-drained" else "false",
                  "TEST_COMMANDS": f"{location}/commands.log", "TEST_PROBES": f"{location}/probes",
                  "TEST_AGENT_COMMANDS": f"{location}/agent-commands.log",
                  "TEST_DOCKER_RAW_COMMANDS": f"{location}/docker-raw.log",
                  "TEST_ENGINE_ID": "a" * 64,
                  "TEST_FAILURE": scenario,
                  "PATH": f"{location}/bin:" + ("/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" if image else os.environ["PATH"])}
        if image:
            args = [shutil.which("docker"), "run", "--rm", "--mount", f"type=bind,source={tmp_path.resolve()},target=/fixture"]
            for key, value in values.items():
                args += ["-e", f"{key}={value}"]
            args += [image]
            return subprocess.run(args, capture_output=True, text=True, timeout=90)
        values["AAVA_COMPOSE_BUILD_HELPER"] = str(ROOT / "scripts/compose-build.sh")
        return subprocess.run([bash, str(runner)], env=dict(os.environ, **values),
                              capture_output=True, text=True, timeout=90)

    result = invoke("rollback", failure)
    if not image:
        assert (tmp_path / "agent-commands.log").exists(), result.stdout + result.stderr
        agent_calls = [json.loads(line) for line in (tmp_path / "agent-commands.log").read_text().splitlines()]
        assert agent_calls[0] == ["update-preflight"]
    assert (result.returncode == 0) == (failure == "none"), result.stdout + result.stderr
    early_refusal = failure in {"preflight-refused", "selector-invalid"}
    if not image:
        if early_refusal:
            # Both refusals must stop before service-specific admission or Docker.
            assert not any(call[0:2] == ["update-preflight", "--services"] for call in agent_calls)
            expected_calls = [["update-preflight"]]
            if failure == "selector-invalid":
                expected_calls.append(["update-compose-args", "--project-root", location])
            assert agent_calls == expected_calls
            assert not (tmp_path / "docker-raw.log").exists()
            assert git("rev-parse", "HEAD") == after
            assert pending.read_bytes() == initial_pending
            assert not (tmp_path / ".env").exists(), "early refusal must not restore configuration"
        else:
            assert any(call[0:2] == ["update-preflight", "--services"] for call in agent_calls)
    command_log = tmp_path / "commands.log"
    commands = command_log.read_text().splitlines() if command_log.exists() else []
    changes = [command for command in commands if command.startswith("compose up") or command.startswith("compose restart")]
    if failure != "none":
        assert not changes, "failed build/late active calls must not change containers"
        assert pending.exists(), "failed rollback must preserve pending actions"
        if remote:
            assert "remote active calls" in result.stdout + result.stderr
            assert git("rev-parse", "HEAD") == after, "unverified remote drain must block before checkout"
        (tmp_path / "probes").unlink(missing_ok=True)
        result = invoke("retry", "remote-drained" if remote else "none")
        assert result.returncode == 0, result.stdout + result.stderr
        archive = state / "rolled-back/retry.pending-docker.json"
    else:
        archive = state / "rolled-back/rollback.pending-docker.json"
    assert git("rev-parse", "HEAD") == before
    assert (tmp_path / ".env").read_text() == "SYNTHETIC=baseline\n"
    assert archive.exists() and not pending.exists()
    raw = [json.loads(line) for line in (tmp_path / "docker-raw.log").read_text().splitlines()]
    operations = [args for args in raw if args[0] == "compose" and args[1] not in {"version", "--help"}]
    assert operations and all(args[:7] == ["compose", "--project-directory", location, "-p", "fixture",
                                           "-f", location + "/docker-compose.yml"] for args in operations)
    commands = (tmp_path / "commands.log").read_text().splitlines()
    changes = [command for command in commands if command.startswith("compose up") or command.startswith("compose restart")]
    assert changes
    if not remote:
        assert all("local_ai_server" not in command for command in changes), "stopped Local AI must stay stopped"
    if failure == "remote-compose":
        assert any("local_ai_server" in command for command in changes)
        assert not any(command.startswith("compose build") for command in commands), "legacy plan has no installed rebuild target"
    else:
        target = "local_ai_server" if remote else "ai_engine"
        assert commands.index(f"compose build {target}") < next(i for i, command in enumerate(commands) if command.startswith("compose up"))
        bakes = [c for c in commands if c.startswith("buildx bake --file - --allow=network.host --load ")]
        assert bakes
        expected_targets = {"local_ai_server"} if remote else {"ai_engine", "local_ai_server"}
        # Rollback builds each image separately, then reconciles only services
        # that were running. Every Bake invocation must stay on that one target.
        assert all(len(c.split()[6:]) == 1 and set(c.split()[6:]) <= expected_targets for c in bakes), bakes
        assert {c.split()[6] for c in bakes} == expected_targets
