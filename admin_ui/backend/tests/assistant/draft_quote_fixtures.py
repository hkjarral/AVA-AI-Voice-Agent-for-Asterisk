"""Script genuine typed spans for isolated-builder fixtures (never production)."""
import copy
import json
import re

from assistant.draft_grounding import normalize,substantive


def _span(words,value):
    for message in reversed(words):
        # Fixtures use plain words; preserve the actual typed casing and whitespace.
        match=re.search(r"(?<!\w)" + r"\s+".join(re.escape(part) for part in str(value).split()) + r"(?!\w)",message,re.I)
        if match:
            return match.group()
    return str(value)


def quotations(name,arguments,words,directory=()):
    from assistant.draft_grounding import _leaves
    source=arguments.get("operator_evidence") or next((message for message in reversed(words) if substantive(message)),words[-1])
    def target(slug):
        agent=next((row for row in directory if row["slug"]==slug),None)
        aliases=(sorted({agent["slug"],agent["slug"].replace("_"," "),agent["display_name"]},key=len,reverse=True)
                 if agent else [slug])
        for message in reversed(words):
            for alias in aliases:
                quote=_span((message,),alias)
                if normalize(quote) in normalize(message):
                    return quote
        return str(slug)
    def evidence(path,value):
        if path in {"slug","inputs.slug"} or path.startswith("inputs.agents."):
            return target(value)
        if path == "inputs.service":
            from services.chat_service_restart import SERVICE_ALIASES
            for alias,service in sorted(SERVICE_ALIASES.items(),key=lambda item:len(item[0]),reverse=True):
                if service==value:
                    quote=_span(words,alias)
                    if any(normalize(quote) in normalize(word) for word in words):
                        return quote
        if path in {"name","section","field"} or isinstance(value,bool) or value is None or value==[]:
            return source
        return _span(words,value)
    if name == "prepare_agent_text_update":
        operands={key:arguments[key] for key in ("slug","field","instruction")}
    elif name == "propose_agent_update":
        operands={"slug":arguments["slug"],**_leaves(arguments["changes"],"changes")}
    elif name == "propose_agent_create":
        operands=_leaves(arguments["draft"],"draft")
    elif name == "propose_setting_change":
        operands={"section":arguments["section"],**_leaves(arguments["changes"],"changes")}
    elif name == "request_action":
        operands={"name":arguments["name"],**(_leaves(arguments["inputs"],"inputs") if arguments["inputs"] or arguments["name"] not in {"pbx.reload_dialplan","pbx.reload_pjsip"} else {})}
    else:
        return {}
    return {path:evidence(path,value) for path,value in operands.items()}


def quote_completion(turn,wire,*,declare_intent=False):
    if not isinstance(turn,list):
        return turn
    result=copy.deepcopy(turn)
    # A scripted model declares the registered operation it deliberately chose.
    # No operator wording is inspected; tests can supply read/mixed/malformed
    # declarations explicitly and setdefault preserves those adversarial cases.
    for call in result if declare_intent else []:
        function=next((spec['function'] for spec in wire.get('tools',[]) if spec['function']['name']==call.get('name')),None)
        shape=(function or {}).get('parameters',{}).get('properties',{}).get('declared_intent')
        args=call.get('arguments')
        if shape and isinstance(args,dict):
            operation=args.get('name') if call['name']=='request_action' else call['name']
            declaration='action:'+str(operation)
            args.setdefault('declared_intent',declaration if declaration in shape.get('enum',[]) else 'read')
    data=None
    for message in wire["messages"]:
        try:
            candidate=json.loads(message.get("content") or "null")
        except (ValueError,TypeError):
            continue
        if isinstance(candidate,dict) and "operator_messages" in candidate and "agent_directory" in candidate:
            data=candidate
            break
    if data is None:
        return result
    for call in result:
        args=call.get("arguments",{})
        args.setdefault("operator_quotes",quotations(call["name"],args,data["operator_messages"],data["agent_directory"]))
    return result
