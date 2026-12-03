"""Permission descriptions composed by Core from the current sender's grants."""
from pydantic import BaseModel, ConfigDict
from assistant.registry import tool
from services.agent_response_words import self_description

class IdentityArgs(BaseModel):
    model_config = ConfigDict(extra='forbid')

class IdentityResult(BaseModel):
    text: str

@tool('self_description', capability='authenticated', args=IdentityArgs, returns=IdentityResult,
      summary='Explain exactly what AVA can do for this sender in this chat. Core supplies the final wording.')
async def describe(principal, args):
    return {'text': self_description(principal)}
