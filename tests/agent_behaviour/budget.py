"""Crash-safe experiment spend ledger. Reservations survive unknown outcomes.

Keep this SQLite file outside disposable checkouts. Never delete/reset it to retry.
Amounts are decimal USD; no credential or message payload is persisted here.
"""
import json
from contextlib import contextmanager
import sqlite3
from decimal import Decimal
from pathlib import Path


class BudgetError(RuntimeError):
    pass


def money(value):
    result = Decimal(str(value))
    if not result.is_finite() or result < 0:
        raise BudgetError('Invalid nonnegative USD amount')
    return result


class BudgetLedger:
    def __init__(self, path, global_cap='20', run_cap=None):
        self.path = Path(path)
        self.global_cap = money(global_cap)
        self.run_cap = money(run_cap) if run_cap is not None else None
        if self.global_cap > Decimal('20'):
            raise BudgetError('Experiment global cap cannot exceed USD 20')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, cap TEXT NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS attempts (id TEXT PRIMARY KEY, run TEXT NOT NULL, reserved TEXT NOT NULL, charged TEXT NOT NULL, status TEXT NOT NULL, metadata TEXT NOT NULL, usage TEXT)')
            db.execute('CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, cap TEXT)')
            db.execute('INSERT OR IGNORE INTO settings VALUES (1, ?)', (str(self.global_cap),))
            if money(db.execute('SELECT cap FROM settings WHERE id=1').fetchone()[0]) != self.global_cap:
                raise BudgetError('Persisted global cap differs; cannot reset ledger')

    @contextmanager
    def _connection(self):
        db = sqlite3.connect(str(self.path), timeout=30, isolation_level='IMMEDIATE')
        try:
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db
        finally:
            db.close()

    def total(self):
        with self._connection() as db:
            return sum((money(row[0]) for row in db.execute('SELECT charged FROM attempts')), Decimal(0))

    def reserve(self, attempt_id, run_id, amount, metadata):
        amount = money(amount)
        if not attempt_id or not run_id or amount <= 0:
            raise BudgetError('Attempt, run and positive reservation required')
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM attempts WHERE id=?', (attempt_id,)).fetchone():
                raise BudgetError('Attempt already exists; use a new explicit retry ID')
            cap = str(self.run_cap) if self.run_cap is not None else None
            db.execute('INSERT OR IGNORE INTO runs VALUES (?, ?)', (run_id, cap))
            if db.execute('SELECT cap FROM runs WHERE id=?', (run_id,)).fetchone()[0] != cap:
                raise BudgetError('Persisted run cap differs')
            if any(money(charged) > money(reserved) for reserved, charged in
                   db.execute('SELECT reserved, charged FROM attempts')):
                raise BudgetError('Unexpected usage overage requires accounting review')
            rows = db.execute('SELECT run, charged FROM attempts').fetchall()
            total = sum((money(v) for _, v in rows), Decimal(0))
            run_total = sum((money(v) for r, v in rows if r == run_id), Decimal(0))
            if total + amount > self.global_cap or (self.run_cap is not None and run_total + amount > self.run_cap):
                raise BudgetError('Request would exceed experiment budget')
            db.execute('INSERT INTO attempts VALUES (?, ?, ?, ?, ?, ?, NULL)',
                       (attempt_id, run_id, str(amount), str(amount), 'reserved', json.dumps(metadata, sort_keys=True)))

    def settle(self, attempt_id, actual, usage):
        actual = money(actual)
        encoded = json.dumps(usage, sort_keys=True)
        with self._connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT charged, status, usage FROM attempts WHERE id=?', (attempt_id,)).fetchone()
            if row is None:
                raise BudgetError('Unknown attempt')
            if row[1] == 'settled':
                if money(row[0]) == actual and row[2] == encoded:
                    return
                raise BudgetError('Conflicting settlement')
            # Unexpected overage is recorded in full, blocking subsequent traffic.
            db.execute('UPDATE attempts SET charged=?, status=?, usage=? WHERE id=?',
                       (str(actual), 'settled', encoded, attempt_id))
