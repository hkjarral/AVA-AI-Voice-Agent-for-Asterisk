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
    # Only public, fixed class names reach local status. Connectivity, target
    # schema, and unknown failures retain the entire batch for a later retry.
    if isinstance(exc, (ValueError, TypeError, OverflowError, KeyError)):
        return "InvalidRecord"
    original = getattr(exc, "orig", None)
    if isinstance(original, (TypeError, ValueError, OverflowError, KeyError)):
        return "InvalidRecord"
    for kind in type(exc).__mro__:
        if kind.__module__.startswith(("sqlite3", "sqlalchemy.")) and kind.__name__ in ("DataError", "IntegrityError"):
            return kind.__name__
    return None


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
        raise TimeoutError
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
    await asyncio.wait_for(finished, timeout=DELIVERY_TIMEOUT_SECONDS)


async def _send_claimed(store, claimed, send):
    """Use one transaction for a healthy batch. Split only record-specific failures."""
    keys = {}
    for call_id, version in claimed:
        keys.setdefault(call_id, []).append((call_id, version))
    payloads = {}
    failed = False
    for call_id, versions in keys.items():
        version = versions[-1][1]
        try:
            row, turns, latest = await store.read_export_record(call_id)
            if latest is None:
                raise ValueError
            version = latest
            if row is not None:
                row["record_version"] = latest
            payloads[call_id] = (row, turns, latest)
        except Exception as exc:
            category = _record_error(exc)
            if not category:
                raise
            await store.fail_export_key(call_id, version, category)
            failed = True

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
        await store.ack_export([item for key in ids for item in keys[key]])
        await store.set_export_state("last_success_at", time.time())

    if len(payloads) > 1:
        try:
            await transmit(payloads)
            return failed
        except Exception as exc:
            if not _record_error(exc):
                raise
    for call_id in payloads:
        try:
            await transmit([call_id])
        except Exception as exc:
            category = _record_error(exc)
            if not category:
                raise
            await store.fail_export_key(call_id, payloads[call_id][2], category)
            failed = True
    return failed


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
