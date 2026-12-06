from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from services import chat_conversation, chat_feed_pacing, chat_links
from .test_apply import draft, people


@pytest.mark.asyncio
async def test_repeated_mixed_references_use_bounded_store_opens_and_current_grants(draft, people, monkeypatch):
    from assistant import proposals
    from services import call_feed_actions

    store, actor, proposal = draft
    _, (_, other, _) = people
    now = call_feed_actions.now()
    pages = [("visible", actor, 1, now + 60), ("hidden", actor, 0, now + 60),
             ("expired", actor, 1, now - 1), ("other-person", other, 1, now + 60)]
    with store.transaction() as db:
        for batch, person, visible, expiry in pages:
            db.execute("""INSERT INTO chat_feed_batches(batch,link_id,base_cursor,last_seq,selection,scope,
                         grouped,visible,created,expires) VALUES(?,?,0,1,'',?,1,?,?,?)""",
                       (batch, person.link_id, chat_feed_pacing.scope(person), visible, now, expiry))
            db.execute("INSERT INTO chat_feed_pages VALUES(?,?,0)", ("page-" + batch, batch))
    refs = [{"kind": "feed_batch", "id": batch} for batch, *_ in pages]
    refs += [{"kind": "proposal", "id": proposal["id"]}, {"kind": "proposal", "id": "f"*32}]
    history = SimpleNamespace(turns=[{"question":"","reply":"Receipt","refs":refs*8} for _ in range(10)], notes=[])
    from unittest.mock import Mock
    accounts = Mock(wraps=chat_links._store)
    revisions = Mock(wraps=proposals.RevisionStore)
    monkeypatch.setattr(chat_links, "_store", accounts)
    monkeypatch.setattr(proposals, "RevisionStore", revisions)
    rendered = await chat_conversation.Conversation(actor, actor.external_id, history).prior_messages()
    items = json.loads(rendered[-1]["content"])["untrusted_previous_exchange"]["items"]
    assert [item["position"] for item in items] == [n for i in range(8) for n in (6*i+1,6*i+5)]
    assert items[0]["open_command"].endswith("page-visible") and items[1]["id"] == proposal["id"]
    assert accounts.call_count <= 3
    assert revisions.call_count == 1
    # An expired proposal can never be restored by a still-valid chat grant.
    proposals.expire_due(datetime.now(timezone.utc) + timedelta(days=31))
    after = await chat_conversation.Conversation(actor, actor.external_id, history).prior_messages()
    assert proposal["id"] not in str(after)
