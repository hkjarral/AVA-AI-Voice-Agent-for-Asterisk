"""SQLAlchemy reporting sink. Import only from the optional export worker or test route."""
import os
import re
import socket
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects import mysql, postgresql, sqlite

from ..logging_config import sanitize_secrets
from .credential_fields import mask_business_data

Policy = Literal["include", "mask", "omit"]
SCHEMA_VERSION = 1
_MASK = "[redacted]"
_PHONE = re.compile(r"(?<!\d)\+?\d(?:[\s().-]*\d){4,}(?!\d)")
# The remaining fields are deliberately absent from restricted exports: opaque
# tool payloads, enrichment and diagnostics can duplicate an entire conversation.
_REPORT_LABELS = ("provider_name", "pipeline_name", "context_name", "routing_method", "voice",
                  "voice_source", "outcome", "external_platform", "external_direction",
                  "external_disposition", "caller_audio_format")
_FREE_TEXT = ("caller_name", "error_message", "external_call_id")
_JSON_FIELDS = ("conversation_history", "pipeline_components", "tool_calls", "pre_call_tool_calls",
                "post_call_tool_calls", "external_metadata", "call_metadata", "call_metadata_updates",
                "diagnostics_snapshot")
_FLOAT_FIELDS = ("duration_seconds", "avg_turn_latency_ms", "max_turn_latency_ms")
_INT_FIELDS = ("total_turns", "barge_in_count")
_DATE_FIELDS = ("start_time", "end_time", "created_at")
_TURN_FIELDS = ("turn_index", "total_ms", "stt_ms", "llm_ms", "tts_ms", "stack")


def get_install_id(path: str | Path) -> str:
    """Atomically publish one complete UUID, never replacing an existing identity."""
    path = Path(path)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".install-id-", delete=False) as temp:
            try:
                temp.write((str(uuid.uuid4()) + "\n").encode("ascii"))
                temp.flush()
                os.fsync(temp.fileno())
                try:
                    os.link(temp.name, path)
                except FileExistsError:
                    pass
            finally:
                os.unlink(temp.name)
    return str(uuid.UUID(path.read_text(encoding="ascii").strip()))


def _utc(value):
    if not value:
        return None
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def _identifier(value, max_length):
    if not isinstance(value, str) or not value or len(value) > max_length:
        raise ValueError("Invalid or oversized export identifier")
    return value


def _version(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError("A positive record_version is required")
    return value


def _number(value, policy):
    if value is None or policy == "omit":
        return None
    if policy == "include":
        return str(value)
    digits = "".join(re.findall(r"\d", str(value)))
    if len(digits) <= 4:
        return "***"
    return "***" + (digits[-2:] if len(digits) <= 6 else digits[-4:])


def _phone_safe(text, policy, known=()):
    if text is None or policy == "include":
        return text
    text = str(text)
    for number in known:
        if number:
            text = re.sub(r"(?<!\w)" + re.escape(str(number)) + r"(?!\w)",
                          lambda _: _number(number, policy) or _MASK, text)
    return _PHONE.sub(lambda m: _number(m.group(), policy) or _MASK, text)


def _transcript(messages, transcript_policy, number_policy, known):
    if messages is None or transcript_policy == "omit":
        return None
    if transcript_policy == number_policy == "include":
        return messages
    # Only export ordinary dialogue fields. Alternate/nested message fields
    # (tool results, attachments and raw provider payloads) can carry free text.
    result = []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        result.append({
            "role": role if role in ("user", "assistant", "system", "tool") else "unknown",
            "content": _phone_safe(content, number_policy, known)
            if transcript_policy == "include" and isinstance(content, str) else _MASK,
        })
    return result


def _stage_snapshot(record):
    snapshot = record.get("diagnostics_snapshot")
    stored = snapshot.get("stage_events") if isinstance(snapshot, dict) else None
    stages = record.get("stage_events") or stored
    return stages if isinstance(stages, dict) else {}


def _private_stages(stages, number_policy, known):
    # Evidence, cause, detail, invocation IDs and opaque payloads may contain
    # caller data. Keep the observed status, timings and sources for reports.
    fields = ("source", "at_ms", "kind", "state", "attempt", "name", "status", "start_ms",
              "end_ms", "error_class", "side")
    def summary(row):
        return {k: _phone_safe(v, number_policy, known) if isinstance(v, str) else v
                for k, v in row.items() if k in fields and isinstance(v, (str, int, float))}

    safe = {k: v for k, v in stages.items() if k in ("v", "tools_truncated") and isinstance(v, int)}
    for group in ("events", "errors"):
        if isinstance(stages.get(group), dict):
            safe[group] = {k: summary(v) for k, v in stages[group].items() if isinstance(v, dict)}
    if isinstance(stages.get("tools"), list):
        safe["tools"] = [summary(row) for row in stages["tools"] if isinstance(row, dict)]
    for name in ("transfer", "hangup"):
        row = stages.get(name)
        if isinstance(row, dict):
            safe[name] = summary(row)
            if isinstance(row.get("observations"), list):
                safe[name]["observations"] = [summary(obs) for obs in row["observations"] if isinstance(obs, dict)]
    return safe


class CallExporter:
    def __init__(self, url: str, *, prefix: str = "ava_", install_id: str,
                 transcripts: Policy, numbers: Policy):
        if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,45}", prefix):
            raise ValueError("Invalid export table prefix")
        if transcripts not in ("include", "mask", "omit") or numbers not in ("include", "mask", "omit"):
            raise ValueError("Invalid export privacy setting")
        self.install_id = _identifier(install_id, 128)
        self.transcripts = transcripts
        self.numbers = numbers
        try:
            target = sa.engine.make_url(url)
            dialect = target.get_backend_name()
            drivers = {"sqlite": "sqlite", "postgres": "postgresql+psycopg",
                       "postgresql": "postgresql+psycopg", "mysql": "mysql+pymysql",
                       "mariadb": "mariadb+pymysql"}
            if dialect not in drivers:
                raise ValueError
            target = target.set(drivername=drivers[dialect])
            options = {"hide_parameters": True, "pool_pre_ping": True}
            if dialect in ("postgres", "postgresql"):
                user_options = target.query.get("options", "")
                options["connect_args"] = {"connect_timeout": 5,
                    "keepalives": 1, "keepalives_idle": 5, "keepalives_interval": 3, "keepalives_count": 3,
                    "options": f"{user_options} -c statement_timeout=15000 -c lock_timeout=5000".strip()}
                if hasattr(socket, "TCP_USER_TIMEOUT"):
                    options["connect_args"]["tcp_user_timeout"] = 20000
            elif dialect in ("mysql", "mariadb"):
                options["connect_args"] = {"connect_timeout": 5, "read_timeout": 20, "write_timeout": 20}
            self.engine = sa.create_engine(target, **options)
            if dialect in ("postgres", "postgresql"):
                @sa.event.listens_for(self.engine, "do_connect")
                def connect_postgres(driver, record, args, params):
                    try:
                        return driver.connect(*args, **params)
                    except driver.loaded_dbapi.OperationalError as exc:
                        reason = str(exc).lower()
                        if "unsupported startup parameter" not in reason or "options" not in reason:
                            raise
                    # Never relax an option explicitly supplied by the operator.
                    fallback = dict(params)
                    if user_options:
                        fallback["options"] = user_options
                    else:
                        fallback.pop("options", None)
                    connection = driver.connect(*args, **fallback)
                    record.info["export_local_timeouts"] = True
                    return connection

                @sa.event.listens_for(self.engine, "begin")
                def set_transaction_timeouts(connection):
                    if connection.info.get("export_local_timeouts"):
                        # Transaction poolers may assign a different backend on
                        # each BEGIN, so a one-time session SET is insufficient.
                        connection.exec_driver_sql("SET LOCAL statement_timeout = 15000")
                        connection.exec_driver_sql("SET LOCAL lock_timeout = 5000")

            if dialect in ("mysql", "mariadb"):
                @sa.event.listens_for(self.engine, "engine_connect")
                def set_statement_timeout(connection):
                    # SQLAlchemy has detected the actual server family by this point,
                    # including MariaDB reached via a mysql:// URL.
                    with connection.connection.dbapi_connection.cursor() as cursor:
                        timeout = ("max_statement_time=15" if connection.dialect.is_mariadb
                                   else "max_execution_time=15000")
                        cursor.execute("SET SESSION " + timeout)
                        cursor.execute("SET SESSION innodb_lock_wait_timeout=5")

        except (ValueError, sa.exc.ArgumentError):
            raise ValueError("Invalid or unsupported export database URL") from None

        metadata = sa.MetaData()
        def table(name, *columns):
            return sa.Table(prefix + name, metadata, *columns, mysql_charset="utf8mb4",
                            mysql_collate="utf8mb4_bin", mysql_engine="InnoDB",
                            mariadb_charset="utf8mb4", mariadb_collate="utf8mb4_bin", mariadb_engine="InnoDB")

        def keys():
            return (sa.Column("install_id", sa.String(128), primary_key=True),
                    sa.Column("call_id", sa.String(255), primary_key=True))

        def version_column():
            return sa.Column("record_version", sa.BigInteger, nullable=False)

        self.schema = table("schema", sa.Column("name", sa.String(40), primary_key=True),
                            sa.Column("version", sa.Integer, nullable=False))
        self.calls = table(
            "calls", *keys(), version_column(), sa.Column("deleted_at", sa.DateTime),
            sa.Column("id", sa.Text),
            *[sa.Column(n, sa.Text) for n in (*_REPORT_LABELS, *_FREE_TEXT, "caller_number",
                                              "called_number", "transfer_destination")],
            *[sa.Column(n, sa.JSON(none_as_null=True)) for n in _JSON_FIELDS],
            *[sa.Column(n, sa.Float) for n in _FLOAT_FIELDS],
            *[sa.Column(n, sa.Integer) for n in _INT_FIELDS],
            *[sa.Column(n, sa.DateTime) for n in _DATE_FIELDS],
            sa.Column("codec_alignment_ok", sa.Boolean),
        )
        def parent_fk():
            return sa.ForeignKeyConstraint(["install_id", "call_id"],
                [self.calls.c.install_id, self.calls.c.call_id], ondelete="CASCADE")
        self.turns = table("call_turns", *keys(), sa.Column("turn_index", sa.Integer, primary_key=True),
                           version_column(), *[sa.Column(n, sa.Float) for n in _TURN_FIELDS[1:-1]],
                           sa.Column("stack", sa.Text), parent_fk())
        self.events = table("call_stage_events", *keys(), sa.Column("event", sa.String(128), primary_key=True),
                            version_column(), sa.Column("at_ms", sa.BigInteger), sa.Column("source", sa.Text),
                            sa.Column("detail", sa.Text), parent_fk())

    def _insert_if_missing(self, conn, table, values):
        dialect = conn.dialect.name
        if dialect in ("mysql", "mariadb"):
            stmt = mysql.insert(table).values(**values)
            first_key = list(table.primary_key)[0]
            stmt = stmt.on_duplicate_key_update({first_key.name: first_key})
        else:
            insert = sqlite.insert if dialect == "sqlite" else postgresql.insert
            stmt = insert(table).values(**values).on_conflict_do_nothing(index_elements=list(table.primary_key))
        conn.execute(stmt)

    def ensure_schema(self) -> None:
        with self.engine.begin() as conn:
            if conn.dialect.name == "postgresql":
                # Concurrent first starts otherwise race on PostgreSQL's pg_type index
                # even when CREATE TABLE IF NOT EXISTS was requested.
                conn.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:name))"), {"name": self.schema.name})
            inspector = sa.inspect(conn)
            tables = (self.schema, self.calls, self.turns, self.events)
            existing = [t for t in tables if inspector.has_table(t.name)]
            if existing and self.schema not in existing:
                raise ValueError("Export table prefix is already in use")
            for table in existing:
                columns = {col["name"] for col in inspector.get_columns(table.name)}
                pk = inspector.get_pk_constraint(table.name)["constrained_columns"]
                if set(table.c.keys()) - columns or pk != [col.name for col in table.primary_key]:
                    raise ValueError("Incompatible export table definition")
            conn.execute(sa.schema.CreateTable(self.schema, if_not_exists=True))
            marker = {"name": "ava_call_export", "version": SCHEMA_VERSION}
            self._insert_if_missing(conn, self.schema, marker)
            if conn.execute(sa.select(self.schema.c.name, self.schema.c.version)).all() != [
                (marker["name"], SCHEMA_VERSION)
            ]:
                raise ValueError("Unsupported export schema version")
            for table in tables[1:]:
                conn.execute(sa.schema.CreateTable(table, if_not_exists=True))

    def _key(self, table, call_id):
        return sa.and_(table.c.install_id == self.install_id, table.c.call_id == call_id)

    def _values(self, record):
        clear = self.transcripts == self.numbers == "include"
        known = tuple(record.get(n) for n in ("caller_number", "called_number", "transfer_destination"))
        values = {n: _phone_safe(record.get(n), self.numbers, known) for n in _REPORT_LABELS}
        values.update({n: record.get(n) if clear else None for n in (*_FREE_TEXT, *_JSON_FIELDS)})
        values.update({n: record.get(n) for n in ("id", *_FLOAT_FIELDS, *_INT_FIELDS, "codec_alignment_ok")})
        values.update({n: _utc(record.get(n)) for n in _DATE_FIELDS})
        values.update({key: _number(record.get(key), self.numbers)
                       for key in ("caller_number", "called_number", "transfer_destination")})
        values["conversation_history"] = _transcript(record.get("conversation_history"), self.transcripts,
                                                    self.numbers, known)
        if not clear:
            stages = _stage_snapshot(record)
            if stages:
                values["diagnostics_snapshot"] = {"stage_events": _private_stages(stages, self.numbers, known)}
            # Send just the shape and status of tool activity under restricted policies.
            for name in ("tool_calls", "pre_call_tool_calls", "post_call_tool_calls"):
                tools = record.get(name)
                if isinstance(tools, list):
                    values[name] = [
                        {k: _phone_safe(tool[k], self.numbers, known) for k in ("name", "status")
                         if isinstance(tool.get(k), str)}
                        for tool in tools if isinstance(tool, dict)
                    ]
        values = sanitize_secrets(None, None, values)
        if clear:
            for name in ("call_metadata", "external_metadata", "call_metadata_updates"):
                values[name] = mask_business_data(values[name])
        return values

    def _erase_children(self, conn, call_id):
        for table in (self.turns, self.events):
            conn.execute(table.delete().where(self._key(table, call_id)))

    def export(self, records: list[dict], turns: dict[str, list[dict]]) -> None:
        with self.engine.begin() as conn:
            for record in sorted(records, key=lambda row: row["call_id"]):
                call_id = _identifier(record["call_id"], 255)
                version = _version(record["record_version"])
                identity = {"install_id": self.install_id, "call_id": call_id}
                # Obtain/lock the parent on all three dialects before replacing any
                # children. A version-zero stub is never committed on its own.
                self._insert_if_missing(conn, self.calls, {**identity, "record_version": 0})
                valid = sa.or_(self.calls.c.record_version < version,
                               sa.and_(self.calls.c.record_version == version, self.calls.c.deleted_at.is_(None)))
                updated = conn.execute(self.calls.update().where(self._key(self.calls, call_id), valid)
                                       .values(**self._values(record), deleted_at=None, record_version=version))
                if not updated.rowcount:
                    continue
                self._erase_children(conn, call_id)
                parent = {**identity, "record_version": version}
                turn_rows = [{**parent, **{n: row.get(n) for n in _TURN_FIELDS}} for row in turns.get(call_id, ())]
                if turn_rows:
                    for row in turn_rows:
                        row["stack"] = _phone_safe(row["stack"], self.numbers, (record.get("caller_number"), record.get("called_number")))
                    conn.execute(self.turns.insert(), turn_rows)
                observations = _stage_snapshot(record)
                event_rows = [
                    {**parent, "event": _identifier(name, 128), "at_ms": mark.get("at_ms"),
                     "source": _phone_safe(mark.get("source"), self.numbers),
                     "detail": mark.get("detail") if self.transcripts == self.numbers == "include" else None}
                    for name, mark in (observations.get("events") or {}).items() if isinstance(mark, dict)
                ]
                if event_rows:
                    conn.execute(self.events.insert(), event_rows)

    def tombstone(self, call_ids: list[str | tuple[str, int]]) -> None:
        """Prefer an outbox version; unversioned calls advance a live parent exactly once."""
        with self.engine.begin() as conn:
            items = [(item, None) if isinstance(item, str) else item for item in call_ids]
            for call_id, version in sorted(items, key=lambda item: item[0]):
                call_id = _identifier(call_id, 255)
                self._insert_if_missing(conn, self.calls, {"install_id": self.install_id, "call_id": call_id,
                                                         "record_version": 0})
                valid = self.calls.c.deleted_at.is_(None)
                if version is None:
                    next_version = self.calls.c.record_version + 1
                else:
                    next_version = _version(version)
                    valid = sa.or_(self.calls.c.record_version < version,
                                   sa.and_(self.calls.c.record_version == version, valid))
                blank = {c.name: None for c in self.calls.c if not c.primary_key}
                blank.update(record_version=next_version, deleted_at=datetime.now(timezone.utc).replace(tzinfo=None))
                deleted = conn.execute(self.calls.update().where(self._key(self.calls, call_id), valid).values(**blank))
                if deleted.rowcount:
                    self._erase_children(conn, call_id)

    def check(self) -> dict:
        try:
            self.ensure_schema()
            with self.engine.begin() as conn:
                probe = "probe-" + uuid.uuid4().hex
                conn.execute(self.calls.insert().values(install_id=self.install_id, call_id=probe, record_version=1))
                if conn.execute(self.calls.delete().where(self._key(self.calls, probe))).rowcount != 1:
                    raise RuntimeError("Probe row missing")
        except Exception as exc:
            # Driver messages can include URLs, credentials, query parameters and bound values.
            return {"ok": False, "error": f"Export database check failed ({type(exc).__name__})"}
        return {"ok": True, "error": None}

    def close(self) -> None:
        self.engine.dispose()
