import hashlib
import json
from pathlib import Path

import pytest

import settings
from services import config_writers as writers
from services.config_actor import Actor
from services.revisions import RevisionStore
from src.core import agent_revision_marker as marker


ALICE = Actor('alice', 'user')
BOB = Actor('bob', 'user')


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTS_DB_PATH',str(tmp_path/'agents.db'))
    for name, filename in [('LOCAL_CONFIG_PATH','local.yaml'),('CONFIG_PATH','base.yaml'),('ENV_PATH','.env')]:
        monkeypatch.setattr(settings,name,str(tmp_path/filename))
    return tmp_path


def test_installed_document_hashes_and_secret_path_digests_are_keyed(local):
    from services.config_state import snapshot
    path=Path(settings.LOCAL_CONFIG_PATH)
    old='headers: {one: "1234", two: "1234"}\n'
    new=old+'label: ok\n'
    path.write_text(old)
    rev=writers.write_yaml(new, actor=ALICE, summary='Public change')
    row=RevisionStore().get(rev)
    digest, flat=RevisionStore().baseline('yaml')
    plain=lambda raw: hashlib.sha256(raw.encode()).hexdigest()
    assert row.base_hash != plain(old) and digest==row.new_hash!=plain(new)
    assert flat['headers.one']['secret_hmac'] != flat['headers.two']['secret_hmac']
    another=snapshot(RevisionStore(),'agent:other',{'headers':{'one':'1234'}},())
    assert flat['headers.one'] != another['headers.one']
    assert oct((local/'revision-state.key').stat().st_mode & 0o777)=='0o600'
    for file in local.glob('config_revisions.db*'):
        assert plain(old).encode() not in file.read_bytes() and plain(new).encode() not in file.read_bytes()


def test_engine_receipt_is_not_a_plain_hash_of_document_fingerprints(local):
    pairs=[marker.change_pair(None,{'slug':'a','extra_json':'{"password":"1234"}'})]
    plain=hashlib.sha256(marker.canonical(sorted(pairs)).encode()).hexdigest()
    marker.append_receipt(local/'agents.db',marker.IMPORT,pairs)
    receipt=json.loads((local/'agents.db.engine-migrations.jsonl').read_text())
    assert receipt['checksum'] != plain


@pytest.mark.parametrize('nested',[True,False])
def test_undo_compares_whole_outer_list_despite_matching_leaf(local,nested):
    path=Path(settings.LOCAL_CONFIG_PATH)
    def text(values):
        rows=[{'parameters': [{'type':value}]} for value in values] if nested else [{'type':value} for value in values]
        return json.dumps({'items':rows})
    path.write_text(text(['first','old','new']))
    rev=writers.write_yaml(text(['first','new','new']),actor=ALICE,summary='Changed second item')
    writers.write_yaml(text(['new','new','last']),actor=BOB,summary='Reordered')
    before=path.read_bytes()
    result=writers.undo(rev,actor=ALICE)
    assert not result.ok and path.read_bytes()==before
    assert result.conflicts[0]['path']=='items' and result.conflicts[0]['actor_id']=='bob'


def test_legacy_index_edit_without_list_guard_refuses(local):
    store=RevisionStore()
    delta={'path':'items[1].type','before':'a','after':'b'}
    rev=store.begin(target='yaml',actor=ALICE,summary='Older row',changes=[delta],
                    inverse=[{**delta,'before':'b','after':'a'}],base_hash='old',new_hash='new',has_secret_change=False)
    store.commit(rev)
    path=Path(settings.LOCAL_CONFIG_PATH); path.write_text('items: [{type: x}, {type: b}]')
    before=path.read_bytes()
    assert not writers.undo(rev,actor=BOB).ok
    assert path.read_bytes()==before


def test_agent_nested_array_guard_is_private_and_allows_unrelated_edits(local):
    from agents_store import AgentsStore
    from services.agent_writes import write_agent
    def field(values):
        return json.dumps({'parameters':[{'type':v,'headers':{'X-Custom':'known-private-token'}} for v in values]})
    with AgentsStore() as store:
        store.create(display_name='Sales',provider='local',prompt='Hi',extra_json=field(['a','b','c']))
        _, rev=write_agent('update','sales',{'extra_json':field(['a','c','c'])},actor=ALICE,summary='List edit')
        write_agent('update','sales',{'greeting':'separate'},actor=BOB,summary='Greeting')
        result=writers.undo(rev,actor=ALICE)
        assert result.ok and store.get_by_slug('sales')['greeting']=='separate'
        _, rev=write_agent('update','sales',{'extra_json':field(['a','c','c'])},actor=ALICE,summary='List edit again')
        write_agent('update','sales',{'extra_json':field(['c','c','d'])},actor=BOB,summary='Shift list')
        failure=writers.undo(rev,actor=ALICE)
        assert not failure.ok and failure.conflicts[0]['path']=='extra_json.parameters'
        assert 'known-private-token' not in str(failure.conflicts)
        assert 'known-private-token' not in str(RevisionStore().list_guards(rev))


def test_v3_upgrade_removes_plain_document_fingerprints_and_rebinds_legacy_fields(local):
    import sqlite3
    from services.config_state import snapshot
    store=RevisionStore()
    old=hashlib.sha256(b'fixture with a short synthetic password').hexdigest()
    inner='a'*64
    with sqlite3.connect(store.path) as db:
        db.execute('DELETE FROM schema_migrations WHERE version>=4')
        db.execute('INSERT INTO config_state VALUES (?,?,?)',('env',old,json.dumps({
            'API_KEY':{'secret_hmac':inner},'PASSWORD':{'secret_hmac':inner}})))
        db.execute("INSERT INTO config_revisions(ts,actor_id,actor_type,target,summary,changes,inverse,base_hash,new_hash,has_secret_change,state) VALUES ('now','sys','system','env','x','[]','[]',?,?,1,'committed')",(old,old))
    receipt=local/'agents.db.engine-migrations.jsonl'
    receipt.write_text(json.dumps({'checksum':old,'operation':marker.IMPORT,'count':1,'time':1})+'\n')
    reopened=RevisionStore()
    digest, flat=reopened.baseline('env')
    assert digest==reopened.get(1).new_hash and digest!=old
    assert flat['API_KEY']!=flat['PASSWORD']
    assert old not in receipt.read_text()
    for file in local.glob('config_revisions.db*'):
        assert old.encode() not in file.read_bytes() and inner.encode() not in file.read_bytes()
    assert RevisionStore().baseline('env')==(digest,flat)


def test_old_reader_defers_physical_cleanup_until_next_open(local):
    import sqlite3
    from contextlib import closing
    store=RevisionStore()
    old=hashlib.sha256(b'old fingerprint fixture').hexdigest()
    with closing(sqlite3.connect(store.path)) as writer, writer:
        writer.execute('DELETE FROM schema_migrations WHERE version=4')
        writer.execute('INSERT INTO config_state VALUES (?,?,?)',('env',old,'{}'))
    with closing(sqlite3.connect(store.path)) as reader:
        reader.execute('BEGIN')
        assert reader.execute('SELECT hash FROM config_state').fetchone()[0]==old
        updated=RevisionStore()
        assert updated.baseline('env')[0]!=old
        with closing(sqlite3.connect(store.path)) as status:
            assert status.execute('SELECT version FROM revision_privacy_cleanup').fetchall()
    RevisionStore()
    with closing(sqlite3.connect(store.path)) as status:
        assert status.execute('SELECT version FROM revision_privacy_cleanup').fetchall()==[]
    for file in local.glob('config_revisions.db*'):
        assert old.encode() not in file.read_bytes()
