"""Verify typed quotations for each operand of the isolated builder's candidate.

Core checks provenance, literal values and live identities. The clean builder
interprets ordinary-language intent; review cards expose its exact source words.
"""
import re
import unicodedata

from pydantic import ValidationError


_NULLABLE_AGENT_FIELDS = {"display_name", "voice", "greeting", "prompt", "advanced.role_label", "advanced.audio_profile"}


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC",text).casefold().split())


def substantive(quote):
    """Nonempty source text; intent is interpreted by the isolated builder."""
    return isinstance(quote,str) and bool(normalize(quote))


def _leaves(value, path):
    if isinstance(value,dict) and value:
        return {key:item for name,child in value.items() for key,item in _leaves(child,path + "." + name).items()}
    if isinstance(value,list) and value:
        return {key:item for index,child in enumerate(value) for key,item in _leaves(child,path + "." + str(index)).items()}
    return {path:value}


def _literal(quote,value):
    if isinstance(value,bool) or value is None or value == []:
        return True
    if isinstance(value,(int,float)):
        return str(value) in re.findall(r"(?<![\w.])[+-]?\d+(?:\.\d+)?(?!\w)",quote)
    return isinstance(value,str) and bool(value) and bool(re.search(r"(?<!\w)" + re.escape(normalize(value)) + r"(?!\w)",normalize(quote)))


def exact_message(quote, value):
    """Verbatim delivery preserves bytes represented by the operator's Unicode text."""
    return isinstance(quote,str) and isinstance(value,str) and bool(value) and value == quote


def _candidate(tool_name,arguments):
    from assistant.tools.propose import CreateArgs,SettingArgs,UpdateArgs
    if tool_name == "prepare_agent_text_update":
        from assistant.tools.text_rewrite import RewriteArgs
        parsed=RewriteArgs.model_validate(arguments)
        return parsed,{"slug":parsed.slug,"field":parsed.field,"instruction":parsed.instruction},{"field"}
    if tool_name == "request_action":
        from assistant.tools.actions import CardRequest
        from services.chat_actions import ACTIONS
        request=CardRequest.model_validate(arguments)
        action=ACTIONS.get(request.name)
        if action is None:
            raise ValueError("unknown action")
        parsed=action.inputs.model_validate(request.inputs,strict=True,extra="forbid")
        values=parsed.model_dump(exclude_unset=True)
        semantic={"name"}
        if request.name == "call.place":
            # References come from Core, never the language model or operator text.
            if values.get("field"):
                values = {key:value for key,value in values.items() if key not in {"job_id","version","content_hash","field"}}
            if not parsed.verbatim:
                semantic.update({"inputs.message"})
                if parsed.field in {"message","greeting","prompt"}:
                    semantic.add("inputs.value")
            semantic.update({"inputs.greeting","inputs.prompt","inputs.verbatim"})
        if request.name in {"engine.switch","engine.switch_back"}:
            semantic.update({"inputs.failing_engine","inputs.all_agents_on"})
        return (request,parsed),{"name":request.name,**(_leaves(values,"inputs") if values or request.name not in {"pbx.reload_dialplan","pbx.reload_pjsip"} else {})},semantic
    if tool_name == "propose_setting_change":
        parsed=SettingArgs.model_validate(arguments)
        from assistant.proposals import SETTING_PATHS
        if not all(f"{parsed.section}.{key}" in SETTING_PATHS for key in parsed.changes):
            raise ValueError("unknown setting")
        return parsed,{"section":parsed.section,**_leaves(parsed.changes,"changes")},{"section"}
    if tool_name in {"propose_agent_update","propose_agent_create"}:
        parsed=(UpdateArgs if tool_name == "propose_agent_update" else CreateArgs).model_validate(arguments)
        values=(parsed.changes if tool_name == "propose_agent_update" else parsed.draft).model_dump(exclude_unset=True)
        if not values:
            raise ValueError("missing field")
        leaves=_leaves(values,"changes" if tool_name == "propose_agent_update" else "draft")
        if any(value is None and path.partition(".")[2] not in _NULLABLE_AGENT_FIELDS for path,value in leaves.items()):
            raise ValueError("field cannot be cleared")
        if tool_name == "propose_agent_update":
            leaves={"slug":parsed.slug,**leaves}
        return parsed,leaves,set()
    raise ValueError("not a change")


def verified_quotes(tool_name,arguments,operator_messages,*,directory=None,conversation=None):
    from assistant import draft_directory
    from services.chat_conversation import ordinary_operator_text
    from services import chat_memory
    if (not isinstance(operator_messages,(tuple,list)) or not operator_messages
            or not isinstance(arguments,dict)):
        return None
    words=tuple(operator_messages)
    if not all(ordinary_operator_text(message) for message in words):
        # Only the current authenticated conversation can recognize Core's
        # canonical granted reference. Standalone callers remain strict.
        if (conversation is None
                or not hasattr(conversation, "state")
                or not callable(getattr(conversation, "operator_messages", None))
                or not chat_memory.is_current(conversation.actor, conversation.room, conversation.state.epoch)
                or conversation.operator_messages(words[-1]) != words):
            return None
    args=dict(arguments)
    quotes=args.pop("operator_quotes",None)
    args.pop("operator_evidence",None)  # legacy metadata is never operand authority
    if not isinstance(quotes,dict):
        return None
    try:
        parsed,operands,semantic=_candidate(tool_name,args)
        if tool_name == "request_action" and parsed[0].name == "call.place" and parsed[1].field:
            from services.chat_call_flow import pending_edit
            if conversation is None:
                return None
            pending = pending_edit(conversation.actor, conversation.room)
            edit = parsed[1]
            if not pending or any(pending.get(key) != getattr(edit,key) for key in ("job_id","version","content_hash")):
                return None
            if pending.get("field") and pending["field"] != edit.field:
                return None
        if set(quotes) != set(operands):
            return None
        for path,value in operands.items():
            quote=quotes[path]
            if not isinstance(quote,str):
                return None
            sources=[message for message in words if normalize(quote) in normalize(message)]
            if not substantive(quote) or len(quote)>4096 or not sources:
                return None
            # Fixed-schema enum meanings are interpreted by the isolated builder.
            # Live identities are verified separately, rather than as literals.
            if (tool_name == "request_action" and parsed[0].name == "call.place" and parsed[1].verbatim
                    and (path == "inputs.message" or path == "inputs.value" and parsed[1].field == "message")):
                if not exact_message(quote,value) or not any(quote in message for message in sources):
                    return None
                continue
            if path in semantic or path == "slug" or path in {"inputs.slug","inputs.service"} or path.startswith("inputs.agents."):
                continue
            if tool_name == "request_action" and parsed[0].name in {"pbx.channel_hangup", "pbx.queue_member_pause"} and path in {"inputs.channel", "inputs.queue", "inputs.member"}:
                from services.chat_pbx_member_actions import exact_operand_quote
                if not exact_operand_quote(value, quote, words):
                    return None
                continue
            if tool_name == "request_action" and parsed[0].name == "call.place" and (path == "inputs.number" or path == "inputs.value" and parsed[1].field == "number"):
                from services.chat_call_request import quoted_number
                if not quoted_number(quote,value) or not any(quoted_number(message,value) for message in sources):
                    return None
                continue
            if not _literal(quote,value) or not any(_literal(message,value) for message in sources):
                return None
        directory=draft_directory.read(words) if directory is None else directory
        def exact_target(quote,slug):
            aliases=[agent for agent in directory if any(normalize(alias)==normalize(quote) for alias in
                     (agent["slug"],agent["slug"].replace("_"," "),agent["display_name"]))]
            return len(aliases)==1 and aliases[0]["slug"]==slug
        if tool_name == "prepare_agent_text_update" and normalize(quotes["instruction"]) == normalize(quotes["slug"]):
            return None
        if tool_name in {"prepare_agent_text_update","propose_agent_update"}:
            values={path:value for path,value in operands.items() if path.startswith("changes.") and isinstance(value,str)}
            if (not exact_target(quotes["slug"],parsed.slug)
                    or not draft_directory.target(words,parsed.slug,directory,values=values)):
                return None
        if tool_name == "request_action":
            request,inputs=parsed
            identity_quotes=[quote for path,quote in quotes.items() if path in {"inputs.slug","inputs.service"} or path.startswith("inputs.agents.")]
            if any(normalize(quotes["name"]) == normalize(quote) for quote in identity_quotes):
                return None
            if request.name in {"agent.set_enabled","agent.set_default"}:
                if (not exact_target(quotes["inputs.slug"],inputs.slug)
                        or not draft_directory.target(words,inputs.slug,directory)):
                    return None
            if request.name == "service.restart":
                from services.chat_service_restart import LABELS,SERVICE_ALIASES
                aliases={**SERVICE_ALIASES,**{name:name for name in LABELS}}
                if aliases.get(normalize(quotes["inputs.service"])) != inputs.service:
                    return None
                for message in reversed(words):
                    named={service for alias,service in aliases.items() if re.search(
                        r"(?<![\w.-])" + re.escape(alias) + r"(?![\w.-])",normalize(message))}
                    if named:
                        if named != {inputs.service}:
                            return None
                        break
            if request.name == "pbx.qualify_endpoint":
                from services.chat_pbx_operations import quoted_endpoint
                if not quoted_endpoint(inputs,quotes,words):return None
            if request.name in {"engine.switch","engine.switch_back"}:
                from services.chat_engine_switch import quoted_targets
                if not quoted_targets(request.name,inputs,quotes,words,directory):
                    return None
        return {path:quotes[path] for path in operands}
    except (ValidationError,TypeError,ValueError,KeyError):
        return None


def grounded(tool_name,arguments,operator_messages,*,review=None,directory=None):
    return verified_quotes(tool_name,arguments,operator_messages,directory=directory) is not None
