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

    exporter = CallExporter(install_id=get_install_id(install_path), **settings)
    try:
        exporter.ensure_schema()
        if records:
            exporter.export(records, turns)
        if deletions:
            exporter.tombstone(deletions)
    finally:
        exporter.close()


async def _in_export_thread(deliver, *args):
    # A stalled driver must never hold the default executor (also used by call saves)
    # or prevent process shutdown. The thread owns and closes its DB connection.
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
        try:
            loop.call_soon_threadsafe(finish, error)
        except RuntimeError:
            pass  # Engine exited while the database driver was closing.

    threading.Thread(target=send, name="ava-call-export", daemon=True).start()
    await finished


async def run_export_loop(store, env=None, *, deliver=_deliver, sleep=asyncio.sleep):
    env = os.environ if env is None else env
    if not export_enabled(env):
        return
    retry = 5
    install_path = Path(env.get("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db").parent / "install_id"
    while True:
        delay = 5
        try:
            settings = export_settings(env)
            await store.prepare_export_policy(settings["transcripts"], settings["numbers"])
            claimed = await store.claim_export_batch()
            if claimed:
                records, turns, deletions = [], {}, []
                for call_id in dict.fromkeys(key for key, _ in claimed):
                    record, timing, version = await store.read_export_record(call_id)
                    if version is None:
                        raise ValueError("Export key has no current version")
                    if record is None:
                        deletions.append((call_id, version))
                    else:
                        record["record_version"] = version
                        records.append(record)
                        turns[call_id] = timing
                await _in_export_thread(deliver, settings, install_path, records, turns, deletions)
                await store.ack_export(claimed)
                await store.set_export_state("last_success_at", time.time())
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
