import asyncio
import hashlib
from pathlib import Path
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import docker
import pytest

from pbx_helper import blocks
from services import pbx_journal as journal, pbx_launcher as launcher, pbx_setup as setup
from services.principal import Principal

ADMIN = Principal(
    "user", "operator-id", "fixture-admin", frozenset({"config.read", "config.approve"}), True
)
RUN = "a" * 32
STAGE = ".ava-" + "b" * 32 + "-ari.tmp"


def test_journal_names_both_stages_before_any_helper_write(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    row = journal.create(RUN, ADMIN.id, action="apply")
    saved = journal.get(RUN)["stages"]
    assert saved == row["stages"] and set(saved) == {"dialplan", "ari"}
    assert all(blocks.valid_stage(name, kind) for kind, name in saved.items())


@pytest.mark.parametrize("unsafe", ["link", "hardlink", "directory", "foreign-name"])
def test_stage_cleanup_is_confined_and_never_sweeps_other_files(tmp_path, unsafe):
    dest = tmp_path / "ari_additional_custom.conf"
    dest.write_bytes(b"old")
    other = tmp_path / ".ava-operator.tmp"
    other.write_bytes(b"protected")
    stage = tmp_path / STAGE
    if unsafe == "link":
        stage.symlink_to(other)
    if unsafe == "hardlink":
        os.link(other, stage)
    if unsafe == "directory":
        stage.mkdir()
    with pytest.raises(blocks.BlockError):
        blocks.cleanup_stage(dest, other.name if unsafe == "foreign-name" else STAGE, "ari")
    assert other.read_bytes() == b"protected" and dest.read_bytes() == b"old"


def test_abrupt_death_before_rename_leaves_only_the_journaled_stage_and_next_write_cleans_it(tmp_path):
    target = tmp_path / "ari_additional_custom.conf"
    target.write_bytes(b"old")
    digest = hashlib.sha256(b"old").hexdigest()
    argv = [
        sys.executable,
        "-c",
        """import os,sys
from pbx_helper import blocks
blocks.os.replace=lambda *args,**kwargs: os._exit(72)
blocks.write_target(sys.argv[1],sys.argv[2],b'synthetic unpublished content',stage_name=sys.argv[3],kind='ari')""",
        str(target),
        digest,
        STAGE,
    ]
    child = subprocess.run(
        argv,
        env={**os.environ, "PYTHONPATH": str(Path(blocks.__file__).resolve().parents[1])},
        capture_output=True,
    )
    assert child.returncode == 72
    assert target.read_bytes() == b"old" and (tmp_path / STAGE).exists()
    blocks.cleanup_stage(target, STAGE, "ari")
    assert not (tmp_path / STAGE).exists()
    (tmp_path / STAGE).write_bytes(b"partial retry")
    blocks.write_target(target, digest, b"restored", stage_name=STAGE, kind="ari")
    assert target.read_bytes() == b"restored" and not (tmp_path / STAGE).exists()


@pytest.mark.asyncio
async def test_unknown_writer_blocks_apply_and_undo_before_any_host_observation(setup_runtime):
    r = setup_runtime
    plan = await setup.preview(ADMIN, runtime=r)
    r.detect = AsyncMock(side_effect=AssertionError("inspected before barrier"))
    r.writer_barrier = AsyncMock(side_effect=RuntimeError("fixture"))
    task = await setup.apply(plan.plan_id, ADMIN, consent=True, runtime=r)
    assert task.outcome == "refused"
    assert (await setup.undo(ADMIN, runtime=r)).outcome == "refused"
    r.detect.assert_not_awaited()
    assert r.writer_barrier.await_count == 2


@pytest.mark.asyncio
async def test_docker_fence_only_removes_exact_owned_run_and_requires_empty_inventory(monkeypatch):
    label = launcher.WRITER_LABEL
    rows = []

    class Item:
        def __init__(self, run, *, genuine=True, survives=False):
            self.attrs = {
                "Config": {
                    "Labels": {label: run},
                    "Entrypoint": ["python", "-I", "-m", "pbx_helper"] if genuine else ["other"],
                },
                "HostConfig": {"NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"]},
            }
            self.survives = survives
            self.killed = 0

        def remove(self, *, force):
            assert force
            self.killed += 1
            if not self.survives:
                rows.remove(self)

    def discover(*, all, filters):
        assert all and filters == {"label": label}
        return list(rows)

    client = SimpleNamespace(containers=SimpleNamespace(list=discover), close=lambda: None)
    monkeypatch.setattr(docker, "from_env", lambda **kwargs: client)
    monkeypatch.setattr(launcher, "FENCE_SECONDS", 0.04)
    own = Item(RUN)
    other = Item("c" * 32)
    rows.extend([own, other])
    with pytest.raises(launcher.Unavailable):
        await launcher.writer_barrier()
    assert own.killed == 0 and other.killed == 0
    with pytest.raises(launcher.Unavailable):
        await launcher.writer_barrier(kill_run=RUN)
    assert other.killed == 0
    rows[:] = [own]
    await launcher.writer_barrier(kill_run=RUN)
    assert own.killed == 1 and not rows
    for item in (Item(RUN, genuine=False), Item(RUN, survives=True)):
        rows[:] = [item]
        with pytest.raises(launcher.Unavailable):
            await launcher.writer_barrier(kill_run=RUN)
        if item.attrs["Config"]["Entrypoint"] == ["other"]:
            assert item.killed == 0


@pytest.mark.asyncio
async def test_resolve_confirms_writer_removal_before_host_reads_or_staging_cleanup(setup_runtime):
    runtime = setup_runtime
    plan = await setup.preview(ADMIN, runtime=runtime)
    helper = runtime.helper
    detection = runtime.detect
    observed = []

    class SimulatedAdminExit(BaseException):
        pass

    async def interrupted(d, request, *, write=False):
        if request["op"] == "write_dialplan":
            persisted = journal.get(request["run_id"])
            assert persisted["stages"]["dialplan"] == request["stage"]
            assert "dialplan" in persisted["intents"]
            raise SimulatedAdminExit
        return await helper(d, request, write=write)

    runtime.helper = interrupted
    with pytest.raises(SimulatedAdminExit):
        await setup.apply(plan.plan_id, ADMIN, consent=True, runtime=runtime)
    run = journal.open_run()["run_id"]

    async def detected():
        observed.append("detect")
        return await detection()

    async def measured(d, request, *, write=False):
        observed.append(request["op"])
        if request["op"] == "cleanup_stage":
            assert request["stage"] == journal.get(run)["stages"][request["target"]]
        return await helper(d, request, write=write)

    runtime.detect = detected
    runtime.helper = measured
    runtime.writer_barrier = AsyncMock(side_effect=RuntimeError("cannot establish removal"))
    result = await setup.resolve(run, ADMIN, runtime=runtime)
    assert result.outcome == "rollback_failed" and journal.open_run()["run_id"] == run
    runtime.writer_barrier.assert_awaited_once_with(kill_run=run)
    assert observed == []

    async def fenced(*, kill_run=None):
        assert kill_run == run
        observed.append("confirmed writer absent")

    runtime.writer_barrier = fenced
    assert (await setup.resolve(run, ADMIN, runtime=runtime)).outcome == "rolled_back"
    assert observed[0] == "confirmed writer absent"
    assert observed.index("cleanup_stage") < observed.index("read_target")
    assert journal.open_run() is None


@pytest.mark.asyncio
async def test_request_cancellation_waits_for_launcher_before_leaving_writer_lock(monkeypatch):
    from threading import Event

    started, completed, release = Event(), Event(), Event()

    def delayed(*args):
        started.set()
        assert release.wait(4)
        completed.set()
        return {"ok": True}

    monkeypatch.setattr(launcher, "_run", delayed)
    worker = asyncio.create_task(
        launcher.run_helper(
            {"op": "restore", "run_id": RUN},
            paths=launcher.HostPaths("/fixture", "/fixture/control"),
            ids=launcher.HostIds(999, 996),
            read_only=False,
        )
    )
    try:
        assert await asyncio.to_thread(started.wait, 2)
        worker.cancel()
        await asyncio.sleep(0)
        assert not worker.done()
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await worker
    assert completed.is_set()


@pytest.mark.parametrize(
    "overrides",
    [
        {"run_id": None},
        {"stage": None},
        {"stage": "../tmp"},
        {"stage": ".ava-" + "a" * 32 + "-dialplan.tmp"},
    ],
)
def test_mutation_requires_a_complete_run_and_target_bound_stage(overrides):
    from pbx_helper import ops

    with pytest.raises(ops.OperationError, match="invalid_request"):
        ops._validate(
            {"op": "cleanup_stage", "target": "ari", "run_id": RUN, "stage": STAGE, **overrides}
        )
