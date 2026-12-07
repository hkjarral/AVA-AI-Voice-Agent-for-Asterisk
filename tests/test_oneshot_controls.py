import sqlite3
from datetime import datetime, timezone

import pytest

from src.core import oneshot_controls as controls


@pytest.fixture
def db():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    controls.create_tables(connection, timezone_name="America/Los_Angeles")
    connection.execute("UPDATE chat_calling_settings SET outbound_agent_slug='outbound'")
    yield connection
    connection.close()


def configured(db):
    db.execute("UPDATE chat_calling_settings SET window_start='09:00',window_end='17:00'")


def test_unconfigured_hours_refuse_without_charge(db):
    with pytest.raises(controls.CallingRefused, match="1\\."):
        controls.check_in(db, "operator", "+15551234567", datetime(2026, 11, 24, 18, tzinfo=timezone.utc))
    assert db.execute("SELECT count(*) FROM chat_calling_usage").fetchone()[0] == 0


def test_dnc_format_variants_fail_closed(db):
    configured(db)
    db.execute("INSERT INTO chat_calling_dnc VALUES(?,?)", (controls.number_key("+1 (555) 123-4567"), "2026-11-24"))
    with pytest.raises(controls.CallingRefused, match="do-not-call"):
        controls.check_in(db, "operator", "15551234567", datetime(2026, 11, 24, 18, tzinfo=timezone.utc))
    db.execute("DROP TABLE chat_calling_dnc")
    with pytest.raises(controls.CallingRefused, match="unavailable"):
        controls.check_in(db, "operator", "+15551234567", datetime(2026, 11, 24, 18, tzinfo=timezone.utc))


def test_cap_charges_per_account_in_callers_transaction(db):
    configured(db)
    db.commit()
    db.execute("BEGIN IMMEDIATE")
    instant = datetime(2026, 11, 24, 18, tzinfo=timezone.utc)
    for _ in range(5):
        result = controls.check_in(db, "one", "+15551234567", instant)
        assert result["ring_timeout_seconds"] == 25 and result["connected_cap_seconds"] == 180
    with pytest.raises(controls.CallingRefused, match="daily"):
        controls.check_in(db, "one", "+15551234567", instant)
    controls.check_in(db, "two", "+15551234567", instant)
    db.rollback()
    assert db.execute("SELECT count(*) FROM chat_calling_usage").fetchone()[0] == 0


def test_hours_and_local_day_follow_configured_zone(db):
    configured(db)
    with pytest.raises(controls.CallingRefused, match="hours"):
        controls.check_in(db, "one", "+15551234567", datetime(2026, 11, 24, 16, tzinfo=timezone.utc))
    controls.check_in(db, "one", "+15551234567", datetime(2026, 11, 24, 18, tzinfo=timezone.utc))
    assert db.execute("SELECT day FROM chat_calling_usage").fetchone()[0] == "2026-11-24"


@pytest.mark.parametrize("value", ["SIP:123", "123;hangup", "*123", "#123", "+123@pbx", "123\n456"])
def test_numbers_reject_dial_strings(value):
    with pytest.raises(ValueError):
        controls.number_key(value)


def test_admission_requires_existing_transaction(db):
    configured(db)
    db.commit()
    with pytest.raises(controls.CallingRefused, match="unavailable"):
        controls.check_in(db, "one", "+15551234567", datetime(2026, 11, 24, 18, tzinfo=timezone.utc))
    assert not db.in_transaction


def test_frozen_agent_cannot_change_before_admission(db):
    configured(db)
    with pytest.raises(controls.CallingRefused, match="changed"):
        controls.check_in(db, "one", "+15551234567", datetime(2026, 11, 24, 18, tzinfo=timezone.utc), expected_agent_slug="other")


def test_dnc_ten_eleven_and_plus_one_numbers_are_equal():
    assert controls.number_key("(555) 123-4567") == controls.number_key("15551234567") == controls.number_key("+15551234567")


def test_missing_dnc_is_never_silently_reinitialized(db):
    db.execute("DROP TABLE chat_calling_dnc")
    with pytest.raises(controls.CallingRefused, match="incomplete"):
        controls.create_tables(db)


def test_competing_accounts_admissions_respect_single_daily_charge(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    path = tmp_path / "calling.db"
    with sqlite3.connect(path) as seed:
        controls.create_tables(seed)
        seed.execute("UPDATE chat_calling_settings SET window_start='09:00',window_end='17:00',daily_cap=1,outbound_agent_slug='outbound'")
    def admit(_):
        with sqlite3.connect(path, timeout=2) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                controls.check_in(connection, "operator", "15551234567", datetime(2026, 11, 24, 12, tzinfo=timezone.utc))
                return True
            except controls.CallingRefused:
                return False
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(admit, range(2))) == [False, True]


def test_repeated_local_hour_shares_the_daily_cap(db):
    db.execute("UPDATE chat_calling_settings SET window_start='01:00',window_end='02:00',daily_cap=1")
    # Both instants are 01:30 on the same Los Angeles date at fall-back.
    first, second = (datetime(2026, 11, 1, hour, 30, tzinfo=timezone.utc) for hour in (8, 9))
    controls.check_in(db, "operator", "2025550113", first)
    with pytest.raises(controls.CallingRefused, match="daily"):
        controls.check_in(db, "operator", "2025550113", second)


def test_overnight_window_uses_local_midnight_and_skips_nonexistent_hour(db):
    db.execute("UPDATE chat_calling_settings SET window_start='23:00',window_end='03:00',daily_cap=1")
    # March 8 jumps from 01:59 to 03:00. The end of the window is exclusive.
    for hour in (7, 8):
        controls.check_in(db, "operator", "2025550113", datetime(2026, 3, 8, hour, 30, tzinfo=timezone.utc))
    with pytest.raises(controls.CallingRefused, match="hours"):
        controls.check_in(db, "operator", "2025550113", datetime(2026, 3, 8, 10, tzinfo=timezone.utc))
    assert [tuple(row) for row in db.execute("SELECT day,used FROM chat_calling_usage ORDER BY day")] == [
        ("2026-03-07", 1), ("2026-03-08", 1),
    ]
