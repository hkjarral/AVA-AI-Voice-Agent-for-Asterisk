"""Pipelines record when they were last saved through the Admin API (UTC); others report null."""
import sqlite3
from datetime import datetime, timezone

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import config

T1 = datetime(2026, 11, 25, 9, 30, tzinfo=timezone.utc)
T2 = datetime(2026, 11, 28, 14, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path, monkeypatch):
    from services import accounts, pipeline_edits
    path = tmp_path / 'accounts.db'
    monkeypatch.setattr(accounts, 'account_db_path', lambda: path)
    monkeypatch.setattr(accounts, '_legacy', lambda: {})
    accounts.AccountStore(path)
    return pipeline_edits, path


@pytest.fixture
def document(monkeypatch):
    current = {'pipelines': {'tour': {'stt': 'local_stt', 'llm': 'openai_llm', 'tts': 'local_tts'},
                             'desk': {'stt': 'local_stt', 'llm': 'openai_llm', 'tts': 'local_tts'}}}
    clock = [T1]

    def persist(text):
        current.clear()
        current.update(yaml.safe_load(text))
        return {'status': 'success'}

    monkeypatch.setattr(config, '_read_merged_config_dict', lambda: current)
    monkeypatch.setattr(config, 'persist_config_content', persist)
    from services import pipeline_edits
    monkeypatch.setattr(pipeline_edits, '_now', lambda: clock[0])
    return current, clock


def _save(current, change):
    doc = yaml.safe_load(yaml.safe_dump(current, sort_keys=False))
    change(doc)
    return config._save_editor_config(yaml.safe_dump(doc, sort_keys=False))


def test_migration_creates_table(store):
    _, path = store
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=41').fetchone()
        assert db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pipeline_edits'").fetchone()


def test_save_stamps_only_created_or_changed_pipelines(store, document):
    pipeline_edits, _ = store
    current, clock = document
    assert pipeline_edits.read() == {}
    _save(current, lambda d: d['pipelines']['tour'].update(llm='other_llm'))
    assert pipeline_edits.read() == {'tour': '2026-11-25T09:30:00+00:00'}
    clock[0] = T2
    _save(current, lambda d: d['pipelines'].update(night={'stt': 'local_stt', 'llm': 'openai_llm', 'tts': 'local_tts'}))
    assert pipeline_edits.read() == {'tour': '2026-11-25T09:30:00+00:00', 'night': '2026-11-28T14:00:00+00:00'}
    # Saving another section leaves pipeline times alone.
    _save(current, lambda d: d.update(llm={'model': 'changed'}))
    assert pipeline_edits.read() == {'tour': '2026-11-25T09:30:00+00:00', 'night': '2026-11-28T14:00:00+00:00'}


def test_deleted_pipeline_forgets_its_time(store, document):
    pipeline_edits, _ = store
    current, _ = document
    _save(current, lambda d: d['pipelines']['tour'].update(llm='other_llm'))
    _save(current, lambda d: d['pipelines'].pop('tour'))
    assert pipeline_edits.read() == {}


def test_failed_save_records_nothing(store, document, monkeypatch):
    pipeline_edits, _ = store
    current, _ = document
    monkeypatch.setattr(config, 'persist_config_content', lambda text: {'status': 'error'})
    _save(current, lambda d: d['pipelines']['tour'].update(llm='other_llm'))
    assert pipeline_edits.read() == {}


def test_stamp_failure_does_not_fail_the_save(store, document, monkeypatch):
    pipeline_edits, _ = store
    current, _ = document

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError('locked')
    monkeypatch.setattr(pipeline_edits, 'record', broken)
    result = _save(current, lambda d: d['pipelines']['tour'].update(llm='other_llm'))
    assert result == {'status': 'success'}


def test_list_returns_every_configured_pipeline_with_null_when_never_saved(store, document):
    current, _ = document
    _save(current, lambda d: d['pipelines']['tour'].update(llm='other_llm'))
    app = FastAPI()
    app.include_router(config.router, prefix='/api/config')
    body = TestClient(app).get('/api/config/pipelines').json()
    assert body == {'pipelines': [{'name': 'tour', 'updated_at': '2026-11-25T09:30:00+00:00'},
                                  {'name': 'desk', 'updated_at': None}]}


def test_list_tolerates_unreadable_edit_store(store, document, monkeypatch):
    pipeline_edits, _ = store

    def broken():
        raise sqlite3.OperationalError('locked')
    monkeypatch.setattr(pipeline_edits, 'read', broken)
    app = FastAPI()
    app.include_router(config.router, prefix='/api/config')
    body = TestClient(app).get('/api/config/pipelines').json()
    assert body == {'pipelines': [{'name': 'tour', 'updated_at': None}, {'name': 'desk', 'updated_at': None}]}


def test_migrations_41_and_42_rerun_without_losing_rows(store):
    from services import accounts
    pipeline_edits, path = store
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT 1 FROM schema_migrations WHERE version=42').fetchone()
        assert [r[1] for r in db.execute('PRAGMA table_info(bot_exchange_daily)')] == \
            ['installation_binding', 'day', 'delivered']
        assert [r[1] for r in db.execute('PRAGMA table_info(bot_exchange_daily)') if r[5]] == ['installation_binding', 'day']
        db.execute("INSERT INTO pipeline_edits VALUES('tour','2026-11-25T09:30:00+00:00')")
        db.execute("INSERT INTO bot_exchange_daily VALUES('fixture-binding','2026-11-28',2)")
        db.execute('PRAGMA user_version=40')
    accounts.AccountStore(path)
    accounts.AccountStore(path)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] >= 42
        assert db.execute('SELECT count(*) FROM schema_migrations WHERE version IN (41,42)').fetchone()[0] == 2
        assert db.execute('SELECT delivered FROM bot_exchange_daily').fetchall() == [(2,)]
    assert pipeline_edits.read() == {'tour': '2026-11-25T09:30:00+00:00'}


def test_pipeline_audio_reset_stamps_the_pipeline(store, document, monkeypatch):
    pipeline_edits, _ = store
    current, _ = document
    current['pipelines']['tour']['options'] = {'stt': {'sample_rate': 48000, 'language': 'en'}}

    async def persist(merged, *, trusted_profile_reset=None):
        return {'status': 'success'}
    monkeypatch.setattr(config, '_persist_audio_reset', persist)
    app = FastAPI()
    app.include_router(config.router, prefix='/api/config')
    assert TestClient(app).post('/api/config/pipelines/tour/audio/reset').status_code == 200
    assert pipeline_edits.read() == {'tour': '2026-11-25T09:30:00+00:00'}


def test_pipeline_audio_reset_without_overrides_records_nothing(store, document):
    pipeline_edits, _ = store
    app = FastAPI()
    app.include_router(config.router, prefix='/api/config')
    assert TestClient(app).post('/api/config/pipelines/tour/audio/reset').status_code == 200
    assert pipeline_edits.read() == {}
