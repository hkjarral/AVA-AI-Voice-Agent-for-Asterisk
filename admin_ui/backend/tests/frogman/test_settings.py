"""No shared dotenv fallback: credentials belong to the Admin-only store."""
import json
from pathlib import Path
import sqlite3

import pytest
from services import frogman_settings as storage
from services.principal import Principal

TOKEN='SYNTHETIC_ADMIN_PRIVATE_FROGMAN_TOKEN'
ORIGIN='https://pbx.example.invalid'


@pytest.fixture
def private(tmp_path,monkeypatch):
    import auth
    from services.accounts import AccountStore
    monkeypatch.setenv('AAVA_ADMIN_STATE_DIR',str(tmp_path))
    monkeypatch.setattr(auth,'USERS_PATH',str(tmp_path/'users.json'))
    auth.save_users({})
    store=AccountStore();account=store.create('SyntheticFrogmanAdmin','synthetic-password','admin')
    person=Principal('user',account.id,account.username,account.capabilities,True)
    monkeypatch.setattr(storage.account_audit,'deliver_after_write',lambda store:None)
    return tmp_path,store,person


def save(person,**changes):
    return storage.configure(storage.Update(expected=1,enabled=True,origin=ORIGIN,token=TOKEN,**changes),actor=person)


def test_private_token_roundtrip_presence_only_audit_and_cas(private):
    root,store,person=private
    result=save(person)
    assert result=={'version':2,'enabled':True,'origin':ORIGIN,'token_set':True,'trusted_ca_set':False}
    assert storage.read_private()['token']==TOKEN
    with store.transaction() as db:
        audit=db.execute("SELECT changes FROM account_audit WHERE target='frogman'").fetchone()[0]
    assert TOKEN not in audit and ORIGIN not in audit
    assert json.loads(audit)==[{'path':'frogman.connection','before':{'secret':True},'after':{'secret':True}}]
    with pytest.raises(storage.Stale):save(person)
    assert not (root/'.env').exists()


def test_origin_change_requires_new_token_never_forwards_saved_secret(private):
    _,_,person=private;save(person)
    with pytest.raises(storage.Invalid):
        storage.configure(storage.Update(expected=2,enabled=True,origin='https://other.example.invalid'),actor=person)
    with pytest.raises(storage.Invalid):
        storage.configure(storage.Update(expected=2,enabled=True,origin='https://other.example.invalid',token=TOKEN),actor=person)
    assert storage.read_private()['origin']==ORIGIN and storage.read_private()['token']==TOKEN
    storage.configure(storage.Update(expected=2,enabled=True,origin='https://other.example.invalid',token='NEW_SYNTHETIC_TOKEN'),actor=person)
    assert storage.read_private()['token']=='NEW_SYNTHETIC_TOKEN'


def test_disable_and_explicit_clear_are_audited(private):
    _,_,person=private;save(person)
    storage.configure(storage.Update(expected=2,enabled=False,origin=ORIGIN),actor=person)
    assert not storage.read_private()['enabled'] and storage.read_private()['token']==TOKEN
    storage.configure(storage.Update(expected=3,enabled=False,origin='',token=None),actor=person)
    assert storage.read_private()['token'] is None


def test_no_legacy_storage_or_environment_secret_fallback(private,monkeypatch):
    from services import frogman
    root,_,_=private
    monkeypatch.delenv('AAVA_ADMIN_STATE_DIR')
    monkeypatch.setenv('FROGMAN_TOKEN',TOKEN)
    monkeypatch.setenv('FROGMAN_URL',ORIGIN)
    monkeypatch.setenv('FROGMAN_ENABLED','true')
    result=frogman.status()
    assert result['state']=='private_storage_required' and not result['token_set']
    with pytest.raises(storage.Unavailable):storage.read_private()


@pytest.mark.parametrize('change',['disable','demote'])
def test_settings_writer_rechecks_named_account_inside_transaction(private,change):
    _,store,person=private
    store.create('SyntheticKeeper','synthetic-password','admin')
    if change=='disable':store.set_disabled(person.id,True)
    else:store.update(person.id,role='viewer')
    with pytest.raises(storage.Forbidden):save(person)
    assert storage.read_private()['token'] is None


def test_packaged_admin_store_not_mounted_in_engine_local_or_bot():
    import yaml
    root=Path(__file__).resolve().parents[4]
    services=yaml.safe_load((root/'docker-compose.yml').read_text())['services']
    owners={name for name,row in services.items() if any(str(mount).split(':')[0]=='admin_state' for mount in row.get('volumes',[]))}
    assert owners=={'admin_ui'}
    assert not any('FROGMAN_TOKEN' in line for line in (root/'.env.example').read_text().splitlines())


@pytest.mark.parametrize('bad_mode',[0o644,0o640])
def test_relaxed_account_file_permissions_refuse_secret_use(private,bad_mode):
    root,store,person=private
    save(person)
    store.path.chmod(bad_mode)
    from services import frogman
    assert frogman.status()['state']=='private_storage_required'
    with pytest.raises(storage.Unavailable):storage.read_private()
