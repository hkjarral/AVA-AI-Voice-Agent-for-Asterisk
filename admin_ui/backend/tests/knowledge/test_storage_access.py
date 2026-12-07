from unittest.mock import Mock
import pytest
from services import knowledge_writes as writes, knowledge_startup as startup
from services.revisions import Actor
from src.knowledge import vault,mount


@pytest.fixture
def location(tmp_path, monkeypatch):
    data = tmp_path/"data"
    data.mkdir()
    private = tmp_path/"private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(private))
    table = tmp_path/"mountinfo"
    table.write_text("")
    monkeypatch.setattr(mount,"MOUNTINFO",table)
    monkeypatch.setattr(writes, "_layout", lambda: vault.layout(data_dir=data))
    return data,table


def test_direct_writes_never_initialize_an_unmounted_knowledge_root(location):
    data, _ = location
    with pytest.raises(writes.KnowledgeWriteUnavailable):
        writes.create_note("Denied.md","synthetic",actor=Actor("fixture","user"))
    assert not list(data.iterdir())


def test_filesystem_without_conditional_rename_is_reported_and_writes_refused(location, monkeypatch):
    import errno
    data,table = location
    table.write_text(f"21 1 8:1 /fixture {data} rw,relatime - ext4 /dev/fixture rw\n")
    monkeypatch.setattr(writes, "_rename_at", Mock(side_effect=OSError(errno.ENOTSUP,"fixture")))
    assert startup.prepare()["state"] == "rename_unavailable"
    assert startup.prepare()["state"] == "rename_unavailable"
    with pytest.raises(writes.KnowledgeWriteUnavailable, match="conditional rename"):
        writes.create_note("Denied.md","synthetic",actor=Actor("fixture","user"))
    assert writes._rename_at.call_count == 1
    assert not (data/"knowledge"/"vault"/"Denied.md").exists()
    assert not list((data/"knowledge"/"vault").glob(".probe-*"))


def test_poll_does_not_create_a_probe_file(location, monkeypatch):
    data,table = location
    table.write_text(f"21 1 8:1 /fixture {data} rw,relatime - ext4 /dev/fixture rw\n")
    (data/"knowledge").mkdir()
    def unexpected(*args):
        raise AssertionError("ordinary health poll created a file")
    monkeypatch.setattr(mount.secrets, "token_hex", unexpected)
    assert mount.observe_mount("admin",data_dir=data)["state"] == "ready"
