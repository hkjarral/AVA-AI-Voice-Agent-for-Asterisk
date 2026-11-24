import os
from pathlib import Path

import pytest
from services import pbx_setup as setup, pbx_journal as journal
from services.principal import Principal
from services import pbx_history

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)


class ExitNow(BaseException):
    """Process death at a durable intent boundary, bypassing Python exception rollback."""


@pytest.mark.asyncio
@pytest.mark.parametrize("point", ["capture", "dialplan", "ari", "env", "engine", "history"])
async def test_restart_resumes_from_durable_intents_without_preview_object(
    setup_runtime, monkeypatch, point
):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    before_step = setup._step

    def terminate(row, name, status):
        before_step(row, name, status)
        if name == point and status == "pass":
            raise ExitNow

    monkeypatch.setattr(setup, "_step", terminate)

    def receipts(key):
        return next((n for n, (run_id, _, _) in enumerate(r.revisions, 1) if run_id == key), None)

    monkeypatch.setattr(pbx_history, "revision_for", receipts, raising=False)
    with pytest.raises(ExitNow):
        await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    setup._candidates.items.clear()
    assert journal.mark_interrupted()["state"] == "interrupted"
    monkeypatch.setattr(setup, "_step", before_step)
    result = await setup.resolve(p.plan_id, ADMIN, runtime=r)
    assert result.outcome == ("refused" if point == "capture" else "rolled_back")
    assert (
        journal.open_run() is None
        and r.env == r.original_env
        and r.raw == r.original
        and r.loaded == r.original
    )
    assert not list(Path(os.environ["AAVA_ADMIN_STATE_DIR"]).rglob("*.before"))
    assert [entry[2] for entry in r.revisions] == ([False, "recovery"] if point == "history" else [])


@pytest.mark.asyncio
async def test_open_receipt_is_idempotent_when_recovery_acknowledgement_is_lost(
    setup_runtime, monkeypatch
):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    real = r.history
    raised = set()

    async def lost(run_id, actor, entries, *, undo=False, recovered=False):
        previous = next((i for i, (key, _, _) in enumerate(r.revisions, 1) if key == run_id), None)
        receipt = previous or await real(run_id, actor, entries, undo=undo, recovered=recovered)
        if recovered not in raised:
            raised.add(recovered)
            raise ExitNow
        return receipt

    r.history = lost
    monkeypatch.setattr(
        pbx_history,
        "revision_for",
        lambda key: next((i for i, (k, _, _) in enumerate(r.revisions, 1) if k == key), None),
        raising=False,
    )
    with pytest.raises(ExitNow):
        await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    journal.mark_interrupted()
    with pytest.raises(ExitNow):
        await setup.resolve(p.plan_id, ADMIN, runtime=r)
    journal.mark_interrupted()
    assert (await setup.resolve(p.plan_id, ADMIN, runtime=r)).outcome == "rolled_back"
    assert len(r.revisions) == 2 and len({entry[0] for entry in r.revisions}) == 2


@pytest.mark.asyncio
async def test_rollback_failure_gives_per_file_states_and_safe_recovery_commands(
    setup_runtime, monkeypatch
):
    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    real = r.helper

    async def damaged(d, req, *, write=False):
        if req["op"] == "restore" and req["target"] == "ari":
            raise OSError
        reply = await real(d, req, write=write)
        if req["op"] == "write_ari_user":
            raise OSError
        return reply

    r.helper = damaged
    result = await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    assert result.outcome == "rollback_failed"
    recovery = result.recovery
    assert {file["target"]: file["state"] for file in recovery["files"]} == {
        "ari": "unverified",
        "dialplan": "restored",
        "env": "untouched",
    }
    assert recovery["preimage_directory"].endswith("/pbx-setup/" + p.plan_id)
    for item in recovery["files"]:
        assert str(item["preimage"]).endswith(item["target"] + ".before")
        assert item["commands"] and any("sha256" in command for command in item["commands"])
    assert "other user private" not in result.model_dump_json()


@pytest.mark.parametrize("point", ["capture", "dialplan", "ari", "env", "engine", "history"])
def test_hard_kill_releases_lock_and_recovers_on_restart(tmp_path, monkeypatch, point):
    import asyncio
    import select
    import signal
    import subprocess
    import sys
    from crash_case import FilesRuntime

    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    read_fd, write_fd = os.pipe()
    child = subprocess.Popen(
        [
            sys.executable,
            str(Path(__file__).with_name("crash_case.py")),
            str(tmp_path),
            point,
            str(write_fd),
        ],
        pass_fds=(write_fd,),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    os.close(write_fd)
    try:
        assert select.select([read_fd], [], [], 12)[0], "Crash point was not reached"
        run_id = os.read(read_fd, 32).decode()
        assert len(run_id) == 32, child.stderr.read(500).decode()
        child.kill()
        assert child.wait(timeout=5) == -signal.SIGKILL
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        os.close(read_fd)
        child.stderr.close()
    from api.pbx import status_snapshot
    open_report = asyncio.run(status_snapshot(include_recovery=True)).open_run
    assert open_report.run_id == run_id and open_report.state == "running"
    assert open_report.operation_active is False
    runtime = FilesRuntime(tmp_path)
    monkeypatch.setattr(
        pbx_history,
        "revision_for",
        lambda key: next((i for i, (k, _, _) in enumerate(runtime.revisions, 1) if k == key), None),
    )
    assert journal.mark_interrupted()["state"] == "interrupted"
    result = asyncio.run(setup.resolve(run_id, ADMIN, runtime=runtime))
    assert result.outcome == ("refused" if point == "capture" else "rolled_back")
    assert runtime.raw == runtime.original and runtime.env == runtime.original_env
    assert journal.open_run() is None and not list(private.rglob("*.before"))


@pytest.mark.asyncio
async def test_recovery_receipt_hashes_preserved_outside_edits(setup_runtime, monkeypatch):
    import hashlib

    r = setup_runtime
    p = await setup.preview(ADMIN, runtime=r)
    real = r.history
    calls = []

    async def lost(run_id, actor, entries, *, undo=False, recovered=False):
        calls.append((run_id, entries, undo, recovered))
        if len(calls) == 1:
            raise ExitNow
        return len(calls)

    r.history = lost
    monkeypatch.setattr(
        pbx_history,
        "revision_for",
        lambda key: next((i for i, (run_id, *_) in enumerate(calls, 1) if key == run_id), None),
    )
    with pytest.raises(ExitNow):
        await setup.apply(p.plan_id, ADMIN, consent=True, runtime=r)
    journal.mark_interrupted()
    r.raw["dialplan"] += b"; retained outside edit\n"
    result = await setup.resolve(p.plan_id, ADMIN, runtime=r)
    assert result.outcome == "rolled_back"
    assert calls[-1][2:] == (False, True)
    entry = next(e for e in calls[-1][1] if e["target"] == "dialplan")
    assert (
        entry["after_sha256"]
        == hashlib.sha256(r.original["dialplan"] + b"; retained outside edit\n").hexdigest()
    )
    assert entry["masked_preview"] == ""


def test_open_run_publishes_only_operator_step_fields(setup_runtime):
    with journal.lock():
        row = journal.create("a" * 32, ADMIN.id, action="apply")
        setup._step(row, "capture", "running")
        row["steps"][0]["private"] = "fixture"
        journal.save(row)
        assert journal.open_run()["steps"] == [
            {"name": "capture", "outcome": "running", "detail": "Started."}
        ]
