"""One durable originate right and an exact answered Local-primary admission.

Normal caller startup owns media, provider instances, history and cleanup.
Only this call receives frozen text; the stored Agent is never edited.
"""

import asyncio
import json
import os
import re
import time

from ..logging_config import get_logger

logger = get_logger(__name__)
_ID = re.compile(r"[a-f0-9]{32}\Z")
_PHONE = re.compile(r"\+?[0-9]{1,15}\Z")


def variables(bound):
    return {
        "AAVA_ONESHOT": "1",
        "AAVA_OUTBOUND": "1",
        "AI_AGENT": bound["agent_slug"],
        "AAVA_LEAD_ID": bound["job_id"],
        "AAVA_ATTEMPT_ID": bound["attempt_id"],
        "AAVA_OUTBOUND_PHONE": bound["canonical_number"],
        "AAVA_CUSTOM_VARS_JSON": bound["custom_vars_json"],
        "CHANNEL(accountcode)": bound["accountcode"],
    }


def text_overrides(engine, call_id):
    bound = getattr(engine, "_oneshot_overrides", {}).get(call_id)
    return (
        {"greeting": bound["greeting"], "prompt": bound.get("effective_prompt", bound["prompt"])}
        if bound
        else {}
    )


async def _finish(engine, attempt, outcome, channel_id=None):
    from . import oneshot_jobs

    try:
        await asyncio.to_thread(oneshot_jobs.finish, attempt, outcome, channel_id=channel_id)
    except Exception:
        engine.__dict__.setdefault("_oneshot_terminal_pending", {})[attempt] = (outcome, channel_id)


async def expire(engine, attempt):
    # Absolute PBX timeout remains in force if Core crashes or transfer removes
    # the session. This independent timer also enforces the cap while Core runs.
    try:
        engine.__dict__.setdefault("_oneshot_outcomes", {})[attempt] = "timeout"
        confirmed = await asyncio.wait_for(engine.ari_client.hangup_channel(attempt), timeout=3)
        if confirmed is True:
            await _finish(engine, attempt, "timeout", channel_id=attempt)
        await engine._cleanup_call(attempt, force_caller_hangup=True)
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.warning("One-shot cap could not confirm release", attempt_id=attempt)


def _schedule_cap(engine, attempt, seconds):
    caps = engine.__dict__.setdefault("_oneshot_caps", {})
    previous = caps.pop(attempt, None)
    if previous and previous is not asyncio.current_task():
        previous.cancel()

    async def cap():
        await asyncio.sleep(seconds)
        await expire(engine, attempt)

    task = asyncio.create_task(cap(), name="oneshot-duration-cap")
    caps[attempt] = task


async def poll_once(engine):
    from . import oneshot_jobs

    pending_terminals = getattr(engine, "_oneshot_terminal_pending", {})
    for attempt, (outcome, channel) in list(pending_terminals.items())[:32]:
        try:
            await asyncio.to_thread(oneshot_jobs.finish, attempt, outcome, channel_id=channel)
        except Exception:
            continue
        pending_terminals.pop(attempt, None)
    await asyncio.to_thread(oneshot_jobs.reconcile)
    await reconcile_runtime(engine)
    pending = await asyncio.to_thread(oneshot_jobs.pending_dispatches, limit=8)
    caller = _caller_id(engine)
    if caller is None or getattr(engine, "_tool_generation", None) is None:
        return
    for row in pending:
        attempt = row.get("attempt_id")
        if not isinstance(attempt, str) or not _ID.fullmatch(attempt):
            continue
        bound = await asyncio.to_thread(oneshot_jobs.claim_dispatch, attempt)
        if not bound:
            continue
        # Claim commits the originate right before this sole network operation.
        # A crash or lost HTTP response can never return it to the pending set.
        try:
            if (
                bound["attempt_id"] != attempt
                or not _ID.fullmatch(bound["job_id"])
                or not _PHONE.fullmatch(bound["canonical_number"])
            ):
                raise ValueError("Invalid durable originate binding")
            engine.__dict__.setdefault("_oneshot_originated", {})[attempt] = bound
            ring = int(bound["ring_timeout_seconds"])
            maximum = int(bound["max_duration_seconds"])
            values = variables(bound)
            values["TIMEOUT(absolute)"] = str(ring + maximum)
            inherited = {"__" + key: value for key, value in values.items() if "(" not in key}
            if not await asyncio.to_thread(oneshot_jobs.can_originate, attempt):
                await asyncio.to_thread(oneshot_jobs.mark_unknown, attempt)
                continue
            response = await asyncio.wait_for(
                engine.ari_client.send_command(
                    "POST",
                    "channels",
                    params={
                        "endpoint": f'Local/{bound["canonical_number"]}@from-internal/n',
                        "app": engine.config.asterisk.app_name,
                        "appArgs": "oneshot," + attempt,
                        "channelId": attempt,
                        "timeout": str(ring),
                        "callerId": caller,
                    },
                    data={"variables": {**values, **inherited}},
                    private=True,
                ),
                timeout=5,
            )
            if not isinstance(response, dict) or response.get("id") != attempt:
                await asyncio.to_thread(oneshot_jobs.mark_unknown, attempt)
                continue
            await asyncio.to_thread(oneshot_jobs.mark_running, attempt)
            if attempt not in getattr(engine, "_oneshot_overrides", {}):
                _schedule_cap(engine, attempt, ring + maximum)
        except asyncio.CancelledError:
            await asyncio.to_thread(oneshot_jobs.mark_unknown, attempt)
            raise
        except Exception:
            # Even an HTTP failure may follow PBX acceptance. No blind retry.
            await asyncio.to_thread(oneshot_jobs.mark_unknown, attempt)


async def run(engine):
    while True:
        try:
            await poll_once(engine)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("One-shot dispatch observation unavailable")
        await asyncio.sleep(1)


async def start_oneshot(engine, channel, args):
    from . import oneshot_jobs

    channel_id = str(channel.get("id") or "")
    starting = engine.__dict__.setdefault("_oneshot_starting", set())
    if channel_id in starting or channel_id in engine._seen_caller_stasis_channels:
        return
    starting.add(channel_id)
    admitted = False
    try:
        match = re.fullmatch(
            r"Local/(\+?[0-9]{1,15})@from-internal-[0-9a-f]+;1", str(channel.get("name") or "")
        )
        if (
            not _ID.fullmatch(channel_id)
            or args != ["oneshot", channel_id]
            or not match
            or channel.get("state") != "Up"
            or not _ID.fullmatch(str(channel.get("accountcode") or ""))
            or channel_id in getattr(engine, "pending_local_channels", {})
            or channel_id in getattr(engine, "_seen_aux_channels", set())
        ):
            raise ValueError("Invalid answered primary identity")

        async def read():
            values = {}
            for key in (
                "AAVA_ONESHOT",
                "AAVA_OUTBOUND",
                "AI_AGENT",
                "AAVA_LEAD_ID",
                "AAVA_ATTEMPT_ID",
                "AAVA_OUTBOUND_PHONE",
                "AAVA_CUSTOM_VARS_JSON",
                "CHANNEL(accountcode)",
            ):
                response = await engine.ari_client.send_command(
                    "GET",
                    f"channels/{channel_id}/variable",
                    params={"variable": key},
                    tolerate_statuses=[404],
                )
                values[key] = response.get("value") if isinstance(response, dict) else None
            return values

        values = await asyncio.wait_for(read(), timeout=5)
        raw = values["AAVA_CUSTOM_VARS_JSON"]
        if (
            values["AAVA_ONESHOT"] != "1"
            or values["AAVA_OUTBOUND"] != "1"
            or values["AAVA_ATTEMPT_ID"] != channel_id
            or values["AAVA_LEAD_ID"] != channel["accountcode"]
            or values["CHANNEL(accountcode)"] != channel["accountcode"]
            or values["AAVA_OUTBOUND_PHONE"] != match.group(1)
            or not isinstance(raw, str)
            or len(raw.encode()) > 65536
        ):
            raise ValueError("Unverified answered metadata")
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("job_id") != values["AAVA_LEAD_ID"]:
            raise ValueError("Invalid approved data")
        bound = await asyncio.to_thread(oneshot_jobs.admit, channel_id, channel_id, values)
        if not bound:
            raise ValueError("No exact approved answered attempt")
        from .oneshot_content import agent_hash

        agent = await asyncio.to_thread(oneshot_jobs.agent_row, bound["agent_slug"])
        if agent_hash(agent) != bound["baseline"]:
            raise ValueError("Approved agent scope changed")
        bound = {
            **bound,
            "agent_tool_configs": json.loads(agent["tool_configs_json"]),
            "agent_hangup_policy": json.loads(agent.get("hangup_policy_json") or "null"),
        }
        engine.__dict__.setdefault("_oneshot_originated", {})[channel_id] = bound
        maximum = str(int(bound["max_duration_seconds"]))

        async def limit():
            await engine.ari_client.set_channel_var(channel_id, "TIMEOUT(absolute)", maximum)
            response = await engine.ari_client.send_command(
                "GET",
                f"channels/{channel_id}/variable",
                params={"variable": "TIMEOUT(absolute)"},
                tolerate_statuses=[404],
            )
            try:
                remaining = float(response.get("value")) if isinstance(response, dict) else 0
            except (TypeError, ValueError):
                return False
            return 0 < remaining <= int(maximum)

        if not await asyncio.wait_for(limit(), timeout=5):
            raise ValueError("Duration cap unconfirmed")
        engine.__dict__.setdefault("_oneshot_overrides", {})[channel_id] = bound
        _schedule_cap(engine, channel_id, int(maximum))
        engine._seen_caller_stasis_channels.add(channel_id)
        admitted = True
        await engine._handle_caller_stasis_start_hybrid(channel_id, channel)
    except asyncio.CancelledError:
        if admitted:
            engine.__dict__.setdefault("_oneshot_outcomes", {})[channel_id] = "cancelled"
        if admitted:
            await engine._cleanup_call(channel_id, force_caller_hangup=True)
        else:
            await engine.ari_client.hangup_channel(channel_id)
        raise
    except Exception:
        logger.warning(
            "One-shot primary admission or startup refused",
            attempt_id=channel_id if _ID.fullmatch(channel_id) else None,
        )
        engine.__dict__.setdefault("_oneshot_outcomes", {})[channel_id] = "failed"
        if admitted:
            await engine._cleanup_call(channel_id, force_caller_hangup=True)
        else:
            await engine.ari_client.hangup_channel(channel_id)
    finally:
        starting.discard(channel_id)


def _caller_id(engine):
    number = getattr(engine, "_outbound_extension_identity", None)
    if not isinstance(number, str) or not _PHONE.fullmatch(number):
        return None
    name = os.getenv("AAVA_OUTBOUND_CALLERID_NAME", "Asterisk AI").strip()
    if not name or len(name) > 80 or any(not char.isprintable() or char in '<>"\\' for char in name):
        return None
    return f"{name} <{number}>"


def _cause_outcome(event, answered):
    cause = event.get("cause") if isinstance(event, dict) else None
    return {17: "busy", 1: "no_route", 3: "no_route", 18: "no_answer", 19: "no_answer", 21: "failed"}.get(
        cause, "completed" if answered and cause == 16 else "unknown"
    )


async def channel_destroyed(engine, channel_id, event=None):
    # Unrecognized inbound/media IDs have no one-shot store side effects.
    known = getattr(engine, "_oneshot_originated", {}).pop(channel_id, None)
    override = getattr(engine, "_oneshot_overrides", {}).pop(channel_id, None)
    if not known and not override:
        return
    task = getattr(engine, "_oneshot_caps", {}).pop(channel_id, None)
    if task and task is not asyncio.current_task():
        task.cancel()
    outcome = getattr(engine, "_oneshot_outcomes", {}).pop(channel_id, None)
    await _finish(engine, channel_id, outcome or _cause_outcome(event, bool(override)), channel_id=channel_id)


def _history_terminal(row):
    """Inspect only an existing installed history DB; never initialize/migrate it."""
    import sqlite3
    import stat
    from pathlib import Path
    from contextlib import closing
    from datetime import datetime
    from .oneshot_content import normalize_number

    path = Path(os.getenv("CALL_HISTORY_DB_PATH", "/app/data/call_history.db"))
    try:
        path = path.resolve(strict=True)
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            fields = {item[1] for item in db.execute("PRAGMA table_info(call_records)")}
            if not {"call_id", "end_time", "outcome", "context_name", "caller_number"} <= fields:
                return None
            records = db.execute(
                "SELECT call_id,end_time,outcome,context_name,caller_number FROM call_records WHERE call_id=? LIMIT 2",
                (row["attempt_id"],),
            ).fetchall()
        if len(records) != 1:
            return None
        record = records[0]
        if (
            record["context_name"] != row["agent_slug"]
            or normalize_number(record["caller_number"]) != row["canonical_number"]
        ):
            return None
        ended = datetime.fromisoformat(record["end_time"].replace("Z", "+00:00"))
        if ended.tzinfo is None or not row["claimed"] <= ended.timestamp() <= time.time() + 5:
            return None
        outcome = record["outcome"]
        outcome = {"error": "failed", "abandoned": "hangup", "no_input_timeout": "timeout"}.get(
            outcome, outcome
        )
        if outcome in {
            "completed",
            "failed",
            "busy",
            "no_answer",
            "cancelled",
            "hangup",
            "no_route",
            "timeout",
        }:
            return outcome
    except (OSError, ValueError, TypeError, sqlite3.Error):
        pass
    return None


async def reconcile_runtime(engine):
    from . import oneshot_jobs

    rows = await asyncio.to_thread(oneshot_jobs.recovery_attempts, limit=32)
    now = time.time()
    due = engine.__dict__.setdefault("_oneshot_recovery_due", {})
    eligible = [row for row in rows if due.get(row["attempt_id"], 0) <= now]
    if not eligible:
        return
    # Durable facade rotates bounded pages. Backoff bounds repeated observations
    # of unknown old attempts without excluding other pages or new jobs.
    for row in eligible:
        due[row["attempt_id"]] = now + 30
    if len(due) > 2048:
        for key in sorted(due, key=due.get)[:1024]:
            due.pop(key, None)
    try:
        channels = await asyncio.wait_for(
            engine.ari_client.send_command("GET", "channels", private=True), timeout=3
        )
        channels = channels if isinstance(channels, list) else None
    except Exception:
        channels = None
    for row in eligible:
        attempt = row["attempt_id"]
        live = next(
            (
                channel
                for channel in channels or ()
                if isinstance(channel, dict) and channel.get("id") == attempt
            ),
            None,
        )
        exact = bool(
            live
            and live.get("accountcode") == row["job_id"]
            and re.fullmatch(
                r"Local/" + re.escape(row["canonical_number"]) + r"@from-internal-[0-9a-f]+;1",
                str(live.get("name") or ""),
            )
        )
        deadline = (
            row["answered"] + row["max_duration_seconds"]
            if row.get("answered")
            else row["claimed"] + row["ring_timeout_seconds"]
        ) + 10
        if exact:
            engine.__dict__.setdefault("_oneshot_originated", {})[attempt] = row
            if now >= deadline:
                await expire(engine, attempt)
            elif attempt not in getattr(engine, "_oneshot_caps", {}):
                _schedule_cap(engine, attempt, max(1, deadline - now))
            continue
        # A live, mismatched identity never permits touching that channel. Only
        # independently terminal history can settle the exact stored attempt.
        terminal = await asyncio.to_thread(_history_terminal, row) if live is None else None
        if terminal:
            await _finish(engine, attempt, terminal, channel_id=attempt)
        elif now >= deadline:
            await asyncio.to_thread(oneshot_jobs.mark_unknown, attempt, after_deadline=True)


async def close(engine):
    tasks = list(getattr(engine, "_oneshot_caps", {}).values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    getattr(engine, "_oneshot_caps", {}).clear()
