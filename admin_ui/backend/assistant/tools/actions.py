"""Prepare one Core-owned confirmation card from a fresh operator request."""
import asyncio

from pydantic import BaseModel, ConfigDict, ValidationError


class CardRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str
    inputs: dict


def schema(actions):
    shapes = {}
    details = []
    for action in actions:
        shape = action.inputs.model_json_schema()
        shapes[action.inputs] = shape
        details.append(f"{action.name}: {action.title}. Inputs: {', '.join(shape.get('properties', {})) or 'none'}.")
    return {"type": "function", "function": {
        "name": "request_action",
        "description": "Request one confirmation card from AVA. " + " ".join(details) + (" For call.place, prompt or field=prompt means a per-call extra instruction of at most 600 characters appended to saved agent instructions; it never replaces them." if any(a.name == "call.place" for a in actions) else ""),
        "parameters": {"type": "object", "additionalProperties": False, "required": ["name", "inputs"],
                       "properties": {"name": {"type": "string", "enum": [a.name for a in actions]},
                                      "inputs": {"anyOf": list(shapes.values())},
                                      "operator_quotes": {"type":"object","additionalProperties":{"type":"string"},"description":"operator_quotes is required for call.place. Use exact dotted keys: name for the operator's call request, inputs.number, inputs.greeting, inputs.message, inputs.prompt or inputs.recipient for each supplied create field; inputs.value for a typed edit. Include inputs.verbatim when verbatim is supplied, even false, quoting the operator instruction. Omit unused optional inputs. Each value is an exact span from authenticated operator text. Example for Call 5550101 and say ready: {\"name\":\"Call\",\"inputs.number\":\"5550101\",\"inputs.message\":\"say ready\"}. Do not use bare number/greeting/message keys. Typed edit references job_id/version/content_hash/field come from Core and have no quote keys."}}}
    }}


CALL_QUOTE_REPAIR = {
    "error": "denied(ungrounded_call)",
    "repair": "retry_with_grounded_operator_quotes",
    "answer_text": (
        "Call quotation validation failed; this does not mean the supplied call details are missing. "
        "Retry request_action for this same request within the existing turn budget, with operator_quotes "
        "using name and exact dotted input keys: inputs.number, inputs.greeting, inputs.message, "
        "inputs.prompt, inputs.recipient, or inputs.value for an edit. Include a quotation for "
        "inputs.verbatim if supplied, including false; omit unused optional inputs. Quote only exact "
        "spans from authenticated operator text. Core edit references have no quote keys. "
        "Do not invent quotations, destinations or new details, and do not place a call. "
        "If the source text is sufficient, repair the tool arguments without asking the operator "
        "to repeat them. If it is insufficient, ask only for the missing detail."
    ),
}


async def request_card(actor, room, name, inputs, *, operator_quotes=None, turn=None,declared_intent=None):
    """The one model-driven path to a card: Core admission, then the action's own request.

    Returns (offer or None, decision). Deny and disabled always win; ask still yields only
    a card, which is the only path to execution in any case.
    """
    from services import chat_actions
    from services.agent_admission import admit,Decision
    from assistant.request_intent import permits_action

    if turn is None and not permits_action(declared_intent,name,inputs):
        return None,Decision('deny','not_requested')

    decision = await asyncio.to_thread(admit, actor, "action", name, inputs, turn)
    if not decision.allowed:
        return None, decision
    # Core rechecks the current grant, switches and concrete inputs. Only the
    # gateway receives the resulting card, including any native approval proof.
    offer = await asyncio.to_thread(chat_actions.request, actor, room, name, inputs, operator_quotes=operator_quotes)
    return offer, decision


async def prepare(conversation, actions, calls,*,declared_intent=None):
    if len(calls) != 1 or calls[0].name != "request_action":
        return False
    try:
        request = CardRequest.model_validate(calls[0].arguments)
        action = next((a for a in actions if a.name == request.name), None)
        if action is None:
            return False
        inputs = action.inputs.model_validate(request.inputs, strict=True, extra="forbid")
    except ValidationError:
        return False
    offer, _ = await request_card(conversation.actor, conversation.room, request.name, inputs.model_dump(mode="json", exclude_unset=request.name == "call.place"),
                                  operator_quotes=conversation.operator_quotes,declared_intent=declared_intent)
    if not offer:
        return False
    conversation.action_offer = offer
    conversation.action_name = request.name
    return True
