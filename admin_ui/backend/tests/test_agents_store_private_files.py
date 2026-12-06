"""Owner-only file modes for the Agents store and its SQLite sidecar files.

SQLite creates the -wal and -shm files with the mode the main file has at that
moment. Before it connects, the store removes every bit except owner read and write
from an existing regular main file, so the sidecars it creates during open start
without group and world access. After the schema is applied, the store sets 0600 on
the main file and on each sidecar that exists. Only regular files are changed. All of
this applies where chmod is permitted. A brand-new store cannot be pre-tightened, so
its sidecars are created with SQLite's default 0644 with the umask applied (0644 under
umask 022) while the schema is created.
"""
import os
import sqlite3
import stat

import pytest

import agents_store
from agents_store import AgentsStore

OWNER_ONLY = stat.S_IRUSR | stat.S_IWUSR
OWNER_READ = stat.S_IRUSR
WORLD_READABLE = OWNER_ONLY | stat.S_IRGRP | stat.S_IROTH
DEFAULT_UMASK = stat.S_IWGRP | stat.S_IWOTH


@pytest.fixture
def set_umask():
    """Pin the process umask to 022 for a test, allow changing it, and restore it."""
    previous = os.umask(DEFAULT_UMASK)
    yield os.umask
    os.umask(previous)


@pytest.fixture
def open_store(set_umask):
    """Open stores and close them at teardown, even when an assertion fails."""
    opened = []

    def _open(path):
        """Open the store at ``path`` and register it for teardown."""
        store = AgentsStore(db_path=str(path))
        opened.append(store)
        return store

    yield _open
    for store in opened:
        store.close()


def _mode(path) -> int:
    """Return the permission bits of ``path``."""
    return stat.S_IMODE(os.stat(path).st_mode)


def _sidecars(db_path) -> list:
    """Return the -wal and -shm paths next to the resolved store file."""
    real = os.path.realpath(str(db_path))
    return [real + "-wal", real + "-shm"]


def _assert_owner_only(db_path) -> None:
    """Assert that the resolved store file and both sidecars exist at 0600."""
    real = os.path.realpath(str(db_path))
    for path in [real] + _sidecars(db_path):
        assert os.path.exists(path), f"{path} should exist while the store is open"
        assert _mode(path) == OWNER_ONLY, path


def _make_world_readable(db_path) -> None:
    """Set the store file and both existing sidecars to the default 0644 mode."""
    for path in [os.path.realpath(str(db_path))] + _sidecars(db_path):
        assert os.path.exists(path), f"{path} should exist while the store is open"
        os.chmod(path, WORLD_READABLE)


def _record_modes_during_setup(monkeypatch, db_path) -> dict:
    """Record the modes of the store and its sidecars when the schema step runs.

    The schema step runs after SQLite has written the schema and before the store
    applies its final modes, so the record shows the modes before the store
    applies 0600.
    """
    seen = {}
    original = AgentsStore._ensure_schema_sync

    def spy(self):
        """Record the mode of each store file, then run the real schema step."""
        for path in [os.path.realpath(str(db_path))] + _sidecars(db_path):
            assert os.path.exists(path), f"{path} should exist by the time the schema is applied"
            seen[path] = _mode(path)
        return original(self)

    monkeypatch.setattr(AgentsStore, "_ensure_schema_sync", spy)
    return seen


@pytest.mark.parametrize("umask", [0o022, 0o002, 0o077], ids=["022", "002", "077"])
def test_new_store_and_sidecars_are_owner_only_when_the_constructor_returns(tmp_path, open_store, set_umask, umask):
    """A new store and its sidecars are 0600 once the constructor has returned."""
    set_umask(umask)
    db_path = tmp_path / "agents.db"
    store = open_store(db_path)
    _assert_owner_only(db_path)
    store.conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (1, 'now')")
    store.conn.commit()
    _assert_owner_only(db_path)


def test_new_store_sidecars_are_world_readable_only_during_setup(tmp_path, open_store, monkeypatch):
    """Documents the accepted limit: under umask 022 a new store's sidecars start at 0644.

    They are 0600 when the constructor returns, before the Admin UI returns the open store.
    A process that opens a sidecar during that window keeps its descriptor, and it can read
    later writes until SQLite removes the file.
    """
    db_path = tmp_path / "agents.db"
    seen = _record_modes_during_setup(monkeypatch, db_path)
    open_store(db_path)
    assert seen[str(db_path)] == WORLD_READABLE
    assert [seen[sidecar] for sidecar in _sidecars(db_path)] == [WORLD_READABLE, WORLD_READABLE]
    _assert_owner_only(db_path)


def test_existing_world_readable_store_and_sidecars_are_tightened(tmp_path, open_store):
    """Reopening a 0644 store with 0644 sidecars leaves all three at 0600."""
    db_path = tmp_path / "agents.db"
    open_store(db_path)
    _make_world_readable(db_path)
    open_store(db_path)
    _assert_owner_only(db_path)


def test_existing_store_without_sidecars_creates_them_owner_only(tmp_path, open_store, monkeypatch):
    """An existing 0644 store with no sidecars gets sidecars at 0600 from the start of the open."""
    db_path = tmp_path / "agents.db"
    open_store(db_path).close()
    for sidecar in _sidecars(db_path):
        assert not os.path.exists(sidecar), f"{sidecar} should be gone after a clean close"
    os.chmod(db_path, WORLD_READABLE)
    seen = _record_modes_during_setup(monkeypatch, db_path)
    open_store(db_path)
    assert seen == {path: OWNER_ONLY for path in [str(db_path)] + _sidecars(db_path)}
    _assert_owner_only(db_path)


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permission bits")
def test_existing_read_only_store_is_not_made_writable_before_open(tmp_path, open_store, monkeypatch):
    """The store only removes bits before connecting, so a 0400 file stays 0400 when SQLite opens it."""
    db_path = tmp_path / "agents.db"
    open_store(db_path).close()
    os.chmod(db_path, OWNER_READ)
    seen = {}
    real_connect = sqlite3.connect

    def spy_connect(*args, **kwargs):
        """Record the store file's mode at the moment SQLite is asked to open it."""
        seen["mode"] = _mode(db_path)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(agents_store.sqlite3, "connect", spy_connect)
    try:
        open_store(db_path)
    except sqlite3.Error:
        pass
    assert seen["mode"] == OWNER_READ


def test_symlinked_store_tightens_the_real_file_and_sidecars(tmp_path, open_store):
    """A symlinked store resolves to its target, and nothing is created beside the link."""
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    target = real_dir / "agents.db"
    open_store(target)
    _make_world_readable(target)
    link = tmp_path / "agents.db"
    link.symlink_to(target)
    open_store(link)
    _assert_owner_only(target)
    assert not os.path.exists(str(link) + "-wal")
    assert not os.path.exists(str(link) + "-shm")


@pytest.mark.parametrize("existing_target", [False, True], ids=["new-target", "existing-target"])
def test_symlink_retarget_during_open_keeps_original_target_private(tmp_path, open_store, monkeypatch, existing_target):
    """Retargeting the configured link cannot separate SQLite's open from permission updates."""
    original = tmp_path / "original.db"
    replacement = tmp_path / "replacement.db"
    if existing_target:
        open_store(original).close()
        os.chmod(original, WORLD_READABLE)
    open_store(replacement).close()
    os.chmod(replacement, WORLD_READABLE)
    replacement_bytes = replacement.read_bytes()
    link = tmp_path / "agents.db"
    link.symlink_to(original)
    new_link = tmp_path / "replacement-link"
    new_link.symlink_to(replacement)
    real_connect = sqlite3.connect

    def retarget_then_connect(*args, **kwargs):
        """Atomically replace the link after path resolution, immediately before SQLite opens."""
        new_link.replace(link)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(agents_store.sqlite3, "connect", retarget_then_connect)
    store = open_store(link)

    opened_path = store.conn.execute("PRAGMA database_list").fetchone()["file"]
    assert os.path.samefile(opened_path, original)
    _assert_owner_only(original)
    assert link.resolve() == replacement
    assert _mode(replacement) == WORLD_READABLE
    assert replacement.read_bytes() == replacement_bytes
    assert all(not os.path.exists(sidecar) for sidecar in _sidecars(replacement))


def test_dangling_symlink_ends_with_an_owner_only_target_and_real_sidecars(tmp_path, open_store):
    """A symlink to a missing file still ends with an owner-only target and real sidecars."""
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    target = real_dir / "agents.db"
    link = tmp_path / "agents.db"
    link.symlink_to(target)
    assert not target.exists()
    open_store(link)
    _assert_owner_only(target)
    assert not os.path.exists(str(link) + "-wal")
    assert not os.path.exists(str(link) + "-shm")


def test_in_memory_store_creates_no_file(tmp_path, open_store, monkeypatch):
    """The in-memory database name is not treated as a path."""
    monkeypatch.chdir(tmp_path)
    store = open_store(":memory:")
    assert store.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0
    assert os.listdir(tmp_path) == []


def _refuse_chmod(monkeypatch):
    """Make chmod raise, as a filesystem that refuses permission changes would."""

    def refusing(*args, **kwargs):
        """Raise PermissionError for any permission change."""
        raise PermissionError("chmod refused")

    monkeypatch.setattr(os, "chmod", refusing)
    monkeypatch.setattr(os, "fchmod", refusing)


def test_chmod_refused_on_a_new_store_still_opens(tmp_path, open_store, monkeypatch):
    """A new store opens and works when every chmod is refused."""
    _refuse_chmod(monkeypatch)
    store = open_store(tmp_path / "agents.db")
    assert store.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0


def test_chmod_refused_on_an_existing_store_still_opens(tmp_path, open_store, monkeypatch):
    """An existing 0644 store opens when chmod is refused, and its mode is left as it was."""
    db_path = tmp_path / "agents.db"
    open_store(db_path)
    _make_world_readable(db_path)
    _refuse_chmod(monkeypatch)
    store = open_store(db_path)
    assert store.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0
    assert _mode(db_path) == WORLD_READABLE


def test_sidecars_recreated_after_a_clean_close_are_owner_only(tmp_path, open_store):
    """Coverage for sidecars that SQLite recreates after a clean close.

    This passes on the base code too, so it is not evidence of the fix.
    """
    db_path = tmp_path / "agents.db"
    first = open_store(db_path)
    first.close()
    for sidecar in _sidecars(db_path):
        assert not os.path.exists(sidecar), f"{sidecar} should be gone after a clean close"
    second = open_store(db_path)
    second.conn.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (1, 'now')")
    second.conn.commit()
    _assert_owner_only(db_path)


def test_empty_database_path_does_not_change_the_working_directory_mode(tmp_path, monkeypatch, set_umask):
    """An empty AGENTS_DB_PATH is not a path, so the working directory keeps its mode."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    os.chmod(workdir, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)
    before = _mode(workdir)
    monkeypatch.chdir(workdir)
    monkeypatch.setenv("AGENTS_DB_PATH", "")
    store = AgentsStore()
    try:
        assert store.conn.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 0
    finally:
        store.close()
    assert _mode(workdir) == before


def test_directory_database_path_is_not_chmodded(tmp_path, set_umask):
    """A directory given as the database path fails to open as before, and its mode is unchanged."""
    directory = tmp_path / "agents.db"
    directory.mkdir()
    os.chmod(directory, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)
    before = _mode(directory)
    with pytest.raises(sqlite3.Error):
        AgentsStore(db_path=str(directory))
    assert _mode(directory) == before


def test_fifo_is_not_chmodded_by_either_helper(tmp_path):
    """Neither mode helper changes a path that is not a regular file."""
    fifo = tmp_path / "agents.fifo"
    os.mkfifo(fifo, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP)
    before = _mode(fifo)
    agents_store._drop_extra_mode_bits(str(fifo))
    agents_store._make_private(str(fifo))
    assert _mode(fifo) == before


def test_bytes_database_path_opens_and_is_owner_only(tmp_path, set_umask):
    """A bytes path opens as it did before and ends with owner-only files."""
    db_path = tmp_path / "agents.db"
    store = AgentsStore(db_path=os.fsencode(db_path))
    try:
        _assert_owner_only(db_path)
    finally:
        store.close()


@pytest.mark.parametrize("helper_name", ["_drop_extra_mode_bits", "_make_private"])
def test_symlinked_sidecar_does_not_change_an_unrelated_file(tmp_path, helper_name):
    """A -wal path that is a symlink is not chmodded, so the file it points to keeps its mode."""
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_text("unrelated")
    os.chmod(unrelated, WORLD_READABLE)
    link = tmp_path / "agents.db-wal"
    link.symlink_to(unrelated)
    getattr(agents_store, helper_name)(str(link))
    assert _mode(unrelated) == WORLD_READABLE


@pytest.mark.parametrize("helper_name", ["_drop_extra_mode_bits", "_make_private"])
def test_sidecar_replaced_after_stat_does_not_redirect_chmod(tmp_path, monkeypatch, helper_name):
    """A replacement link cannot redirect chmod away from the verified regular inode."""
    sidecar = tmp_path / "agents.db-wal"
    sidecar.write_text("original")
    os.chmod(sidecar, WORLD_READABLE)
    before = sidecar.stat()
    displaced = tmp_path / "original-wal"
    unrelated = tmp_path / "unrelated.txt"
    unrelated.write_text("unrelated")
    os.chmod(unrelated, WORLD_READABLE)
    real_lstat, real_fstat = os.lstat, os.fstat
    swapped = False

    def replace_after_stat(info):
        nonlocal swapped
        if not swapped and (info.st_dev, info.st_ino) == (before.st_dev, before.st_ino):
            sidecar.rename(displaced)
            sidecar.symlink_to(unrelated)
            swapped = True
        return info

    monkeypatch.setattr(os, "lstat", lambda *args, **kwargs: replace_after_stat(real_lstat(*args, **kwargs)))
    monkeypatch.setattr(os, "fstat", lambda *args, **kwargs: replace_after_stat(real_fstat(*args, **kwargs)))
    getattr(agents_store, helper_name)(str(sidecar))

    assert swapped
    assert _mode(unrelated) == WORLD_READABLE
    assert _mode(displaced) == OWNER_ONLY


@pytest.mark.parametrize("helper_name", ["_drop_extra_mode_bits", "_make_private"])
@pytest.mark.parametrize("refused", [False, True], ids=["chmod-succeeds", "chmod-refused"])
def test_private_mode_helpers_close_opened_files(tmp_path, monkeypatch, helper_name, refused):
    """Permission helper descriptors close after both successful and refused mode changes."""
    import errno

    path = tmp_path / "agents.db-wal"
    path.write_text("original")
    opened = []
    real_open = os.open

    def record_open(*args, **kwargs):
        fd = real_open(*args, **kwargs)
        opened.append(fd)
        return fd

    monkeypatch.setattr(os, "open", record_open)
    if refused:
        _refuse_chmod(monkeypatch)
    getattr(agents_store, helper_name)(str(path))

    assert len(opened) == 1
    with pytest.raises(OSError) as error:
        os.fstat(opened[0])
    assert error.value.errno == errno.EBADF
