"""Reviewable, versioned proposals in the same SQLite journal as their target revisions."""
from __future__ import annotations

from builtins import list as list_type
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
import re
from uuid import uuid4

from services.config_diff import has_secret_change, redact
from services.config_writers import current_rev, writer_lock
from services.revisions import RevisionStore

AGENT_PATHS = frozenset({
    "display_name", "provider", "extra_json.pipeline", "voice", "greeting",
    "prompt", "tools_json", "role_label", "audio_profile",
})
# Explicit fields keep future engine settings outside the proposal surface until reviewed.
_FIELDS = {
    "vad": {
        bool: "enhanced_enabled adaptive_threshold_enabled fallback_enabled upstream_squelch_enabled",
        int: ("webrtc_aggressiveness webrtc_start_frames webrtc_end_silence_frames energy_threshold "
              "min_utterance_duration_ms max_utterance_duration_ms utterance_padding_ms fallback_interval_ms "
              "fallback_buffer_size upstream_squelch_base_rms upstream_squelch_min_speech_frames upstream_squelch_end_silence_frames"),
        float: "confidence_threshold noise_adaptation_rate upstream_squelch_noise_factor upstream_squelch_noise_ema_alpha",
        str: "vad_mode",
    },
    "barge_in": {
        bool: "enabled pipeline_talk_detect_enabled provider_fallback_enabled",
        int: ("initial_protection_ms min_ms energy_threshold cooldown_ms pipeline_min_ms pipeline_energy_threshold "
              "pipeline_talk_detect_silence_ms pipeline_talk_detect_talking_threshold talk_detect_initial_protection_ms "
              "post_tts_end_protection_ms greeting_protection_ms provider_output_suppress_ms provider_output_suppress_extend_ms "
              "provider_output_suppress_chunk_extend_ms"),
    },
}
_SETTING_TYPES = {f"{section}.{key}": kind for section, fields in _FIELDS.items()
                  for kind, keys in fields.items() for key in keys.split()}
SETTING_PATHS = frozenset(_SETTING_TYPES)
_STATES = ("pending", "approved", "rejected", "expired", "superseded", "failed")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")
_AUTH = re.compile(r"\b(?:Bearer|Basic|ApiKey)\s+[^\s,;]+|-----BEGIN [ A-Z]*PRIVATE KEY-----", re.I)
_DESTINATION = re.compile(
    r"""(?:\b(?:[a-z][a-z0-9+.-]*://|(?:sips?|tel|mailto):|(?:PJSIP|SIP|Local)/)[^\s<>"']*|"""
    r"\b(?:[a-z0-9-]+\.)+[a-z0-9-]+:\d{1,5}\b|\[[0-9a-f:]+\]:\d{1,5}\b|"
    r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b|(?<!\w)\+?\d(?:[ .()\-]*\d){6,}(?!\w)|"
    r"\b(?:transfer|dial|extension|forward|call)(?:\s+|:\s*)(?:(?:to|extension|number)(?:\s+|:\s*))*[+#*]?\d+\b)", re.I)
OTHER_INSTALLATION = "created on another installation or before its key changed"
PRE_BINDING = "created before this version"
_AGENT_TARGET = re.compile(r"agent:[a-z0-9_]{1,64}\Z")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def _ensure_tables(store):
    with store._connect() as db:
        objects = {row[0] for row in db.execute("""SELECT name FROM sqlite_master
            WHERE name IN ('proposals_v2_on_commit','proposals_v2_on_insert','proposal_decisions')""")}
        columns = {row["name"] for row in db.execute("PRAGMA table_info(proposals)")}
        if len(objects) == 3 and {"revised_by", "installation_tag", "operator_quotes"} <= columns:
            return
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS proposal_decisions(
            id TEXT PRIMARY KEY, actor TEXT NOT NULL, decided_at TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS proposals(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, target TEXT NOT NULL, base_rev INTEGER NOT NULL,
            changes TEXT NOT NULL, reasons TEXT NOT NULL, summary TEXT NOT NULL,
            version INTEGER NOT NULL, content_hash TEXT NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected','expired','superseded','failed')),
            requested_by TEXT NOT NULL, requested_via TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
            decided_by TEXT, decided_at TEXT, applied_revs TEXT NOT NULL DEFAULT '[]', fail_reason TEXT,
            revised_by TEXT, installation_tag TEXT)""")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(proposals)")}
        if "operator_quotes" not in columns:
            db.execute("""ALTER TABLE proposals ADD COLUMN operator_quotes TEXT NOT NULL DEFAULT '{}'""")
        if "installation_tag" not in columns:
            db.execute("ALTER TABLE proposals ADD COLUMN installation_tag TEXT")
        if "revised_by" not in columns:
            db.execute("ALTER TABLE proposals ADD COLUMN revised_by TEXT")
        db.execute("CREATE INDEX IF NOT EXISTS proposals_by_target ON proposals(target) WHERE state='pending'")
        db.execute("CREATE INDEX IF NOT EXISTS proposals_by_expiry ON proposals(expires_at) WHERE state='pending'")
        # Includes grouped, recovered and external writes in the same transaction.
        # A decision uses its proposal ID as its revision group.
        for suffix, event in (("commit", "UPDATE OF state"), ("insert", "INSERT")):
            db.execute(f"DROP TRIGGER IF EXISTS proposals_on_{suffix}")
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS proposals_v2_on_{suffix}
                AFTER {event} ON config_revisions WHEN NEW.state='committed'
                BEGIN
                    UPDATE proposals SET state='superseded'
                    WHERE state='pending' AND (target=NEW.target OR (target='yaml' AND NEW.target='yaml:base'))
                      AND id IS NOT NEW.group_id
                      AND NOT EXISTS(SELECT 1 FROM config_revisions AS applied
                          WHERE applied.group_id=proposals.id AND applied.state='committed');
                END""")


def _ensure_schema(store):
    _ensure_tables(store)
    # State restored together with the original private key is the same installation.
    # A journal transferred alone cannot transfer the authority to apply pending drafts.
    tag = hmac.digest(store.privacy_key, b"ava.proposals.installation.v1", "sha256").hex()
    with store._connect() as db:
        foreign = "state='pending' AND installation_tag IS NOT ?"
        if db.execute(f"SELECT 1 FROM proposals WHERE {foreign} LIMIT 1", (tag,)).fetchone():
            db.execute("BEGIN IMMEDIATE")
            db.execute(f"DELETE FROM proposal_decisions WHERE id IN (SELECT id FROM proposals WHERE {foreign})", (tag,))
            db.execute(
                f"""UPDATE proposals SET state='superseded',
                    fail_reason=CASE WHEN installation_tag IS NULL THEN ? ELSE ? END
                    WHERE {foreign}""", (PRE_BINDING, OTHER_INSTALLATION, tag),
            )
    return tag


def _decode(row):
    if row is None:
        return None
    result = dict(row)
    result.pop("installation_tag", None)
    for key in ("changes", "reasons", "applied_revs", "operator_quotes"):
        result[key] = json.loads(result[key])
    return result


def _row(db, proposal_id):
    return _decode(db.execute("SELECT * FROM proposals WHERE id=?", (proposal_id,)).fetchone())


def _utc(now=None):
    now = datetime.now(timezone.utc) if now is None else now
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("invalid_time")
    return now.astimezone(timezone.utc)


def current_revision(target):
    """Observe effective inputs, then return the target's M1 revision."""
    if target == "yaml":
        current_rev("yaml:base")
    return current_rev(target)


def _text(value, hidden, *, limit, check_destinations=True):
    from services.agent_files import _unsafe_string
    if type(value) is not str or len(value) > limit or re.search(r"[\uD800-\uDFFF\x00]", value):
        raise ValueError("not_proposable")
    if _unsafe_string(value, hidden) or _AUTH.search(value):
        raise ValueError("secret_in_proposal")
    if check_destinations and _DESTINATION.search(value):
        raise ValueError("not_proposable")


def _destinations(text):
    if not isinstance(text, str):
        return Counter()
    return Counter(match.group() for match in _DESTINATION.finditer(text))


def _check_value(path, value, hidden):
    if type(value) is dict and set(value) == {"missing"} and value["missing"] is True:
        return
    from assistant.proposal_apply import CREATE_ROUTING_PATHS
    if path in CREATE_ROUTING_PATHS:
        if type(value) is not bool:
            raise ValueError("not_proposable")
        return
    if path in SETTING_PATHS:
        kind = _SETTING_TYPES[path]
        if kind is float:
            if type(value) not in (int, float) or not -1e308 <= value <= 1e308 or not math.isfinite(value):
                raise ValueError("not_proposable")
            return
        if type(value) is not kind or (kind is str and value not in ("auto", "local", "provider")):
            raise ValueError("not_proposable")
    elif path == "tools_json":
        if value is None:
            return
        if type(value) is not list_type or len(value) > 50:
            raise ValueError("not_proposable")
        for name in value:
            _text(name, hidden, limit=128)
            if not _IDENTIFIER.fullmatch(name):
                raise ValueError("not_proposable")
        if len(set(value)) != len(value):
            raise ValueError("not_proposable")
    elif value is not None:
        prose = path in ("greeting", "prompt")
        _text(value, hidden, limit=65536 if prose else 160, check_destinations=not prose)
        if path in ("provider","extra_json.pipeline","audio_profile") and value and not _IDENTIFIER.fullmatch(value):
            raise ValueError("not_proposable")


def _validate(kind, target, changes, reasons, summary, *, source=None):
    from services.agent_files import _context
    if type(target) is not str or not ((kind in ("agent_create","agent_update") and _AGENT_TARGET.fullmatch(target))
                                      or (kind == "setting_change" and target == "yaml")):
        raise ValueError("not_proposable")
    if type(changes) is not list_type or not 1 <= len(changes) <= 64 or type(reasons) is not dict:
        raise ValueError("not_proposable")
    _, hidden = _context()
    if source is not None:
        _text(source, hidden, limit=64)
        if not _IDENTIFIER.fullmatch(source):
            raise ValueError("not_proposable")
    _text(summary, hidden, limit=1024)
    if not summary.strip():
        raise ValueError("not_proposable")
    _text(target, hidden, limit=70)
    paths = set()
    allow = SETTING_PATHS if kind == "setting_change" else AGENT_PATHS
    if kind == "agent_create":
        from assistant.proposal_apply import CREATE_ROUTING_PATHS, read_creation_routing, reviewed_routing
        allow = AGENT_PATHS | CREATE_ROUTING_PATHS
    for item in changes:
        if type(item) is not dict or set(item) != {"path","before","after"}:
            raise ValueError("not_proposable")
        path = item["path"]
        _text(path, hidden, limit=200)
        if path not in allow:
            # A caller cannot supply serialized YAML tags to the journal decoder.
            # First classify just the unknown field name using a harmless scalar.
            if has_secret_change(redact([dict(path=path, before="", after="")], target=target)):
                raise ValueError("secret_in_proposal")
            raise ValueError("not_proposable")
        if path in paths:
            raise ValueError("not_proposable")
        for side in ("before", "after"):
            if item[side] == {"secret": True}:
                raise ValueError("secret_in_proposal")
            _check_value(path, item[side], hidden)
        if has_secret_change(redact([item], target=target)):
            raise ValueError("secret_in_proposal")
        if item["before"] == item["after"]:
            raise ValueError("no_changes")
        if path in ("greeting", "prompt"):
            # Count complete destinations, including the URI itself. Prose may keep
            # or remove a public reference without introducing another destination.
            if _destinations(item["after"]) - _destinations(item["before"]):
                raise ValueError("not_proposable")
        paths.add(path)
    if kind == "agent_create" and reviewed_routing(changes) != read_creation_routing():
        raise ValueError("superseded")
    if set(reasons) != paths:
        raise ValueError("missing_reason")
    for reason in reasons.values():
        _text(reason, hidden, limit=1024)
        if not reason.strip():
            raise ValueError("missing_reason")
    if len(_json(changes).encode()) > 256 * 1024:
        raise ValueError("not_proposable")


def _hash(kind, target, base_rev, changes, operator_quotes=None):
    payload = dict(kind=kind, target=target, base_rev=base_rev, changes=changes)
    if operator_quotes:
        payload["operator_quotes"] = operator_quotes
    return hashlib.sha256(_json(payload).encode()).hexdigest()


def create(kind, target, changes, reasons, summary, *, requested_by, requested_via, expected_base_rev=None, operator_quotes=None):
    store = RevisionStore()
    with writer_lock(store):
        _validate(kind, target, changes, reasons, summary, source=requested_via)
        if requested_via is None or not requested_by.id:
            raise ValueError("not_proposable")
        from assistant.review_quotes import checked_quotes
        operator_quotes = checked_quotes(operator_quotes)
        tag = _ensure_schema(store)
        base = current_revision(target)
        if expected_base_rev is not None and expected_base_rev != base:
            raise ValueError("superseded")
        proposal_id = uuid4().hex
        now = _utc()
        with store._connect() as db:
            db.execute("""INSERT INTO proposals(id,kind,target,base_rev,changes,reasons,summary,version,
                content_hash,state,requested_by,requested_via,created_at,expires_at,installation_tag,operator_quotes)
                VALUES(?,?,?,?,?,?,?,1,?,'pending',?,?,?,?,?,?)""",
                (proposal_id, kind, target, base, _json(changes), _json(reasons), summary,
                 _hash(kind, target, base, changes, operator_quotes), requested_by.id, requested_via,
                 now.isoformat(), (now+timedelta(hours=24)).isoformat(), tag, _json(operator_quotes)))
            return _row(db, proposal_id)


def revise(id, changes, reasons, *, by, expected_version=None, expected_content_hash=None):
    store = RevisionStore()
    with writer_lock(store):
        _ensure_schema(store)
        with store._connect() as db:
            original = _row(db, id)
        if original is None:
            raise ValueError("not_found")
        if not by.id:
            raise ValueError("not_proposable")
        _validate(original["kind"], original["target"], changes, reasons, original["summary"])
        base = current_revision(original["target"])
        _expire(store, _utc())
        with store._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = _row(db,id)
            if row["state"] != "pending":
                raise ValueError(row["state"])
            if ((expected_version is not None and expected_version != row["version"])
                    or (expected_content_hash is not None and expected_content_hash != row["content_hash"])):
                raise ValueError("stale_proof")
            db.execute("""UPDATE proposals SET changes=?,reasons=?,base_rev=?,operator_quotes='{}',version=version+1,
                content_hash=?,revised_by=? WHERE id=?""", (_json(changes), _json(reasons), base,
                _hash(row["kind"], row["target"], base, changes), by.id, id))
            return _row(db,id)


def _expire(store, now):
    with store._connect() as db:
        return db.execute("""UPDATE proposals SET state='expired' WHERE state='pending' AND expires_at<=?
                          AND NOT EXISTS (SELECT 1 FROM proposal_decisions WHERE id=proposals.id)""",
                          (now.isoformat(),)).rowcount


def expire_due(now=None):
    store = RevisionStore()
    _ensure_schema(store)
    return _expire(store, _utc(now))


def get(id):
    store = RevisionStore()
    _ensure_schema(store)
    _expire(store, _utc())
    with store._connect() as db:
        return _row(db,id)


def pending_many(ids):
    if not ids:
        return []
    store = RevisionStore()
    _ensure_schema(store)
    _expire(store, _utc())
    with store._connect() as db:
        slots = ",".join("?" for _ in ids)
        rows = db.execute(f"SELECT * FROM proposals WHERE state='pending' AND id IN ({slots})", tuple(ids))
        return [_decode(row) for row in rows]


def list(state=None, target=None, limit=50):
    if (state is not None and state not in _STATES) or type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("invalid_filter")
    store = RevisionStore()
    _ensure_schema(store)
    _expire(store, _utc())
    with store._connect() as db:
        rows = db.execute("""SELECT * FROM proposals WHERE (? IS NULL OR state=?)
                          AND (? IS NULL OR target=?) ORDER BY created_at DESC,id DESC LIMIT ?""",
                          (state,state,target,target,limit))
        return [_decode(row) for row in rows]


def supersede_for(target):
    store = RevisionStore()
    _ensure_schema(store)
    with store._connect() as db:
        return db.execute("""UPDATE proposals SET state='superseded' WHERE state='pending'
                          AND (target=? OR (target='yaml' AND ?='yaml:base'))""", (target,target)).rowcount
