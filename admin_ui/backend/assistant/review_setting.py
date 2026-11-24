"""Map recorded, typed failures to the settings an administrator can review."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict

from src.core.call_stages import _decode, _mapping, _observation


class ReviewSetting(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    stage: Literal["reply_generated", "speech_recognised"]
    status: Literal["failed"] = "failed"
    agent_slug: str
    setting_path: Literal["engine", "advanced.audio_profile"]
    advice_code: Literal["review_model_provider", "review_input_audio_profile"]

    def permits(self, kind, target, requested):
        if kind != "agent_update" or target != "agent:" + self.agent_slug:
            return False
        if self.setting_path == "engine":
            return set(requested) == {"engine"}
        return set(requested) == {"advanced"} and set(requested["advanced"] or {}) == {"audio_profile"}

    @property
    def evidence(self):
        return _ADVICE[self.advice_code]


_RULES = {
    ("reply_generated", "provider_error"): ("engine", "review_model_provider"),
    ("speech_recognised", "media_timeout"): ("advanced.audio_profile", "review_input_audio_profile"),
}
_ADVICE = {
    "review_model_provider": "The reply generation stage recorded a provider error. Review the agent engine. Changing it may not resolve the problem.",
    "review_input_audio_profile": "Speech recognition recorded a media timeout after caller audio arrived. Review the agent input audio profile. Changing it may not resolve the problem.",
}


def has_reviewable_stage(stage):
    return any(stage == name for name, _ in _RULES)


def review_setting(record, stages):
    slug = record.get("context_name")
    if (record.get("routing_method") not in ("default", "ai_context", "ai_agent")
            or not isinstance(slug, str) or not re.fullmatch(r"[a-z0-9_]{1,64}", slug)):
        return None
    failure = next((stage for stage in stages if stage.status == "failed"), None)
    if failure is None:
        return None
    snapshot = _mapping(_decode(record.get("diagnostics_snapshot")))
    block = _mapping(snapshot.get("stage_events"))
    error = _mapping(_mapping(block.get("errors")).get(failure.name))
    category = error.get("error_class")
    if block.get("v") != 1 or not _observation(error) or not isinstance(category, str):
        return None
    rule = _RULES.get((failure.name, category))
    if not rule:
        return None
    if failure.name == "speech_recognised" and not any(
        s.name == "caller_audio" and s.status == "ok" and s.at_ms is not None
        and s.at_ms <= error["at_ms"] for s in stages
    ):
        return None
    return ReviewSetting(stage=failure.name, agent_slug=slug, setting_path=rule[0], advice_code=rule[1])
