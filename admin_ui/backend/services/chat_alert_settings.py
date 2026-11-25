"""Audited, versioned operator rule controls; no recipient or delivery preferences."""
from contextlib import closing
import json,os,sqlite3
from typing import ClassVar,Literal
from pydantic import ConfigDict,Field,model_validator
from services.chat_alert_conditions import Strict,Thresholds
from services import account_audit,chat_links

Kind=Literal['phone_line_down','agent_failing','unanswered_transfer','extension_offline','caller_waiting','callback_requested','unusual_activity','daily_all_is_well']
KINDS={
 'phone_line_down':('Phone line down',True,'AVA checks outgoing phone lines every minute when local line checks are enabled. It warns you when a previously working line stays down.'),
 'agent_failing':('Calls failing',True,'By default, AVA warns you if three different calls fail at the same step in five minutes. A successful call at that step confirms recovery.'),
 'unanswered_transfer':('Unanswered transfer',True,'AVA records a follow-up when the person receiving a transfer does not answer before ringing ends.'),
 'extension_offline':('Extension offline',True,'AVA watches transfer phones that were previously online. By default, it waits 60 seconds before warning you and 60 seconds before reporting recovery.'),
 'caller_waiting':('Caller waiting',True,'By default, AVA warns you when someone waits 60 seconds in a queue or during a transfer. If the phone system stops reporting, AVA cannot verify the wait.'),
 'callback_requested':('Callback requested',True,'A caller who asks for a return call opens a follow-up. Mark it done when you finish.'),
 'unusual_activity':('Unusual activity',True,'AVA checks for repeated calls from one known number and compares the last full hour with the same local hour on earlier days. It waits for enough saved call history.'),
 'daily_all_is_well':('Daily checks passed',True,'AVA sends a daily all-clear only when it can verify that the phones and services it monitors are working. The checks use existing observations without placing a call.'),
}

class OperatorThresholds(Thresholds):
    # Observation freshness is an internal evidence boundary, never an operator
    # option to turn stale data into current health.
    freshness:ClassVar[int]=15

class Policy(Strict):
    daily_time:str|None=Field(default='09:00',pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    registration_reads: bool = Field(default_factory=lambda: os.getenv("AAVA_PBX_REGISTRATION_READ_ENABLED", "").lower() == "true")
    enabled:dict[Kind,bool]=Field(default_factory=lambda:{k:v[1] for k,v in KINDS.items()})
    selected_extensions:list[str]=Field(default_factory=list,max_length=500)
    thresholds:OperatorThresholds=Field(default_factory=OperatorThresholds)
    @model_validator(mode='after')
    def valid(self):
        import re
        if self.enabled.get('daily_all_is_well') and self.daily_time is None:raise ValueError('Choose a daily local time')
        if set(self.enabled)!=set(KINDS):raise ValueError('Choose every registered alert kind')
        if any(value and not KINDS[k][1] for k,value in self.enabled.items()):raise ValueError('A verified alert source is not available')
        if len(set(self.selected_extensions))!=len(self.selected_extensions) or any(not re.fullmatch(r'(PJSIP|SIP)/[0-9]{1,6}',v) for v in self.selected_extensions):raise ValueError('Choose current transfer extensions')
        return self

class Stale(Exception):pass
class Unavailable(Exception):pass


def defaults():return {**Policy().model_dump(mode='json'),'version':1}


def create_tables(db):
    db.execute('CREATE TABLE IF NOT EXISTS chat_alert_operator_settings(id INTEGER PRIMARY KEY CHECK(id=1),document TEXT NOT NULL,version INTEGER NOT NULL)')
    db.execute('INSERT OR IGNORE INTO chat_alert_operator_settings VALUES(1,?,1)',(json.dumps(Policy().model_dump(mode='json'),sort_keys=True),))


def read_in(db):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='chat_alert_operator_settings'").fetchone():return defaults()
    row=db.execute('SELECT document,version FROM chat_alert_operator_settings WHERE id=1').fetchone()
    try:
        if row is None or type(row[1]) is not int or row[1]<1:raise ValueError
        return {**Policy.model_validate(json.loads(row[0])).model_dump(mode='json'),'version':row[1]}
    except (ValueError,TypeError):raise Unavailable() from None


def read():
    from services.accounts import account_db_path
    path=account_db_path()
    if path.is_symlink():raise Unavailable()
    if not path.is_file():return defaults()
    try:
        with closing(sqlite3.connect(path.absolute().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:return read_in(db)
    except sqlite3.Error:raise Unavailable() from None


def eligible_extensions():
    from services.chat_alert_sources import _roster,_extension_targets
    roster=_roster()
    if roster is None:raise Unavailable()
    targets=_extension_targets(roster)
    if targets is None:raise Unavailable()
    return [{'id':technology+'/'+target,'label':technology+' '+target} for technology,target in sorted(targets)]


def view():
    store=chat_links._store()
    with store.transaction() as db:create_tables(db);value=read_in(db)
    available=True
    try:extensions=eligible_extensions()
    except (Unavailable,sqlite3.Error,OSError,ValueError,TypeError):extensions=[];available=False
    from api.calls import _get_server_timezone
    from services.chat_daily_health import status as daily_status
    return {**value,'daily_status':daily_status(),'daily_timezone':str(_get_server_timezone()),'kinds':[{'id':k,'label':v[0],'available':v[1],'guidance':v[2]} for k,v in KINDS.items()],
            'eligible_extensions':extensions,'extensions_available':available}


def configure(document,*,expected,actor):
    from services.revisions import Actor
    current=read()
    value=Policy.model_validate({**{k:v for k,v in current.items() if k!='version'},**document}).model_dump(mode='json')
    if value['selected_extensions']:
        allowed={r['id'] for r in eligible_extensions()}
        if not set(value['selected_extensions'])<=allowed:raise ValueError('Choose current transfer extensions')
    store=chat_links._store()
    with store.transaction() as db:
        create_tables(db);old=read_in(db)
        if old['version']!=expected:raise Stale()
        prior={k:old[k] for k in value}
        if prior!=value:
            db.execute('UPDATE chat_alert_operator_settings SET document=?,version=version+1 WHERE id=1',(json.dumps(value,sort_keys=True),))
            account_audit.enqueue(db,actor=Actor(actor.name,'user',actor.id),target='ava_bot',summary='Configured operator alert rules',
                                  changes=[{'path':'chat_alerts.operator_rules','before':prior,'after':value}])
    account_audit.deliver_after_write(store)
    return view()
