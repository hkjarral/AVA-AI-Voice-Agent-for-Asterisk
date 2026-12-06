"""Request-local authority for model-driven fallback operations.

Only registered classes from the initial offer can be declared. Tool data and
later builder passes cannot change that declaration.
"""
from copy import deepcopy

WRITE_TOOLS=frozenset({'request_action','propose_agent_update','propose_agent_create',
                       'propose_setting_change','prepare_agent_text_update'})
DECLARATION='declared_intent'
INSTRUCTION=("On this first tool-selecting completion, put one identical declared_intent on every call. "
    "Choose read for a question, diagnosis, summary, hypothetical operation or rejection. Choose action:<class> "
    "only when the current operator request, interpreted with the conversation, asks for that operation. "
    "Available tools are capabilities, not requests. Earlier replies do not authorize a new operation. "
    "The declaration is immutable before any data is returned. If a question suggests a change, answer first "
    "and ask whether the operator wants it; their reply can begin a separate action request.")


def permits_action(value,name,inputs):
    if not isinstance(value,str):return False
    from services.chat_actions import ACTIONS
    if not isinstance(name,str) or name not in ACTIONS:return False
    if value=='action:'+str(name):return True
    if name!='proposal.apply' or not isinstance(inputs,dict) or not isinstance(inputs.get('id'),str):return False
    from assistant import proposals
    proposal=proposals.get(inputs['id'])
    if proposal is None:return False
    source={'agent_update':'propose_agent_update','agent_create':'propose_agent_create',
            'setting_change':'propose_setting_change'}.get(proposal['kind'])
    return source is not None and (value=='action:'+source or source=='propose_agent_update' and value=='action:prepare_agent_text_update')


class RequestIntent:
    def __init__(self,offered):
        self.classes=set()
        for spec in offered:
            function=spec['function'];name=function['name']
            if name=='request_action':
                self.classes.update(function['parameters'].get('properties',{}).get('name',{}).get('enum',[]))
            elif name in WRITE_TOOLS:self.classes.add(name)
        self.value=None if self.classes else 'read'

    def consume(self,calls):
        declarations=[]
        for call in calls:
            arguments=call.get('arguments') if isinstance(call,dict) else getattr(call,'arguments',None)
            declarations.append(arguments.pop(DECLARATION,None) if isinstance(arguments,dict) else None)
        if self.value is not None or not calls:return
        first=declarations[0]
        valid=isinstance(first,str) and (first=='read' or first.startswith('action:') and first[7:] in self.classes)
        self.value=first if valid and all(value==first for value in declarations) else 'read'

    def allows(self,name,arguments,last=False):
        if last:return False
        if name not in WRITE_TOOLS:return True
        if name=='request_action':return permits_action(self.value,arguments.get('name'),arguments.get('inputs'))
        return self.value=='action:'+name

    def schemas(self,offered,last=False):
        if last:return []
        result=[]
        for original in offered:
            spec=deepcopy(original);function=spec['function'];name=function['name']
            if self.value is None:
                parameters=function['parameters']
                parameters.setdefault('properties',{})[DECLARATION]={'type':'string',
                    'enum':['read',*['action:'+name for name in sorted(self.classes)]],
                    'description':'Request intent, frozen before tool data.'}
                parameters['required']=[*parameters.get('required',[]),DECLARATION]
            elif name=='request_action':
                names=function['parameters']['properties']['name']['enum']
                declaration=self.value.removeprefix('action:')
                matching=[name for name in names if self.value=='action:'+name or name=='proposal.apply' and
                          declaration in WRITE_TOOLS-{'request_action'}]
                if not matching:continue
                function['parameters']['properties']['name']['enum']=matching
            elif not self.allows(name,{}):continue
            result.append(spec)
        return result


def prose_messages(system,question,turns,*,instruction_context=()):
    """Only verified operator prose and separately reviewed configuration enter."""
    messages=[{'role':'system','content':system+'\n\n'+INSTRUCTION}]
    messages.extend(deepcopy(instruction_context))
    history_start=len(messages)
    for turn in turns[-10:]:
        value=turn.get('question')
        if isinstance(value,str) and value:
            messages.append({'role':'user','content':value.encode('utf-8')[:1400].decode('utf-8','ignore')})
    messages.append({'role':'user','content':question})
    while len(messages)>history_start+1 and sum(len(message['content'].encode('utf-8')) for message in messages)>24*1024:
        messages.pop(history_start)
    return messages
