"""Run a unique synthetic project on an explicitly identified disposable Unix daemon."""

from contextlib import contextmanager
import json
import io
import tarfile
import os
from pathlib import Path
import shutil
import subprocess
import time
import uuid

import pytest

COMPOSE = Path(__file__).with_name("compose.yaml")


def fixture_coordinates():
    socket = os.environ.get("AVA_H1_DOCKER_HOST")
    daemon_id = os.environ.get("AVA_H1_DAEMON_ID")
    if not socket and not daemon_id:
        pytest.skip("Set AVA_H1_DOCKER_HOST and AVA_H1_DAEMON_ID for a disposable local daemon.", allow_module_level=True)
    if not socket or not socket.startswith("unix:///") or not daemon_id:
        raise RuntimeError("A disposable Unix Docker daemon and its ID must be specified.")
    return socket, daemon_id


@contextmanager
def fixture(includes):
    socket, daemon_id = fixture_coordinates()
    if includes not in ("yes", "no"):
        raise ValueError("Invalid fixture include setting")
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker CLI unavailable.")
    base = [docker, "--host", socket]
    project = "ava-h1-" + uuid.uuid4().hex[:16]
    env = {**os.environ, "FIXTURE_INCLUDES": includes}

    def invoke(args, *, timeout=30):
        return subprocess.run(
            args, env=env, check=True, capture_output=True, text=True, timeout=timeout
        ).stdout

    def verify_daemon():
        if invoke(base + ["info", "--format", "{{.ID}}"]).strip() != daemon_id:
            raise RuntimeError("The selected fixture daemon identity changed.")

    compose = [*base, "compose", "-p", project, "-f", str(COMPOSE)]
    verify_daemon()
    try:
        invoke(compose + ["up", "-d", "--no-build", "--pull", "never"])

        def command(*args):
            return invoke(compose + ["exec", "-T", "pbx", *args])

        command.verified_socket = socket
        command.fixture_project = project

        def helper_reply(request, *, write=False):
            # Fixture volumes contain no host paths or operator state. The
            # release launcher mounts the socket file; here the run volume is
            # dedicated to the fixture and read-only in the helper.
            op = request["op"]
            user = "65534:65534" if op == "probe_socket" else "999:996"
            flags = [
                "run",
                "--rm",
                "--pull",
                "never",
                "--read-only",
                "--log-driver",
                "none",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--user",
                user,
                "-i",
                "--mount",
                f"type=volume,src={project}_run,dst=/run/asterisk,readonly",
            ]
            config_writers = {"write_dialplan", "write_ari_user", "restore", "cleanup_stage"}
            if op in config_writers | {"curated_execute", "endpoint_execute", "member_execute"}:
                flags += ["--label", "org.ava.pbx-writer.run=" + request["run_id"]]
            socket_only = {
                "probe_socket", "socket_settings", "catalog_read", "registrations",
                "endpoint_inspect", "endpoint_execute", "member_inspect", "member_execute",
                "member_observe",
            }
            if op not in socket_only:
                mode = "" if write and op in config_writers | {"check_access"} else ",readonly"
                flags += ["--mount", f"type=volume,src={project}_conf,dst=/etc/asterisk{mode}"]
            reply = subprocess.run(
                base + flags + [env.get("AVA_H1_HELPER_IMAGE", "ava-h1-helper:local")],
                env=env,
                input=json.dumps(request),
                capture_output=True,
                text=True,
                check=True,
                timeout=50,
            )
            return json.loads(reply.stdout)

        def helper(request, *, write=False):
            result = helper_reply(request, write=write)
            if result.get("ok") is not True:
                raise RuntimeError(result.get("error", "helper_unavailable"))
            return result["result"]

        def python_input(code, payload, *, start=False):
            flags = compose + ["exec", "-T", "pbx", "python3", "-c", code]
            if start:
                process = subprocess.Popen(
                    flags,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    text=True,
                )
                process.stdin.write(json.dumps(payload) + "\n")
                process.stdin.flush()
                return process
            result = subprocess.run(
                flags,
                env=env,
                input=json.dumps(payload),
                capture_output=True,
                text=True,
                check=True,
                timeout=8,
            )
            return result.stdout.strip()

        command.helper_reply = helper_reply
        command.helper = helper
        command.python_input = python_input

        def probe(*, crash=None):
            if crash not in (None, "externalmedia", "audiosocket"):
                raise ValueError("Unknown diagnostic fixture transport.")
            verify_daemon()
            container = invoke(compose + ["ps", "-q", "pbx"]).strip()
            label = invoke(
                base
                + ["inspect", "-f", '{{ index .Config.Labels "com.docker.compose.project" }}', container]
            ).strip()
            if label != project:
                raise RuntimeError("Fixture project identity changed.")
            root = COMPOSE.parents[2]
            archive = io.BytesIO()
            with tarfile.open(fileobj=archive, mode="w:gz") as bundle:
                # Copy only the source used by the diagnostic. Never send the
                # working directory, application config, secrets, or caller data.
                sources = {
                    "src": "__init__ ari_client config fish_audio_url logging_config media_transport_capabilities pbx_contexts rtp_server",
                    "src/utils": "diagnostic_paths provider_catalog",
                    "src/config": "__init__ loaders security provider_instances connection_recovery defaults audio_baselines normalization",
                    "src/core": "__init__ conversation_coordinator models pbx_selftest playback_manager session_store stage_events",
                    "src/audio": "__init__ audiosocket_protocol audiosocket_server resampler",
                    "src/audio/transports": "__init__ asterisk_websocket base codec identity legacy websocket_control",
                }
                files = [
                    f"{directory}/{module}.py"
                    for directory, modules in sources.items()
                    for module in modules.split()
                ]
                files.append("src/utils/provider_catalog.json")
                for name in files:
                    path = root / name
                    if path.is_symlink():
                        raise RuntimeError("Unexpected source symlink.")
                    bundle.add(path, arcname=name, recursive=False)
                bundle.add(COMPOSE.with_name("media_probe.py"), arcname="media_probe.py")
            result = subprocess.run(
                base
                + [
                    "run",
                    "--rm",
                    "--pull",
                    "never",
                    "-i",
                    "--cap-drop",
                    "ALL",
                    "--security-opt",
                    "no-new-privileges",
                    "--network",
                    "container:" + container,
                    "--read-only",
                    "--tmpfs",
                    "/fixture:rw,mode=1777",
                    "ava-h1-probe:local",
                    "sh",
                    "-ec",
                    "tar xz; exec python media_probe.py" + (" " + crash if crash else ""),
                ],
                input=archive.getvalue(),
                capture_output=True,
                timeout=75,
            )
            output = (result.stdout + result.stderr).decode(errors="replace")
            if result.returncode:
                raise RuntimeError("Synthetic media probe failed: " + output[-2200:])
            report = [line[7:] for line in output.splitlines() if line.startswith("RESULT ")]
            if len(report) != 1:
                raise RuntimeError("Missing synthetic media report.")
            return json.loads(report[0])

        command.probe = probe
        end = time.monotonic() + 35
        while time.monotonic() < end:
            try:
                if "fully booted" in command("asterisk", "-rx", "core waitfullybooted"):
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(0.25)
        else:
            raise RuntimeError("Fixture Asterisk did not boot.")
        yield command
    finally:
        verify_daemon()
        invoke(compose + ["down", "--volumes", "--timeout", "4"])
