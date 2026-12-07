"""Removal rows on owned offline fixtures. Run in order; erase uses physical copies.

No row is executed by unit tests. The caller owns the disposable rig and its
volume copies; failures retain both for inspection.
"""
import json
import os
from pathlib import Path
import time

from run import Rig


def core(rig, expression):
    return json.loads(rig.exec('admin_ui',expression))


def summary(rig):
    return core(rig,'import json;from services.bot_control import summary;print(json.dumps(summary()))')


def footprint(rig):
    return core(rig,"""import hashlib,json;from services.accounts import AccountStore
d=AccountStore()._connect()
tables=('assistant_actions','agent_audit','chat_decision_cards','agent_action_refs','agent_resumes')
retained={t:hashlib.sha256(repr([tuple(r) for r in d.execute('SELECT * FROM '+t+' ORDER BY rowid')]).encode()).hexdigest() for t in tables}
b=dict(d.execute('SELECT * FROM bot_install').fetchone())
print(json.dumps({'install_id':b['install_id'],'first_connected_at':b['first_connected_at'],
'token_set':bool(b['telegram_token']),'key_set':bool(b['license_key']),
'links':[dict(r) for r in d.execute('SELECT id,channel,external_id,installation_binding FROM chat_links ORDER BY id')],
'notes':[tuple(r) for r in d.execute('SELECT * FROM chat_memory_notes ORDER BY owner,id')],
'retained':retained,
'cards':[dict(r) for r in d.execute('SELECT * FROM chat_decision_cards ORDER BY rowid')],
'card_bindings':{r['receipt']:r['binding'] for r in d.execute("SELECT c.receipt,coalesce(o.binding,l.installation_binding) AS binding FROM chat_decision_cards c LEFT JOIN chat_card_receipt_origins o ON o.receipt=c.receipt LEFT JOIN chat_decision_turns t ON t.scope=c.scope LEFT JOIN chat_links l ON l.id=t.link_id")},
'resumes':[dict(r) for r in d.execute('SELECT * FROM agent_resumes ORDER BY rowid')],
'draft_refs':[dict(r) for r in d.execute("SELECT r.ref_id,r.turn_id,i.binding FROM agent_action_refs r JOIN chat_action_intents i ON i.id=r.ref_id JOIN agent_turns t ON t.turn_id=r.turn_id WHERE r.kind='action' AND i.state='draft' AND t.state='awaiting'")],
'generation':d.execute('SELECT generation FROM agent_install').fetchone()[0]}))""")


def assert_retained_settlement(before, after, bindings):
    """Permit only the exact chat retirement delta; retained truth cannot disappear."""
    assert set(before['retained']) == set(after['retained'])
    assert all(before['retained'][t] == after['retained'][t]
               for t in before['retained'] if t not in ('chat_decision_cards','agent_resumes'))
    cards = {r['receipt']:r for r in after['cards']}
    assert len(cards) == len(after['cards']) == len(before['cards'])
    assert set(cards) == {r['receipt'] for r in before['cards']}
    for old in before['cards']:
        current = cards[old['receipt']]
        if before['card_bindings'].get(old['receipt']) not in bindings:
            assert json.dumps(current,sort_keys=True) == json.dumps(old,sort_keys=True)
        assert {k:v for k,v in old.items() if k not in ('used','expires')} == {
            k:v for k,v in current.items() if k not in ('used','expires')}
        assert current == old or (current['used'] == 1 and current['expires'] == 0)
    resumes = {r['resume_id']:r for r in after['resumes']}
    original = {r['resume_id']:r for r in before['resumes']}
    assert len(resumes) == len(after['resumes']) and len(original) == len(before['resumes'])
    assert all(key in resumes and json.dumps(resumes[key],sort_keys=True) == json.dumps(value,sort_keys=True)
               for key,value in original.items())
    expected = {(r['ref_id'],r['turn_id']) for r in before['draft_refs'] if r['binding'] in bindings}
    added = [value for key,value in resumes.items() if key not in original]
    assert {(r['ref_id'],r['turn_id']) for r in added} == expected and len(added) == len(expected)
    assert all(r['kind'] == 'action' and r['outcome'] == 'expired' and r.get('acked_at') is None
               and r.get('delivered_at') in (None,-1) for r in added)


def private(rig, code):
    args=['run','--rm','--network','none','--user','1000:1000','--cap-drop','ALL',
          '--label','com.ava.qualification.project='+rig.project]
    for name in ('bot_private','bot_public','agent_public'):
        args+=['--mount','type=volume,src='+rig.config['volumes'][name]['name']+',dst=/fixture/'+name+',readonly']
    return json.loads(rig.docker(*args,'--entrypoint','python',rig.config['services']['ava_bot']['image'],'-c',code))


def keys(rig):
    return private(rig,"""import hashlib,json,pathlib
roots=[pathlib.Path('/fixture')/n for n in ('bot_private','bot_public','agent_public')]
print(json.dumps({str(p.relative_to('/fixture')):hashlib.sha256(p.read_bytes()).hexdigest() for root in roots for p in root.rglob('*') if p.is_file() and (p.name.endswith(('.key','.pub')) or p.parent.name=='keys')}))""")


def remove(rig, erase=False):
    old=os.environ.get('AAVA_AGENT_DRAIN_TIMEOUT')
    os.environ['AAVA_AGENT_DRAIN_TIMEOUT']='45'
    try:rig.install(remove=True,erase=erase)
    finally:
        if old is None:os.environ.pop('AAVA_AGENT_DRAIN_TIMEOUT',None)
        else:os.environ['AAVA_AGENT_DRAIN_TIMEOUT']=old


def k1(rig):
    from rows import scenario,one,container,peer_state,ask
    ask(rig,'keep-victim-warmup',10991,'Synthetic linked chat later unlinked')
    ask(rig,'keep-return-warmup',10992,'Synthetic authorized return chat')
    scenario(rig,'remove-pending-card','combined_result_prepare')
    card=json.loads(rig.exec('admin_ui',"print(open('/app/project/combined-result.synthetic.json').read())"))
    rig.exec('ava_bot',"from pathlib import Path;Path('/tmp/qualification-pause-delivery').touch()")
    scenario(rig,'remove-result-due','combined_result_confirm')
    result=json.loads(rig.exec('admin_ui',"print(open('/app/project/combined-result.synthetic.json').read())"))
    scenario(rig,'remove-business-pending','lifecycle_business_prepare')
    scenario(rig,'remove-second-pending-card','combined_result_prepare')
    before=footprint(rig);key_before=keys(rig);since=time.time()
    remove(rig)
    operation=one(rig,'SELECT id,kind,state,authoritative,intent_json FROM optional_migrations ORDER BY epoch DESC LIMIT 1')
    after=footprint(rig)
    assert operation['authoritative']=='removed:kept' and operation['state']=='completed'
    assert container(rig,'ava_bot')['status']=='exited'
    assert all(before[k]==after[k] for k in ('install_id','first_connected_at','token_set','links','notes'))
    assert_retained_settlement(before,after,json.loads(operation['intent_json'])['removal_bindings'])
    assert keys(rig)==key_before and key_before
    assert summary(rig)['connection'].get('data_kept') is True
    pending=one(rig,"SELECT delivery,text FROM agent_replies WHERE turn_id='"+result['outbox']['turn_id']+"' AND reply_seq="+str(result['outbox']['reply_seq']))
    assert pending['delivery']=='due' and pending['text']==result['outbox']['text']
    messages=[m for m in peer_state(rig)['messages'] if m['at']>=since and 'AVA Bot is being removed' in m['body'].get('text','')]
    assert messages and len({(m['channel'],str(m['body'].get('chat_id') or m['body'].get('channel'))) for m in messages})==len(messages)
    assert any(m['method']=='editMessageText' and 'has expired' in m['body'].get('text','') for m in peer_state(rig)['messages'] if m['at']>=since)
    bell=one(rig,"SELECT count(*) AS n FROM bot_removal_notices WHERE id='removed:"+operation['id']+"'")
    assert bell['n']==1
    ledger=private(rig,"import json;print(json.dumps(json.load(open('/fixture/bot_private/lifecycle.json'))))")
    assert ledger['remove:'+operation['id']]['whatsapp:12025550102@s.whatsapp.net']=='skipped:proactive_claim_required'
    assert 'proactive_claim_required' in rig.compose('logs','--no-color','ava_bot')
    remove(rig)
    assert one(rig,'SELECT id FROM optional_migrations ORDER BY epoch DESC LIMIT 1')['id']==operation['id']
    state={'before':before,'keys':key_before,'removal':operation,'since':since,'result':result,'notices':len(messages)}
    rig.record('removal-kept',state)
    return {'result':'pass','layer':'compose','native_notices':len(messages),'bell':bell['n'],'undelivered_result':'retained due','same_operation_retry':True}


def k2(rig):
    from rows import peer_state,one,scenario,ask,telegram,texts
    state=json.loads((rig.directory/'removal-kept.json').read_text())
    victim=one(rig,"SELECT id FROM chat_links WHERE channel='telegram' AND external_id='10991'")
    rig.exec('admin_ui','from services.chat_links import remove_link;assert remove_link('+repr(victim['id'])+')')
    since=time.time();rig.install()
    rig.wait(lambda: summary(rig)['connection']['status']=='online')
    after=footprint(rig)
    assert all(state['before'][k]==after[k] for k in ('install_id','first_connected_at','notes'))
    assert after['links']==[row for row in state['before']['links'] if row['id']!=victim['id']]
    assert keys(rig)==state['keys'] and after['generation']>state['before']['generation']
    def returned():
        return [m for m in peer_state(rig)['messages'] if m['at']>=since and m['body'].get('text','').startswith('AVA is back.')]
    assert returned()==[]  # Startup and retained results cannot proactively emit the notice.
    first=ask(rig,'return-first-authorized',10992,'Synthetic first authorized question after keep')
    assert first['reply']['body']['text'].startswith('AVA is back. Your links and settings were kept.')
    second=ask(rig,'return-second-authorized',10992,'Synthetic second authorized question after keep')
    assert second['reply']['body']['text']=='Synthetic offline answer.'
    denied_at=time.time();telegram(rig,10991,'Synthetic unlinked question after keep')
    denied=rig.wait(lambda:texts(rig,10991,denied_at))
    assert all('AVA is back' not in message['body'].get('text','') for message in denied)
    assert one(rig,"SELECT count(*) AS n FROM chat_links WHERE channel='telegram' AND external_id='10991'")['n']==0
    scenario(rig,'return-business-inbound','lifecycle_business_resume')
    messages=returned()
    assert len({(m['channel'],str(m['body'].get('chat_id') or m['body'].get('channel'))) for m in messages})==len(messages)
    outbox=state['result']['outbox']
    rig.wait(lambda: one(rig,"SELECT delivery FROM agent_replies WHERE turn_id='"+outbox['turn_id']+"' AND reply_seq="+str(outbox['reply_seq']))['delivery']=='sent')
    assert one(rig,"SELECT count(*) AS n FROM bot_removal_notices WHERE id='returned:"+state['removal']['id']+"'")['n']==1
    rig.install();time.sleep(4)
    assert returned()==messages
    result_messages=[m for m in peer_state(rig)['messages'] if m['at']>=state['since'] and m['channel']=='telegram' and m['body'].get('chat_id')==str(state['result']['room']) and m['body'].get('text')==outbox['text']]
    assert len(result_messages)==1
    return {'result':'pass','layer':'compose','same_install_and_clock':True,'fresh_bootstrap':True,'native_notices':len(messages),'first_authorized_reply_prefixed_second_plain':True,'unlinked_chat_no_notice':True,'business_normal_inbound':True,'same_reinstall_retry':True,'result_delivered_once':True}


def clone(rig, name='removal-volume-copy'):
    """Quiescent physical volume copies in a new owned project; originals retained."""
    rig.compose('stop','-t','60')
    # Each copy needs its own private /29 so it can coexist with the source and other rigs.
    prefixes=os.environ.get('QUALIFICATION_COPY_PREFIXES','').split(',')
    prefix=prefixes[0 if name=='removal-volume-copy' else -1].strip() or '10.253.240'
    clone=Rig(rig.directory/name,rig.config['services']['admin_ui']['image'],rig.config['services']['ava_bot']['image'],prefix=prefix)
    clone.compose('create','--no-build',*clone.config['services'])
    for volume in clone.config['volumes']:
        if volume not in rig.config['volumes']:continue
        source=rig.config['volumes'][volume]['name'];destination=clone.config['volumes'][volume]['name']
        if not rig.docker('volume','ls','-q','--filter','name=^'+source+'$'):continue
        clone.docker('run','--rm','--network','none','--user','0:0','--cap-drop','ALL','--cap-add','CHOWN','--cap-add','FOWNER',
            '--cap-add','DAC_OVERRIDE','--cap-add','DAC_READ_SEARCH',
            '--label','com.ava.qualification.project='+clone.project,
            '--mount','type=volume,src='+source+',dst=/source,readonly',
            '--mount','type=volume,src='+destination+',dst=/target',
            '--entrypoint','python',clone.config['services']['ava_bot']['image'],'-c',
            "import os,shutil;shutil.copytree('/source','/target',dirs_exist_ok=True);os.chown('/target',1000,1000);[(os.chown(os.path.join(r,n),1000,1000)) for r,ds,fs in os.walk('/target') for n in ds+fs]")
    clone.compose('start','namespace','peers','docker_proxy','engine','admin_ui')
    clone.wait(lambda: clone.exec('admin_ui',"import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:3003/health').status)")=='200')
    clone.install()
    rig.record('removal-copy' if name=='removal-volume-copy' else 'removal-offline-copy',{'directory':str(clone.directory),'source_project':rig.project,'copy_project':clone.project})
    return clone


def k3(rig):
    from rows import one
    copied=clone(rig);before=footprint(copied);key_before=keys(copied)
    remove(copied,erase=True)
    after=footprint(copied)
    assert after['install_id']!=before['install_id'] and after['first_connected_at']==before['first_connected_at']
    assert not after['links'] and not after['token_set'] and not after['key_set'] and not after['notes']
    assert after['retained']==before['retained']
    assert not keys(copied) and key_before
    counts=private(copied,"import pathlib,json;print(json.dumps({n:len(list((pathlib.Path('/fixture')/n).iterdir())) for n in ('bot_private','bot_public','agent_public')}))")
    assert set(counts.values())=={0}
    assert one(copied,'SELECT count(*) AS n FROM bot_removal_purges WHERE acknowledged=0')['n']==0
    assert one(copied,"SELECT count(*) AS n FROM account_audit WHERE summary='Removed and erased AVA Bot'")['n']==1
    assert summary(copied)['onboarding']=={'last_step':None,'completed_at':None}
    receipt=one(copied,'SELECT erase_receipt_json FROM optional_migrations ORDER BY epoch DESC LIMIT 1')
    assert json.loads(receipt['erase_receipt_json'])['deleted']
    assert one(copied,"SELECT count(*) AS n FROM bot_removal_settlements WHERE reason LIKE 'erased:%'")['n']>0
    copied.record('removal-erased',{'before':before,'keys':key_before,'after':after})
    offline=clone(rig,'removal-offline-volume-copy')
    remove(offline);offline_before=footprint(offline)
    remove(offline,erase=True)
    offline_after=footprint(offline)
    assert offline_after['retained']==offline_before['retained'] and not keys(offline)
    assert one(offline,"SELECT count(*) AS n FROM bot_removal_settlements WHERE reason LIKE 'erased:%'")['n']>0
    assert json.loads(one(offline,'SELECT erase_receipt_json FROM optional_migrations ORDER BY epoch DESC LIMIT 1')['erase_receipt_json'])['deleted']
    return {'result':'pass','layer':'compose','physical_volume_copy':True,'live_and_offline':True,'all_optional_stores_empty':True,'purges_acknowledged':True,'core_retained':True}


def k4(rig):
    copied=Rig.attach(Path(json.loads((rig.directory/'removal-copy.json').read_text())['directory']))
    state=json.loads((copied.directory/'removal-erased.json').read_text());copied.install()
    fresh=footprint(copied)
    assert fresh['install_id']==state['after']['install_id'] and fresh['install_id']!=state['before']['install_id']
    assert fresh['first_connected_at']==state['before']['first_connected_at']
    assert not fresh['links'] and not fresh['token_set'] and not fresh['key_set']
    assert all(value not in set(state['keys'].values()) for value in keys(copied).values())
    assert summary(copied)['onboarding']=={'last_step':None,'completed_at':None}
    return {'result':'pass','layer':'compose','fresh_identity_keys_onboarding':True,'original_trial_clock':True,'new_links_required':True}


def k5(rig):
    copied=Rig.attach(Path(json.loads((rig.directory/'removal-copy.json').read_text())['directory']))
    # Reconfigure synthetic adapters, then expire the actual entitlement clock.
    copied.compose('exec','-T','admin_ui','python','/fixture/seed.py')
    copied.install()
    copied.exec('admin_ui',"import time;from services.accounts import AccountStore\nwith AccountStore().transaction() as d:d.execute('UPDATE bot_install SET first_connected_at=?',(int(time.time())-40*86400,))")
    copied.wait(lambda: summary(copied)['license']['state']=='expired',timeout=90)
    before=footprint(copied);time.sleep(16);after=footprint(copied)
    assert all(before[k]==after[k] for k in ('install_id','first_connected_at','links','notes','token_set'))
    remove(copied);assert summary(copied)['connection']['data_kept'] is True
    copied.install();remove(copied,erase=True)
    assert not footprint(copied)['token_set']
    return {'result':'pass','layer':'compose','expired_data_retained':True,'keep_and_erase_from_expired':True}
