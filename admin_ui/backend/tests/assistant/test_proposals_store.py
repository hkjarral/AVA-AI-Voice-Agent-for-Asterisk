"""The proposal proof and its invalidation share the operator's revision journal."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from threading import Event

import pytest

from services.principal import Principal
from services.revisions import Actor, RevisionStore

ADMIN = Principal('user', 'account-fixture', 'Display name', frozenset({'config.approve'}), True)
MISSING = {'missing': True}


@pytest.fixture
def site(tmp_path, monkeypatch):
    from assistant import proposals
    import settings

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setattr(settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setattr(settings, "CONFIG_PATH", str(tmp_path / "base.yaml"))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(tmp_path / "local.yaml"))
    (tmp_path / 'local.yaml').write_text('{}\n')
    (tmp_path / 'base.yaml').write_text('providers:\n  local:\n    api_key: fixture-hidden-value\n')
    return proposals


def change(path='greeting', after='Welcome'):
    return {'path': path, 'before': MISSING, 'after': after}


def draft(site, changes=None, kind='agent_update', target='agent:desk', reasons=None, summary='Update the welcome'):
    changes = [change()] if changes is None else changes
    if reasons is None:
        reasons = {item['path']: 'Match the requested behavior.' for item in changes}
    return site.create(kind, target, changes, reasons, summary, requested_by=ADMIN, requested_via='web')


def revision(target, group_id=None):
    return RevisionStore().begin(target=target, actor=Actor('fixture','user'), summary='Operator edit',
                                 changes=[], inverse=[], base_hash='', new_hash='', has_secret_change=False,
                                 group_id=group_id)


def test_create_revise_and_reopen(site):
    store = RevisionStore()
    rev = revision('agent:desk')
    store.commit(rev)
    first = draft(site)
    assert first['base_rev'] == rev and first['state'] == 'pending' and first['version'] == 1
    assert first['requested_by'] == ADMIN.id and first['applied_revs'] == []
    assert datetime.fromisoformat(first['expires_at']) - datetime.fromisoformat(first['created_at']) == timedelta(hours=24)
    proof = {key:first[key] for key in ('kind','target','base_rev','changes')}
    assert first['content_hash'] == hashlib.sha256(json.dumps(proof, sort_keys=True,separators=(',',':'), ensure_ascii=False).encode()).hexdigest()
    equivalent = draft(site, [dict(reversed(tuple(change().items())))])
    assert equivalent['content_hash'] == first['content_hash']
    updated = site.revise(first['id'], [change(after='Good morning')], {'greeting':'Shorter greeting.'}, by=ADMIN)
    assert updated['version'] == 2 and updated['content_hash'] != first['content_hash']
    assert site.get(first['id']) == updated and site.get('unknown') is None
    assert {r['id'] for r in site.list(target='agent:desk', state='pending')} == {first['id'],equivalent['id']}


def test_invalidation_joins_revision_commit_and_preserves_deciding_group(site):
    p, sibling = draft(site), draft(site)
    other = draft(site,target='agent:other')
    store = RevisionStore()
    unsuccessful = revision('agent:desk')
    store.fail(unsuccessful,'failed')
    assert site.get(p['id'])['state'] == 'pending'
    winner = revision('agent:desk',p['id'])
    with store._connect() as db:
        db.execute('BEGIN IMMEDIATE')
        store._finish(db, winner, 'committed', None)
        assert db.execute('SELECT state FROM proposals WHERE id=?',(sibling['id'],)).fetchone()[0] == 'superseded'
        db.rollback()
    assert site.get(sibling['id'])['state'] == 'pending'
    store.commit(winner)
    assert site.get(sibling['id'])['state'] == 'superseded'
    assert site.get(p['id'])['state'] == site.get(other['id'])['state'] == 'pending'
    assert site.supersede_for('agent:desk') == 1
    with pytest.raises(ValueError,match='superseded'):
        site.revise(p['id'],[change()],{'greeting':'Use it.'},by=ADMIN)


def test_lock_covers_revision_read_through_insert(site, monkeypatch):
    from services.config_writers import writer_lock
    entered, release, started = Event(), Event(), Event()
    current = site.current_revision
    def pause(target):
        value = current(target)
        entered.set()
        assert release.wait(5)
        return value
    monkeypatch.setattr(site,'current_revision',pause)
    def edit():
        started.set()
        store = RevisionStore()
        with writer_lock(store):
            store.commit(revision('agent:desk'))
    with ThreadPoolExecutor(2) as pool:
        creation = pool.submit(draft,site)
        assert entered.wait(5)
        # An independently opened descriptor cannot lock the same journal while
        # create is between its base-revision observation and insertion.
        import fcntl
        with RevisionStore().path.with_suffix(".writer.lock").open("rb") as other:
            with pytest.raises(BlockingIOError):
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        mutation = pool.submit(edit)
        assert started.wait(5)
        release.set()
        created = creation.result()
        mutation.result()
    assert site.get(created['id'])['state'] == 'superseded'


def test_expiration_and_base_yaml_invalidation(site):
    item = draft(site)
    seen = datetime.fromisoformat(item['created_at'])
    assert site.expire_due(seen) == 0
    assert site.expire_due(seen + timedelta(days=1)) == 1
    assert site.get(item['id'])['state'] == 'expired'
    yaml = draft(site,[change('vad.vad_mode','local')],'setting_change','yaml')
    base = revision('yaml:base')
    RevisionStore().commit(base)
    assert site.get(yaml['id'])['state'] == 'superseded'
    assert site.expire_due(seen + timedelta(days=3)) == 0


@pytest.mark.parametrize(('parts','error'), [
    ({'target':'env'}, 'not_proposable'),
    ({'target':'agent:../../etc'}, 'not_proposable'),
    ({'changes':[change('extra_json.transfer_destination', '123')]}, 'not_proposable'),
    ({'changes':[change('providers.secret_key','fake')]}, 'secret_in_proposal'),
    ({'changes':[change('greeting',{'secret':True})]}, 'secret_in_proposal'),
    ({'changes':[change('tools_json',['hangup', 'https://example.invalid/private'])]}, 'secret_in_proposal'),
    ({'changes':[change('extra_json',{'pipeline':'x'})]}, 'not_proposable'),
    ({'summary':'Use api_key=fixture-private'}, 'secret_in_proposal'),
    ({'reasons':{'greeting':'Use fixture-hidden-value.'}}, 'secret_in_proposal'),
    ({'changes':[dict(change(), before='Bearer fixture-private')]}, 'secret_in_proposal'),
    ({'changes':[change(after='Call +1 (202) 555-0100.')]}, 'not_proposable'),
    ({'summary':'Route to sip:private@example.invalid'}, 'not_proposable'),
    ({'summary':'See https://example.invalid'}, 'not_proposable'),
    ({'summary':'Use hooks.example.invalid:8043'}, 'not_proposable'),
    ({'summary':'Use [2001:db8::7]:5040'}, 'not_proposable'),
    ({'summary':'Dial extension: 1234'}, 'not_proposable'),
    ({'changes':[change(after={'$yaml':['unknown','fixture-private']})]}, 'not_proposable'),
    ({'changes':[change(after='\ud800')]}, 'not_proposable'),
    ({'kind':'setting_change','target':'yaml','changes':[change('vad.confidence_threshold',float('nan'))]}, 'not_proposable'),
    ({'reasons':{}}, 'missing_reason'),
    ({'changes':[change(), change(after='Elsewhere')]}, 'not_proposable'),
    ({'kind':'setting_change','target':'yaml','changes':[change('vad.unknown',3)]}, 'not_proposable'),
    ({'kind':'setting_change','target':'yaml','changes':[change('vad.energy_threshold','3')]}, 'not_proposable'),
])
def test_closed_and_private_before_persistence(site, tmp_path, parts, error):
    with pytest.raises(ValueError, match=error):
        draft(site,**parts)
    assert site.list() == []
    for db_file in tmp_path.glob('*.db*'):
        assert b'fixture-private' not in db_file.read_bytes() and b'fixture-hidden-value' not in db_file.read_bytes()


def test_manual_base_edit_invalidates_existing_effective_settings(site, tmp_path):
    item = draft(site, [change('vad.energy_threshold', 1000)], 'setting_change', 'yaml')
    (tmp_path / 'base.yaml').write_text('vad:\n  energy_threshold: 1500\n')
    site.current_revision('yaml')
    assert site.get(item['id'])['state'] == 'superseded'
    assert RevisionStore().last_committed('yaml:base').actor_type == 'external'


def test_optional_capture_and_revision_proofs(site):
    item = draft(site)
    updated = site.revise(item['id'], [change(after='Hello')], {'greeting':'Use the shorter welcome.'},
                          by=ADMIN, expected_version=item['version'], expected_content_hash=item['content_hash'])
    with pytest.raises(ValueError, match='stale_proof'):
        site.revise(item['id'], [change()], {'greeting':'Use another greeting.'}, by=ADMIN,
                    expected_version=item['version'], expected_content_hash=item['content_hash'])
    assert site.get(item['id']) == updated
    with pytest.raises(ValueError, match='superseded'):
        site.create('agent_update', 'agent:desk', [change()], {'greeting':'Use a shorter welcome.'},
                    'Change welcome', requested_by=ADMIN, requested_via='web', expected_base_rev=999)
    assert len(site.list()) == 1


def test_safe_request_source_is_separate_from_account_identity(site):
    args = ('agent_update','agent:desk',[change()],{'greeting':'Use the welcome.'},'Update greeting')
    proto = site.create(*args, requested_by=ADMIN, requested_via='assistant')
    assert proto['requested_via'] == 'assistant' and proto['requested_by'] == ADMIN.id
    with pytest.raises(ValueError, match='secret_in_proposal'):
        site.create(*args, requested_by=ADMIN, requested_via='fixture-hidden-value')
    assert site.list() == [proto]


def test_review_quotes_bind_the_card_and_do_not_survive_an_edit(site):
    from services.chat_approval import _render
    values = [change()]
    quotes = {"slug": "Desk", "changes.greeting": "Welcome"}
    item = site.create("agent_update", "agent:desk", values, {"greeting":"Requested."}, "Change greeting",
                       requested_by=ADMIN, requested_via="web", operator_quotes=quotes)
    assert item["operator_quotes"] == quotes
    assert item["content_hash"] != draft(site, values)["content_hash"]
    card, proof = _render(site.get(item["id"]))
    assert proof["hash"] == item["content_hash"]
    assert any(key.startswith("You said") and "Welcome" in value for key, value in card["card"]["fields"])
    edited = site.revise(item["id"], [change(after="Hello")], {"greeting":"Edited."}, by=ADMIN)
    assert edited["operator_quotes"] == {}
    with pytest.raises(ValueError):
        site.create("agent_update", "agent:desk", values, {"greeting":"Requested."}, "Change greeting",
                    requested_by=ADMIN, requested_via="web", operator_quotes={"slug":"fixture-hidden-value"})
