"""Wire format for an ephemeral, text-only Agent test."""

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Name = Annotated[str, StringConstraints(min_length=1, max_length=128)]
Text = Annotated[str, StringConstraints(max_length=16000)]


class DraftAdvanced(Closed):
    role_label: Name | None = None
    extension: Name | None = None
    audio_profile: Name | None = None
    notes: Text | None = None
    email_from: Name | None = None
    email_recipient: Name | None = None
    email_enabled: bool | None = None
    avatar_preset: Literal["male", "female"] | None = None
    background_music: Name | None = None
    connection_audio: Name | None = None
    pre_call_tools: list[Name] | None = None
    post_call_tools: list[Name] | None = None
    in_call_http_tools: list[Name] | None = None
    disable_global_pre_call_tools: list[Name] | bool | None = None
    disable_global_post_call_tools: list[Name] | bool | None = None
    disable_global_in_call_tools: list[Name] | bool | None = None
    no_input: dict | None = None
    tool_configs: dict | None = None
    hangup_policy: dict | None = None


class Draft(Closed):
    display_name: Name
    engine: Name
    prompt: Text | None = None
    greeting: Text | None = None
    voice: Name | None = None
    tools: list[Name] = Field(default_factory=list, max_length=100)
    advanced: DraftAdvanced = Field(default_factory=DraftAdvanced)


class Saved(Closed):
    slug: Name


class Unsaved(Closed):
    draft: Draft


class Route(Closed):
    selector: Literal["default", "provider", "pipeline"]
    value: Name | None = None

    @model_validator(mode="after")
    def selected(self):
        if (self.selector == "default") != (self.value is None):
            raise ValueError("Select a configured route")
        return self


class Message(Closed):
    role: Literal["user", "assistant"]
    content: Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class Caller(Closed):
    name: Name | None = None
    number: Name | None = None


class Conversation(Closed):
    route: Route | None = None
    messages: list[Message] = Field(max_length=40)
    caller: Caller | None = None

    @model_validator(mode="after")
    def ends_with_user(self):
        if self.messages and self.messages[-1].role != "user":
            raise ValueError("A turn must end with a user message")
        return self


class DraftConversation(Conversation):
    agent: Unsaved


class TestConversation(Conversation):
    agent: Saved | Unsaved


ERRORS = {
    "loopback_required": (503, "Typed Agent tests require Admin and engine on the same host with a loopback engine URL."),
    "unavailable": (503, "The engine is unavailable."),
    "rate_limit": (429, "The account test limit has been reached. Try again later."),
    "invalid_request": (422, "The conversation or selected route is invalid."),
    "request_too_large": (413, "The conversation is too large."),
    "unknown_agent": (404, "The selected Agent is unavailable."),
    "no_text_path": (503, "No configured text model can answer for this route. Check provider settings."),
    "busy": (429, "Two typed tests are already in progress. Try again shortly."),
    "timeout": (504, "The typed test timed out."),
    "provider_error": (502, "The text model could not complete this test."),
    "client_disconnected": (499, "The test client disconnected."),
}
MAX_BODY = 128 * 1024


class TurnError(Exception):
    def __init__(self, code):
        self.code = code
        self.status, self.reason = ERRORS[code]
        super().__init__(self.reason)


class SimulatedCall(Closed):
    tool: Name
    arguments: dict


class Stage(Closed):
    step: Literal["resolve", "render", "model", "tools"]
    ms: int = Field(ge=0)
    detail: str


class TextEngine(Closed):
    provider: Name
    model: str | None
    mode: Literal["native_text", "stand_in"]


class TurnResponse(Closed):
    reply: str
    greeting: str | None = None
    would_call: list[SimulatedCall] = Field(max_length=12)
    trace: list[Stage] = Field(max_length=4)
    total_ms: int = Field(ge=0)
    engine: TextEngine
    notes: list[str]
