"""Bounded private activity for Core-authorized chat requests."""
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
from datetime import datetime, timezone

from services import chat_links
from services.credential_spans import credential_spans
from services.account_audit import deliver_after_write, enqueue

MAX_ACTIONS = 10_000
MAX_TEXT = 2048
_KINDS = {'message', 'approval', 'dispatch', 'report', 'link'}
_RESULTS = {'completed', 'unlinked', 'rate_limited', 'unavailable', 'withheld', 'approved', 'undone', 'rejected', 'failed', 'unknown'}
# Free text can contain one-time credentials. Keep metadata only for those messages.
_SENSITIVE = re.compile(r'(?i)(?:\b(?:password|passcode|pin|secret|token|api[ _-]?key|authorization|bearer|link(?:ing)?[ -]?code)\b|\b(?:avs_|ava_|avl_|sk-|xox[baprs]-|gsk_|eyJ[A-Za-z0-9_-]{10,}\.)|\b[0-9]{7,12}:[A-Za-z0-9_-]{20,}|(?:^|\s)/link\b|\b[A-Za-z0-9_-]{32,}\b)')


class SettingChanged(ValueError):
    pass


def _store():
    return chat_links._store()


def _capture(db):
    row = db.execute('SELECT capture_text FROM assistant_activity_settings WHERE id=1').fetchone()
    return bool(row and row[0] == 1)


def settings():
    with closing(_store()._connect()) as db:
        return {'capture_text': _capture(db)}


def set_capture(enabled, *, expected, actor):
    if type(enabled) is not bool or type(expected) is not bool:
        raise ValueError('invalid activity setting')
    store = _store()
    with store.transaction() as db:
        before = _capture(db)
        if before != expected:
            raise SettingChanged()
        if before != enabled:
            db.execute('INSERT INTO assistant_activity_settings(id,capture_text) VALUES(1,?) '
                       'ON CONFLICT(id) DO UPDATE SET capture_text=excluded.capture_text', (int(enabled),))
            if not enabled:
                db.execute('UPDATE assistant_actions SET message_text=NULL WHERE message_text IS NOT NULL')
            enqueue(db,actor=actor,target='chat_activity',summary='Chat troubleshooting capture changed',
                    changes=[{'path':'capture_text','before':before,'after':enabled}])
    deliver_after_write(store)
    return {'capture_text': enabled}


def count_unlinked(channel, *, generation, installation_binding, day=None):
    """One saturating counter for the current installation and UTC day per channel."""
    today = (day or datetime.now(timezone.utc).date()).isoformat()
    with _store().transaction() as db:
        if not chat_links.active(db, channel, generation=generation, installation_binding=installation_binding):
            return
        db.execute("""INSERT INTO chat_unlinked_counts(channel,binding,day,requests) VALUES(?,?,?,1)
            ON CONFLICT(channel) DO UPDATE SET binding=excluded.binding, day=excluded.day,
            requests=CASE WHEN binding=excluded.binding AND day=excluded.day
                          THEN min(requests + 1, 2147483647) ELSE 1 END
            WHERE binding != excluded.binding OR day <= excluded.day""", (channel, installation_binding, today))


def record(*, account_id, channel, kind, result, message_text=None, revision=None, call_id=None):
    if channel not in chat_links.CHANNELS or kind not in _KINDS or result not in _RESULTS:
        raise ValueError('invalid activity metadata')
    if result == "unlinked":
        return None
    if revision is not None and (type(revision) is not int or not 0 < revision < 2**63):
        raise ValueError('invalid revision')
    if call_id is not None and (type(call_id) is not str or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', call_id)):
        raise ValueError('invalid call reference')
    with _store().transaction() as db:
        # Never accept a channel username or third-party handle as a Core actor.
        if account_id is not None and not db.execute('SELECT 1 FROM accounts WHERE id=?',(account_id,)).fetchone():
            account_id = None
        text = None
        if (kind == 'message' and result == 'completed' and account_id and _capture(db)
                and isinstance(message_text,str) and len(message_text) <= 8192
                and not _SENSITIVE.search(message_text) and not credential_spans(message_text, template=True)):
            text = ''.join(c for c in message_text[:MAX_TEXT] if c.isprintable() or c in '\n\t') or None
        row = db.execute('INSERT INTO assistant_actions(at,account_id,channel,kind,result,message_text,revision,call_id) '
                         'VALUES(?,?,?,?,?,?,?,?)',(datetime.now(timezone.utc).isoformat(timespec='seconds'),account_id,
                                                  channel,kind,result,text,revision,call_id))
        db.execute('DELETE FROM assistant_actions WHERE id <= ?', (row.lastrowid - MAX_ACTIONS,))
        return row.lastrowid


def recent(*, before=None, limit=25):
    if type(limit) is not int or not 1 <= limit <= 100 or (before is not None and (type(before) is not int or not 0 < before < 2**63)):
        raise ValueError('invalid activity page')
    with closing(_store()._connect()) as db:
        rows = db.execute('SELECT a.id,a.at,u.username AS actor,a.channel,a.kind,a.result,a.message_text,a.revision,a.call_id '
                          'FROM assistant_actions a LEFT JOIN accounts u ON a.account_id=u.id '
                          'WHERE a.id < ? ORDER BY a.id DESC LIMIT ?', (before or 2**63 - 1, limit + 1)).fetchall()
    visible = [dict(row) for row in rows[:limit]]
    ids = {row['call_id'] for row in visible if row['call_id']}
    records = {}
    if ids:
        # The history page opens a persisted record UUID, distinct from its ARI call ID.
        path = Path(os.getenv('CALL_HISTORY_DB_PATH','/app/data/call_history.db'))
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.2)) as db:
                marks = ','.join('?' for _ in ids)
                records = dict(db.execute(f'SELECT call_id,id FROM call_records WHERE call_id IN ({marks}) ORDER BY start_time,id', tuple(ids)))
        except (OSError, sqlite3.Error):
            pass
    for row in visible:
        row['record_id'] = records.get(row['call_id'])
    return {'actions': visible, 'next_before': visible[-1]['id'] if len(rows) > limit else None}
