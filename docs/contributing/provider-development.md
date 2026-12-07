# Provider Development

This guide covers how to add new AI providers and pipeline adapters to AAVA.

## Two Integration Surfaces

AAVA has two ways to integrate AI providers:

### 1. Full-Agent Providers

Monolithic providers that handle STT+LLM+TTS as a single streaming session. These connect via WebSocket and manage the entire conversation flow.

- **Location**: `src/providers/`
- **Examples**: `openai_realtime.py`, `deepgram.py`, `google_live.py`, `elevenlabs_agent.py`
- **When to use**: When the provider offers an all-in-one voice API

### 2. Pipeline Adapters

Modular components that slot into the STT/LLM/TTS pipeline. Each adapter handles one piece of the pipeline and can be mixed with other adapters.

- **Location**: `src/pipelines/`
- **Examples**: `google.py` (google_stt, google_tts), `elevenlabs.py`, `groq.py`
- **When to use**: When adding a standalone STT, LLM, or TTS service

## Tutorial: Adding a Pipeline Adapter

Pipeline adapters are the most common contribution. Here's how to add one, using the existing Google adapter (`src/pipelines/google.py`) as the reference pattern.

### Step 1: Create the Adapter File

```python
# src/pipelines/my_provider.py

import structlog
from typing import AsyncIterator, Optional

logger = structlog.get_logger(__name__)


async def my_provider_stt(audio_chunks: AsyncIterator[bytes], config: dict) -> AsyncIterator[str]:
    """
    Stream audio chunks to My Provider's STT API and yield transcription text.

    Args:
        audio_chunks: Async iterator of raw audio bytes (format per audio profile)
        config: Provider config from ai-agent.yaml providers.my_provider section
    """
    api_key = config.get('api_key', '')
    model = config.get('stt_model', 'default-model')

    # Connect to provider API
    # Stream audio chunks
    # Yield transcription results as they arrive
    async for chunk in audio_chunks:
        # Your STT integration here
        pass


async def my_provider_tts(text: str, config: dict) -> bytes:
    """
    Convert text to speech using My Provider's TTS API.

    Args:
        text: Text to synthesize
        config: Provider config section

    Returns:
        Raw audio bytes in the format specified by the audio profile
    """
    api_key = config.get('api_key', '')
    voice = config.get('voice', 'default-voice')

    # Call provider TTS API
    # Return audio bytes
    return b''
```

### Step 2: Register in Pipeline Orchestrator

The pipeline orchestrator in `src/pipelines/` needs to know about your adapter. Add the mapping so that config references like `stt: my_provider_stt` resolve to your function.

### Step 3: Add Configuration

Add a provider section to `config/ai-agent.yaml`:

```yaml
providers:
  my_provider:
    api_key: "${MY_PROVIDER_API_KEY}"
    stt_model: "model-name"
    tts_model: "model-name"
    voice: "default-voice"

pipelines:
  my_pipeline:
    stt: my_provider_stt
    llm: openai_chat      # Can mix with other providers
    tts: my_provider_tts
```

### Step 4: Add Environment Variable

Add the API key to `.env.example`:

```bash
MY_PROVIDER_API_KEY=your-key-here
```

### Step 5: Create a Setup Guide

Create `docs/Provider-MyProvider-Setup.md` following the pattern of existing setup guides:
- Provider overview and pricing
- API key setup instructions
- Configuration examples
- Troubleshooting tips

### Step 6: Test

1. Write unit tests for your adapter
2. Test with a real call using your provider
3. Verify `agent check` still passes

## Reporting call stages

Call History, the support bundle and `agent rca` use the same first-observation marks. Each call has a `session.stage_events` recorder. The first successful `mark(event, source=...)` stores its source and elapsed milliseconds. Later marks leave that observation intact.

| Event | Where to record it |
| --- | --- |
| `session_registered` | The engine has registered the session. |
| `greeting_audio_first_sent` | The media writer has successfully sent the first non-silent greeting payload. |
| `caller_frame_first_received` | The inbound transport accepts the first frame for the active call and connection. |
| `user_transcript_first_final` | Speech recognition yields a nonempty final caller transcript. |
| `model_output_first` | The model produces its first reply text/token or audio identified as the reply to a user turn. |
| `reply_audio_first_sent` | The media writer has successfully sent the first non-silent model-reply payload. |

A full-agent adapter emits a normalized event through its existing `on_event` callback. For example, this method translates the speech service's finality flag. The engine looks up the registered call, checks the role, text and flag, and calls `session.stage_events.mark("user_transcript_first_final", source="provider")`.

```python
async def on_recognition(self, call_id, text, *, final):
    await self.on_event({
        "type": "Transcript",
        "role": "user",
        "call_id": call_id,
        "text": text,
        "is_final": final,
    })
```

For reply text, a full-agent adapter can send `agent_transcript` with `stage_purpose="model_reply"` when the provider identifies that response as the model's reply. Leave the purpose unset when correlation is unavailable. An integrated pipeline can call the recorder directly when its STT or LLM adapter returns the corresponding result. Use `source="provider"` for these results, `"engine"` for local media/session observations, and `"asterisk"` for PBX observations.

On frame paths, check the recorder's first-observation flag before checking or marking a frame. The playback manager already correlates greeting and reply audio, excludes silence and filler, and marks successful writes. Failed writes leave the flag clear for the next frame. Keep frame callbacks free of per-frame logging, database writes, and remote calls. Leave transcript text, provider payloads and credentials out of the diagnostic detail.

Run the callback example against a registered test session with `python -m pytest -q tests/test_provider_stage_example.py`.

### How AVA records the end of a call

A registered call's hangup stage completes when its owning channel is destroyed or AVA confirms its own terminal action for that call. An accepted caller-channel DELETE or a confirmed transfer handoff records `ava`. A hangup tool request or a farewell can initiate that action. A scheduled farewell, an unanswered transfer request and a cleanup DELETE returning 404 do not establish completion. AVA also excludes cleanup issued in reaction to the channel leaving Stasis.

When the owning channel is destroyed without a confirmed AVA action, the stage records `remote` and displays “ended from the caller's side or by the PBX, not by AVA”. Asterisk's soft flag, hangup source and numeric causes do not select the side. The destruction cause supersedes any provisional request cause. An isolated StasisEnd can also represent a dialplan handoff, so it leaves the side unknown. Existing calls retain their recorded labels. Provider adapters should report intent through their normal engine events so the engine can correlate the actual action with its call.

## Expectations for Contributions

- Add or update setup docs (user-facing): `docs/Provider-*-Setup.md`
- Add tests under `tests/` when behavior changes
- Follow the existing code style (structlog for logging, async patterns)
- Verify audio format alignment with the transport layer (sample rate, encoding)

## References

- Architecture overview: [architecture-quickstart.md](architecture-quickstart.md)
- Architecture deep dive: [architecture-deep-dive.md](architecture-deep-dive.md)
- Provider implementation references:
  - [Provider-Google-Implementation.md](references/Provider-Google-Implementation.md)
  - [Provider-Deepgram-Implementation.md](references/Provider-Deepgram-Implementation.md)
  - [Provider-OpenAI-Implementation.md](references/Provider-OpenAI-Implementation.md)
- Existing setup guides:
  - [Provider-Google-Setup.md](../Provider-Google-Setup.md)
  - [Provider-Deepgram-Setup.md](../Provider-Deepgram-Setup.md)
  - [Provider-OpenAI-Setup.md](../Provider-OpenAI-Setup.md)
  - [Provider-ElevenLabs-Setup.md](../Provider-ElevenLabs-Setup.md)

## Voice capability matrix (v7.3.0+)

When adding or changing a provider, declare how it handles per-agent voice and keep this
matrix + `src/utils/voice_catalog.py` in sync (the catalog is the single source consumed by
both the engine's soft validation and `GET /api/config/providers/meta`, which drives the
Agent form's voice control).

| Kind | voice_mode | Config field | Session-settable? | Runtime validation |
|---|---|---|---|---|
| `openai_realtime` | `static` | `voice` | ✅ `session.update` at start | Closed GA list (`OPENAI_GA_VOICES`) — unknown → warn + fall back to provider default |
| `grok` | `freeform` | `voice` | ✅ session config | None (custom clone IDs are valid) |
| `google_live` | `static` | `tts_voice_name` | ✅ `prebuiltVoiceConfig` in setup | Known prebuilt catalog (`known_voice_map`, case-insensitive canonicalization) — unknown → warn + fall back to configured voice. voice_mode matches the runtime: closed catalog → `static` UI, never a free-text hint |
| `deepgram` | `static` | `tts_model` | ✅ Settings message — **must cover BOTH the primary payload and `_last_settings_minimal` (retry)**; both consume the `speak_model` local via `resolve_speak_model()` | Known Aura catalog + agent-language match — unknown/mismatch fails closed before Settings; never silently substitute a customer voice |
| `elevenlabs_agent` | `platform_managed` | — | ❌ voice baked into the platform agent | Override ignored with explanatory log |
| `local`, modular adapters | `unsupported` | pipeline TTS options | — | Per-agent voice N/A (future work) |

For a NEW provider with voices:
1. Read `context.get("voice")` at session setup with fallback to your config field
   (see `_set_session_voice_from_context` in `openai_realtime.py`/`grok.py` for the pattern;
   validation only if the provider's voice list is closed. Document the failure
   policy: most providers fall back, while Deepgram deliberately fails closed
   because a fallback could change both the customer's voice and language).
2. Add the kind + catalog to `src/utils/voice_catalog.py` (voice_mode, voices, voice_field).
3. Add tests mirroring `tests/test_agent_voice_override_v730.py`.
4. Update `docs/VOICE_SELECTION.md`'s per-provider table.
