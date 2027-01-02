"""Synthetic checks for the caller PIN store. Fictional callers only; nothing here places a call."""
from concurrent.futures import ThreadPoolExecutor
import io
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys
import threading
import time
import zipfile

from fastapi import HTTPException
import pytest

from services import archive_privacy, caller_pins
from services.caller_pins import (CallerPinStore, ErasurePending, Limits, Outcome, ProfileExists,
                                  StoreUnavailable, WeakPin)

TENANT, NUMBER, PIN, OTHER = "tenant-a", "0400000000", "274916", "274917"


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture(autouse=True)
def fast_hash(monkeypatch):
    monkeypatch.setitem(caller_pins._SCRYPT, "n", 2 ** 4)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


class Rig:
    def __init__(self, root):
        self.clock, self.count = Clock(), 0
        self.db, self.vault = root / "state" / caller_pins.DB_NAME, root / "keys" / caller_pins.VAULT_NAME
        self.db.parent.mkdir()
        self.vault.parent.mkdir()
        self.saved = root / "backup"
        self.saved.mkdir()
        self.open()

    def open(self, **kwargs):
        self.store = CallerPinStore(self.db, self.vault, clock=self.clock, parallel_checks=kwargs.get("parallel", 8))
        return self.store

    def enroll(self, number=NUMBER):
        return self.store.create(TENANT, number, PIN)

    def check(self, subject, pin=PIN, attempt=None):
        self.count += 1
        return self.store.verify(TENANT, subject, "call-1", attempt or f"attempt-{self.count}", pin).outcome

    def backup(self, *paths):
        for path in paths:
            shutil.copy2(path, self.saved / path.name)

    def restore(self, *paths):
        for path in paths:
            shutil.copy2(self.saved / path.name, path)

    def states(self):
        return {item.subject: item.state for item in self.store.erasures()}


def test_result_is_bound_to_tenant_subject_call_and_attempt(rig):
    subject = rig.enroll()
    assert rig.store.find(TENANT, NUMBER) == subject and rig.store.find("tenant-b", NUMBER) is None
    result = rig.store.verify(TENANT, subject, "call-7", "attempt-7", PIN)
    assert (result.tenant, result.subject, result.call_id, result.attempt) == (TENANT, subject, "call-7", "attempt-7")
    assert result.outcome is Outcome.VERIFIED
    assert rig.store.verify("tenant-b", subject, "call-7", "attempt-8", PIN).outcome is Outcome.UNAVAILABLE
    assert not rig.store.is_current("tenant-b", subject)
    assert subject not in repr(result) and PIN not in repr(result)


def test_hidden_number_has_no_candidate(rig):
    for number in (None, "", "anonymous", "Restricted", "0400 000 000"):
        assert rig.store.find(TENANT, number) is None


def test_an_attempt_is_used_once(rig):
    subject = rig.enroll()
    assert rig.check(subject, OTHER, "one") is Outcome.WRONG
    assert rig.check(subject, PIN, "one") is Outcome.UNAVAILABLE
    assert rig.check(subject, PIN, "two") is Outcome.VERIFIED
    assert rig.check(subject, PIN, "two") is Outcome.UNAVAILABLE


@pytest.mark.parametrize("pin", ["000000", "123456", "987654", "890123", "121212", "274274", "112212", "400000"])
def test_easy_pins_are_refused(rig, pin):
    with pytest.raises(WeakPin):
        rig.store.create(TENANT, NUMBER, pin)


@pytest.mark.parametrize("pin", ["", "12345", "1234567", "27491a", "٢٧٤٩١٦", 274916, None])
def test_malformed_pin_is_refused_without_counting(rig, pin):
    subject = rig.enroll()
    for _ in range(12):
        with pytest.raises(ValueError):
            rig.check(subject, pin)
    assert rig.check(subject) is Outcome.VERIFIED


def test_five_wrong_pins_lock_for_fifteen_minutes_across_a_restart(rig):
    subject, other = rig.enroll(), rig.enroll("0400000001")
    assert [rig.check(subject, OTHER) for _ in range(5)] == [Outcome.WRONG] * 5
    rig.open()
    assert rig.check(subject) is Outcome.LOCKED
    assert rig.check(other) is Outcome.VERIFIED
    rig.clock.now += 899
    assert rig.check(subject) is Outcome.LOCKED
    rig.clock.now += 1
    assert rig.check(subject) is Outcome.VERIFIED


def test_lock_runs_from_the_last_wrong_pin(rig):
    subject = rig.enroll()
    for _ in range(5):
        rig.check(subject, OTHER)
        rig.clock.now += 200
    rig.clock.now += 899 - 200
    assert rig.check(subject) is Outcome.LOCKED
    rig.clock.now += 1
    assert rig.check(subject) is Outcome.VERIFIED


def test_correct_pin_ends_the_streak_but_not_the_window(rig):
    subject = rig.enroll()
    for _ in range(4):
        rig.check(subject, OTHER)
    assert rig.check(subject) is Outcome.VERIFIED
    assert rig.check(subject, OTHER) is Outcome.WRONG
    assert rig.check(subject) is Outcome.LOCKED


def test_ten_in_a_row_need_an_administrator(rig):
    subject = rig.enroll()
    for _ in range(10):
        assert rig.check(subject, OTHER) is Outcome.WRONG
        rig.clock.now += 100_000
    assert rig.check(subject) is Outcome.LOCKED
    assert rig.store.clear_lock(TENANT, subject)
    assert rig.check(subject) is Outcome.VERIFIED
    assert rig.store.find(TENANT, NUMBER) == subject


def test_moving_the_clock_back_does_not_unlock(rig):
    subject = rig.enroll()
    for _ in range(5):
        rig.check(subject, OTHER)
    rig.clock.now -= 500_000
    assert rig.check(subject) is Outcome.LOCKED


def test_moving_the_clock_back_after_the_cleanup_does_not_unlock(rig):
    subject = rig.enroll()
    for _ in range(5):
        rig.check(subject, OTHER)
    locked_at = rig.clock.now
    rig.clock.now += 1000
    assert rig.check(subject) is Outcome.VERIFIED
    rig.clock.now = locked_at + 90_000
    assert rig.check(subject) is Outcome.VERIFIED
    rig.clock.now = locked_at + 10
    assert rig.check(subject) is Outcome.LOCKED


def test_limits_are_validated_and_survive_restart_and_recovery(rig):
    subject = rig.enroll()
    rig.store.set_limits(Limits(attempts=2, streak=3))
    rig.open()
    assert [rig.check(subject, OTHER) for _ in range(3)] == [Outcome.WRONG, Outcome.WRONG, Outcome.LOCKED]
    assert rig.store.recover(vault_restored=False) and rig.store.limits() == Limits(attempts=2, streak=3)
    for bad in ({"attempts": 0}, {"attempts": True}, {"window_seconds": 1}, {"lock_seconds": 0}, {"streak": 4}):
        with pytest.raises(ValueError):
            Limits(**bad)


def test_parallel_guesses_get_no_free_attempts(rig, monkeypatch):
    subject = rig.enroll()
    gate, real = threading.Barrier(5, timeout=20), caller_pins._digest

    def together(*args):
        gate.wait()
        return real(*args)

    monkeypatch.setattr(caller_pins, "_digest", together)
    with ThreadPoolExecutor(8) as pool:
        outcomes = list(pool.map(lambda n: rig.store.verify(TENANT, subject, "c", f"p{n}", OTHER).outcome, range(8)))
    assert outcomes.count(Outcome.WRONG) == 5 and outcomes.count(Outcome.LOCKED) == 3


def test_busy_check_is_not_counted(rig, monkeypatch):
    subject = rig.enroll()
    rig.open(parallel=1)
    entered, release, real = threading.Event(), threading.Event(), caller_pins._digest

    def slow(*args):
        entered.set()
        assert release.wait(20)
        return real(*args)

    monkeypatch.setattr(caller_pins, "_digest", slow)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(rig.check, subject)
        assert entered.wait(20)
        assert [rig.store.verify(TENANT, subject, "c", f"b{n}", OTHER).outcome for n in range(12)] \
            == [Outcome.UNAVAILABLE] * 12
        with pytest.raises(StoreUnavailable):
            rig.enroll("0400000001")
        release.set()
        assert first.result() is Outcome.VERIFIED
    assert rig.check(subject) is Outcome.VERIFIED


def test_crash_during_the_check_still_counts(rig, monkeypatch):
    subject = rig.enroll()
    with monkeypatch.context() as patch:
        patch.setattr(caller_pins, "_digest", lambda *args: (_ for _ in ()).throw(KeyboardInterrupt))
        for _ in range(5):
            with pytest.raises(KeyboardInterrupt):
                rig.check(subject)
    rig.open()
    assert rig.check(subject) is Outcome.LOCKED


@pytest.mark.parametrize("change", ["reset", "recover"])
def test_reset_during_a_check_wins(rig, monkeypatch, change):
    subject, real = rig.enroll(), caller_pins._digest

    def interrupted(*args):
        if change == "reset":
            assert rig.store.reset(TENANT, subject, confirm_erase=True)
        else:
            assert rig.store.recover(vault_restored=False)
        return real(*args)

    monkeypatch.setattr(caller_pins, "_digest", interrupted)
    assert rig.check(subject) is Outcome.UNAVAILABLE
    assert not rig.store.is_current(TENANT, subject)


def test_recovery_during_enrollment_stores_nothing(rig, monkeypatch):
    real = caller_pins._digest
    monkeypatch.setattr(caller_pins, "_digest", lambda *args: (rig.store.recover(vault_restored=False), real(*args))[1])
    with pytest.raises(StoreUnavailable):
        rig.enroll()
    assert rig.store.find(TENANT, NUMBER) is None


def test_reset_retires_at_once_and_reenrollment_waits_for_the_block(rig):
    old = rig.enroll()
    with pytest.raises(ProfileExists):
        rig.enroll()
    with pytest.raises(ValueError):
        rig.store.reset(TENANT, old, confirm_erase=False)
    assert rig.store.is_current(TENANT, old)
    assert rig.store.reset(TENANT, old, confirm_erase=True) and not rig.store.reset(TENANT, old, confirm_erase=True)
    assert not rig.store.is_current(TENANT, old) and rig.store.find(TENANT, NUMBER) is None
    assert rig.check(old) is Outcome.UNAVAILABLE
    with pytest.raises(ErasurePending):
        rig.enroll()
    assert not rig.store.erased(TENANT, old), "deletion cannot be confirmed before the scope is blocked"
    assert rig.store.scope_blocked(TENANT, old) and not rig.store.scope_blocked(TENANT, old)
    new = rig.enroll()
    assert new != old and rig.check(new) is Outcome.VERIFIED and rig.states() == {old: "blocked"}
    assert not rig.store.reset(TENANT, old, confirm_erase=True), "a stale screen cannot reset the new profile"
    assert rig.store.is_current(TENANT, new)


def test_failed_erasure_stays_visible_until_confirmed(rig):
    subject = rig.enroll()
    assert not rig.store.erasure_failed(TENANT, subject, "timeout"), "an active subject has no erasure"
    rig.store.reset(TENANT, subject, confirm_erase=True)
    rig.store.scope_blocked(TENANT, subject)
    assert rig.store.erasure_failed(TENANT, subject, "provider_timeout")
    with pytest.raises(ValueError):
        rig.store.erasure_failed(TENANT, subject, "Failed for 0400000000")
    rig.open()
    [item] = rig.store.erasures()
    assert (item.state, item.failures, item.last_error) == ("blocked", 1, "provider_timeout")
    assert rig.store.erased(TENANT, subject) and rig.store.erasures() == []


@pytest.mark.parametrize("change", ["reset", "wrong_pin"])
def test_restoring_an_older_store_blocks_until_recovery(rig, change):
    subject = rig.enroll()
    rig.backup(rig.db)
    if change == "reset":
        rig.store.reset(TENANT, subject, confirm_erase=True)
    else:
        rig.check(subject, OTHER)
    rig.restore(rig.db)
    rig.open()
    for call in (lambda: rig.store.find(TENANT, NUMBER), lambda: rig.store.is_current(TENANT, subject), rig.enroll):
        with pytest.raises(StoreUnavailable):
            call()
    assert rig.check(subject) is Outcome.UNAVAILABLE
    assert rig.store.recover(vault_restored=False)
    assert not rig.store.is_current(TENANT, subject) and rig.states() == {subject: "queued"}


def test_recovery_finds_subjects_created_after_the_backup(rig):
    before = rig.enroll()
    rig.backup(rig.db)
    after = rig.enroll("0400000001")
    rig.restore(rig.db)
    assert rig.store.recover(vault_restored=False)
    assert rig.states() == {before: "queued", after: "queued"}
    with pytest.raises(ErasurePending):
        rig.enroll("0400000001")


def test_the_same_backup_is_detected_again_after_recovery(rig):
    subject = rig.enroll()
    rig.backup(rig.db)
    rig.check(subject)
    for _ in range(2):
        rig.restore(rig.db)
        assert rig.check(subject) is Outcome.UNAVAILABLE
        assert rig.store.recover(vault_restored=False)


@pytest.mark.parametrize("loss", ["older", "missing", "empty"])
def test_lost_vault_stays_blocked_until_unlisted_data_is_confirmed_erased(rig, loss):
    subject = rig.enroll()
    rig.backup(rig.vault)
    rig.store.reset(TENANT, subject, confirm_erase=True)
    rig.store.scope_blocked(TENANT, subject)
    current = rig.enroll()
    if loss == "older":
        rig.restore(rig.vault)
    else:
        rig.vault.unlink()
        if loss == "empty":
            rig.vault.touch()
    rig.open()
    assert rig.check(current) is Outcome.UNAVAILABLE
    assert rig.store.recover(vault_restored=False) is False and rig.store.recover(vault_restored=False) is False
    with pytest.raises(StoreUnavailable):
        rig.enroll("0400000002")
    assert rig.states()[current] == "queued"
    for known in rig.states():
        assert rig.store.scope_blocked(TENANT, known) and rig.store.erased(TENANT, known)
    rig.store.confirm_unlisted_erased()
    assert rig.check(rig.enroll()) is Outcome.VERIFIED


def test_missing_store_is_not_replaced_by_an_empty_one(rig):
    subject = rig.enroll()
    rig.db.unlink()
    rig.open()
    with pytest.raises(StoreUnavailable):
        rig.store.find(TENANT, NUMBER)
    assert not rig.db.exists()
    assert rig.store.recover(vault_restored=False) and rig.states() == {subject: "queued"}


@pytest.mark.parametrize("admin_file", ["same moment", "missing"])
def test_restored_vault_stays_blocked_when_the_administrator_says_so(rig, admin_file):
    before = rig.enroll()
    rig.backup(rig.db, rig.vault)
    rig.enroll("0400000001")
    rig.restore(rig.vault)
    rig.restore(rig.db) if admin_file == "same moment" else rig.db.unlink()
    rig.open()
    with pytest.raises(TypeError):
        rig.store.recover()
    assert rig.store.recover(vault_restored=True) is False
    assert rig.states() == {before: "queued"}
    with pytest.raises(StoreUnavailable):
        rig.enroll("0400000001")


@pytest.mark.parametrize("finished", [False, True])
def test_old_store_with_a_current_revision_cannot_revive_a_subject(rig, finished):
    """A leftover journal beside a restored file can bring the current revision back."""
    subject = rig.enroll()
    rig.backup(rig.db)
    rig.store.reset(TENANT, subject, confirm_erase=True)
    if finished:
        assert rig.store.scope_blocked(TENANT, subject) and rig.store.erased(TENANT, subject)
    with sqlite3.connect(rig.vault) as db:
        [revision] = db.execute("SELECT revision FROM meta").fetchone()
    rig.restore(rig.db)
    with sqlite3.connect(rig.db) as db:
        db.execute("UPDATE meta SET revision=?", (revision,))
    assert not rig.store.is_current(TENANT, subject)
    assert rig.check(subject) is Outcome.UNAVAILABLE


def test_copy_from_before_a_recovery_never_matches_again(rig):
    subject = rig.enroll()
    rig.backup(rig.db)
    rig.store.recover(vault_restored=False)
    with sqlite3.connect(rig.vault) as db:
        [revision] = db.execute("SELECT revision FROM meta").fetchone()
    rig.restore(rig.db)
    with sqlite3.connect(rig.db) as db:
        db.execute("UPDATE meta SET revision=?", (revision,))
    with pytest.raises(StoreUnavailable):
        rig.store.is_current(TENANT, subject)


def test_long_lock_outlives_the_attempt_cleanup(rig):
    subject = rig.enroll()
    rig.store.set_limits(Limits(attempts=2, window_seconds=86400, lock_seconds=86400))
    rig.check(subject, OTHER)
    rig.check(subject)
    rig.clock.now += 86000
    assert rig.check(subject, OTHER) is Outcome.WRONG
    rig.clock.now += 86399
    assert rig.check(subject) is Outcome.LOCKED
    rig.clock.now += 1
    assert rig.check(subject) is Outcome.VERIFIED


def test_old_attempts_are_removed(rig):
    subject = rig.enroll()
    for _ in range(3):
        rig.check(subject)
    rig.clock.now += 86401
    rig.check(subject)
    with sqlite3.connect(rig.db) as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone() == (1,)


def test_blocked_scope_forgets_the_caller_number(rig):
    subject = rig.enroll()
    rig.store.reset(TENANT, subject, confirm_erase=True)
    assert NUMBER.encode() in rig.vault.read_bytes()
    rig.store.scope_blocked(TENANT, subject)
    assert NUMBER.encode() not in rig.vault.read_bytes() + rig.db.read_bytes()


def test_both_files_use_the_settings_that_make_commits_atomic(rig):
    db = rig.store._open()
    try:
        for name in ("main", "vault"):
            assert [db.execute(f"PRAGMA {name}.{setting}").fetchone()[0]
                    for setting in ("journal_mode", "synchronous", "secure_delete")] == ["delete", 3, 1]
    finally:
        db.close()


def test_killed_process_keeps_both_files_in_step(rig):
    script = """
import sys
from services import caller_pins
caller_pins._SCRYPT["n"] = 16
store = caller_pins.CallerPinStore(sys.argv[1], sys.argv[2])
for n in range(int(sys.argv[3]), 10**9):
    print(store.create("tenant-a", "05%08d" % n, "274916"), flush=True)
"""
    env = {**os.environ, "PYTHONPATH": str(Path(caller_pins.__file__).parents[1])}
    for run in range(6):
        with subprocess.Popen([sys.executable, "-c", script, rig.db, rig.vault, str(run * 10 ** 6)],
                              stdout=subprocess.PIPE, text=True, env=env) as child:
            saved = [child.stdout.readline().strip()]
            time.sleep(0.02 + run * 0.007)
            child.kill()
            saved += child.stdout.read().split("\n")[:-1]
        assert saved[0] and all(rig.store.is_current(TENANT, subject) for subject in saved)
        with sqlite3.connect(rig.db) as db, sqlite3.connect(rig.vault) as vault:
            query = "SELECT subject FROM {} ORDER BY subject"
            assert db.execute(query.format("profiles")).fetchall() == vault.execute(query.format("subjects")).fetchall()


def test_failed_transaction_changes_neither_file(rig):
    subject = rig.enroll()
    with sqlite3.connect(rig.vault) as db:
        db.execute("CREATE TRIGGER fail BEFORE UPDATE ON subjects BEGIN SELECT RAISE(ABORT,'synthetic'); END")
    with pytest.raises(StoreUnavailable):
        rig.store.reset(TENANT, subject, confirm_erase=True)
    assert rig.store.is_current(TENANT, subject) and rig.check(subject) is Outcome.VERIFIED


def test_two_openers_share_one_new_store(tmp_path):
    for name in ("state", "keys"):
        (tmp_path / name).mkdir()
    paths = tmp_path / "state" / caller_pins.DB_NAME, tmp_path / "keys" / caller_pins.VAULT_NAME
    with ThreadPoolExecutor(4) as pool:
        stores = list(pool.map(lambda _: CallerPinStore(*paths), range(4)))
    subject = stores[0].create(TENANT, NUMBER, PIN)
    assert all(store.is_current(TENANT, subject) for store in stores)


def test_files_are_private_separate_and_hold_no_pin(rig, tmp_path):
    rig.enroll()
    for path in (rig.db, rig.vault):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and PIN.encode() not in path.read_bytes()
    with sqlite3.connect(rig.vault) as db:
        [key] = db.execute("SELECT key FROM meta").fetchone()
    assert key not in rig.db.read_bytes()
    with pytest.raises(ValueError):
        CallerPinStore(rig.db, rig.db.parent / "keys" / caller_pins.VAULT_NAME)


@pytest.mark.parametrize("name", ["db", "vault"])
def test_ordinary_open_makes_a_copied_file_private_before_reading_it(rig, monkeypatch, name):
    subject, path = rig.enroll(), getattr(rig, name)
    path.chmod(0o644)
    connect, modes = sqlite3.connect, []

    def spy(*args, **kwargs):
        modes.extend(stat.S_IMODE(item.stat().st_mode) for item in (rig.db, rig.vault))
        return connect(*args, **kwargs)

    monkeypatch.setattr(caller_pins.sqlite3, "connect", spy)
    assert rig.open().is_current(TENANT, subject)
    assert modes == [0o600, 0o600]


@pytest.mark.parametrize("name", ["db", "vault"])
def test_file_that_cannot_be_made_private_is_not_read(rig, monkeypatch, name):
    subject, path = rig.enroll(), getattr(rig, name)
    path.chmod(0o644)

    def refuse(*args, **kwargs):
        raise PermissionError

    monkeypatch.setattr("services.sqlite_files.os.chmod", refuse)
    with pytest.raises(StoreUnavailable):
        rig.open().is_current(TENANT, subject)


def test_vault_is_refused_anywhere_in_the_admin_state_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        CallerPinStore(tmp_path / "pins" / caller_pins.DB_NAME, tmp_path / "keys" / caller_pins.VAULT_NAME)


def test_files_must_keep_the_names_that_downloads_refuse(tmp_path):
    with pytest.raises(ValueError):
        CallerPinStore(tmp_path / "state" / caller_pins.DB_NAME, tmp_path / "keys" / "secrets.sqlite")
    with pytest.raises(ValueError):
        CallerPinStore(tmp_path / "state" / "pins.db", tmp_path / "keys" / caller_pins.VAULT_NAME)


def test_downloads_refuse_pin_files_and_links_to_them(rig, tmp_path):
    link = tmp_path / "ai-agent.yaml"
    link.symlink_to(rig.vault)
    for source in (rig.db, link):
        with pytest.raises(HTTPException):
            archive_privacy.allowed_source(source)
    for member in ("operator/caller-pins.db", "caller-pins-vault.db-journal"):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(member, "synthetic")
        with zipfile.ZipFile(buffer) as archive, pytest.raises(HTTPException):
            archive_privacy.check_members(archive)
