"""Public, bounded projections of the running engine configuration."""

import math

_FIELDS = {
    "vad": ("vad_mode", "enhanced_enabled", "webrtc_aggressiveness", "webrtc_start_frames",
            "webrtc_end_silence_frames", "energy_threshold", "confidence_threshold",
            "min_utterance_duration_ms", "max_utterance_duration_ms", "utterance_padding_ms"),
    "barge_in": ("enabled", "initial_protection_ms", "min_ms", "energy_threshold", "cooldown_ms",
                 "pipeline_min_ms", "pipeline_energy_threshold", "pipeline_talk_detect_enabled",
                 "post_tts_end_protection_ms"),
    "streaming": ("chunk_size_ms", "min_start_ms", "low_watermark_ms", "provider_grace_ms",
                  "fallback_timeout_ms", "greeting_min_start_ms", "greeting_rtp_wait_ms"),
}
SECTIONS = frozenset((*_FIELDS, "audio_transport", "llm"))


def effective_section(config, section):
    if section not in SECTIONS:
        raise ValueError("Unknown settings section")
    source = getattr(config, section, None)
    if source is None:
        return {}
    if section == "audio_transport":
        return {"mode": source} if source in ("externalmedia", "audiosocket", "websocket") else {}
    if section == "llm":
        return {"greeting_configured": bool(getattr(source, "initial_greeting", None)),
                "prompt_configured": bool(getattr(source, "prompt", None))}
    return public_settings(section, {key: getattr(source, key, None) for key in _FIELDS[section]})


def public_settings(section, fields):
    """Validate the public wire projection at either side of the health API."""
    if section == "audio_transport":
        mode = fields.get("mode")
        return {"mode": mode} if mode in ("externalmedia", "audiosocket", "websocket") else {}
    if section == "llm":
        return {key: fields[key] for key in ("greeting_configured", "prompt_configured")
                if type(fields.get(key)) is bool}
    values = {}
    for key in _FIELDS[section]:
        value = fields.get(key)
        if key == "vad_mode":
            if value in ("auto", "local", "provider"):
                values[key] = value
        elif key in ("enhanced_enabled", "enabled", "pipeline_talk_detect_enabled"):
            if type(value) is bool:
                values[key] = value
        elif type(value) is int or (type(value) is float and math.isfinite(value)):
            values[key] = value
    return values
