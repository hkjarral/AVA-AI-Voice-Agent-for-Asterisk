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


@contextmanager
def fixture(includes):
    socket = os.environ.get("AVA_H1_DOCKER_HOST")
    daemon_id = os.environ.get("AVA_H1_DAEMON_ID")
    if not socket and not daemon_id:
        pytest.skip("Set AVA_H1_DOCKER_HOST and AVA_H1_DAEMON_ID for a disposable local daemon.")
    if includes not in ("yes", "no") or not socket or not socket.startswith("unix:///") or not daemon_id:
        raise RuntimeError("A disposable Unix Docker daemon and its ID must be specified.")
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

        def probe():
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
                    "tar xz; exec python media_probe.py",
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
