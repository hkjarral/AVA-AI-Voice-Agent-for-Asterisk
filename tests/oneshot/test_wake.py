"""Payload-free signed hints wake the durable scanner, never originate calls."""

import asyncio
from types import SimpleNamespace

import pytest

from src.core import oneshot_admission as admission
from src.core.admin_request_auth import AdminRequestVerifier
from src.engine import Engine
from tests.test_admin_request_auth import NOW, publish, signed
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


@pytest.mark.asyncio
async def test_wake_during_active_scan_is_not_lost_and_hints_coalesce(monkeypatch):
    engine = SimpleNamespace()
    first, release, second = asyncio.Event(), asyncio.Event(), asyncio.Event()
    scans = []

    async def scan(_engine):
        scans.append(None)
        if len(scans) == 1:
            first.set()
            await release.wait()
        else:
            second.set()
        return False

    monkeypatch.setattr(admission, "poll_once", scan)
    task = asyncio.create_task(admission.run(engine, idle_interval=10))
    try:
        await asyncio.wait_for(first.wait(), 1)
        for _ in range(1000):
            admission.wake(engine)
        release.set()
        await asyncio.wait_for(second.wait(), 1)
        await asyncio.sleep(0.01)
        assert len(scans) == 2
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_idle_poll_remains_fallback_and_wake_interrupts_idle(monkeypatch):
    engine = SimpleNamespace()
    scans = asyncio.Queue()

    async def scan(_engine):
        scans.put_nowait(True)
        return False

    monkeypatch.setattr(admission, "poll_once", scan)
    task = asyncio.create_task(admission.run(engine, idle_interval=0.03))
    try:
        await asyncio.wait_for(scans.get(), 1)
        await asyncio.wait_for(scans.get(), 1)  # no hint: fallback still scans
        admission.wake(engine)
        await asyncio.wait_for(scans.get(), 1)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_signed_hint_authenticates_empty_body_and_has_no_job_input(tmp_path):
    path = tmp_path / "admin.pub"
    key = Ed25519PrivateKey.generate()
    publish(path, key)
    engine = Engine.__new__(Engine)
    engine._admin_request_verifier = AdminRequestVerifier(path, clock=lambda: NOW)
    request = signed(key, path="/calling/wake", body=b"")
    response = await engine._oneshot_wake_handler(request)
    assert response.status == 202
    assert engine._oneshot_wake_event.is_set()
    engine._oneshot_wake_event.clear()
    assert (await engine._oneshot_wake_handler(request)).status == 401  # replay
    assert not engine._oneshot_wake_event.is_set()
    bad = signed(Ed25519PrivateKey.generate(), path="/calling/wake", body=b"")
    assert (await engine._oneshot_wake_handler(bad)).status == 401
    assert not engine._oneshot_wake_event.is_set()
    content = signed(key, path="/calling/wake", body=b'{"job":"private"}')
    assert (await engine._oneshot_wake_handler(content)).status == 400
    assert not engine._oneshot_wake_event.is_set()
