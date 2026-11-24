"""Opt-in call-history export. All remote database work runs outside the call loop."""

import asyncio
import logging
import os
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


logger = logging.getLogger(__name__)
DELIVERY_TIMEOUT_SECONDS = 45


class ExportUnavailable(Exception):
    """A connection, schema, or installation error applies to the whole target."""


def _record_error(exc):
    # Only fixed categories reach public status. Exception text can contain caller data.
    if isinstance(exc, (ValueError, TypeError, OverflowError, KeyError)):
        return "InvalidRecord"
    original = getattr(exc, "orig", None)
    if isinstance(original, (TypeError, ValueError, OverflowError, KeyError)):
        return "InvalidRecord"
    for kind in type(exc).__mro__:
        if kind.__module__.startswith(("sqlite3", "sqlalchemy.")) and kind.__name__ in ("DataError", "IntegrityError"):
            return kind.__name__
    return "RecordDeliveryError"


def export_enabled(env) -> bool:
    return (env.get("AAVA_EXPORT_ENABLED") or "").strip().lower() in {"true", "1", "yes"}


def export_settings(env, *, require_url=True) -> dict:
    url = (env.get("AAVA_EXPORT_DB_URL") or "").strip()
    if url or require_url:
        try:
            parsed = urlsplit(url)
            if (not re.fullmatch(r"(postgres(?:ql)?|mysql|mariadb)(?:\+[a-z0-9_]+)?", parsed.scheme)
                    or not parsed.hostname or any(c.isspace() for c in parsed.hostname)):
                raise ValueError
            if parsed.port == 0 or parsed.fragment:
                raise ValueError
        except ValueError:
            raise ValueError("Enter a PostgreSQL, MySQL or MariaDB connection URL with a host") from None
    prefix = (env.get("AAVA_EXPORT_TABLE_PREFIX") or "ava_").strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,45}", prefix):
        raise ValueError("Enter a valid export table prefix")
    transcripts = (env.get("AAVA_EXPORT_TRANSCRIPTS") or "mask").strip().lower()
    numbers = (env.get("AAVA_EXPORT_NUMBERS") or "mask").strip().lower()
    if any(policy not in ("mask", "omit", "include") for policy in (transcripts, numbers)):
        raise ValueError("Unsupported export privacy setting")
    return dict(url=url, prefix=prefix, transcripts=transcripts, numbers=numbers)


def _deliver(settings, install_path, records, turns, deletions):
    from src.core.call_export import CallExporter, get_install_id

    exporter = None
    try:
        try:
            exporter = CallExporter(install_id=get_install_id(install_path), **settings)
            exporter.ensure_schema()
        except Exception:
            raise ExportUnavailable from None
        if records:
            exporter.export(records, turns)
        if deletions:
            exporter.tombstone(deletions)
    finally:
        if exporter is not None:
            exporter.close()


async def _in_export_thread(remote_slot, deliver, *args):
    # A stalled driver must never hold the default executor (also used by call saves)
    # or prevent process shutdown. The thread owns and closes its DB connection.
    if not remote_slot.acquire(blocking=False):
        raise ExportUnavailable
    loop = asyncio.get_running_loop()
    finished = loop.create_future()

    def finish(error):
        if not finished.done():
            if error is None:
                finished.set_result(None)
            else:
                finished.set_exception(error)

    def send():
        error = None
        try:
            deliver(*args)
        except Exception as exc:
            error = exc
        finally:
            remote_slot.release()
        try:
            loop.call_soon_threadsafe(finish, error)
        except RuntimeError:
            pass  # Engine exited while the database driver was closing.

    threading.Thread(target=send, name="ava-call-export", daemon=True).start()
    try:
        await asyncio.wait_for(finished, timeout=DELIVERY_TIMEOUT_SECONDS)
    except TimeoutError:
        if finished.cancelled():
            raise ExportUnavailable from None  # Driver still occupies the only slot.
        raise


async def _send_claimed(store, claimed, send):
    """Keep shared outages retryable and count only isolated per-version failures."""
    keys = {}
    for call_id, version in claimed:
        keys.setdefault(call_id, []).append((call_id, version))
    payloads, failures = {}, {}
    for call_id, versions in keys.items():
        try:
            row, turns, latest = await store.read_export_record(call_id)
            if latest is None:
                raise ValueError
            if row is not None:
                row["record_version"] = latest
            payloads[call_id] = (row, turns, latest)
        except Exception as exc:
            failures[call_id] = (max(version for _, version in versions), _record_error(exc))

    async def transmit(ids):
        records, timing, deletions = [], {}, []
        for key in ids:
            record, turns, latest = payloads[key]
            if record is None:
                deletions.append((key, latest))
            else:
                records.append(record)
                timing[key] = turns
        await send(records, timing, deletions)

    delivered = []
    if len(payloads) > 1:
        try:
            await transmit(payloads)
            delivered.extend(payloads)
        except ExportUnavailable:
            raise  # Schema/connection setup failed before any record was handled.
        except Exception:
            pass  # The driver class alone cannot distinguish an outage from one bad row.
    if not delivered:
        for key, (_, _, version) in payloads.items():
            try:
                await transmit([key])
                delivered.append(key)
            except ExportUnavailable:
                raise
            except Exception as exc:
                failures[key] = (version, _record_error(exc))
    if not delivered:
        raise ExportUnavailable

    retrying_record = False
    for key, (version, category) in failures.items():
        quarantined = await store.fail_export_key(key, version, category)
        if not quarantined:
            retrying_record = True
    if retrying_record:
        # Leave one successful, idempotent delivery in the queue. Even across a
        # restart, the next attempt can distinguish continued per-record failure
        # from the database having gone offline since this attempt.
        delivered.pop()
    await store.ack_export([item for key in delivered for item in keys[key]])
    await store.set_export_state("last_success_at", time.time())
    return retrying_record


async def run_export_loop(store, env=None, *, deliver=_deliver, sleep=asyncio.sleep):
    env = os.environ if env is None else env
    if not export_enabled(env):
        return
    retry = 5
    remote_slot = threading.BoundedSemaphore(1)
    install_path = Path(env.get("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db").parent / "install_id"
    while True:
        delay = 5
        try:
            settings = export_settings(env)
            await store.prepare_export_policy(settings["transcripts"], settings["numbers"])
            claimed = await store.claim_export_batch()
            if claimed:
                async def send(rows, turns, deletions):
                    await _in_export_thread(remote_slot, deliver, settings, install_path, rows, turns, deletions)
                if await _send_claimed(store, claimed, send):
                    raise ExportUnavailable
                await store.set_export_state("last_error", None)
            retry = 5
        except asyncio.CancelledError:
            raise
        except Exception:
            # Driver exceptions may contain the DSN, SQL parameters or transcripts.
            try:
                await store.set_export_state("last_error_at", time.time())
                await store.set_export_state("last_error", "Export failed. Check the saved settings and database connection.")
            except Exception:
                logger.warning("Call export could not persist its retry status")
            delay, retry = retry, min(300, retry * 2)
        await sleep(delay)
