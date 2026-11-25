"""Prepare one Core-owned confirmation card from a fresh operator request."""
import asyncio
import re

from pydantic import BaseModel, ConfigDict, ValidationError


class CardRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    name: str
    inputs: dict


# These are requests for a separate, interactive card. A reply to the actual
# card follows the native decision protocol and never returns to the model.
_ACTION_REQUEST = re.compile(
    r"^(?:(?:please|can you|could you|would you|i want to|i'd like to)\s+)*"
    r"(?:apply|undo|request (?:an? )?action|prepare (?:an? )?action)\b", re.I,
)
UNAVAILABLE = "This action is unavailable. Open AVA to review it."


def requests_card(question):
    return bool(_ACTION_REQUEST.match(question.strip()))


def schema(actions):
    shapes = {}
    details = []
    for action in actions:
        shape = action.inputs.model_json_schema()
        shapes[action.inputs] = shape
        details.append(f"{action.name}: {action.title}. Inputs: {', '.join(shape.get('properties', {})) or 'none'}.")
    return {"type": "function", "function": {
        "name": "request_action",
        "description": "Request one confirmation card from AVA. " + " ".join(details),
        "parameters": {"type": "object", "additionalProperties": False, "required": ["name", "inputs"],
                       "properties": {"name": {"type": "string", "enum": [a.name for a in actions]},
                                      "inputs": {"anyOf": list(shapes.values())}}}
    }}


async def prepare(conversation, actions, calls):
    from services import chat_actions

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
    # Core rechecks the current grant, switches and concrete inputs. Only the
    # gateway receives the resulting card, including any native approval proof.
    offer = await asyncio.to_thread(chat_actions.request, conversation.actor, conversation.room,
                                    request.name, inputs.model_dump(mode="json"))
    if not offer:
        return False
    conversation.action_offer = offer
    conversation.action_name = request.name
    return True
