from .installations import activate, source
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3

import pytest

from services import chat_links as links
from services.accounts import AccountStore


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    root = tmp_path / "admin"
    root.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(root))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    store = AccountStore()
    activate(store, extra_channels=("slack", "whatsapp"))
    a = store.create("desk-one","synthetic-password","viewer",())
    b = store.create("desk-two","synthetic-password","viewer",())
    now = [1000000.]
    monkeypatch.setattr(links, "_now", lambda: now[0])
    return store, a.id, b.id, now


def test_code_is_shown_once_usable_only_in_channel_and_expires(site):
    store, owner, _, now = site
    issued = links.issue(owner,"telegram")
    code = issued["code"]
    assert code.encode() not in store.path.read_bytes()
    assert not links.redeem("slack","first",code, **source('slack'))
    assert links.redeem("telegram","first",code, **source())
    assert not links.redeem("telegram","second",code, **source())
    assert code not in json.dumps(links.list_links(owner))
    other = links.issue(owner,"slack")["code"]
    now[0] += 600
    assert not links.redeem("slack","first",other, **source('slack'))


def test_racing_redemption_has_one_owner_and_does_not_replace_existing_link(site):
    _, owner, other, _ = site
    code = links.issue(owner,"telegram")["code"]
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(lambda _: links.redeem("telegram","person",code, **source()),range(2)))
    assert sorted(outcomes)==[False,True]
    assert not links.redeem("telegram","person",links.issue(other,"telegram")["code"], **source())
    own=links.list_links(owner)
    assert len(own)==1 and own[0]["external_id"]=="person"
    assert not links.remove_link(own[0]["id"],owner=other)
    assert links.remove_link(own[0]["id"],owner=owner)
    assert links.list_links(owner)==[]


def test_disable_and_delete_revoke_pending_code_and_stop_identity_resolution(site):
    store, owner, _, _ = site
    assert links.redeem("slack","user",links.issue(owner,"slack")["code"], **source('slack'))
    code=links.issue(owner,"whatsapp")["code"]
    assert links.resolve_account("slack","user")==owner
    store.set_disabled(owner,True)
    assert links.resolve_account("slack","user") is None and not links.redeem("whatsapp","user",code, **source('whatsapp'))
    store.set_disabled(owner,False)
    assert not links.redeem("whatsapp","user",code, **source('whatsapp'))
    store.delete(owner)
    assert links.resolve_account("slack","user") is None
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT count(*) FROM chat_links WHERE account_id=?",(owner,)).fetchone()[0]==0


def test_codes_are_limited_per_account_and_groups_default_to_counts(site):
    _, owner, other, now = site
    for _ in range(5):
        links.issue(owner,"telegram")
    with pytest.raises(links.RateLimited):
        links.issue(owner,"slack")
    assert links.issue(other,"telegram")["code"]
    now[0]+=600
    assert links.issue(owner,"slack")["code"]
    links.allow_group("telegram","group",owner=owner)
    assert links.groups()[0]["audience"]=="counts"
    assert links.remove_group("telegram","group")
    assert not links.groups()
    with pytest.raises(links.Refused):
        links.issue("recovery","telegram")


def test_expected_link_id_matches_only_the_successful_current_code(site):
    import hashlib
    import re

    _, owner, other, _ = site
    first, second, duplicate = (links.issue(owner, "telegram") for _ in range(3))
    expected = second["expected_link_id"]
    assert re.fullmatch("[0-9a-f]{32}", expected)
    assert expected != first["expected_link_id"]
    assert expected != hashlib.sha256(second["code"].encode()).hexdigest()[:32]
    assert not links.redeem("telegram", "someone", expected, **source())
    assert not links.redeem("telegram", "someone", second["code"], **{**source(), "generation":0})
    assert links.redeem("telegram", "someone", first["code"], **source())
    assert not links.redeem("telegram", "someone", duplicate["code"], **source())
    assert [row["id"] for row in links.list_links(owner)] == [first["expected_link_id"]]
    assert links.redeem("telegram", "someone-else", second["code"], **source())
    assert {row["id"] for row in links.list_links(owner)} == {first["expected_link_id"],expected}
    assert links.list_links(other) == []
    assert links.remove_link(expected, owner=owner)
    assert [row["id"] for row in links.list_links(owner)] == [first["expected_link_id"]]
