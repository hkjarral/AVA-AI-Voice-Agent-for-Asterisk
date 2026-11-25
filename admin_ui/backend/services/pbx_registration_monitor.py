"""One installation-wide sample of outbound PJSIP registrations per minute."""

import asyncio
import logging
import secrets
import sqlite3
import time

from services import alerts, pbx_commands

INTERVAL = 60
MAX_AGE = 75
# A socket-owner probe and a fixed read each have a 60-second launcher deadline.
LEASE = 150


def _table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS registration_poll (
        id INTEGER PRIMARY KEY CHECK(id=1), holder TEXT, lease_until REAL NOT NULL,
        next_at REAL NOT NULL, sample TEXT
    )""")
    db.execute("INSERT OR IGNORE INTO registration_poll VALUES(1,NULL,0,0,NULL)")


def claim(now):
    with alerts._db() as db:
        _table(db)
        holder = secrets.token_hex(16)
        changed = db.execute(
            """UPDATE registration_poll SET holder=?, lease_until=?, next_at=?
               WHERE id=1 AND next_at<=? AND (holder IS NULL OR lease_until<=?)""",
            (holder, now + LEASE, now + INTERVAL, now, now),
        )
        return holder if changed.rowcount else None


def publish(holder, sample, now):
    with alerts._db() as db:
        changed = db.execute(
            """UPDATE registration_poll SET holder=NULL, lease_until=0, sample=?
               WHERE id=1 AND holder=? AND lease_until>?""", (sample.model_dump_json(), holder, now),
        )
        return bool(changed.rowcount)


def observations(key, now):
    from services import chat_alert_conditions as rules
    from services import chat_alert_sources as sources
    from services.chat_report_events import _reader

    if not pbx_commands.registration_reads_enabled():
        return ()
    try:
        with _reader(alerts._path()) as db:
            if db is None:
                return ()
            row = db.execute("SELECT sample FROM registration_poll WHERE id=1").fetchone()
        if not row or not row[0]:
            return ()
        sample = pbx_commands.RegistrationObservation.model_validate_json(row[0])
    except (sqlite3.Error, OSError, ValueError):
        return ()
    if sample.coverage != "known" or not now - MAX_AGE <= sample.observed_at <= now:
        return ()
    states = {"registered": "good", "unregistered": "bad", "rejected": "bad", "stopped": "unknown"}
    return tuple(
        sources.Observation(rules.Line(
            subject=sources.reference(key, "trunk", registration.registration_id),
            observed_at=sample.observed_at, known=True, state=states[registration.status],
            source="registration",
        ), "pjsip_registration")
        for registration in sample.registrations
    )


async def poll(*, now=None):
    from services import chat_alert_settings
    try:
        policy = await asyncio.to_thread(chat_alert_settings.read)
    except (chat_alert_settings.Unavailable, OSError, ValueError):
        return
    if not (policy["registration_reads"] and policy["enabled"]["phone_line_down"]):
        return
    stamp = now if now is not None else time.time()
    holder = await asyncio.to_thread(claim, stamp)
    if holder:
        sample = await pbx_commands.monitor_registrations()
        await asyncio.to_thread(publish, holder, sample, now if now is not None else time.time())


async def periodic():
    while True:
        try:
            await poll()
        except (sqlite3.Error, OSError, ValueError):
            logging.getLogger(__name__).warning("The registration monitor could not store an observation.")
        await asyncio.sleep(INTERVAL)
