"""Audited, versioned operator rule controls; no recipient or delivery preferences."""
from contextlib import closing
import json,os,sqlite3
from typing import ClassVar,Literal
from pydantic import ConfigDict,Field,model_validator
from services.chat_alert_conditions import Strict,Thresholds
from services import account_audit,chat_links

Kind=Literal['phone_line_down','agent_failing','unanswered_transfer','extension_offline','caller_waiting','callback_requested','unusual_activity','daily_all_is_well']
KINDS={
 'phone_line_down':('Phone line down',True,'Enable local registration checks first. AVA watches previously registered lines once per minute. A lost observation leaves the outcome unknown.'),
 'agent_failing':('Calls failing',True,'Three distinct calls failing at the same recorded stage in five minutes by default. Recovery needs a new positive stage observation.'),
 'unanswered_transfer':('Unanswered transfer',True,'AVA reports an attended transfer when its destination leg ends before answering or reaches its dial deadline.'),
 'extension_offline':('Extension offline',True,'Selected configured transfer destinations only. Defaults: offline for 60 seconds; recover after 60 healthy seconds.'),
 'caller_waiting':('Caller waiting',True,'Default: 60 seconds in a continuously observed queue or an AVA-owned attended/predial transfer ringing or awaiting handoff. Structured live-agent requests can report a missing default destination, selected endpoint offline, or a fresh native busy check. Unknown telemetry and reconnect gaps do not prove people unavailable.'),
 'callback_requested':('Callback requested',True,'An in-call tool records the caller’s callback request in a shared note. Marking that request done resolves it.'),
 'unusual_activity':('Unusual activity',True,'Counts repeated calls from the same caller number in saved history. Anonymous calls are excluded. Incomplete history cannot confirm a return to normal. Hourly volume counts when ordinary calls were saved. By default it compares the last closed hour against seven prior days of verified history at the same local hour. Missing coverage postpones the comparison.'),
 'daily_all_is_well':('Daily checks passed',True,'At the selected local time, AVA requires fresh engine/PBX, applicable registration and selected extension observations, current in-scope provider serviceability, readable call evidence and zero unresolved relevant alerts. Missing, stale, disabled or configuration-only checks withhold the notice; no new provider tests run. AVA retries for five minutes, skips nonexistent daylight-saving times and sends once per local date. This does not test calls or carrier service.'),
}

class OperatorThresholds(Thresholds):
    # Observation freshness is an internal evidence boundary, never an operator
    # option to turn stale data into current health.
    freshness:ClassVar[int]=15

class Policy(Strict):
    daily_time:str|None=Field(default=None,pattern=r'^(?:[01][0-9]|2[0-3]):[0-5][0-9]$')
    registration_reads: bool = Field(default_factory=lambda: os.getenv("AAVA_PBX_REGISTRATION_READ_ENABLED", "").lower() == "true")
    enabled:dict[Kind,bool]=Field(default_factory=lambda:{k:v[1] and k not in {"phone_line_down", "unusual_activity", "daily_all_is_well"} for k,v in KINDS.items()})
    selected_extensions:list[str]=Field(default_factory=list,max_length=500)
    thresholds:OperatorThresholds=Field(default_factory=OperatorThresholds)
    @model_validator(mode='after')
    def valid(self):
        import re
        if self.enabled.get('daily_all_is_well') and self.daily_time is None:raise ValueError('Choose a daily local time')
        if self.enabled.get("phone_line_down") and not self.registration_reads:
            raise ValueError("Enable local registration checks first")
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
    return {**value,'daily_timezone':str(_get_server_timezone()),'kinds':[{'id':k,'label':v[0],'available':v[1],'guidance':v[2]} for k,v in KINDS.items()],
            'eligible_extensions':extensions,'extensions_available':available}


def configure(document,*,expected,actor):
    from services.revisions import Actor
    current=read()
    value=Policy.model_validate({'daily_time':current['daily_time'],**document}).model_dump(mode='json')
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
