# SPDX-License-Identifier: Elastic-2.0
"""Private installer files, never a network protocol or a source of chat authority.

Dispatch is persisted before native sends: an ambiguous send is never replayed.
This prevents duplicates after a crash; it cannot prove native delivery.
"""
import json
import asyncio
import hashlib
import logging
import os
from pathlib import Path
import re
import tempfile
import stat

from .channels.base import EXPIRED_CARD
from .scheduler import _eligible

REMOVING = 'AVA Bot is being removed from this system. Pending requests were cancelled. If AVA Bot is installed again, just ask again.'
RETURNED = 'AVA is back. Your links and settings were kept.'


def read(path):
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
        with os.fdopen(fd,'r') as stream:
            info=os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or stat.S_IMODE(info.st_mode)!=0o600 or info.st_size>1024*1024:
                return None
            value=json.loads(stream.read(1024*1024+1))
        return value if isinstance(value,dict) else None
    except (ValueError,OSError):
        return None


def write(path, value):
    fd, temporary=tempfile.mkstemp(prefix='.'+path.name,dir=path.parent)
    try:
        with os.fdopen(fd,'w') as stream:
            os.fchmod(stream.fileno(),0o600)
            json.dump(value,stream,sort_keys=True);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
        sync(path.parent)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)


def sync(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def direct(channel, destination):
    patterns={'telegram':r'[1-9][0-9]{0,18}','slack':r'[DUW][A-Z0-9]{1,31}',
              'whatsapp':r'[1-9][0-9]{1,19}(?:@s\.whatsapp\.net|@lid)?'}
    return isinstance(destination,str) and re.fullmatch(patterns.get(channel,r'(?!)'),destination) is not None


class Lifecycle:
    def __init__(self, root='/var/lib/ava-bot'):
        self.root=Path(root)

    def _load(self):
        path=self.root/'lifecycle.json'
        ledger=read(path)
        if ledger is None:
            if path.exists() or path.is_symlink():raise ValueError('lifecycle ledger unavailable')
            ledger={}
        notices={k:v for k,v in ledger.items() if k not in ('returned_from','return_pending')}
        if any(not isinstance(entries,dict) or any(value not in ('attempted','sent','skipped:proactive_claim_required','skipped:proactive_unavailable') for value in entries.values()) for entries in notices.values()):
            raise ValueError('lifecycle ledger invalid')
        if 'returned_from' in ledger and (not isinstance(ledger['returned_from'],str) or not re.fullmatch('[a-f0-9]{32}',ledger['returned_from'])):
            raise ValueError('return identity invalid')
        if not isinstance(ledger.get('return_pending',{}),dict):raise ValueError('return pending state invalid')
        return ledger

    def claim(self, identity, destination):
        ledger=self._load()
        entries=ledger.setdefault(identity,{})
        if destination in entries:return False
        entries[destination]='attempted'
        write(self.root/'lifecycle.json',ledger)
        return True

    def mark_returned(self, operation_id):
        if not isinstance(operation_id,str) or not re.fullmatch('[a-f0-9]{32}',operation_id):raise ValueError('invalid return identity')
        ledger=self._load()
        if ledger.get('returned_from')!=operation_id:
            ledger['returned_from']=operation_id
            ledger['return_pending']={}
            write(self.root/'lifecycle.json',ledger)

    def defer_return(self,channel,destination,binding,generation):
        """Record a normal direct inbound whose Core reply will arrive by lease.

        This is not permission to send. The eventual real reply must pass the
        scheduler's existing fresh attempt/current-authority checks first.
        """
        ledger=self._load();operation=ledger.get('returned_from')
        if not operation:return
        key=channel+':'+destination
        ledger.setdefault('return_pending',{})[key]={'operation':operation,'binding':binding,'generation':generation}
        write(self.root/'lifecycle.json',ledger)

    def return_prefix(self,channel,destination,binding,generation,*,deferred=False):
        """Called only after the real inbound reply's current Core authorization."""
        ledger=self._load();operation=ledger.get('returned_from')
        if not operation:return None
        key=channel+':'+destination
        if deferred and ledger.get('return_pending',{}).get(key)!={'operation':operation,'binding':binding,'generation':generation}:
            return None
        if not self.claim('returned:'+operation,key):return None
        ledger=self._load();ledger.get('return_pending',{}).pop(key,None)
        write(self.root/'lifecycle.json',ledger)
        return RETURNED

    def sent(self, identity, destination):
        path=self.root/'lifecycle.json';ledger=read(path) or {}
        ledger[identity][destination]='sent';write(path,ledger)

    def admitted(self,channel,identity,key):
        reason=('proactive_claim_required' if channel.capabilities.proactive_claim_required else
                'proactive_unavailable' if not _eligible(channel,{'destination_kind':'direct'}) else None)
        if reason:
            path=self.root/'lifecycle.json';ledger=read(path) or {}
            ledger[identity][key]='skipped:'+reason;write(path,ledger)
            logging.getLogger(__name__).info('AVA Bot lifecycle notice skipped: %s; destination hash %s',
                reason,hashlib.sha256(key.encode()).hexdigest()[:12])
            return False
        return True

    async def poll(self, runtime):
        removal=read(self.root/'removal.json')
        if removal and isinstance(removal.get('operation_id'),str) and re.fullmatch('[a-f0-9]{32}',removal['operation_id']) and removal.get('mode') in ('keep','erase'):
            runtime.removing=True
            # Let already attempted native deliveries finish under the ordinary
            # lease rules, then include any cards they just published.
            while getattr(runtime,'inflight',None) or getattr(runtime,'delivery_inflight',None):
                await asyncio.sleep(.1)
            identity='remove:'+removal['operation_id']
            for name,session in list(runtime.sessions.items()):
                channel=session.channel
                if channel is None:continue
                refs={ref for ref,expires in getattr(session,'held_cards',{}).items() if expires>runtime.monotonic()}
                # Adapter-held buttons also include proactively delivered cards.
                peer=getattr(channel,'_peer',channel)
                for binding in list(getattr(peer,'buttons',{}).values()):
                    expires,ref=(binding[0],binding[1]) if isinstance(binding,tuple) else (binding.expires,binding.ref)
                    if expires>peer.clock():refs.add(ref)
                for binding in list(getattr(peer,'choices',{}).values()):
                    if binding[0]>peer.clock():refs.add(binding[1])
                rooms={r.conversation for r in refs if direct(name,r.conversation)}
                for room in rooms:
                    key=name+':'+room
                    if not self.claim(identity,key):continue
                    for ref in refs:
                        if ref.conversation==room and channel.capabilities.edit_message and callable(getattr(channel,'edit',None)):
                            try:await channel.edit(ref,EXPIRED_CARD)
                            except Exception:pass
                    if not self.admitted(channel,identity,key):continue
                    try:
                        await channel.send_text(room,REMOVING)
                        self.sent(identity,key)
                    except Exception:pass  # Ambiguous native send is never replayed.
                getattr(session,'held_cards',{}).clear()
                getattr(session,'next_cards',{}).clear()
                getattr(peer,'buttons',{}).clear()
                getattr(peer,'choices',{}).clear()
            ledger=read(self.root/'lifecycle.json') or {}
            count=sum(v=='sent' for v in ledger.get(identity,{}).values())
            write(self.root/'removal.ack.json',{'operation_id':removal['operation_id'],'chats_notified':count})
            return
