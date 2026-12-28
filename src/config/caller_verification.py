"""Operator input only. Never accept a verifier, tenant, proof or PIN from YAML."""
import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from src.tool_names import TOOL_ALIASES

Method = Literal["pin", "external", "either"]
AgentSlug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9_]{1,64}$")]
ToolName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$")]


class CallerVerificationConfig(BaseModel):
    """Omitted entries inherit. Configured requirements survive disabling the verifier."""
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    enabled: bool = False
    default: Literal["none", "pin", "external", "either"] = "none"
    agents: dict[AgentSlug, Method] = Field(default_factory=dict)
    tools: dict[ToolName, Method] = Field(default_factory=dict)
    ttl_seconds: int = Field(default=300, ge=1, le=3600)
    challenge_seconds: int = Field(default=30, ge=1, le=120)
    allow_preference_enrollment: bool = False

    def revision(self) -> str:
        """Compare effective settings across Admin and engine without sending rule names."""
        payload = json.dumps(self.model_dump(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode()).hexdigest()

    @field_validator("tools")
    @classmethod
    def canonical_names(cls, value):
        # A rule on an alias would never match a canonical dispatch.
        if TOOL_ALIASES.keys() & value.keys():
            raise ValueError("Use canonical tool names for caller verification")
        return value
