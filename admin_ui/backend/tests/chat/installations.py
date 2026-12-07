"""Synthetic, offline adapter installations for chat authority fixtures."""
from contextlib import closing

from services import bot_control, chat_links


def activate(store, *, extra_channels=()):
    settings = bot_control.configure({"expected":0, "enabled":True,
        "telegram_token":"123456789:offline_test_token_material"}, actor="fixture")
    bot_control.control({"op":"connected", "api_version":2, "channel":"telegram",
        "install_id":settings["install_id"], "generation":settings["generation"], "bot_id":"123456789"})
    with store.transaction() as db:
        for channel in extra_channels:
            db.execute("UPDATE chat_channel_settings SET generation=?,enabled=1 WHERE channel=?",
                       (settings["generation"],channel))
            db.execute("INSERT INTO chat_installations VALUES(?,?,lower(hex(randomblob(16))),?,1)",
                       (channel, "fixture-installation", settings["generation"]))


def source(channel="telegram"):
    with closing(chat_links._store()._connect()) as db:
        row = chat_links.active(db, channel)
        return {"generation":row["generation"], "installation_binding":row["binding"]}


def counted(n):
    """Ask AVA's answer to a count question, now that no phrase is matched by the gateway."""
    from unittest.mock import AsyncMock
    from assistant.runtime import Answer, ModelInfo
    return AsyncMock(return_value=Answer(text=f"{n} call{'' if n == 1 else 's'} today.",
                                         model=ModelInfo(provider="fixture", model="local")))
