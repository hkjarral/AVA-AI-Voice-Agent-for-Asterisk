"""The Telegram rename respects Telegram's long retry_after across restarts and runs only when the name changed."""
import asyncio
import logging

import httpx

from services import bot_control, business_profile, chat_links, telegram_admin

from .test_bot_onboarding import TOKEN, site, telegram  # noqa: F401 - the Admin site fixture

LIMITED = {"ok": False, "error_code": 429, "description": "Too Many Requests: retry after 30000",
           "parameters": {"retry_after": 30000}}


def _ok(request):
    return httpx.Response(200, json={"ok": True, "result": True})


def _state():
    from contextlib import closing
    with closing(chat_links._store()._connect()) as db:
        return dict(chat_links.setup_state(db))


def test_a_long_retry_after_is_kept_and_respected_after_a_restart(site, monkeypatch, caplog):
    bot_control.configure({"expected": 0, "enabled": True, "telegram_token": TOKEN}, actor="fixture")
    now = [1_000_000.0]
    monkeypatch.setattr(telegram_admin, "_now", lambda: now[0])
    calls = telegram(monkeypatch, lambda r: httpx.Response(429, json=LIMITED))
    assert asyncio.run(telegram_admin.sync_names()) == "failed" and len(calls) == 1
    assert float(_state()["telegram_name_sync_not_before"]) == 1_000_000.0 + 30000
    # A restart keeps nothing in memory: the deadline is read from the setup state.
    calls = telegram(monkeypatch, _ok)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=telegram_admin.__name__):
        now[0] += 3600
        assert asyncio.run(telegram_admin.sync_names()) == "deferred"
    assert calls == [] and _state()["telegram_name_sync"] == "failed"
    skipped = [r for r in caplog.records if r.name == telegram_admin.__name__]
    assert [r.levelno for r in skipped] == [logging.INFO]
    now[0] += 30000
    assert asyncio.run(telegram_admin.sync_names()) == "ok" and len(calls) == 2
    assert _state()["telegram_name_sync_not_before"] is None


def test_no_call_when_the_name_is_unchanged(site, monkeypatch):
    bot_control.configure({"expected": 0, "enabled": True, "telegram_token": TOKEN}, actor="fixture")
    calls = telegram(monkeypatch, _ok)
    assert asyncio.run(telegram_admin.sync_names()) == "ok" and len(calls) == 2
    assert asyncio.run(telegram_admin.sync_names()) == "ok" and len(calls) == 2
    assert _state()["telegram_name_sync"] == "ok"
    monkeypatch.setattr(business_profile, "for_assistant", lambda: business_profile.Profile(bot_name="Front Desk"))
    assert asyncio.run(telegram_admin.sync_names()) == "ok" and len(calls) == 4
    assert b'"Front Desk"' in calls[2].content
