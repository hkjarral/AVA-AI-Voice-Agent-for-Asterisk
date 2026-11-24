"""A real detached Linux writer survives its Admin-side transport process."""

import asyncio
import json
import os
import subprocess
import sys
import time

import pytest

from runner import fixture, fixture_coordinates

# The optional Linux integration suite also uses Admin and Docker dependencies.
fixture_coordinates()

import docker
from services import pbx_journal as journal
from services import pbx_launcher, pbx_setup as setup
from services.principal import Principal
from test_setup import FixtureRuntime

# Test-only timing seam. The real installed helper content is staged and fsynced
# normally. Pause immediately before its ARI file rename, even after the peer exits.
_PAUSE = """
import os, time
replace = os.replace
def paused(src, dst, **kwargs):
    if str(src).endswith('-ari.tmp'):
        time.sleep(120)
    return replace(src, dst, **kwargs)
os.replace = paused
"""

# The child controls only this test's uniquely named, empty-network project.
# Kernel EOF after a real process exit leaves Docker running a complete request.
_ABRUPT_PEER = """
import sys,json,os,socket,docker
url,project,image,request=json.load(sys.stdin)
client=docker.DockerClient(base_url=url,timeout=6)
assert client.info()['ID']==os.environ['AVA_H1_DAEMON_ID']
container=client.containers.create(image,entrypoint=['python','-I','-m','pbx_helper'],
    command=[],stdin_open=True,auto_remove=True,read_only=True,network_mode='none',cap_drop=['ALL'],
    user='999:996',security_opt=['no-new-privileges'],log_config=docker.types.LogConfig(type='none'),
    mounts=[docker.types.Mount('/run/asterisk',project+'_run',type='volume',read_only=True),
            docker.types.Mount('/etc/asterisk',project+'_conf',type='volume'),
            docker.types.Mount('/usr/local/lib/python3.11/site-packages',project+'_pause',type='volume',read_only=True)],
    labels={'org.ava.pbx-writer.run':request['run_id']})
wire=client.api.attach_socket(container.id,params={'stdin':1,'stdout':1,'stream':1})._sock
container.start()
wire.sendall(json.dumps(request).encode())
wire.shutdown(socket.SHUT_WR)
os._exit(87)
"""


@pytest.mark.slow
@pytest.mark.asyncio
async def test_disconnected_admin_fences_live_ari_writer_before_restart_rollback(tmp_path, monkeypatch):
    principal = Principal("user", "test-id", "fixture-admin", frozenset({"config.read"}), True)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    with fixture("yes") as cmd:
        runtime = FixtureRuntime(cmd, tmp_path, monkeypatch)
        client = docker.DockerClient(base_url=cmd.verified_socket, timeout=8)
        assert client.info()["ID"] == os.environ["AVA_H1_DAEMON_ID"]
        project = cmd.fixture_project
        assert project.startswith("ava-h1-")
        image = client.images.get("ava-h1-helper:local").id
        packages = "/usr/local/lib/python3.11/site-packages"
        timing_volume = client.volumes.create(project + "_pause")
        run = None

        class Disconnected(BaseException):
            pass

        try:
            # Copy-up of the real helper package into a disposable volume, with one
            # test-only timing hook installed in that volume for this writer alone.
            install_hook = (
                "from pathlib import Path; Path("
                + repr(packages + "/sitecustomize.py")
                + ").write_text("
                + repr(_PAUSE)
                + ")"
            )
            client.containers.run(
                image,
                entrypoint=["python", "-c", install_hook],
                command=[],
                mounts=[docker.types.Mount(packages, timing_volume.name, type="volume")],
                user="0:0",
                cap_drop=["ALL"],
                network_mode="none",
                read_only=True,
                security_opt=["no-new-privileges"],
                remove=True,
            )
            target = "/etc/asterisk/ari_additional_custom.conf"
            snapshot = cmd("sha256sum", target)
            plan = await setup.preview(principal, runtime=runtime)
            send = runtime.helper

            async def interrupted(d, request, *, write=False):
                nonlocal run
                if request["op"] != "write_ari_user":
                    return await send(d, request, write=write)
                run = request["run_id"]
                assert journal.open_run()["run_id"] == run
                assert journal.get(run)["stages"]["ari"] == request["stage"]
                peer = await asyncio.to_thread(
                    subprocess.run,
                    [sys.executable, "-c", _ABRUPT_PEER],
                    input=json.dumps([cmd.verified_socket, project, image, request]),
                    text=True,
                    capture_output=True,
                    timeout=15,
                )
                assert peer.returncode == 87, "transport process did not reach its forced exit"
                raise Disconnected

            runtime.helper = interrupted
            with pytest.raises(Disconnected):
                await setup.apply(plan.plan_id, principal, consent=True, runtime=runtime)
            runtime.helper = send
            stage = "/etc/asterisk/" + journal.get(run)["stages"]["ari"]
            until = time.monotonic() + 8
            while time.monotonic() < until:
                try:
                    cmd("test", "-s", stage)
                    break
                except subprocess.CalledProcessError:
                    await asyncio.sleep(0.08)
            else:
                pytest.fail("Detached helper never reached the journaled pre-rename stage")
            owned = {"label": pbx_launcher.WRITER_LABEL + "=" + run}
            assert len(client.containers.list(filters=owned)) == 1
            assert cmd("sha256sum", target) == snapshot
            marker = "/etc/asterisk/.ava-fixture-unrelated.tmp"
            cmd("touch", marker)
            result = await setup.resolve(run, principal, runtime=runtime)
            assert result.outcome == "rolled_back", result.message
            assert client.containers.list(all=True, filters=owned) == []
            cmd("test", "!", "-e", stage)
            cmd("test", "-f", marker)
            assert cmd("sha256sum", target) == snapshot
            assert journal.open_run() is None
        finally:
            runtime.close()
            if run:
                for c in client.containers.list(
                    all=True, filters={"label": pbx_launcher.WRITER_LABEL + "=" + run}
                ):
                    if c.image.id == image:
                        c.remove(force=True)
            timing_volume.remove()
            client.close()
