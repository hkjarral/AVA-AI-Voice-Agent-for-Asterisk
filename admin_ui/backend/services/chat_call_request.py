"""Deterministic pilot grammar and scoped, short-lived human contact choices."""
from collections import OrderedDict
import asyncio
import re
import threading
import time
import unicodedata

from src.core.oneshot_content import normalize_number

_PENDING=OrderedDict()
_LOCK=threading.Lock()
_TTL=300


def quoted_number(quote, value):
    """Verify the operator supplied the exact digits and optional leading plus.

    Call preparation applies the installation's dialing normalization only after
    the builder's claim has been verified against the original request.
    """
    if not isinstance(quote, str) or not isinstance(value, str):
        return False
    separators = r"[(). -]"
    wanted = re.sub(separators, "", value.strip())
    if not re.fullmatch(r"\+?[0-9]{1,15}", wanted):
        return False
    text = unicodedata.normalize("NFKC", quote)
    spans = re.finditer(r"(?<![\w+])\+?[0-9](?:[0-9(). -]*[0-9])?(?![\w+])", text)
    return any(re.sub(separators, "", span.group()) == wanted for span in spans)


def _without_cc(text):
    mention=r'(?:<@[A-Z0-9]+(?:\|[^<>\n]+)?>|@[A-Za-z0-9_.-]+)'
    separator=r'(?:[\s,;&().]|\band\b)'
    footer=r'(?:^|\s)(?:cc|bcc)\s*:'+separator+r'*'+mention+r'(?:'+separator+r'*'+mention+r')*'+separator+r'*$'
    while match:=re.search(footer,text,re.I):
        text=text[:match.start()].rstrip()
    return text


def parse_request(text):
    if not isinstance(text,str) or len(text)>6000:
        return None
    text=re.sub(r'^\s*<@[A-Z0-9]+(?:\|[^<>\n]+)?>\s*','',text).strip()
    text=_without_cc(text.replace('&lt;','<').replace('&gt;','>').replace('&amp;','&'))
    prefix=r"(?:(?:please|can you|could you|would you|will you|i want you to|i need you to|i would like you to|i['’]d like you to)\s+)*"
    person=r'(?:them|him|her|the recipient|the customer|the team)'
    intro=(r'(?:let\s+'+person+r'\s+know|say|tell|inform|notify|'
           r'(?:give|leave|deliver|relay|share)\s+(?:'+person+r'\s+)?'
           r'(?:(?:the following|this|the|a)\s+)?(?:message|update)|'
           r'with\s+(?:(?:the following|this|the|a)\s+)?(?:message|update))(?=\s|:|$)')
    match=re.fullmatch(prefix+r'(?:call|dial|ring|phone|make\s+a\s+call\s+to)\s+'
                      r'(?:(?:extension|ext\.?|number)\s+)?(.+?)(?:\s+|\s*,\s*)'
                      r'(?:(?:and|to)\s+)?('+intro+r')\s*:?\s*(.+)',text,re.I|re.S)
    if not match:
        return None
    target,lead,message=match.group(1).strip(),match.group(2).strip(),match.group(3).strip()
    if lead.lower() in {'tell','inform','notify'}:
        message=re.sub(r'^'+person+r'(?=\s|:|$)','',message,count=1,flags=re.I).strip()
    message=re.sub(r'^that(?=\s|:|$)','',message,count=1,flags=re.I).lstrip(':').strip()
    if not message or not target:
        return None
    if target.startswith('<tel:'):
        link=re.fullmatch(r'<tel:([^|<>]+)(?:\|([^<>]+))?>',target)
        if not link:
            raise ValueError("Enter the phone number as plain text.")
        number=normalize_number(link.group(1))
        if link.group(2) is not None and normalize_number(link.group(2))!=number:
            raise ValueError("The phone link and its label must match.")
        return {"number":number,"message":message}
    named_number=re.fullmatch(r"(.{1,100}?)\s+(?:at|on)\s+([+()0-9][0-9() .-]*)",target,re.I)
    if named_number:
        return {"number":normalize_number(named_number.group(2)),"recipient":named_number.group(1).strip(),"message":message}
    try:
        return {"number":normalize_number(target),"message":message}
    except ValueError:
        if len(target)>128 or not target.isprintable():
            raise ValueError("Enter one name or phone number.")
        return {"name":target,"message":message}


def _prune():
    now=time.monotonic()
    for key,value in list(_PENDING.items()):
        if value[0]<=now:
            _PENDING.pop(key,None)


def purge_pending():
    """Drop expired unresolved call wording even when no new message arrives."""
    with _LOCK:
        _prune()


def _offer(person,room,values,source=None,contact=None):
    from services import chat_actions
    quotes={"inputs.message":values["message"]}
    if source:
        quotes["name"]=source
    offer=chat_actions.request(person,room,"call.place",values,operator_quotes=quotes)
    if offer and contact and offer[0].get("kind")=="card":
        origin="Call history" if contact.source=="call_history" else "Outbound lead"
        offer[0]["card"]["fields"].append(["Contact source",origin+(" · "+contact.observed_on if contact.observed_on else "")])
    return offer or ({"kind":"text","text":"Calling from chat is unavailable. Ask an administrator to check Calling and Operations in AVA Bot."},None)


async def fast_request(person,conversation,text,thread_ts=None):
    from services import chat_actions,contact_candidates
    from services.chat_conversation import ordinary_operator_text
    if not chat_actions.direct(person) or not person.on_behalf_of.is_admin or not person.has("outbound.call"):
        return None
    room=conversation+("\n"+thread_ts if thread_ts else "")
    key=(person,room)
    with _LOCK:
        _prune()
        pending=_PENDING.get(key)
    if pending:
        with contact_candidates.conversation(person,conversation,text,thread_ts=thread_ts) as lookup:
            selected=lookup.pick(text)
            candidate=lookup.selected_candidate() if selected else None
        if candidate and candidate.handle not in pending[3]:
            with _LOCK:
                _PENDING.pop(key,None)
            return None
        if candidate:
            with _LOCK:
                if _PENDING.get(key)!=pending:
                    return None
                _PENDING.pop(key,None)
            return await asyncio.to_thread(_offer,person,room,{"number":candidate.phone,"recipient":candidate.name,"message":pending[1]},pending[2],candidate)
    if not ordinary_operator_text(text):
        return None
    try:
        request=parse_request(text)
    except ValueError as exc:
        return {"kind":"text","text":str(exc)},None
    if request is None:
        return None
    if "number" in request:
        return await asyncio.to_thread(_offer,person,room,request,text)
    if not person.has("calls.content"):
        return {"kind":"text","text":"Enter the phone number; searching stored names requires call content permission."},None
    from assistant.dispatcher import call_tool,ToolError
    with contact_candidates.conversation(person,conversation,text,thread_ts=thread_ts) as lookup:
        try:
            result=await call_tool(person,"find_contact",{"name":request["name"]})
        except ToolError:
            return {"kind":"text","text":"AVA cannot verify that contact. Enter the phone number."},None
        candidate=lookup.unique_candidate()
        if candidate:
            return await asyncio.to_thread(_offer,person,room,{"number":candidate.phone,"recipient":candidate.name,"message":request["message"]},text,candidate)
        if result["count"]==0:
            return {"kind":"text","text":"No matching contact was found. Enter the phone number and the message to deliver."},None
        with _LOCK:
            _prune()
            if len(_PENDING)>=1024:
                _PENDING.popitem(last=False)
            _PENDING[key]=(time.monotonic()+_TTL,request["message"],text,frozenset(match["handle"] for match in result["matches"]))
        return lookup.card(),None
