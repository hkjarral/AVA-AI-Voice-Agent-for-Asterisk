# Deepgram Provider Setup Guide

## Overview

Deepgram Voice Agent is a monolithic real-time conversational AI provider that combines speech-to-text, LLM reasoning, and text-to-speech in a single streaming API. Ideal for low-latency telephony applications with built-in function calling support.

**Performance**: 1-2 second response latency | Full duplex | Native tool execution

If you used the Admin UI Setup Wizard, you may not need to follow this guide end-to-end. For first-call onboarding and transport selection, see:
- `INSTALLATION.md`
- `Transport-Mode-Compatibility.md`

For how provider/Agent selection works (including `AI_AGENT` / `AI_PROVIDER`), see:
- `Configuration-Reference.md` → "Call Selection & Precedence (Provider / Pipeline / Agent)"

## Quick Start

### 1. Get Deepgram API Key

1. Sign up at [Deepgram Console](https://console.deepgram.com/)
2. Navigate to **API Keys**
3. Create a new API key with Voice Agent access
4. Copy your API key

### 2. Configure API Key

Add your Deepgram API key to `.env`:

```bash
# Deepgram Voice Agent (required for deepgram provider)
DEEPGRAM_API_KEY=your_api_key_here
```

The default Voice Agent Think stage is managed by Deepgram. It does not require
or send a separate `OPENAI_API_KEY`; that key is needed only by configurations
that independently use an OpenAI provider or modular OpenAI LLM component.

**Test API Key**:
```bash
curl -X GET "https://api.deepgram.com/v1/projects" \
  -H "Authorization: Token ${DEEPGRAM_API_KEY}"
```

### 3. Configure Provider

The Deepgram provider is configured in `config/ai-agent.yaml`:

```yaml
providers:
  deepgram:
    # API key is injected from `DEEPGRAM_API_KEY` in `.env` (env-only; do not commit keys to YAML)
    enabled: true
    type: full
    capabilities: ["stt", "llm", "tts"]
    greeting: "Hi {caller_name}, I'm Ava. How can I help you today?"
    
    # Models — see "Choosing models" below
    model: nova-3                        # Deepgram's current recommended default
    agent_language: en                   # en, es, de, fr, it, nl, or ja
    tts_model: aura-2-thalia-en
    
    # Audio (telephony defaults)
    input_encoding: mulaw
    input_sample_rate_hz: 8000
    output_encoding: mulaw
    output_sample_rate_hz: 8000
    
    # Optional behavior overrides (otherwise inherits from context / llm prompt)
    instructions: "Voice assistant. Be concise."
    continuous_input: true
```

**Key Settings**:
- `model`: Deepgram listen (STT) model — see **Choosing models** below
- `agent_language`: Voice Agent conversation language; must match the Aura voice suffix
- `tts_model`: Aura speak (TTS) voice (example: `aura-2-thalia-en`)
- `input_encoding`/`input_sample_rate_hz`: what the engine receives from Asterisk (telephony defaults are μ-law @ 8 kHz)

#### Choosing models

| Model | Type | Status | When to use |
|-------|------|--------|-------------|
| `nova-3` | Listen (STT) | **GA — AAVA default** | General Voice Agent compatibility path. AAVA projects the selected language to `listen.provider.language`. |
| `flux-general-en` | Listen (STT) + turn detection | GA, conversational | **Recommended for voice agents.** English-only conversational STT with built-in EndOfTurn / EagerEndOfTurn detection. Selectable from the Admin UI's Deepgram STT Model dropdown. End-to-end verified on the Voice Agent path (2026-05-09). |
| `flux-general-multi` | Listen (STT) + turn detection | GA, conversational | Multilingual Voice Agent path. AAVA supplies one `language_hints` entry matching the selected conversation language. |
| `nova-2-phonecall` | Listen (STT) | Legacy compatibility | English-only telephony compatibility option; retain only after a live `SettingsApplied` validation on the target account. |
| `aura-2-thalia-en` | Speak (TTS) | GA | Default voice. Browse the full Aura-2 voice catalog at [developers.deepgram.com/docs/tts-models](https://developers.deepgram.com/docs/tts-models). |

#### Managed reasoning model

In the Deepgram Voice Agent's **Models** tab, choose **Managed Reasoning Model**.
For YAML, set `providers.deepgram.think_model` to `gpt-6-luna` (Standard) or
`gpt-6.1-terra` (Advanced). These are [Deepgram pricing tiers](https://developers.deepgram.com/docs/voice-agent-llm-models).
Both use the existing Deepgram key. Leave `model` (speech recognition) and
`tts_model` (voice) unchanged. Modular pipelines keep their own LLM settings.

When AVA sends functions with either new model it sets
`agent.think.provider.reasoning_mode` to `none` on setup and retry. With the
managed default, both models accepted settings but failed on the first tool
turn during testing. Deepgram's [configuration guide](https://developers.deepgram.com/docs/configure-voice-agent)
describes the field but omits this value for OpenAI models. Both accepted it
in live Voice Agent tests. Tool-free sessions keep the provider default.

The default remains `gpt-4o-mini`. An explicit `think_model` takes precedence
over the historical global LLM model on initial setup and retry. Before rollout,
test a spoken reply and a harmless tool request on your account. A greeting
alone can play without invoking the reasoning model. To roll back, restore
the previous value or remove the new override if the field was originally absent.

#### Voice Agent languages

AAVA intentionally supports the languages it can provide end to end with its
verified Aura catalog: `en`, `es`, `de`, `fr`, `it`, `nl`, and `ja`. Existing
BCP-47 variants such as `en-US` and `es-419` are preserved in configuration and
normalized to their base language for listen-model projection and voice checks.

The selected Aura model must encode the same language in its suffix. For
example, `agent_language: es` pairs with `aura-2-celeste-es`. A mismatch or an
unknown Aura model fails the Deepgram call before Settings are sent, with an
actionable log message; AAVA does not silently substitute another voice.

Deepgram's speak language is encoded by the Aura model. AAVA therefore does not
send an unsupported `agent.speak.provider.language` field. The deprecated
top-level `agent.language` remains temporarily on Nova/V1 Settings for backward
compatibility, but is omitted for Flux/V2 because Deepgram rejects that field
when the V2 listen API is selected.

Existing custom/legacy listen-model values are preserved and passed through,
but are not presented as new recommended choices in the Admin UI. Whisper Cloud
is not offered for Voice Agent because it does not support live streaming.

> **Upgrade behavior in v6.5.0 — read this before upgrading.** Pre-v6.5.0 the Deepgram Voice Agent provider hardcoded `listen.provider.model: "nova-3"` in the Settings JSON sent to Deepgram, regardless of the YAML `model:` field. v6.5.0 makes the YAML field actually apply. To preserve the previously-effective production behavior on upgrade, the shipped default is now **`nova-3`** (was previously documented as `nova-2` but had no runtime effect). Operators who had explicitly set `model: nova-2` in their YAML will see Deepgram move to Nova-2 *for real* on this upgrade — if you intentionally relied on the hidden Nova-3 hardcoding, leave the YAML at `nova-3` after upgrade.
>
> **Flux Voice Agent payload.** When the configured `model` starts with `flux-` (e.g., `flux-general-en`, `flux-general-multi`), the Voice Agent provider automatically adds `listen.provider.version: "v2"` and any configured Flux-specific tuning fields (`eot_threshold`, `eager_eot_threshold`, `keyterms`) to the Settings JSON, per [Deepgram's Configure Voice Agent documentation](https://developers.deepgram.com/docs/configure-voice-agent). Defaults: `eot_threshold: 0.7`, `eager_eot_threshold: None` (disabled). Configurable under `providers.deepgram.*` in YAML or via the Admin UI Providers page — a "Flux Turn-Detection Tuning" panel appears in the Deepgram form when a `flux-*` model is selected, with inputs for `eot_threshold`, `eager_eot_threshold`, and `keyterms`.
>
> **Valid ranges (Pydantic-enforced at config load):** `eot_threshold` 0.5–0.9, `eager_eot_threshold` 0.3–0.9, with `eager_eot_threshold` strictly less than `eot_threshold` when both are set. Out-of-range or inverted values fail fast at startup rather than becoming opaque provider-side failures.
>
> **Standalone Flux pipeline path (advanced)** — the standalone Flux pipeline adapter at `src/pipelines/deepgram_flux.py` (registered as `deepgram_flux_stt`) supports the same tuning knobs for hybrid pipelines (Flux STT + non-Deepgram LLM/TTS). Use this only when you need Flux STT decoupled from Deepgram's Voice Agent. The engine supplies raw `linear16`, mono, 16 kHz audio and the Admin UI defaults new Flux pipelines to Deepgram's recommended 80 ms chunk size.

### 4. Configure Asterisk Dialplan

Add to `/etc/asterisk/extensions_custom.conf`:

```ini
[from-ai-agent-deepgram]
exten => s,1,NoOp(AI Voice Agent - Deepgram)
exten => s,n,Set(AI_AGENT=demo_deepgram)
exten => s,n,Set(AI_PROVIDER=deepgram)
exten => s,n,Stasis(asterisk-ai-voice-agent)
exten => s,n,Hangup()
```

**Recommended**: Set `AI_AGENT` and `AI_PROVIDER` when you want an explicit per-extension override:
- `AI_AGENT` selects the Agent (greeting, prompt, profile, tools)
- `AI_PROVIDER=deepgram` forces this provider for the call

If you omit these, the engine selects the default Agent/provider using the precedence rules in `docs/Configuration-Reference.md`.

### 5. Reload Asterisk

```bash
asterisk -rx "dialplan reload"
```

### 6. Create FreePBX Custom Destination

1. Navigate to **Admin → Custom Destinations**
2. Click **Add Custom Destination**
3. Set:
   - **Target**: `from-ai-agent-deepgram,s,1`
   - **Description**: `Deepgram AI Agent`
4. Save and Apply Config

### 7. Test Call

Route a test call to the custom destination and verify:
- ✅ Greeting plays within 1-2 seconds
- ✅ AI responds to your questions naturally
- ✅ Duplex communication (can interrupt AI)
- ✅ Tools execute if configured (transfer, email, etc.)
- ✅ Greeting and responses remain continuous when `ConversationText` events arrive
- ✅ With no caller speech, the 30-second check-in and 15-second final warning play completely before hangup
- ✅ A normal `hangup_call` farewell finishes before the caller channel disconnects

## Agent Configuration

Define this behavior in **Admin UI → Agents**. The legacy-shaped example below is
provided only for preparing one-time migration input; `contexts:` YAML is not a live
v7.4 Agent configuration surface:

```yaml
contexts:
  demo_deepgram:
    greeting: "Hi {caller_name}, I'm Ava. How can I help you today?"
    profile: telephony_ulaw_8k
    prompt: |
      You are Ava, a helpful AI assistant for {company_name}.
      
      Your role is to assist callers with inquiries and route calls as needed.
      
      CONVERSATION STYLE:
      - Be friendly, professional, and concise
      - Speak naturally without filler words
      - Answer questions directly and clearly
      - Confirm user requests before executing tools
      
      CALL ENDING PROTOCOL:
      1. When user indicates they're done → ask "Is there anything else?"
      2. If user confirms done → say brief farewell + IMMEDIATELY call hangup_call
      3. NEVER leave call hanging in silence
      
      TOOL USAGE:
      - Use transfer tool to send callers to appropriate departments
      - Use email tools when caller requests transcript or summary
      - Always confirm actions with user before executing
```

**Template Variables**:
- `{caller_name}` - Caller ID name
- `{caller_number}` - Caller phone number
- `{company_name}` - Your company name (set in config)

## Tool Configuration

Enable tools for Deepgram in `config/ai-agent.yaml`:

```yaml
providers:
  deepgram:
    tools:
      - transfer              # Transfer calls to extensions/queues
      - cancel_transfer       # Cancel an active transfer
      - hangup_call           # End call with farewell
      - leave_voicemail       # Send caller to voicemail
      - send_email_summary    # Auto-send call summary
      - request_transcript    # Email transcript on request
```

**Tool Execution**: Deepgram natively supports function calling. Tools are executed automatically when the AI decides to use them based on conversation context.

## Troubleshooting

### Issue: "No Audio" or "Silence"

**Cause**: Sample rate or encoding mismatch

**Fix**:
```yaml
providers:
  deepgram:
    input_encoding: mulaw        # Must match Asterisk/transport
    input_sample_rate_hz: 8000   # Must match Asterisk/transport
```

### Issue: "High Latency" (>3 seconds)

**Cause**: Network latency or model selection

**Fix**:
1. Check network: `ping api.deepgram.com`
2. Confirm you're on `model: nova-3` (faster and more accurate than nova-2 for most use cases)
3. Verify API key not rate-limited

### Issue: "Tools Not Working"

**Cause**: Incorrect function calling format

**Fix**: Verify tools are in provider config (not pipeline-level). Deepgram uses its own function calling format - check logs for `FunctionCallRequest` events.

**See**: `docs/contributing/COMMON_PITFALLS.md#deepgram-function-calling`

### Issue: "AI Cuts Off Mid-Sentence"

**Cause**: Barge-in / gating too aggressive (telephony noise can trigger interruptions)

**Fix**:
```yaml
barge_in:
  enabled: true
  # Raise thresholds if the agent gets interrupted by line noise
  energy_threshold: 800
  min_ms: 200
```

### Issue: Greeting Splits or Farewell Never Hangs Up

**Cause**: Releases before v7.3.1 treated any JSON control frame received during a Deepgram audio burst as the end of that response. A `ConversationText` frame could therefore split one greeting, and terminal tool intent could race the real `AgentAudioDone` boundary.

**Fix**: Upgrade to v7.3.1 or newer. The adapter now closes audio only on Deepgram's explicit `AgentAudioDone`, orders terminal tool execution, and has bounded missing-audio/completion fallbacks. If the symptom persists, collect the call with `agent rca <call-id>` and confirm that `Deepgram lifecycle event` logs contain the provider's `AgentAudioDone`.

## Production Considerations

### API Key Management
- Rotate keys every 90 days
- Use separate keys for dev/staging/production
- Monitor usage in Deepgram Console

### Cost Optimization
- Deepgram charges per minute of audio processed
- Monitor concurrent calls to manage costs
- Consider usage-based pricing tier for high volume

### Monitoring
- Track response latency in logs
- Monitor Deepgram API status: https://status.deepgram.com/
- Set up alerts for API errors or high latency

## See Also

- **Implementation & API Reference**: `docs/contributing/references/Provider-Deepgram-Implementation.md`
- **Golden Baseline**: `docs/case-studies/Deepgram-Agent-Golden-Baseline.md`
- **Common Pitfalls**: `docs/contributing/COMMON_PITFALLS.md`
- **Tool Calling Guide**: `docs/TOOL_CALLING_GUIDE.md`

---

**Deepgram Provider Setup - Complete** ✅

For questions or issues, see the [GitHub repository](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk).


## Optional startup connection recovery

This full-agent provider supports bounded retries before session setup. Upgrades preserve a 10-second opening timeout and zero retries. Enable recovery per provider under **Startup connection recovery (Expert)** in the Admin UI, then restart AI Engine. Setup, keepalive, and mid-call behavior remain separate. See [connection recovery configuration and real-call tests](Provider-Connection-Recovery.md) for deadlines, rollback, and qualification steps.
