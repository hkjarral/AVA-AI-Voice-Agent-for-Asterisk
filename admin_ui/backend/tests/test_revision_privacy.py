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


def test_engine_marker_carries_no_hash_or_key(local):
    marker.append_receipt(local/'agents.db', marker.IMPORT, 1)
    receipt = json.loads((local/'agents.db.engine-migrations.jsonl').read_text())
    assert set(receipt) == {'time', 'version', 'operation', 'count'}
    assert not (local/'revision-state.key').exists()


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


def test_v6_scrub_removes_historical_credentials_from_revisions_baseline_and_pending_checkpoint(local):
    import sqlite3
    from contextlib import closing
    token='fixture-m1-journal-leak'
    cases=[
        ('env','SMTP_PASS',token+'-env'),
        ('env','CACHE_DSN','redis://user:'+token+'-dsn@cache.invalid/0'),
        ('yaml','providers.example.base_url','https://provider.invalid/v1?custom='+token+'-query'),
        ('yaml','contexts.c.tool_overrides.lookup.url','https://hook.invalid/'+token+'-path'),
        ('agent:sales','extra_json.tool_overrides.lookup.url','https://hooks.slack.com/services/'+token+'-agent'),
        ('agent:sales','tools_json.lookup.url','https://hook.invalid/'+token+'-legacy-tools'),
        ('agent:sales','mcp_json.servers.lookup.url','https://mcp.invalid/'+token+'-mcp'),
    ]
    store=RevisionStore()
    with closing(sqlite3.connect(store.path)) as db, db:
        db.execute('DELETE FROM schema_migrations WHERE version=6')
        for target,path,value in cases:
            change={'path':path,'before':'public-replaced','after':value}
            inv={**change,'after':'public-replaced','before':value}
            rev=db.execute("""INSERT INTO config_revisions(ts,actor_id,actor_type,target,summary,changes,inverse,
                base_hash,new_hash,has_secret_change,state) VALUES ('now','alice','user',?,'older change',?,?,?, ?,0,'pending')""",
                (target,json.dumps([change]),json.dumps([inv]),store.document_digest('a'),store.document_digest('b'))).lastrowid
            db.execute('UPDATE config_revisions SET apply_plan=? WHERE rev=?',
                       (json.dumps({'steps':[{'service':'ai_engine','method':'restart','endpoint':token}]}),rev))
            db.execute('INSERT INTO revision_checkpoints VALUES (?,?)',(rev,json.dumps({path:value})))
            previous=db.execute('SELECT flat FROM config_state WHERE target=?',(target,)).fetchone()
            flat=json.loads(previous[0]) if previous else {}
            flat.update({path:value,'public_field':'keep-public-value'})
            db.execute('INSERT OR REPLACE INTO config_state VALUES (?,?,?)',(target,store.document_digest('b'),json.dumps(flat)))
    assert token.encode() in store.path.read_bytes()
    upgraded=RevisionStore()
    with closing(sqlite3.connect(upgraded.path)) as db:
        assert db.execute('SELECT count(*) FROM schema_migrations WHERE version=6').fetchone()[0]==1
        assert db.execute('SELECT count(*) FROM config_revisions WHERE has_secret_change=1').fetchone()[0]==len(cases)
        for target,path,_ in cases:
            _,flat=upgraded.baseline(target)
            stored_path = path.split('.',1)[0] if target.startswith('agent:') else path
            assert set(flat[stored_path])=={'secret_hmac'} and flat['public_field']=='keep-public-value'
        for value, in db.execute('SELECT flat FROM revision_checkpoints'):
            assert token not in value and 'secret_hmac' in value
        for row in upgraded.list():
            assert row.changes[0]['after']=={'secret':True} and row.inverse[0]['before']=={'secret':True}
    for file in local.glob('config_revisions.db*'):
        assert token.encode() not in file.read_bytes()
    assert len(RevisionStore().list())==len(cases)


def test_unavailable_alias_map_scrubs_older_env_values_and_permits_yaml_repair(local, monkeypatch):
    from api import config
    store = RevisionStore()
    private = "private alias from an unreadable deployment"
    change = {"path":"CUSTOM_SETTING", "before":"old", "after":private}
    rev = store.begin(target="env", actor=ALICE, changes=[change],
                      inverse=[{**change, "before":private, "after":"old"}],
                      summary="Older env save", base_hash="old", new_hash="new", has_secret_change=False)
    with store._connect() as db:
        db.execute("DELETE FROM schema_migrations WHERE version=6")
        db.execute("INSERT INTO config_state VALUES (?,?,?)", ("env", store.document_digest("new"),
                                                            json.dumps({"CUSTOM_SETTING":private})))
    def missing():
        raise ValueError("Alias configuration unavailable")
    monkeypatch.setattr(config, "_credential_env_references", missing)
    upgraded = RevisionStore()
    assert upgraded.get(rev).has_secret_change
    assert set(upgraded.baseline("env")[1]["CUSTOM_SETTING"]) == {"secret_hmac"}
    assert all(private.encode() not in file.read_bytes() for file in local.glob("config_revisions.db*"))
    assert writers.write_yaml("public: repaired\n", actor=ALICE, summary="Repair") > rev


def test_v6_readers_keep_old_frames_until_checkpoint_retries(local):
    import sqlite3
    from contextlib import closing
    store = RevisionStore()
    token = "fixture-private-old-reader"
    with closing(sqlite3.connect(store.path)) as reader, closing(sqlite3.connect(store.path)) as writer:
        with writer:
            writer.execute("DELETE FROM schema_migrations WHERE version=6")
            writer.execute("INSERT INTO config_state VALUES (?,?,?)",
                           ("yaml", store.document_digest("fixture"), json.dumps({"providers.p.base_url":
                                               "https://fixture.invalid?opaque=" + token})))
        reader.execute("BEGIN")
        assert token in reader.execute("SELECT flat FROM config_state").fetchone()[0]
        wal = Path(str(store.path) + "-wal")
        assert wal.is_file() and token.encode() in wal.read_bytes()
        fresh = RevisionStore()
        assert token not in json.dumps(fresh.baseline("yaml"))
        assert reader.execute("SELECT version FROM revision_privacy_cleanup").fetchall() == []
        assert writer.execute("SELECT version FROM revision_privacy_cleanup").fetchall() == [(6,)]
        reader.rollback()
        RevisionStore()
        assert writer.execute("SELECT version FROM revision_privacy_cleanup").fetchall() == []
        assert all(token.encode() not in file.read_bytes() for file in local.glob("config_revisions.db*"))


def test_v6_private_map_child_names_are_removed_from_old_flattened_paths(local):
    path = "smtp_pwd.fixture-private-map-child"
    store = RevisionStore()
    change = {"path":path,"before":"first","after":"second"}
    rev = store.begin(target="yaml", actor=ALICE, changes=[], inverse=[],
                      summary="Older mapping", base_hash="first", new_hash="second", has_secret_change=False)
    with store._connect() as db:
        db.execute("DELETE FROM schema_migrations WHERE version=6")
        db.execute("UPDATE config_revisions SET changes=?, inverse=? WHERE rev=?",
                   (json.dumps([change]),json.dumps([change]),rev))
        db.execute("INSERT INTO config_state VALUES (?,?,?)", ("yaml",store.document_digest("second"),
                                                             json.dumps({path:"second"})))
        db.execute("INSERT INTO revision_checkpoints VALUES (?,?)", (rev,json.dumps({path:"second"})))
    upgraded = RevisionStore()
    assert set(upgraded.baseline("yaml")[1]) == {"smtp_pwd"}
    assert upgraded.get(rev).changes == [{"path":"smtp_pwd","before":{"secret":True},"after":{"secret":True}}]
    assert all(b"fixture-private-map-child" not in file.read_bytes() for file in local.glob("config_revisions.db*"))


def test_v6_retires_old_agent_json_with_lost_encoding_provenance(local):
    from services.agent_writes import write_agent
    from agents_store import AgentsStore
    with AgentsStore() as agents:
        agents.create(display_name="Legacy", provider="local", prompt="Hi")
    store = RevisionStore()
    token = "private-lost-agent-shape"
    paths = ["extra_json.label", "tools_json[0]", "tools_json[1]", f"tool_configs_json.{token}.flag",
             "mcp_json.servers.old.command", "hangup_policy_json.flag"]
    flat = dict.fromkeys(paths, token)
    flat.update({"role_label":"Public role"})
    directions = [{"path":path, "before":None, "after":value} for path,value in flat.items()]
    rev = store.begin(target="agent:legacy", actor=ALICE, changes=[], inverse=[],
                      summary="Historical edit", base_hash="old", new_hash="new", has_secret_change=False)
    with store._connect() as db:
        db.execute("DELETE FROM schema_migrations WHERE version=6")
        db.execute("UPDATE config_revisions SET changes=?,inverse=? WHERE rev=?",
                   (json.dumps(directions),json.dumps(directions),rev))
        db.execute("INSERT OR REPLACE INTO config_state VALUES (?,?,?)",
                   ("agent:legacy", store.document_digest("new"),json.dumps(flat)))
        db.execute("INSERT INTO revision_checkpoints VALUES (?,?)", (rev,json.dumps(flat)))
        db.execute("INSERT INTO revision_list_guards VALUES (?,?,?)",(rev, f"tool_configs_json.{token}", "a"*64))
    assert token.encode() in store.path.read_bytes()
    upgraded = RevisionStore()
    row = upgraded.get(rev)
    assert row.summary == "Historical edit" and row.actor_id == "alice" and row.has_secret_change
    assert row.changes == row.inverse
    assert {change['path'] for change in row.changes} == {
        'extra_json','tools_json','tool_configs_json','hangup_policy_json','mcp_json','role_label'}
    assert upgraded.list_guards(rev) == {}
    assert upgraded.baseline("agent:legacy")[1]["role_label"] == "Public role"
    assert all(token.encode() not in file.read_bytes() for file in local.glob("config_revisions.db*"))
    _, fresh = write_agent("update","legacy",{"extra_json":'{"language":"English"}'}, actor=BOB,summary="New edit")
    assert "English" in json.dumps(upgraded.get(fresh).changes)


def test_pre_hmac_receipt_cleanup_uses_installed_private_key_only(local,monkeypatch):
    private = local/'private'
    private.mkdir()
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR', str(private))
    marker_file = local/'agents.db.engine-migrations.jsonl'
    old = 'c'*64
    marker_file.write_text(json.dumps({'checksum':old})+'\n')
    alternate = local/'unrelated'/'journal.db'
    RevisionStore(alternate)
    assert old in marker_file.read_text() and not (local/'revision-state.key').exists()
    installed = RevisionStore()
    assert installed.path.parent == private and old not in marker_file.read_text()
    assert (private/'revision-state.key').is_file() and not (local/'revision-state.key').exists()
