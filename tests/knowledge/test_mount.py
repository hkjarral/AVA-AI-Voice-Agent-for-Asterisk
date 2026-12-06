import pytest

from src.knowledge.mount import compare_mounts, observe_mount


def mounted(path):
    return f"36 35 8:16 /origin {path} rw,relatime - ext4 /dev/example rw\n"


def test_real_directory_and_role_access_are_required(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    metadata = mounted(data)
    missing = observe_mount("engine", data_dir=data, mountinfo=metadata)
    assert missing == {"state": "missing"}
    (data / "knowledge").mkdir()
    admin = observe_mount("admin", data_dir=data, mountinfo=metadata)
    engine = observe_mount("engine", data_dir=data, mountinfo=metadata)
    assert admin == engine
    assert admin["state"] == "ready" and len(admin["identity"]) == 64
    assert compare_mounts(admin, engine)["status"] == "ok"
    assert list((data / "knowledge").iterdir()) == []


def test_separate_but_accessible_roots_report_mismatch(tmp_path):
    left, right = tmp_path / "one", tmp_path / "two"
    for p in (left, right):
        (p / "knowledge").mkdir(parents=True)
    observations = [observe_mount(role, data_dir=p, mountinfo=mounted(p))
                    for role, p in (("admin",left),("engine",right))]
    result = compare_mounts(*observations)
    assert result["status"] == "error"
    assert "different" in result["message"].lower()
    assert all(item["identity"] not in str(result) for item in observations)


def test_missing_parent_mount_and_symlink_are_not_accepted(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (data / "knowledge").symlink_to(outside, target_is_directory=True)
    assert observe_mount("admin", data_dir=data, mountinfo=mounted(outside)) == {"state":"not_mounted"}
    assert observe_mount("admin", data_dir=data, mountinfo=mounted(data)) == {"state":"unavailable"}
    assert list(outside.iterdir()) == []


def test_read_only_admin_mount_and_unobserved_engine_are_distinct(tmp_path):
    (tmp_path/"knowledge").mkdir()
    ro = mounted(tmp_path).replace(" rw,relatime", " ro,relatime")
    assert observe_mount("admin", data_dir=tmp_path, mountinfo=ro) == {"state":"read_only"}
    engine = observe_mount("engine", data_dir=tmp_path, mountinfo=ro)
    assert engine["state"] == "ready"
    assert compare_mounts(engine, None)["status"] == "warning"
    assert compare_mounts({"state":"read_only"},engine)["status"] == "error"


@pytest.mark.asyncio
async def test_engine_rechecks_a_directory_created_after_startup_without_touching_call_setup(monkeypatch):
    from unittest.mock import Mock
    from src.engine import Engine
    from src.knowledge import mount
    facts = Mock(side_effect=[{"state":"missing"}, {"state":"ready","identity":"synthetic"}])
    monkeypatch.setattr(mount, "observe_mount", facts)
    engine = Engine.__new__(Engine)
    assert (await engine._knowledge_observation())["state"] == "missing"
    assert (await engine._knowledge_observation())["state"] == "missing"
    engine._knowledge_observed_at -= 6
    assert (await engine._knowledge_observation())["state"] == "ready"
    assert facts.call_count == 2


@pytest.mark.asyncio
async def test_observation_exception_is_contained_at_startup_and_health(monkeypatch):
    from src.engine import Engine
    from src.knowledge import mount
    def broken(*_):
        raise RuntimeError("fixture mount lookup failed")
    monkeypatch.setattr(mount, "observe_mount", broken)
    engine = Engine.__new__(Engine)
    assert await engine._knowledge_observation() == {"state":"unavailable"}
    assert await engine._knowledge_observation() == {"state":"unavailable"}


@pytest.mark.asyncio
async def test_hung_mount_probe_does_not_queue_workers_and_recovers(monkeypatch):
    import asyncio
    import threading
    from src.engine import Engine
    from src.knowledge import mount
    release = threading.Event()
    entered = []
    def stalled(role):
        entered.append(role)
        release.wait(3)
        return {"state":"ready","identity":"synthetic"}
    monkeypatch.setattr(mount, "observe_mount", stalled)
    engine = Engine.__new__(Engine)
    try:
        answers = await asyncio.wait_for(asyncio.gather(*(engine._knowledge_observation() for _ in range(15))), .8)
        assert all(value == {"state":"unavailable"} for value in answers)
        assert await engine._knowledge_observation() == {"state":"unavailable"}
        assert entered == ["engine"]
    finally:
        release.set()
    for _ in range(100):
        if (await engine._knowledge_observation())["state"] == "ready":
            break
        await asyncio.sleep(.01)
    assert (await engine._knowledge_observation())["state"] == "ready"
    assert entered == ["engine"]


def test_unsupported_storage_guides_the_operator_to_a_local_disk():
    check = compare_mounts({"state": "rename_unavailable"}, {"state": "ready"})
    assert check["blocking"] is False and check["status"] == "error"
    assert "local disk" in check["message"] and "Connection Check" in check["message"]


def test_mount_recovery_messages_use_operator_language():
    changed=compare_mounts({'state':'vault_changed'},None)['message']
    assert 'original Knowledge folder' in changed and 'restore' in changed.lower()
    for admin,engine in [({'state':'unavailable'},None),({'state':'ready','identity':'fixture'},{'state':'missing'})]:
        message=compare_mounts(admin,engine)['message']
        assert 'data folder' in message and 'Connection Check' in message
        assert 'shared data mount' not in message and 'identity markers' not in message


def test_different_knowledge_folders_give_an_operator_recheck_step():
    message = compare_mounts(
        {"state": "ready", "identity": "folder-a"},
        {"state": "ready", "identity": "folder-b"},
    )["message"]
    assert "different" in message and "same data folder" in message
    assert "Connection Check" in message
