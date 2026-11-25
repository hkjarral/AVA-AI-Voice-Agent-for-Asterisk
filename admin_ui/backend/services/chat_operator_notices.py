"""Private, fixed-text operator episodes using the existing native report leases."""

import hashlib
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import re
import sqlite3
import time

from services import alerts, chat_alert_facts, chat_authority, chat_links

KIND = "operator_notice"
LABELS = {
    "phone_line_down": "Phone line needs checking",
    "extension_offline": "Extension phone offline",
    "agent_failing": "Agent calls failing",
    "unanswered_transfer": "Transfer unanswered",
    "caller_waiting": "Caller waiting",
    "callback_requested": "Callback requested",
    "unusual_activity": "Unusual call activity",
    "daily_all_is_well": "Daily checks passed",
}
CRITICAL = {"phone_line_down", "agent_failing"}
RETENTION = 7 * 86400


def migrate(db):
    db.execute(
        "CREATE TABLE IF NOT EXISTS chat_operator_notice_templates(link_id TEXT PRIMARY KEY,receipt TEXT NOT NULL,at INTEGER NOT NULL)"
    )
    db.execute(
        """CREATE TABLE IF NOT EXISTS chat_operator_notice_cursor(
        link_id TEXT NOT NULL, kind TEXT NOT NULL, source_id TEXT,
        seq INTEGER NOT NULL DEFAULT 0, anchor TEXT, started REAL NOT NULL,
        muted INTEGER NOT NULL DEFAULT 0, previous_seq INTEGER NOT NULL DEFAULT 0, previous_anchor TEXT, PRIMARY KEY(link_id,kind))"""
    )
    columns = {
        r[1] for r in db.execute("PRAGMA table_info(chat_operator_notice_cursor)")
    }
    for name, definition in (
        ("previous_seq", "INTEGER NOT NULL DEFAULT 0"),
        ("previous_anchor", "TEXT"),
    ):
        if name not in columns:
            db.execute(
                f"ALTER TABLE chat_operator_notice_cursor ADD COLUMN {name} {definition}"
            )
    db.execute(
        "CREATE INDEX IF NOT EXISTS chat_operator_notice_slots ON chat_subscriptions(link_id) WHERE json_extract(event_spec,'$.kind')='operator_notice'"
    )
    db.execute("""CREATE TRIGGER IF NOT EXISTS chat_operator_notice_remove_link
        AFTER DELETE ON chat_links BEGIN
        DELETE FROM chat_operator_notice_cursor WHERE link_id=OLD.id;
        DELETE FROM chat_operator_notice_templates WHERE link_id=OLD.id;
        DELETE FROM chat_subscriptions WHERE link_id=OLD.id
          AND json_extract(event_spec,'$.kind')='operator_notice'; END""")


def enabled(db, kind):
    try:
        from services.chat_alert_settings import read_in
    except ImportError:
        return False
    try:
        return read_in(db)["enabled"].get(kind) is True
    except Exception:
        return False


@contextmanager
def _source_reader():
    path = alerts._path()
    if path.is_symlink() or not path.is_file():
        yield None
        return
    with closing(
        sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute(
            "BEGIN"
        )  # One coherent read snapshot for identity, sequence and phase.
        deadline = time.monotonic() + 0.25
        db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        yield db


def _source(db):
    if "seq" not in {
        r[1] for r in db.execute("PRAGMA table_info(chat_alert_transitions)")
    }:
        raise ValueError("Source sequence is unavailable")
    row = db.execute(
        "SELECT value FROM chat_alert_meta WHERE name='private_key'"
    ).fetchone()
    if row is None or not isinstance(row[0], bytes) or len(row[0]) != 32:
        raise ValueError("Source identity is unavailable")
    info = alerts._path().stat()
    identity = hashlib.sha256(
        row[0] + f"{info.st_dev}:{info.st_ino}".encode()
    ).hexdigest()
    high = db.execute(
        "SELECT seq FROM sqlite_sequence WHERE name='chat_alert_transitions'"
    ).fetchone()
    return identity, int(high[0]) if high else 0


def _anchor(row):
    if (
        not row
        or not isinstance(row["alert_id"], str)
        or re.fullmatch(r"[0-9a-f]{32}", row["alert_id"]) is None
        or (
            row["phase"] not in {"opened", "resolved"}
            and not (
                row["phase"] == "notice"
                and "kind" in row.keys()
                and row["kind"] == "daily_all_is_well"
            )
        )
    ):
        return None
    return f"{row['alert_id']}:{row['phase']}" if row else None


def _provision(db, link, started):
    for kind in LABELS:
        db.execute(
            "INSERT OR IGNORE INTO chat_operator_notice_cursor(link_id,kind,started) VALUES(?,?,?)",
            (link["id"], kind, started),
        )
        handle = hashlib.sha256(
            f"ava-operator-notice:{link['id']}:{kind}".encode()
        ).hexdigest()[:32]
        db.execute(
            """INSERT OR IGNORE INTO chat_subscriptions(handle,owner,link_id,channel,binding,
            weekdays,local_time,created,updated,event_spec) VALUES(?,?,?,?,?,'[0,1,2,3,4,5,6]','00:00',?,?,?)""",
            (
                handle,
                link["account_id"],
                link["id"],
                link["channel"],
                link["installation_binding"],
                int(started),
                int(started),
                json.dumps({"kind": KIND, "alert_kind": kind}),
            ),
        )


def stage(now=None, *, scope=None):
    """Provision bounded per-kind slots; never copy a private alert subject."""
    store = chat_links._store()
    with store.transaction() as db:
        if scope is not None:
            channel, generation, binding = scope
            if not chat_links.active(
                db, channel, generation=generation, installation_binding=binding
            ):
                return False
        rows = db.execute("""SELECT l.*, coalesce(f.started_at,l.linked_at) AS started
            FROM chat_links l JOIN accounts a ON a.id=l.account_id
            LEFT JOIN chat_call_feed f ON f.link_id=l.id
            JOIN active_chat_installations i ON i.channel=l.channel AND i.binding=l.installation_binding
            WHERE a.role='admin' AND a.disabled=0
              AND ((SELECT count(*) FROM chat_operator_notice_cursor c WHERE c.link_id=l.id)<8
                   OR (SELECT count(*) FROM chat_subscriptions s WHERE s.link_id=l.id
                       AND json_extract(s.event_spec,'$.kind')='operator_notice')<8)""")
        for link in rows:
            _provision(db, link, link["started"])
        return True


def recipient(actor):
    """The default episode stream belongs only to linked direct administrators."""
    return bool(
        actor
        and actor.audience == "direct"
        and actor.on_behalf_of
        and actor.on_behalf_of.is_admin
        and actor.has("config.read")
        and actor.has("calls.read")
    )


def _eligible(db, store, row, actor, now, zone):
    from services.chat_subscriptions import quiet_now

    spec = json.loads(row["event_spec"])
    kind = spec.get("alert_kind")
    if (
        kind not in LABELS
        or actor is None
        or actor.audience != "direct"
        or actor.on_behalf_of is None
        or not actor.on_behalf_of.is_admin
        or not actor.has("config.read")
        or not actor.has("calls.read")
        or not chat_authority.current_in(db, store, actor)
        or not enabled(db, kind)
    ):
        return False
    state = db.execute(
        "SELECT muted FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
        (row["link_id"], kind),
    ).fetchone()
    if state is None or state[0]:
        return False
    quiet = db.execute(
        "SELECT quiet_start,quiet_end FROM chat_call_feed WHERE link_id=?",
        (row["link_id"],),
    ).fetchone()
    return kind in CRITICAL or not quiet or not quiet_now(now, zone, *quiet)


def _scan(db, row, now, occurrence=None):
    """Fence replacement/rewind; pruning cannot recycle source sequence numbers."""
    kind = json.loads(row["event_spec"]).get("alert_kind")
    state = db.execute(
        "SELECT * FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
        (row["link_id"], kind),
    ).fetchone()
    if state is None:
        return None
    try:
        with _source_reader() as source:
            if source is None:
                return None
            identity, high = _source(source)
            old = source.execute(
                "SELECT t.alert_id,t.phase,a.kind FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id WHERE t.seq=?",
                (state["seq"],),
            ).fetchone()
            low = source.execute(
                "SELECT min(seq) FROM chat_alert_transitions"
            ).fetchone()[0]
            anchor_changed = old is not None and state["anchor"] != _anchor(old)
            anchor_lost = (
                old is None
                and state["seq"]
                and state["anchor"] is not None
                and low is not None
                and low <= state["seq"]
            )
            rewind = state["source_id"] is not None and (
                state["source_id"] != identity
                or high < state["seq"]
                or anchor_changed
                or anchor_lost
            )
            if rewind:
                db.execute(
                    "UPDATE chat_operator_notice_cursor SET source_id=?,seq=?,anchor=?,started=? WHERE link_id=? AND kind=?",
                    (
                        identity,
                        high,
                        _anchor(
                            source.execute(
                                "SELECT t.alert_id,t.phase,a.kind FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id WHERE t.seq=?",
                                (high,),
                            ).fetchone()
                        ),
                        now,
                        row["link_id"],
                        kind,
                    ),
                )
                return None
            cursor = state["seq"]
            if state["source_id"] is None:
                cursor = source.execute(
                    "SELECT coalesce(max(seq),0) FROM chat_alert_transitions WHERE at<?",
                    (state["started"],),
                ).fetchone()[0]
                prior = source.execute(
                    "SELECT t.alert_id,t.phase,a.kind FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id WHERE t.seq=?",
                    (cursor,),
                ).fetchone()
                db.execute(
                    "UPDATE chat_operator_notice_cursor SET source_id=?,seq=?,anchor=? WHERE link_id=? AND kind=?",
                    (identity, cursor, _anchor(prior), row["link_id"], kind),
                )
            skipped = json.loads(row["event_spec"]).get("_summary_skip", [])
            if not isinstance(skipped, list) or len(skipped) > 500:
                return None
            suppressed = {
                item.get("seq"): item.get("anchor")
                for item in skipped
                if isinstance(item, dict)
                and item.get("source_id") == identity
                and type(item.get("seq")) is int
            }
            has_facts = any(
                col[1] == "facts"
                for col in source.execute("PRAGMA table_info(chat_alert_transitions)")
            )
            facts_column = (
                "CASE WHEN length(t.facts)<=256 THEN t.facts END"
                if has_facts
                else "NULL"
            )
            for _ in range(501):
                condition = "t.seq=?" if occurrence is not None else "t.seq>?"
                item = source.execute(
                    f"""SELECT t.seq,t.alert_id,t.phase,t.at,a.kind,{facts_column} AS facts
                    FROM chat_alert_transitions t JOIN alerts a ON a.id=t.alert_id
                    WHERE {condition} AND a.kind=? AND t.at>=? AND t.at>=? AND t.at<=?
                      AND (a.kind!='daily_all_is_well' OR t.phase IN ('opened','notice'))
                    ORDER BY t.seq LIMIT 1""",
                    (
                        occurrence if occurrence is not None else cursor,
                        kind,
                        state["started"],
                        now - RETENTION,
                        now,
                    ),
                ).fetchone()
                if not item or _anchor(item) is None:
                    return None
                if item["phase"] == "notice":
                    fact = chat_alert_facts.read(item["facts"], kind, "notice")
                    if fact is None:
                        return None
                    retired = (
                        fact["state"] == "unverified"
                        and source.execute(
                            "SELECT 1 FROM chat_daily_line_recovery WHERE key=? AND verified IS NOT NULL",
                            (fact["key"],),
                        ).fetchone()
                    )
                    if not retired:
                        break
                    if occurrence is not None:
                        return None
                    cursor = item["seq"]
                    db.execute(
                        "UPDATE chat_operator_notice_cursor SET seq=?,anchor=? WHERE link_id=? AND kind=?",
                        (cursor, _anchor(item), row["link_id"], kind),
                    )
                    continue
                if item["phase"] != "resolved" or suppressed.get(
                    item["seq"]
                ) != _anchor(item):
                    break
                # This close was already included in a consumed two-ended summary.
                # Advance only this exact row; interleaved episodes remain eligible.
                if occurrence is not None:
                    return None
                cursor = item["seq"]
                db.execute(
                    "UPDATE chat_operator_notice_cursor SET seq=?,anchor=? WHERE link_id=? AND kind=?",
                    (cursor, _anchor(item), row["link_id"], kind),
                )
            else:
                return None
            pair = None
            if (
                item["phase"] == "opened"
                and item["seq"] > cursor
                and kind in RECOVERY
                and len([seq for seq in suppressed if seq > cursor]) < 500
            ):
                pair = source.execute(
                    f"""SELECT t.seq,t.alert_id,t.phase,t.at,{facts_column} AS facts FROM chat_alert_transitions t
                    WHERE t.alert_id=? AND t.phase='resolved' AND t.seq>? AND t.at>=? AND t.at<=?""",
                    (item["alert_id"], item["seq"], item["at"], now),
                ).fetchone()
            measurements = chat_alert_facts.read(item["facts"], kind, item["phase"])
            return {
                **({"facts": measurements} if measurements else {}),
                **(
                    {
                        "ended_seq": pair["seq"],
                        "ended_anchor": _anchor(pair),
                        "ended_at": pair["at"],
                        "ended_facts": chat_alert_facts.read(
                            pair["facts"], kind, "resolved"
                        ),
                    }
                    if pair
                    else {}
                ),
                "source_id": identity,
                "seq": item["seq"],
                "anchor": _anchor(item),
                "phase": item["phase"],
                "at": item["at"],
                "alert_kind": kind,
            }
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return None


def due(db, store, row, actor, now, zone):
    if not _eligible(db, store, row, actor, now, zone):
        return None
    proof = _scan(db, row, now)
    return proof["seq"] if proof else None


def prepare(db, store, row, actor, occurrence, now, zone, *, claim):
    if not _eligible(db, store, row, actor, now, zone):
        return False
    proof = _scan(db, row, now, occurrence)
    if not proof:
        return False
    spec = json.loads(row["event_spec"])
    if claim:
        spec["notice"] = proof
        db.execute(
            "UPDATE chat_subscriptions SET event_spec=? WHERE handle=?",
            (json.dumps(spec), row["handle"]),
        )
    return spec.get("notice") == proof


def authorize(db, store, row, actor, occurrence, now, zone, *, consume=False):
    if not prepare(db, store, row, actor, occurrence, now, zone, claim=False):
        return False
    proof = json.loads(row["event_spec"])["notice"]
    state = db.execute(
        "SELECT seq FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
        (row["link_id"], proof["alert_kind"]),
    ).fetchone()
    if state is None or occurrence <= state[0]:
        return False
    if consume:
        spec = json.loads(row["event_spec"])
        skip = [
            item
            for item in spec.get("_summary_skip", [])
            if isinstance(item, dict)
            and item.get("source_id") == proof["source_id"]
            and type(item.get("seq")) is int
            and item["seq"] > state[0]
        ]
        if "ended_seq" in proof:
            entry = {
                "source_id": proof["source_id"],
                "seq": proof["ended_seq"],
                "anchor": proof["ended_anchor"],
            }
            if entry not in skip:
                skip.append(entry)
        if len(skip) > 500:
            return False
        spec["_summary_skip"] = skip
        db.execute(
            "UPDATE chat_subscriptions SET event_spec=? WHERE handle=?",
            (json.dumps(spec), row["handle"]),
        )
        # Commit this fence before releasing text to the native sender. A killed
        # process or uncertain native finish can lose a notice, never replay it.
        db.execute(
            "UPDATE chat_operator_notice_cursor SET previous_seq=seq,previous_anchor=anchor,seq=?,anchor=? WHERE link_id=? AND kind=?",
            (occurrence, proof["anchor"], row["link_id"], proof["alert_kind"]),
        )
    return True


def template_waiting(db, link_id):
    return (
        db.execute(
            "SELECT 1 FROM chat_operator_notice_templates WHERE link_id=?", (link_id,)
        ).fetchone()
        is not None
    )


def reserve_template(db, row, now):
    # One generic approved notice covers all pending operator kinds. Persist
    # before releasing the native attempt; uncertainty cannot justify another.
    db.execute(
        "INSERT OR IGNORE INTO chat_operator_notice_templates VALUES(?,?,?)",
        (row["link_id"], row["receipt"], now),
    )
    held = db.execute(
        "SELECT receipt FROM chat_operator_notice_templates WHERE link_id=?",
        (row["link_id"],),
    ).fetchone()
    return held is not None and held[0] == row["receipt"]


def release_template(db, row):
    db.execute(
        "DELETE FROM chat_operator_notice_templates WHERE link_id=? AND receipt=?",
        (row["link_id"], row["receipt"]),
    )


def release_held(db, row):
    """Only a positive native held result can release an attempted text fence."""
    proof = json.loads(row["event_spec"]).get("notice") or {}
    db.execute(
        """UPDATE chat_operator_notice_cursor SET seq=previous_seq,anchor=previous_anchor
        WHERE link_id=? AND kind=? AND source_id=? AND seq=? AND anchor=?""",
        (
            row["link_id"],
            proof.get("alert_kind"),
            proof.get("source_id"),
            row["occurrence"],
            proof.get("anchor"),
        ),
    )


RECOVERY = {
    "phone_line_down": "The phone line check is passing again",
    "extension_offline": "The selected extension's phone is reachable again",
    "agent_failing": "A new successful processing step was recorded for the agent's calls",
    "caller_waiting": "The observed wait ended",
    "unusual_activity": "Recorded call activity is below the configured threshold again",
}
NEXT_STEP = {
    "phone_line_down": "Check the phone line in Asterisk. This check does not confirm incoming calls or count missed calls.",
    "extension_offline": "Check the selected extension and its phone. Reachability does not show whether a person is available.",
    "agent_failing": "Open AVA Call History to review the recorded processing steps.",
    "caller_waiting": "Check active calls and the waiting caller's current status. An ended wait does not prove that anyone answered.",
    "unusual_activity": "Open AVA Call History to review the recorded call counts.",
}


def local_stamp(value):
    from api.calls import _get_server_timezone

    return datetime.fromtimestamp(value, _get_server_timezone()).strftime(
        "%Y-%m-%d %H:%M %Z"
    )


def text(spec, actor=None, *, db=None):
    proof = spec.get("notice") or {}
    label = LABELS.get(proof.get("alert_kind"))
    if label is None or proof.get("phase") not in {"opened", "resolved", "notice"}:
        return None
    if proof.get("phase") == "notice":
        fact = chat_alert_facts.read(
            json.dumps(proof.get("facts")), proof["alert_kind"], "notice"
        )
        if not fact:
            return None
        if fact["state"] == "working":
            return f"The phone-line check is now passing. Recorded at {local_stamp(proof['at'])}. AVA has now observed the outgoing registration check working; incoming calls have not been tested."
        line = "the main line" if fact["main"] else "the phone lines"
        return (
            f"Line not verified. Recorded at {local_stamp(proof['at'])}. AVA has not seen {line} working since it started. "
            "This can mean the line is down, or that AVA cannot check it yet. To check: "
            "1. Make a test call to your number. 2. If it fails, open AVA, Home, and look at Phone lines. "
            "3. If AVA shows nothing there, run Connection Check."
        )
    if (
        proof["alert_kind"] in {"unanswered_transfer", "callback_requested"}
        and proof["phase"] == "resolved"
    ):
        from services.chat_alert_history_details import completion_text

        return completion_text(proof, actor, db=db)
    stamp = local_stamp(proof["at"])
    if "ended_seq" in proof and proof["alert_kind"] in RECOVERY:
        opening_scope = chat_alert_facts.describe(
            proof.get("facts"), proof["alert_kind"], "opened"
        )
        closing_scope = chat_alert_facts.describe(
            proof.get("ended_facts"), proof["alert_kind"], "resolved"
        )
        return (
            f"Earlier: {label}. Recorded at {stamp}. "
            + opening_scope
            + f"{RECOVERY[proof['alert_kind']]}. Recorded at {local_stamp(proof['ended_at'])}. "
            + closing_scope
            + NEXT_STEP[proof["alert_kind"]]
        )
    scope = chat_alert_facts.describe(
        proof.get("facts"), proof["alert_kind"], proof["phase"]
    )
    if (
        proof["alert_kind"] == "phone_line_down"
        and proof["phase"] == "resolved"
        and not scope
    ):
        scope = (
            "A complete outage duration and missed-call count could not be verified. "
        )
    if proof["alert_kind"] == "daily_all_is_well":
        scope = (
            "At the recorded check time, fresh evidence covered the engine and PBX, "
            "selected transfer extensions, applicable outbound registrations, and "
            "in-scope provider serviceability. No unresolved relevant alerts were observed. "
        )
    return (
        ("Resolved: " if proof["phase"] == "resolved" else "Observed: ")
        + (
            RECOVERY.get(proof["alert_kind"], label)
            if proof["phase"] == "resolved"
            else label
        )
        + f". Recorded at {stamp}. "
        + scope
        + (
            "Open AVA Call History to review the follow-up. Acknowledging this notice does not complete it."
            if proof["alert_kind"] in {"unanswered_transfer", "callback_requested"}
            else NEXT_STEP.get(
                proof["alert_kind"], "Open AVA Home to check the evidence."
            )
        )
    )


def handle(actor, words):
    command = " ".join(words.casefold().split())
    if command == "alerts" or command.startswith(("alerts mute ", "alerts unmute ")):
        command = "/" + command
    if command != "/alerts" and not command.startswith("/alerts "):
        return None
    if actor.audience != "direct":
        return "Alert preferences apply to your direct chat. Open it and send /alerts."
    aliases = {
        "line": "phone_line_down",
        "extension": "extension_offline",
        "agent": "agent_failing",
        "transfer": "unanswered_transfer",
        "waiting": "caller_waiting",
        "callback": "callback_requested",
        "activity": "unusual_activity",
        "daily": "daily_all_is_well",
        **{k: k for k in LABELS},
    }
    parts = command.split()
    store = chat_links._store()
    with store.transaction() as db:
        if (
            not actor.on_behalf_of
            or not actor.on_behalf_of.is_admin
            or not chat_authority.current_in(db, store, actor)
        ):
            return "Linked administrator access is required for operator alerts."
        if command == "/alerts":
            muted = {
                row[0]
                for row in db.execute(
                    "SELECT kind FROM chat_operator_notice_cursor WHERE link_id=? AND muted=1",
                    (actor.link_id,),
                )
            }
            lines = ["Alert preferences for this direct chat"]
            for kind, label in LABELS.items():
                state = "muted" if kind in muted else "on"
                if not enabled(db, kind):
                    state = "disabled on this installation"
                lines.append(f"{label} — {state}")
            lines.append(
                "Use /alerts mute or /alerts unmute followed by line, extension, agent, transfer, waiting, callback, activity, daily or all."
            )
            return "\n".join(lines)
        if (
            len(parts) != 3
            or parts[1] not in {"mute", "unmute"}
            or parts[2] not in {*aliases, "all"}
        ):
            return "Use /alerts mute line, waiting, callback, extension, agent, transfer, activity, daily or all; use unmute to resume."
        link = db.execute(
            "SELECT * FROM chat_links WHERE id=?", (actor.link_id,)
        ).fetchone()
        _provision(db, link, link["linked_at"])
        kinds = LABELS if parts[2] == "all" else [aliases[parts[2]]]
        for kind in kinds:
            db.execute(
                "UPDATE chat_operator_notice_cursor SET muted=? WHERE link_id=? AND kind=?",
                (int(parts[1] == "mute"), actor.link_id, kind),
            )
        return (
            "Alerts silenced for this direct chat."
            if parts[1] == "mute"
            else "Alerts resumed for this direct chat."
        )
