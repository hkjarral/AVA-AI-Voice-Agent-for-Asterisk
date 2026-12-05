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
                                      "operator_quotes": {"type":"object","additionalProperties":{"type":"string"},"description":"For call.place, exact operator source span for name and each supplied input leaf; pending edit references are Core context."}}}
    }}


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
