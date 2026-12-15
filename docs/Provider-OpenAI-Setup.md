# OpenAI Realtime Provider Setup Guide

## OpenAI model migration in 2027

Check the models saved under Providers and any overrides in pipelines. When the wizard creates a missing Realtime provider it selects `gpt-realtime-2.1`. If a provider already exists, including the one in the shipped base YAML, the wizard keeps its model. Check the effective selection in **Providers** after setup. Verify project access before switching and test a greeting, a reply and hangup on each affected route.

| OpenAI shutdown | What to check |
|---|---|
| January 6 | For native `tts-1`, `tts-1-hd` or `gpt-4o-mini-tts`, select the Realtime workflow, `gpt-realtime-2.1-mini` and a supported voice such as `alloy`. Check the WebSocket endpoint and retry a short synthesis before taking calls. The replacement cannot use the Speech HTTP endpoint. |
| January 14 | Move native GPT-4o and GPT-4.1 chat selections to a supported model such as `gpt-6-luna`. New hybrid configurations, CLI diagnostics and implicit native webhook summaries use Luna. Verify a summary and its delivery after upgrading. |
| January 20 | Replace `gpt-realtime`, `gpt-realtime-mini` and their retiring aliases with a model the project can access, such as `gpt-realtime-2.1` or `gpt-realtime-2.1-mini`. |
| February 26 | For native Whisper or GPT-4o transcription selections, verify the supported input formats and language settings with `gpt-transcribe` before switching. |
| June 1 | Move [`gpt-realtime-2`](https://developers.openai.com/api/docs/models/gpt-realtime-2) to `gpt-realtime-2.1` after checking access. |

The older `config/ai-agent.example.yaml` is kept compatible with installed overrides. For a **new native OpenAI** pipeline, use the following example under the pipeline's `options`. Preserve your STT configuration. Remove a stale Speech URL only after confirming this route uses OpenAI directly. Never apply this example to a third-party gateway.

```yaml
llm:
  base_url: "https://api.openai.com/v1"
  model: "gpt-6-luna"
tts:
  tts_transport: realtime
  model: "gpt-realtime-2.1-mini"
  voice: alloy
```

The native invalid-model retry to `tts-1` ends January 6 UTC. AVA does not redirect a Speech request to a WebSocket. Custom compatible Speech endpoints retain their existing retry behavior. Explicit webhook summary providers keep their own settings. For the implicit path, set the same `OPENAI_BASE_URL` in Admin and the engine so the model shown matches the endpoint used. A custom gateway still receives the legacy request format.

See [OpenAI deprecations](https://developers.openai.com/api/docs/deprecations) and [speech migration guidance](https://developers.openai.com/api/docs/guides/text-to-speech).

## Overview

OpenAI Realtime API provides low-latency bidirectional streaming conversational AI using Realtime models. Ideal for natural voice interactions with built-in speech-to-speech capabilities and native tool execution.

**Performance**: 0.5-1.5 second response latency | Full duplex | Server-side echo cancellation

If you used the Admin UI Setup Wizard, you may not need to follow this guide end-to-end. For first-call onboarding and transport selection, see:
- `INSTALLATION.md`
- `Transport-Mode-Compatibility.md`

For how provider/Agent selection works (including `AI_AGENT` / `AI_PROVIDER`), see:
- `Configuration-Reference.md` → "Call Selection & Precedence (Provider / Pipeline / Agent)"

## Model access and optional fallback

Select a Realtime model available to the project that owns the API key. The catalog lists compatible models, and access varies by project. If setup fails with `model_not_found`, choose an accessible model in **Providers → OpenAI Realtime → Models** and make a two-turn test call. If only `gpt-realtime-2.1-mini` works, selecting it directly avoids a failed connection on every call.

**Allow mini fallback** is off by default. To enable it in YAML, set `allow_mini_fallback: true` alongside `model` under the Realtime provider. With the standard OpenAI GA endpoint, rejection of `gpt-realtime-2` or `gpt-realtime-2.1` with `model_not_found` before session creation permits one attempt with `gpt-realtime-2.1-mini`. The account and project stay the same. The model can affect pricing and response quality. Transport retries still follow the connection recovery settings.

The engine keeps the accepted model on reconnect and tries the saved model first on the next call. Custom gateways, other model IDs, authentication failures and timeouts do not trigger a model change. If setup fails, the normal provider startup failure policy applies.

## Quick Start

### 1. Get OpenAI API Key

1. Sign up at [OpenAI Platform](https://platform.openai.com/)
2. Navigate to **API Keys**
3. Create a new API key
4. Copy your API key

**Note**: OpenAI Realtime API requires a paid account with Realtime API access enabled.

### 2. Configure API Key

Add your OpenAI API key to `.env`:

```bash
# OpenAI (required for openai_realtime provider and local_hybrid pipeline)
OPENAI_API_KEY=your_api_key_here
```

**Test API Key**:
```bash
curl -X GET "https://api.openai.com/v1/models" \
  -H "Authorization: Bearer ${OPENAI_API_KEY}"
```

### 3. Configure Provider

The OpenAI Realtime provider is configured in `config/ai-agent.yaml`:

```yaml
providers:
  openai_realtime:
    # API key is injected from `OPENAI_API_KEY` in `.env` (env-only; do not commit keys to YAML)
    enabled: true
    greeting: "Hi {caller_name}, I'm your AI assistant. How can I help you today?"
    
    # API Version: "ga" (only supported value as of 2026-05-12 — Beta was sunset that day)
    api_version: ga
    # Model: choose from the GA Realtime catalog — see "Choosing a model" below
    model: gpt-realtime-2.1
    allow_mini_fallback: false
    temperature: 0.6                          # Creativity (0.0-1.0)
    max_response_output_tokens: 4096          # Max output length
    
    # Voice Configuration
    voice: alloy                              # Example voice (see OpenAI docs for availability)
    
    # Audio Configuration
    # Inbound from Asterisk/transport (telephony defaults)
    input_encoding: ulaw
    input_sample_rate_hz: 8000
    # Format sent to OpenAI (PCM16 @ 24kHz — GA minimum)
    provider_input_encoding: linear16
    provider_input_sample_rate_hz: 24000      # GA requires >= 24000 Hz
    # Provider output (PCM16 @ 24kHz from OpenAI, engine transcodes downstream)
    output_encoding: linear16
    output_sample_rate_hz: 24000              # GA outputs at 24kHz; engine transcodes to 8kHz mulaw
    target_encoding: mulaw
    target_sample_rate_hz: 8000
    
    # Modalities
    response_modalities: ["audio", "text"]
    
    # Turn Detection (VAD)
    turn_detection:
      type: server_vad
      threshold: 0.5
      silence_duration_ms: 1000
      prefix_padding_ms: 300
```

**Key Settings**:
- `api_version`: `ga` is the only supported value. OpenAI sunset the Beta Realtime API on 2026-05-12; setting `beta` will fail with `error.code: beta_api_shape_disabled`. The Admin UI emits a one-shot warning if it detects a legacy `beta` override in your YAML.
- `model`: see **Choosing a model** below.
- `provider_input_sample_rate_hz`: must be `24000` for GA (minimum enforced by API).
- `output_sample_rate_hz`: `24000` — OpenAI outputs PCM16 @ 24kHz; engine transcodes to mulaw @ 8kHz downstream
- `turn_detection.type`: `server_vad` (existing default) or opt-in `semantic_vad` (nested under `audio.input` in GA).
- GA mode internally manages `turn_detection.create_response`; do not add `create_response` in YAML.

#### Semantic VAD and input noise reduction

In **Providers → OpenAI Realtime → Turn Detection (VAD)**, choose **Semantic VAD**
to estimate when the caller has finished speaking. **Eagerness** accepts `auto`
(default, equivalent to `medium`), `low` (more patient), `medium`, or `high`
(faster). Server VAD remains the default. Its threshold, silence and padding
settings stay saved when switching modes, but are not sent in a Semantic VAD
payload. Eagerness is not sent in a Server VAD payload.

**Input Noise Reduction** is independent of turn mode and starts **Off**. Choose
**Near field** for close microphones or **Far field** for room/speakerphone input.
Optional **Noise Reduction Strength** accepts 0–1; empty uses OpenAI's default
of 1 when a new session enables filtering. Zero is valid. This provider-side
filter runs before OpenAI's VAD/model; it can reduce false triggers but can also
suppress quiet speech. Semantic VAD improves end-of-turn timing and is not a
guaranteed background-noise remedy.

```yaml
providers:
  openai_realtime: # also supported on named type: openai_realtime instances
    api_version: ga
    turn_detection:
      type: semantic_vad
      eagerness: auto
    noise_reduction:
      type: near_field # or far_field
      strength: 0.7   # optional; omit for OpenAI default
```

Set `noise_reduction: null` to explicitly turn filtering off. Omitting that key
preserves the historical payload and the new-session default (Off). In an
operator-local YAML file, null removes the merged key, so the next fresh session
uses that Off default; a null in the base YAML is sent as an explicit API null.
Clearing local strength similarly removes it and restores the new-session
default of 1. No active session is edited in place. Omitting
`turn_detection`, or setting it to null, preserves automatic Server VAD; it does
not enable manual turns. A present Server VAD block fills omitted fields with
the historical AVA defaults: threshold 0.5, silence 200 ms, padding 200 ms.
Without a block, OpenAI defaults apply (silence 500 ms and padding 300 ms).
Shipped templates explicitly select silence 1000 ms and padding 300 ms.

These settings belong only to the OpenAI Realtime full-agent provider, including
named instances. Other providers, modular OpenAI adapters, AVA squelch/local VAD,
no-input policy, credentials and Agent routing are unchanged. Both new features
require GA; the legacy Beta wire path is not extended. **Push to Talk is
unsupported**: existing `turn_detection.type: none` configurations must select
Server VAD or Semantic VAD before saving/enabling. They are rejected rather than
sent as an invalid OpenAI payload.

Save the provider, then restart AI Engine after active calls finish. A restart
affects the shared engine, so allow all calls to drain first. Each new call and
reconnect uses the saved input settings. GA greeting protection continues to use
AVA's existing caller-input transport guard and does not change VAD mode.
The INFO event `OpenAI input processing acknowledged` records only VAD/noise
operational fields from the provider acknowledgement; it does not log the full
session. Call diagnostics retain configured call-time filter type/strength;
an omitted noise setting means the new-session default (Off).

For acceptance, compare the same model, voice, transport and call script with
Server VAD/Off, Semantic VAD/Off, and then optional noise filtering. Check greeting,
quiet/hesitant speech, noise-only intervals, interruption, a second turn, farewell,
and zero remaining sessions/channels/playbacks. Automated payload and UI checks
do not prove handset quality. Roll back by selecting Server VAD and Off, saving,
and restarting after calls drain; no database migration is required.

Verified contracts for issue #926:
[OpenAI VAD guide](https://developers.openai.com/api/docs/guides/realtime-vad)
and [GA session updates](https://developers.openai.com/api/reference/resources/realtime/client-events).

#### Choosing a model

The shipped provider uses `api_version: ga` and `model: gpt-realtime-2.1`. Check the model list in **Providers** for the current AVA catalog. Existing installations can retain other model IDs, including legacy or gateway-specific values. For migration from beta, see [the migration guide](MIGRATION.md).

A working key or access to another Realtime model does not establish access to the selected model. Check the project and model together. See [Model access and optional fallback](#model-access-and-optional-fallback) before enabling a secondary choice.

References:
- [OpenAI Deprecations](https://developers.openai.com/api/docs/deprecations) — beta sunset + preview model removal dates
- [`gpt-realtime`](https://developers.openai.com/api/docs/models/gpt-realtime)
- [`gpt-realtime-1.5`](https://developers.openai.com/api/docs/models/gpt-realtime-1.5) — best audio-in/audio-out quality
- [`gpt-realtime-2`](https://developers.openai.com/api/docs/models/gpt-realtime-2) — reasoning voice model
- [`gpt-realtime-mini`](https://developers.openai.com/api/docs/models/gpt-realtime-mini) — cost-optimized
- [Realtime model prompting guide](https://developers.openai.com/api/docs/guides/realtime-models-prompting)

### 4. Critical Turn Detection Configuration ⚠️

**REQUIRED FOR PRODUCTION**: Use automatic VAD for turn detection. Existing
Server VAD settings below remain the baseline; Semantic VAD is an opt-in GA alternative.

In `config/ai-agent.yaml`:

```yaml
providers:
  openai_realtime:
    turn_detection:
      type: server_vad
      threshold: 0.5              # Standard sensitivity
      silence_duration_ms: 1000   # 1 second before responding
      prefix_padding_ms: 300      # Capture speech before VAD trigger
```

**Why This Matters**:
- OpenAI's server-side VAD handles speech detection
- `threshold: 0.5` balances sensitivity (too high blocks user speech)
- `silence_duration_ms: 1000` waits 1 second after speech stops before responding
- GA preserves the selected VAD mode during greetings; AVA's existing input
  transport guard protects greeting playback. The legacy Beta path toggles VAD.

**VAD Fallback Timer** (Added Dec 2025):
- 5-second fallback timer ensures VAD is re-enabled even if greeting detection fails
- Guarantees two-way conversation can proceed

**Known Limitation** ⚠️:
OpenAI Realtime API has an intermittent **modalities bug** where responses may be text-only:
- Some responses return without audio (transcript only)
- Farewell messages occasionally don't have audio
- This is an OpenAI API issue, not a configuration problem
- Workaround: 5-second hangup timeout ensures call ends even without farewell audio

**See**: `docs/case-studies/OpenAI-Realtime-Golden-Baseline.md` for validated configuration

### 5. Configure Asterisk Dialplan

Add to `/etc/asterisk/extensions_custom.conf`:

```ini
[from-ai-agent-openai]
exten => s,1,NoOp(AI Voice Agent - OpenAI Realtime)
exten => s,n,Set(AI_AGENT=demo_openai)
exten => s,n,Set(AI_PROVIDER=openai_realtime)
exten => s,n,Stasis(asterisk-ai-voice-agent)
exten => s,n,Hangup()
```

**Recommended**: Set `AI_AGENT` and `AI_PROVIDER` when you want an explicit per-extension override:
- `AI_AGENT` selects the Agent (greeting, prompt, profile, tools)
- `AI_PROVIDER=openai_realtime` forces this provider for the call

If you omit these, the engine selects the default Agent/provider using the precedence rules in `docs/Configuration-Reference.md`.

### 6. Reload Asterisk

```bash
asterisk -rx "dialplan reload"
```

### 7. Create FreePBX Custom Destination

1. Navigate to **Admin → Custom Destinations**
2. Click **Add Custom Destination**
3. Set:
   - **Target**: `from-ai-agent-openai,s,1`
   - **Description**: `OpenAI Realtime AI Agent`
4. Save and Apply Config

### 8. Test Call

Route a test call to the custom destination and verify:
- ✅ Greeting plays within 1 second
- ✅ AI responds naturally to questions
- ✅ Can interrupt AI mid-sentence (barge-in)
- ✅ No echo or self-interruption
- ✅ Tools execute if configured

## Agent Configuration

Define this behavior in **Admin UI → Agents**. The legacy-shaped example below is
provided only for preparing one-time migration input; `contexts:` YAML is not a live
v7.4 Agent configuration surface:

```yaml
contexts:
  demo_openai:
    greeting: "Hi {caller_name}, I'm your AI assistant. How can I help you today?"
    # Use a profile that exists in `config/ai-agent.yaml` (example: wideband internal processing for OpenAI Realtime).
    profile: openai_realtime_24k
    prompt: |
      You are a helpful AI assistant for {company_name}.
      
      Your role is to assist callers professionally and efficiently.
      
      CONVERSATION STYLE:
      - Be warm, professional, and concise
      - Use natural language without robotic phrases
      - Answer questions directly and clearly
      - Confirm important actions before executing
      
      CALL ENDING PROTOCOL:
      1. When user says goodbye → ask "Is there anything else I can help with?"
      2. If user confirms done → give brief farewell + IMMEDIATELY call hangup_call tool
      3. NEVER leave silence - always explicitly end the call
      
      TOOL USAGE:
      - Use transfer tool to route calls to appropriate departments
      - Use email tools when caller requests information sent to them
      - Always confirm before executing tools that affect the call
```

**Template Variables**:
- `{caller_name}` - Caller ID name
- `{caller_number}` - Caller phone number
- `{company_name}` - Your company name (set in config)

## Tool Configuration

Enable tools for OpenAI Realtime in `config/ai-agent.yaml`:

```yaml
providers:
  openai_realtime:
    tools:
      - transfer              # Transfer calls to extensions/queues
      - cancel_transfer       # Cancel an active transfer
      - hangup_call           # End call with farewell
      - leave_voicemail       # Send caller to voicemail
      - send_email_summary    # Auto-send call summary
      - request_transcript    # Email transcript on request
```

**Tool Execution**: OpenAI Realtime natively supports function calling. Tools are executed automatically when the AI decides to use them based on conversation context.

## Troubleshooting

### Issue: "Echo / Self-Interruption"

**Cause**: VAD aggressiveness set too low

**Fix**:
```yaml
vad:
  webrtc_aggressiveness: 1  # MUST be 1, not 0
```

**Verification**: Check logs for gate closures - should be 1-2 per call, not 50+

### Issue: "Tools Not Working"

**Cause**: Schema format mismatch (post-AAVA-85 regression)

**Fix**: Verify you're on latest version. Tool registry now uses `to_openai_realtime_schema()` (flat format), not `to_openai_schema()` (nested format).

**Logs to Check**:
- ✅ "OpenAI session configured with N tools"
- ❌ "Missing required parameter: 'session.tools[0].name'"

**See**: `docs/contributing/COMMON_PITFALLS.md#tool-execution-issues`

### Issue: "No Audio" or "Silence"

**Cause**: Modalities not set correctly

**Fix**:
```yaml
providers:
  openai_realtime:
    response_modalities: ["audio", "text"]
```

### Issue: "High Latency" (>2 seconds)

**Cause**: Network latency or model selection

**Fix**:
1. Check network: `ping api.openai.com`
2. Verify using latest realtime model
3. Check OpenAI status: https://status.openai.com/

### Issue: "AI Doesn't Respond"

**Cause**: VAD not detecting speech or turn detection issues

**Fix**:
```yaml
providers:
  openai_realtime:
    turn_detection:
      type: server_vad
      threshold: 0.5
      silence_duration_ms: 1000
```

## Production Considerations

### API Key Management
- Rotate keys every 90 days
- Use separate keys for dev/staging/production
- Monitor usage in OpenAI Dashboard
- Set spending limits to prevent overages

### Cost Optimization
- OpenAI Realtime charges per audio minute + token usage
- Monitor concurrent calls to manage costs
- Consider usage limits for high-volume scenarios
- Audio: ~$0.06/minute input, ~$0.24/minute output
- Tokens: Additional LLM costs for text processing

### Monitoring
- Track response latency in logs
- Monitor OpenAI API status: https://status.openai.com/
- Set up alerts for API errors or high latency
- Watch for rate limiting (500 requests/day default)

### Rate Limits
- Realtime API has lower rate limits than standard API
- Default: 500 requests/day, 100 concurrent sessions
- Request increase through OpenAI if needed
- Implement queuing for high-volume deployments

## See Also

- **Implementation Details**: `docs/contributing/references/Provider-OpenAI-Implementation.md`
- **Golden Baseline**: `docs/case-studies/OpenAI-Realtime-Golden-Baseline.md`
- **Common Pitfalls**: `docs/contributing/COMMON_PITFALLS.md`
- **Tool Calling Guide**: `docs/TOOL_CALLING_GUIDE.md`
- **VAD Configuration**: Critical setting documented in golden baseline

---

**OpenAI Realtime Provider Setup - Complete** ✅

For questions or issues, see the [GitHub repository](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk).


## Optional startup connection recovery

This full-agent provider supports bounded retries before session setup. Upgrades preserve a 10-second opening timeout and zero retries. Enable recovery per provider under **Startup connection recovery (Expert)** in the Admin UI, then restart AI Engine. Setup, keepalive, and mid-call behavior remain separate. See [connection recovery configuration and real-call tests](Provider-Connection-Recovery.md) for deadlines, rollback, and qualification steps.
