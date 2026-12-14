# Tool Calling Guide

**Version**: 7.7.5<br>
**Status**: Provider-specific qualification (see setup guides)<br>
**Last Updated**: October 2026

Complete guide to AI tool calling in Asterisk AI Voice Agent—enabling AI agents to perform actions like call transfers and email management.

---

## Table of Contents

- [Overview](#overview)
- [Supported Providers](#supported-providers)
- [Post-Call Reporting Contract](#post-call-reporting-contract)
- [Available Tools](#available-tools)
- [Calendar Booking Boundaries](#calendar-booking-boundaries)
- [Pre-Call Tools (HTTP Lookups)](#pre-call-tools-http-lookups)
- [Native Pushover Tools](#native-pushover-tools)
- [A2A agent delegation](A2A-Agent-Tool.md)
- [Native Calendly Booking](#native-calendly-booking)
- [In-call Generated Summaries](#in-call-generated-summaries)
- [In-Call HTTP Tools](#in-call-http-tools)
- [Post-Call Tools (Webhooks)](#post-call-tools-webhooks)
- [Configuration](#configuration)
- [Dialplan Setup](#dialplan-setup)
- [Testing](#testing)
- [Production Examples](#production-examples)
- [Troubleshooting](#troubleshooting)
- [Architecture](#architecture)

---

## Overview

### What is Tool Calling?

Tool calling enables AI agents to perform real-world actions during conversations instead of just responding with text:

- **Call Transfers**: Transfer callers to human agents or departments
- **Email Management**: Send transcripts and call summaries via email
- **Graceful Hangups**: End calls with appropriate farewell messages

### Key Benefits

✅ **Provider-Agnostic**: Write tools once, use with any AI provider  
✅ **Production-Ready**: Validated with real-world call traffic  
✅ **Type-Safe**: Strong typing with comprehensive validation  
✅ **Unified Architecture**: Single codebase for all providers  
✅ **Easy to Extend**: Add new tools with minimal code

---

## Supported Providers

| Provider | Status | Notes |
|----------|--------|-------|
| **OpenAI Realtime** | ✅ Full Support | Production validated (Nov 9, 2025) |
| **Deepgram Voice Agent** | ✅ Full Support | Production validated (Nov 9, 2025) |
| **Google Gemini Live** | ✅ Full Support (provider-level) | General provider support; historical production validation dated Nov 2025. Gemini 3.8 live validation is limited to documented Vertex paths, not broader Developer API qualification. |
| **xAI Grok Voice Agent** | ✅ Full Support (v6.5.2) | Custom function-tools identical to OpenAI Realtime schema. xAI-native tools (`web_search`, `x_search`, `file_search`, `mcp`) accepted via YAML `extra_tools` escape hatch — forwarded verbatim to the session. |
| **ElevenLabs Agent** | ✅ Full Support | Full-agent provider |
| **Modular Pipelines (local_hybrid)** | ✅ Full Support | Production validated (Nov 19, 2025) - AAVA-85 |

The shared tool registry adapts tools to each provider, but schema, concurrency
and model qualification differ. Gemini 3.8 keeps call-state actions blocking
and permits only read-only extension checks to run non-blocking; its attached
live validation is limited to the documented Vertex paths. See the
[Google Live guide](Provider-Google-Setup.md) before changing a model.

## Calendar Booking Boundaries

- [Microsoft Calendar](Microsoft-calendar-tool.md) supports exact-interval
  availability, caller-confirmed invitations and tracked same-call
  reschedule/cancel. Invitations and working-hours/horizon enforcement are
  opt-in; preserve existing OAuth caches, identities and saved calendar IDs on
  upgrade. Consent and ownership checks apply to full-agent and modular/hybrid
  paths without rewriting saved Agent prompts.
- A created event is not proof of invitation delivery or attendee acceptance.
  Creation retries reconcile stable transaction IDs; observed ETags guard
  mutations. Later-call, untracked, externally edited or restart-lost bookings
  require staff. Availability checks are not atomic/distributed reservations.
- The maintainer confirmed #686's acceptance plan tested and validated for
  v7.6.2. This is release-scoped evidence, not authorization to send invitations
  or edit a production calendar. Follow the guide's per-installation rollout
  and rollback boundaries.
- [Google Calendar](Google-calendar-tool.md) retains its own configuration and
  supported actions; do not infer Microsoft invitation/lifecycle behavior from
  the shared tool name or reporting contract.

## Post-Call Reporting Contract

The call-detail API returns terminal in-call executions in the persisted
`tool_calls` array. `conversation_history` remains transcript-only and must not
be used as a tool telemetry stream.

Starting with v7.5.3, new entries retain the legacy UI fields and add a stable,
append-only reduction contract:

```json
{
  "type": "tool_result",
  "call_id": "1785299332.302",
  "tool_call_id": "provider-call-7",
  "name": "blind_transfer",
  "action": "blind_transfer",
  "status": "success",
  "target_id": "***REDACTED***",
  "params": {"destination": "***REDACTED***"},
  "result": "success",
  "message": "Transfer accepted for ***REDACTED***",
  "redaction_mode": "strict",
  "redacted_fields": ["params.destination", "target_id", "message"],
  "timestamp": "2026-07-29T04:00:00+00:00",
  "duration_ms": 121.4
}
```

- Native provider identifiers are preserved exactly. Local or pipeline calls
  without an upstream identifier receive a unique `generated-*` id per
  invocation; the former `local-{tool_name}` collision is not retained.
- A provider retry that reuses its tool-call id produces another terminal entry
  with that same id. Consumers should reduce by `tool_call_id`, not count raw
  success entries.
- `target_id` prefers an identifier returned by the tool and falls back to an
  identifier supplied to compensating actions. This lets a calendar
  `create_event` followed by `delete_event` reconcile to zero net creations.
- `status` is normalized to `success` or `failure`; `result` retains the legacy
  raw status for backward compatibility.
- `params` is a diagnostic view, not an execution replay payload. Its persistence
  policy is controlled by `CALL_HISTORY_TOOL_REDACTION_MODE`: `strict` (the
  default) redacts credentials, caller PII/free text, and routing targets;
  `show_routing` preserves destinations/extensions/queues/mailboxes while still
  redacting credentials and caller data; `off` stores tool diagnostics verbatim.
  Invalid values fail closed to `strict`. The original parameters are always used
  for execution, regardless of the persistence policy.
- New entries include `redaction_mode` and `redacted_fields`. Under `strict`, a
  routing-derived top-level `target_id` is redacted along with its parameter;
  resource identifiers needed for reducers (for example, calendar event ids)
  remain available. Messages that echo a redacted parameter are sanitized too.
  Policy changes affect future entries only, and historical `***REDACTED***` values
  cannot be recovered.
- Voicemail first records `voicemail_initiated`: its announcement is armed, not
  a completed transfer. Native providers finish a correlated spoken reply;
  modular pipelines finish their TTS playback. The engine then waits for caller
  transport buffers to drain before requesting ARI continue. This is mandatory
  even when optional blind-transfer deferral/announcement settings are disabled;
  native voicemail does not require Local AI Server TTS. Its native announcement
  uses the shared 4-second start and 20-second finish bounds. ElevenLabs requires
  authoritative `agent_response_complete` events; idle estimates cannot release
  voicemail. Missing/failed speech,
  interrupted completion, or announcement/drain timeout cancels the handoff and
  uses the existing transfer recovery path. No fixed announcement delay or
  post-handoff question is used. No new operator setting is required.
- For ElevenLabs, enable `agent_response_complete` in the agent's `client_events`
  before qualifying voicemail. This is an ElevenLabs agent setting, not an AVA
  provider override; see the official [client-event documentation](https://elevenlabs.io/docs/eleven-agents/customization/events/client-events#agent_response_complete).
  An `audio_idle_fallback`, duration estimate, or partial/interrupted response is
  not completion. If the event is missing, voicemail cancels before ARI continue
  and Call History records a cancelled handoff. Verify the account event setting
  and repeat the audible acceptance test after configuring it; AVA does not
  change the provider account automatically. Recovery can resume the AI only
  while it still owns the caller. A superseding routing owner suppresses recovery
  speech as well as voicemail. Never automatically retry an uncertain ARI request.
- A voicemail handoff rejected by ARI is a failure and restores engine ownership.
  A timeout, 5xx, or lost response is also a failed invocation, with
  `handoff_indeterminate: true`: the caller may already have left Stasis. Call
  History and scheduled-call details show an uncertainty notice; never replay
  that transfer automatically. Pending/unconfirmed voicemail ownership is an
  `error` call outcome, not a confirmed `transferred` outcome. The engine retains
  its transfer guard until caller lifecycle cleanup so it cannot hang up a
  potentially handed-off leg. A canceled in-flight request has the same guard.
  `voicemail_completed` records accepted continue, `voicemail_failed` records a
  cancellation/rejection, and `voicemail_indeterminate` records an uncertain
  request. These append terminal evidence under the original invocation ID.
  Cancellation after continue is submitted retains indeterminate evidence under
  that invocation even if a newer routing action has taken ownership. Only the
  matching old deferred action is retired; the newer routing fields and action
  remain untouched. History and post-call tools share cleanup's terminal reporting
  outcome: if the request is still unconfirmed at that boundary, its conservative
  `error` result is retained even if ARI acceptance arrives during teardown. That
  reporting snapshot does not freeze live routing ownership or the terminal tool
  evidence; an accepted caller is still spared from engine hangup.
- The event records the tool execution fact only. A successful voicemail route
  does not claim that a message was recorded, and a successful transfer does
  not claim that a human answered.

### MCP Tools (Experimental)

This repo is adding support for **MCP-backed tools** (Model Context Protocol) that can be called the same way as built-in tools, using the existing `ToolRegistry` + provider adapters.

- Design + branch guide: `docs/MCP_INTEGRATION.md`
- Key constraint: MCP tools must be exposed with **provider-safe names** (no `.` namespacing) and respect the selected Agent's tool allowlist.

### Modular Pipeline Tool Execution

**Status**: ✅ Production validated (Nov 19, 2025)

Modular pipelines (e.g., `local_hybrid`) now support full tool execution through OpenAI Chat Completions API integration. This enables cost-effective tool calling with local STT/TTS and cloud LLM.

**How It Works**:
1. User speech detected via STT (Vosk, Google, etc.)
2. LLM (OpenAI Chat API) receives tool schemas and conversation context
3. LLM returns `tool_calls` in response if tool needed
4. Pipeline orchestrator executes tools via unified registry
5. Tool results incorporated into conversation

**Supported Tools**: All 6 tools validated in production
- ✅ `transfer` - Tested with call transfers to ring groups
- 🟡 `attended_transfer` - Deployed (warm transfer w/ announcement + DTMF acceptance; prompts use Local AI Server TTS or the configured `tts_provider`)
- ✅ `hangup_call` - Tested with farewell messages
- ✅ `send_email_summary` - Tested with auto-summaries
- ✅ `request_transcript` - Tested with email delivery
- 🟡 `cancel_transfer` - Deployed (requires active transfer to test)
- 🟡 `leave_voicemail` - Deployed (requires voicemail config)

**Configuration**:
```yaml
pipelines:
  local_hybrid:
    stt: vosk_local          # Local STT
    llm: openai              # Cloud LLM with function calling
    tts: piper_local         # Local TTS
    tools:
      - transfer
      - hangup_call
      - send_email_summary
      - request_transcript
```

**Production Evidence**:
- **Call 1763582071.6214**: Transfer to sales team ring group (✅ Success)
- **Call 1763582133.6224**: Hangup + transcript email (✅ Success)

**Key Benefits**:
- Cost-effective: Local STT/TTS, only pay for LLM tool detection
- Privacy-focused: Audio processed locally, only text to cloud LLM
- Feature parity: Same tools as monolithic providers
- Flexible: Mix and match STT/LLM/TTS components

**See Also**:
- Implementation details: `docs/contributing/milestones/milestone-18-hybrid-pipelines-tool-implementation.md`
- Common pitfalls: `docs/contributing/COMMON_PITFALLS.md#tool-execution-issues`

---

## Available Tools

### Telephony Tools

#### 1. Unified Transfer Tool

**Purpose**: Transfer caller to extensions, queues, or ring groups with intelligent routing

**Transfer Types**:

- **Extension**: Direct dial to specific agent (uses ARI `continue` to the destination/default dialplan context, default `from-internal`)
- **Queue**: Transfer to ACD queue for next available agent (uses ARI `continue` to the destination/default dialplan context, default `ext-queues`)
- **Ring Group**: Transfer to ring group that rings multiple agents (uses ARI `continue` to the destination/default dialplan context, default `ext-group`)

**Key Features**:
- Single unified interface for all transfer types
- Smart routing based on destination configuration
- Proper cleanup handling for each transfer type
- Caller remains connected after AI session ends

**Example Conversations**:
```
# Extension Transfer
Caller: "I need to speak with John in sales"
AI: "Transferring you to Sales agent now."
[Direct dial to extension 2765]

# Queue Transfer
Caller: "I need help from support"
AI: "Transferring you to Technical support queue now."
[Caller enters queue 300, hears MOH, next agent answers]

# Ring Group Transfer
Caller: "Can I talk to the sales team?"
AI: "Transferring you to Sales team ring group now."
[Ring group 600 rings all members simultaneously]
```

**Technical Implementation**:
- Transfer tools can defer the ARI action until caller-facing playback completes, so the handoff sentence is not cut off
- Deferred blind transfers report failure if admission is rejected before predial preparation or when preparation finishes; a competing transfer or completion owner is preserved.
- Dialplan context precedence is `destinations.<key>.dialplan_context`, then the type default (`extension_context`, `queue_context`, `ringgroup_context`), then built-in FreePBX defaults
- Queue/Ring Group transfers use `continue` (channel leaves Stasis, `transfer_active` flag prevents premature hangup)
- All transfer types verified in production

**Production Evidence**: 
- Extension: Call ID `1762734947.4251` (OpenAI) ✅
- Queue: Call ID `1763002719.4744` ✅
- Ring Group: Call ID `1763005247.4767` ✅

#### 2. Attended Transfer (Warm Transfer)

**Purpose**: Warm transfer with operator-style handoff (MOH + announcement + DTMF accept/decline)

**Behavior**:
- Caller is placed on **Music On Hold** while the destination is contacted.
- Destination hears a **one-way announcement** (TTS) summarizing caller + context.
- Destination must press **DTMF** to accept/decline:
  - Default: `1 = accept`, `2 = decline`, timeout = decline.
- On accept: AI audio is removed and the engine bridges **caller ↔ destination** directly.
- On decline, timeout, or the destination hanging up before accepting: MOH stops and the AI resumes with the caller (optionally plays a short “unable to transfer” prompt).
- Engine remains alive as a passive bridge supervisor until hangup.
- After an accepted handoff, a phone-initiated onward transfer can replace the
  destination leg. AVA adopts the new channel identified by
  `StasisStart.replace_channel`, keeps the existing caller bridge, and retires the
  old leg's cleanup ownership. It does not replay announcements or restart the AI.
  Initial pickup still follows the normal announcement and acceptance flow.
  Duplicate replacement events are ignored; the active destination or caller
  ending still triggers normal cleanup. Unknown replacement relationships do not
  acquire ownership of an existing call.

**Onward-transfer validation (#699)**:

1. Call AVA, request an attended transfer to extension A, answer A, and accept it.
2. Use A's phone transfer button to blind-transfer the external caller to B.
3. Confirm B rings and can answer with two-way audio. Repeat B → C if available.
4. Confirm the engine logs **Attended transfer ownership moved to replacement
   channel**, with no caller cleanup when an old extension leaves.
5. Hang up the final destination, then repeat with the external caller hanging up.
   Each call must leave one history record, run post-call hooks once, and retire
   its bridge and tracked channels. Also check busy/no-answer onward destinations.

This path has automated ARI event coverage. Qualify the patch on the target
Asterisk/FreePBX and handset combination before treating it as live verified.
Deploy the engine change after active calls finish; no configuration or database
migration is required. Existing in-memory sessions are not recovered on restart.

**Key constraints**:
- This tool is separate from `transfer`; it does **not** change existing transfer behavior.
- Only supported for `type: extension` destinations.
- Announcement and prompt TTS is mandatory. Local AI Server speaks every prompt unless `tools.attended_transfer.tts_provider` is set; when it is set, that provider speaks the agent announcement, the AI briefing, the accept/decline prompt, `caller_connected_prompt` and `caller_declined_prompt`.
- A configured `tts_provider` fails closed: there is no fallback to Local AI Server or to another provider. The accept prompt (and the announcement in `basic_tts` and `caller_recording`) is synthesized before dialling, while the caller hears hold music. If that synthesis fails, the music stops, no call is placed to the destination and the AI carries on with the caller. In `basic_tts`, the commit returns a failure. In `caller_recording`, the tool has already acknowledged initiation with success; its background workflow invokes engine recovery instead of changing that tool result.
- `ai_briefing` still needs Local AI Server LLM capability to write the briefing. Only the speaking moves to `tts_provider`.
- Config compatibility: `agent_accept_prompt_template` is the canonical key; `agent_accept_prompt` is accepted as a legacy alias.
- Settings are fixed per call at call start, so a config reload applies to the next call, not a transfer in progress. Helper RTP bind settings are process-wide and need a restart. Keys: [Configuration-Reference](Configuration-Reference.md#attended-transfer-toolsattended_transfer).

#### Announcement voice (`tts_provider`)

`tools.attended_transfer.tts_provider` is optional. Its value is a pipeline TTS component key (`google_tts`, `deepgram_tts`, `openai_tts`, `elevenlabs_tts`, `groq_tts`, `azure_tts`, `cambai_tts`, `fishaudio_tts` or a custom Fish Audio `*_tts` instance), and the provider must be configured under `providers:` with working credentials. Unset, every prompt is synthesized by Local AI Server, as before.

`tools.attended_transfer.tts_options` is optional and used only with `tts_provider`. It takes `voice` (a provider voice name, for example `en-US-Chirp3-HD-Charon` for Google) and `language` (for example `en-US`). Omitted keys fall back to the provider block's own voice and language. `language` has no effect with `openai_tts`, `groq_tts`, `elevenlabs_tts` or `fishaudio_tts`, which take a voice only.

- Rendered announcement, briefing, and prompt text is sent to the selected TTS provider. This can include caller names, numbers, and conversation summaries. Consider this data transmission and any caller-notice obligations before selecting a cloud provider.
- Output is always forced to mu-law 8 kHz, whatever the provider block says.
- `tts_timeout_seconds` (default 8) bounds each synthesis, for Local AI Server and for the selected provider alike, and is passed to the adapter as its request timeout. A timeout counts as a failure. Pre-dial synthesis runs while the caller is on hold music, and the texts are synthesized concurrently, so synthesis adds up to one `tts_timeout_seconds` before dialing. Pipeline adapter cleanup has separate two-second budgets for closing the call and stopping the adapter (up to four additional seconds); a slow cleanup does not discard successfully synthesized audio.
- In `ai_briefing` mode only the accept prompt is prepared before dialling. The briefing is written after the destination answers, so the intro and the briefing are synthesized then (as is the basic announcement when the briefing falls back to `basic_tts`). If the intro or fallback announcement fails, the answered destination is hung up and the AI carries on with the caller. If only the briefing fails, it is skipped and the accept prompt follows.
- Failures are logged with the exception class only, never the message.
- Admin UI: Tools > Transfer > Attended Transfer > **Announcement voice** lists the configured TTS providers with a ready / not ready status (from `GET /api/config/providers/tts-options`). Voice name and Voice language appear once a provider is selected. Choosing "Local AI Server (default)" removes both keys.
- The ready status is read from the saved configuration, not from the running engine. Adding or changing a TTS provider (its `providers:` block or credentials) needs an AI Engine restart before attended transfers can use it; a config reload is not enough.

For Google, `google_tts` authenticates with an API key or `GOOGLE_APPLICATION_CREDENTIALS`; see the Google (pipelines) note in [Configuration-Reference.md](Configuration-Reference.md).

**How destination selection works**:
- The tool parameter is `destination` and it maps to a key under `tools.transfer.destinations`.
  - Example: `destination: "support_agent"` → dials `target: "6000"`.
- The engine supports fuzzy matching for common user terms (e.g., `"sales"`, `"support"`, `"6000"`), but for deterministic behavior configure prompts to use destination keys.

**Caller briefing parameters**:
- `attended_transfer` takes two optional string parameters, `caller_name` and `call_reason`, alongside the required `destination`.
- The model passes them only when the caller has said their name or reason. The tool description tells it never to guess and never to use caller ID.
- The tool drops control and format characters (except the joiners U+200C and U+200D, which some scripts need), collapses whitespace, and caps `caller_name` at 80 characters and `call_reason` at 200, cutting at a word boundary. Empty values and common placeholder text (`unknown`, `n/a`, `none`, `not provided`, `not given`, `-`, case-insensitive) are ignored, so the fallbacks apply.
- They fill `{screened_caller_name}` and `{screened_call_reason}`. `{screened_caller_display}` falls back to `{caller_display}`. `{screened_reason_display}` falls back to the AI-briefing summary, then `{context_name}`. `{caller_name}` keeps meaning the caller ID name.
- In `ai_briefing` mode, a model-supplied `call_reason` takes priority over the AI summary in `{screened_reason_display}`. The summary stays available as `{screening_summary}`.
- The default announcement does not use these placeholders, so nothing changes until your `announcement_template` references them (`basic_tts` mode).
- In `caller_recording` mode the recorded clip is the briefing, and the parameters are ignored.
- The tool and the engine keep the values out of their own logs and out of tool results. The speech backend receives the rendered announcement text and may log it, so check its log level if the template includes these placeholders. Call history redacts `caller_name` and `call_reason` in `strict` and `show_routing` modes.

```yaml
tools:
  attended_transfer:
    screening_mode: "basic_tts"
    announcement_template: "Hi, this is Ava. I'm transferring {screened_caller_display} about {screened_reason_display}."
```

**Recommended context policy**:
- For predictable behavior, enable either `transfer` or `attended_transfer` per context/pipeline.
- If you enable both, add an explicit rule in the context prompt describing when to use each.

#### 3. Cancel Transfer

**Purpose**: Allow caller to cancel in-progress transfer

**Example**:
```
Caller: "Actually, never mind"
AI: "No problem, I've cancelled that transfer. How else can I help?"
```

#### 4. Hangup Call

**Purpose**: Gracefully end call with farewell message

**Example**:
```
AI: "Is there anything else I can help you with today?"
Caller: "No, that's all"
AI: "Thank you for calling. Goodbye!"
[Call ends]
```

#### 5. Check Extension Status (Availability)

**Purpose**: Check whether an internal extension is available (e.g., `NOT_INUSE`) during the call so the AI can decide whether to transfer or continue the conversation.

**How it works**:
- Queries ARI device states (`GET /ari/deviceStates/{deviceStateName}`), typically using `<TECH>/<EXT>`:
  - `PJSIP/2765`
  - `SIP/6000`
- Also queries any operator-configured custom device states for that extension (see `device_states` below), so a single check can cover both the native SIP/PJSIP device and any custom devstate an operator projects onto it.
- Each raw device-state value is classified into a `free` / `busy` / `unavailable` bucket via the configurable `state_mapping` (see below), and the tool returns a labeled `availability_status` (`available`, `in_call`, `dnd`, `away`, `on_hold`, `ringing`, `unavailable`) plus an `availability_reason` and a full `device_states[]` breakdown of every value that was checked.

**ARI limitation — device state, not presence**: Asterisk's ARI only exposes **device state** (`NOT_INUSE`, `INUSE`, `BUSY`, `RINGING`, `UNAVAILABLE`, etc.), not the AMI presence layer. There is no ARI-native way to read a "Do Not Disturb" or "Away" presence flag. To make DND/away visible to this tool, project it onto a **custom device state** that ARI can see:
```text
; Flip a custom devstate from the dialplan, a feature code, or a script:
devstate change Custom:DND102 BUSY
```
or expose it as a hint:
```text
exten => 1000,hint,PJSIP/alice,CustomPresence:alice
```
Then map that custom device state to the extension in `device_states` (below) with a `status` of `dnd` or `away`. AMI presence itself remains out of scope — only device states are read.

**Configuration — global state mapping (optional)**: `tools.check_extension_status.state_mapping` controls which raw device-state values count as free, busy, or unavailable. Values not listed in `free` or `busy` are treated as `unavailable` (fail-closed).
```yaml
tools:
  check_extension_status:
    restrict_to_configured_extensions: true
    state_mapping:
      free: ["NOT_INUSE"]
      busy: ["INUSE", "BUSY", "RINGING", "RINGINUSE", "ONHOLD"]
      unavailable: ["UNAVAILABLE", "INVALID", "UNKNOWN"]
```

**Configuration — per-extension device states (optional but recommended)**: in addition to the native `dial_string`/`device_state_tech` device, an extension can list additional device states to check (e.g. a custom DND devstate) and the `availability_status` label each should resolve to.
```yaml
tools:
  extensions:
    internal:
      "2765":
        dial_string: "PJSIP/2765"
        device_state_tech: "PJSIP"  # auto | PJSIP | SIP | IAX2 | DAHDI
        device_states:
          - id: "Custom:DND2765"
            status: "dnd"
          - id: "Custom:Away2765"
            status: "away"
```

> **Use the full ARI device-state name, including the `Custom:` prefix.** The `id`
> is looked up verbatim over ARI (`GET /deviceStates/{id}`). `Custom:DND2765` resolves;
> a bare `DND2765` does not exist, returns `INVALID`, and — being fail-closed — would
> report the extension **unavailable on every call**. Verify the exact name with
> `asterisk -rx "devstate list" | grep -i dnd`.
>
> **FreePBX:** dialing the DND feature code (`*78`) flips `Custom:DND<ext>` to `BUSY`
> (e.g. `*78` on 2765 → `Custom:DND2765 = BUSY`), so `id: "Custom:DND<ext>"` with
> `status: dnd` is the value to configure. The native `PJSIP/<ext>` device state does
> **not** reflect DND — it stays `NOT_INUSE` unless the endpoint is actually on a call —
> which is why the custom state must be listed explicitly.

**Tool output**:
- Returns `device_state` and `available` (boolean) for backward compatibility, plus `availability_status`, `availability_reason`, and `device_states[]` (each entry's raw id, value, and resolved bucket/status).

### Business Tools

#### 5. Request Transcript (Caller-Initiated)

**Purpose**: Caller requests email transcript during call

**Features**:
- Email parsing from speech ("john dot smith at gmail dot com")
- Domain validation via DNS MX records
- Confirmation flow (AI reads back email)
- Deduplication (prevents duplicate sends)
- Admin receives BCC

**Example Conversation**:
```
Caller: "Can you email me a transcript of this call?"
AI: "I'd be happy to send you a transcript. What email address should I use?"
Caller: "john dot smith at gmail dot com"
AI: "That's john.smith@gmail.com - is that correct?"
Caller: "Yes"
AI: "Perfect! I'll send the transcript there shortly."
[Email sent after call ends]
```

**Production Evidence**: Call ID `1762745321.4286`
- Email validation: ✅ Working
- Confirmation flow: ✅ Implemented
- Deduplication: ✅ Prevents duplicates

#### 6. Send Email Summary (Auto-Triggered)

**Purpose**: Automatically send call summary to admin after every call

**Content**:
- Full conversation transcript
- Call duration and metadata
- Caller information
- Professional HTML formatting

**Example Email**:
```
Subject: Call Summary - +1 (555) 010-1234 - 2025-11-10 16:43

Hello Admin,

Call Summary
Duration: 1m 24s
Caller: John Smith (+1 (555) 010-1234)
Time: November 10, 2025 at 4:43 PM

Transcript:
AI: Hello! Thanks for calling. How can I help you today?
Caller: I need help with my account
AI: I'd be happy to help. Let me transfer you to support.
...
```

---

See also [Calendly](#native-calendly-booking) and [in-call summaries](#in-call-generated-summaries).

## Native Calendly Booking

`calendly_calendar` lists appointments, finds slots and books after canonical
recap/fresh approval. Explicit Agent assignment and appointment scope are required.
The durable journal blocks replay after uncertainty/restart. Native later-call
management and group/pooled appointments are excluded. See [setup and recovery](Calendly-calendar-tool.md).

## In-call Generated Summaries

Configure an existing HTTP tool's LLM, timeout and failure policy, using protected
summary placeholders. It snapshots available conversation history at invocation,
without filtering recorded turns by transfer state; unobserved human conversation
cannot be summarized. Invoke before transfer for a pre-transfer snapshot. No
provider fallback or blind retry is introduced. See [summary contracts](In-Call-Summaries.md).

## Native Pushover Tools

Create a named **Pushover** tool through the same Pre-Call, In-Call or Post-Call
editor as HTTP tools. Configure its application token, enabled user/group recipient
rows, templates and optional summary; then Update tool and Save & Apply. Use normal
Agent selection/global opt-outs. In-call descriptions and Agent prompts govern
AI invocation; pre/post-call selection governs automatic lifecycle execution.

Public defaults contain caller number and call ID, plus the observed outcome for
completion. A summary appears only when enabled; CRM/company fields are optional
custom templates. Saved custom bodies are preserved. One invocation generates its
summary once and delivers the same content to enabled recipients, with individual
delivery diagnostics. Preview never sends; recipient
validation and tests require explicit clicks. The Tool Type selector links to the
official Pushover documentation. See the complete [Pushover Tool guide](Pushover.md)
for setup, multiple recipients/groups, prompts, templates, transfer policies,
credentials, limits and testing.

## HTTP Template Safety and Compatibility

See [HTTP tool templates](HTTP-Tool-Templates.md) for phase-specific examples,
inline variable guidance, configuration validation, synthetic previews, and
in-call transcript-so-far payloads.

The engine's pre-call lookups, in-call HTTP tools, and post-call webhooks resolve
`${ENV_VAR}` and `{variable}` only in the original operator-authored template.
Inserted caller data, model arguments, enrichment, transcripts, summaries, and
environment values are never interpreted as additional placeholders. Environment
names use uppercase letters, digits, and underscores; data names also support
dots and hyphens. Missing environment variables become empty strings. Unknown
data placeholders remain literal in text; a missing JSON placeholder fails the
request before any HTTP call.

**Request bodies:** operator-configured Content-Type selects the format; per-call
placeholders cannot select Content-Type. Absent Content-Type means
`application/json`. JSON and `application/*+json` templates must produce valid
JSON. Inside a quoted JSON string, substitutions are escaped as text. An unquoted
placeholder represents one complete JSON value: native numbers, booleans, null,
arrays, and objects retain their type; serialized strings must parse as exactly
one JSON value. For example, `{"note":"{notes}","count":{count}}` escapes notes
and accepts a numeric count. Invalid JSON is an error, never a raw-body fallback.
The serialized `transcript_json`, `summary_json`, `tool_calls_json`,
`pre_call_results_json`, and `call_metadata_json` placeholders remain supported.
A custom name ending in `_json` does not bypass validation or string escaping.

Explicit `text/plain` bodies use literal single-pass substitution.
`application/x-www-form-urlencoded` bodies are parsed into template fields before
substitution and encoded afterward, so inserted ampersands cannot add fields.
Other template body formats fail closed. Existing raw-text templates must declare
`Content-Type: text/plain`; XML, multipart, and other structured formats need a
dedicated serializer instead of arbitrary text substitution. GET and HEAD still
send no body; POST, PUT, PATCH, DELETE, and OPTIONS retain body support.

**URLs and headers:** use operator configuration or `${BASE_URL}` for the origin.
Per-call placeholders may supply URL components, not a scheme, host, or port.
Their slashes, query delimiters, percent signs, and fragments are encoded; dot
path segments are rejected. Use fixed path separators in the template rather
than a per-call value containing a whole URL or multiple path segments. Pass
query values through `query_params` without pre-encoding them. Header CR/LF is
replaced with spaces; legitimate environment-backed authorization remains valid.

The Admin UI's HTTP **Test** endpoint is a separate operator-only implementation;
its preview is not acceptance evidence for the engine's runtime renderer. Verify
configured tools against these engine rules before enabling them.

## Pre-Call Tools (HTTP Lookups)

**New in v4.2** — Pre-call tools run after call answer but before AI speaks, enabling CRM enrichment and caller data lookup.

### Pre-Call Overview

Pre-call tools fetch external data (e.g., CRM contact info, account status) and inject it into AI prompts via output variables. This allows the AI to greet callers by name, reference their account, or provide personalized service.

Hold audio belongs to the individual pre-call invocation. On success, error,
timeout, cancellation, or caller cleanup, AVA stops only that invocation's ARI
playback ID before continuing where possible. A start still in flight retains a
bounded finalizer that stops the same ID after the response arrives. Parallel
tools never stop each other's playback, greeting speech, or unrelated ringback;
connection audio is handed off before starting hold audio. Failed stop requests
receive three bounded attempts. No new setting is needed: existing
`hold_audio_file`, threshold, and tool timeout controls keep their meanings.

### Generic HTTP Lookup Tool

The `generic_http_lookup` tool makes HTTP requests to external APIs and maps response fields to prompt variables.

**Configuration Example (GoHighLevel)**:

```yaml
tools:
  ghl_contact_lookup:
    kind: generic_http_lookup
    phase: pre_call
    enabled: true
    timeout_ms: 2000
    hold_audio_file: "custom/please-wait"  # Optional MOH during lookup
    hold_audio_threshold_ms: 500           # Play if lookup takes >500ms
    url: "https://rest.gohighlevel.com/v1/contacts/lookup"
    method: GET
    headers:
      Authorization: "Bearer ${GHL_API_KEY}"
    query_params:
      phone: "{caller_number}"
    output_variables:
      customer_name: "contacts[0].firstName"
      customer_email: "contacts[0].email"
      account_type: "contacts[0].customFields.account_type"
    call_metadata_fields:
      account_type:
        persist: true
        correctable: true
        description: "Caller-confirmed account type"
        max_length: 64
```

`output_variables` remain prompt-only by default. Under **Tools → Pre-Call HTTP
Lookups**, enable **Persist in Call History** on an individual output to copy it
into the bounded `call_metadata` object. Enable **Allow Agent to correct** only
when the value is safe for the caller to correct, then explicitly assign the
built-in `update_call_metadata` tool to the Agent. The correction tool is not
global and is absent from a live call unless that call has at least one selected,
correctable field.

Call metadata is intentionally non-authoritative: reserved caller, routing,
consent/DNC, transfer, disposition, provider, and credential-like names are
rejected. Values are scalar and bounded. Corrections apply only to the active
call; they do not write back to the CRM or affect another call.

**Variable Substitution**:

| Variable | Description |
|----------|-------------|
| `{caller_number}` | Caller's phone number (ANI) |
| `{called_number}` | DID that was called |
| `{caller_name}` | Caller ID name |
| `{context_name}` | AI_CONTEXT from dialplan |
| `{call_id}` | Unique call identifier |
| `{campaign_id}` | Outbound campaign ID |
| `{lead_id}` | Outbound lead ID |
| `${ENV_VAR}` | Environment variable |

**Response Path Extraction**:

- Simple fields: `"firstName"` → `response["firstName"]`
- Nested fields: `"contact.email"` → `response["contact"]["email"]`
- Array access: `"contacts[0].name"` → `response["contacts"][0]["name"]`

**Using Output Variables in Prompts**:

```yaml
contexts:
  support:
    prompt: |
      You are a helpful support agent.
      The caller's name is {customer_name}.
      Their account type is {account_type}.
      Greet them by name and offer personalized assistance.
    tools:
      - hangup_call
      - transfer
```

### Pre-Call Example Configurations

**HubSpot Contact Lookup**:

```yaml
tools:
  hubspot_lookup:
    kind: generic_http_lookup
    phase: pre_call
    enabled: true
    timeout_ms: 3000
    url: "https://api.hubapi.com/crm/v3/objects/contacts/search"
    method: POST
    headers:
      Authorization: "Bearer ${HUBSPOT_API_KEY}"
      Content-Type: "application/json"
    body_template: |
      {
        "filterGroups": [{
          "filters": [{
            "propertyName": "phone",
            "operator": "EQ",
            "value": "{caller_number}"
          }]
        }]
      }
    output_variables:
      customer_name: "results[0].properties.firstname"
      customer_company: "results[0].properties.company"
```

**Custom CRM API**:

```yaml
tools:
  custom_crm:
    kind: generic_http_lookup
    phase: pre_call
    enabled: true
    url: "https://api.yourcrm.com/v1/lookup"
    method: GET
    headers:
      X-API-Key: "${CRM_API_KEY}"
    query_params:
      phone: "{caller_number}"
      context: "{context_name}"
    output_variables:
      customer_name: "data.full_name"
      customer_status: "data.status"
      last_interaction: "data.last_call_date"
```

---

## In-Call HTTP Tools

**New in v4.2** — In-call HTTP tools are AI-invoked during a live conversation to fetch real-time data from external APIs.

### In-Call Overview

Unlike pre-call tools (automatic, before AI speaks) and post-call webhooks (after hangup), in-call HTTP tools are invoked by the AI during the conversation when it needs fresh data. The AI decides when to call them based on conversation context.

**Use Cases**:
- Check appointment availability
- Look up order status  
- Query real-time inventory
- Fetch account balance
- Any API call where the AI needs data mid-conversation

### In-Call HTTP Tool Configuration

```yaml
in_call_tools:
  check_availability:
    kind: in_call_http_lookup
    enabled: true
    description: "Check appointment availability for a given date and time"
    timeout_ms: 5000
    url: "https://api.example.com/availability"
    method: POST
    headers:
      Authorization: "Bearer ${API_KEY}"
      Content-Type: "application/json"
    parameters:
      - name: date
        type: string
        description: "Date in YYYY-MM-DD format"
        required: true
      - name: time
        type: string
        description: "Time in HH:MM format"
        required: true
    body_template: |
      {
        "customer_id": "{customer_id}",
        "date": "{date}",
        "time": "{time}"
      }
    return_raw_json: false
    output_variables:
      available: "data.available"
      next_slot: "data.next_available_slot"
    error_message: "I'm sorry, I couldn't check availability right now."
```

### Enable In-Call HTTP Tools per Context

In-call HTTP tools are allowlisted per context (same as other in-call tools). In the Admin UI, you enable these under **Contexts → In-Call Tools**.

**Example**:
```yaml
contexts:
  support:
    tools:
      - hangup_call
      - attended_transfer
    in_call_http_tools:
      - check_availability
      - order_status
```

### Variable Substitution (Precedence)

In-call HTTP tools have access to four sources, in this precedence order:

1. **Context variables** (auto-injected): `{caller_number}`, `{called_number}`, `{call_id}`, etc.
2. **Effective call metadata**, when selected: corrected values such as `{customer_id}`
3. **Pre-call variables** (from pre-call HTTP lookups): `{customer_id}`, `{customer_name}`, etc.
4. **AI parameters**: only names declared in the tool's `parameters` configuration,
   and only when the name is absent from the preceding sources

Built-ins cannot be overwritten by enrichment, metadata, or model arguments.
Existing enrichment keys remain protected even when empty; declaring a same-named
parameter does not grant permission to replace them. Undeclared and shadowing
arguments are ignored with a value-free warning. If the session/enrichment lookup
fails or the session no longer exists, the HTTP request fails closed.

Metadata retains its existing precedence over the corresponding pre-call value.
Only operator-selected fields can enter this namespace, and caller corrections
must use `update_call_metadata` with its configured correction policy. These
values are non-authoritative: do not mark identity/authorization identifiers as
correctable or use caller-correctable values as credentials or routing authority.
Use separate parameter names for newly collected data instead of shadowing CRM
fields. Renaming parameters may require updating the tool template and Agent
instructions together.

This means you can use data fetched by pre-call tools in your in-call tool requests. For example, if a pre-call lookup fetches `customer_id`, you can use `{customer_id}` in the in-call tool's body template.

### Key Differences from Other Tool Types

| Aspect | Pre-Call Tools | In-Call HTTP Tools | Post-Call Webhooks |
|--------|---------------|--------------------|--------------------|
| Trigger | Automatic (after answer) | AI-invoked | Automatic (after hangup) |
| Parameters | Context variables only | AI params + context + pre-call vars | Call data + context |
| Timing | Before AI speaks | During conversation | After call ends |
| Results | Injected into prompt | Returned to AI | Fire-and-forget |

### In-Call Example Configurations

**Order Status Lookup**:

```yaml
in_call_tools:
  order_status:
    kind: in_call_http_lookup
    enabled: true
    description: "Look up the status of an order by order number"
    timeout_ms: 5000
    url: "https://api.example.com/orders/{order_number}"
    method: GET
    headers:
      Authorization: "Bearer ${API_KEY}"
    parameters:
      - name: order_number
        type: string
        description: "The order number to look up"
        required: true
    output_variables:
      status: "data.status"
      estimated_delivery: "data.estimated_delivery"
      tracking_number: "data.tracking_number"
    error_message: "I couldn't find that order. Please verify the order number."
```

**Appointment Booking**:

```yaml
in_call_tools:
  book_appointment:
    kind: in_call_http_lookup
    enabled: true
    description: "Book an appointment for a customer"
    timeout_ms: 8000
    url: "https://api.example.com/appointments"
    method: POST
    headers:
      Authorization: "Bearer ${API_KEY}"
      Content-Type: "application/json"
    parameters:
      - name: date
        type: string
        description: "Appointment date (YYYY-MM-DD)"
        required: true
      - name: time
        type: string
        description: "Appointment time (HH:MM)"
        required: true
      - name: service_type
        type: string
        description: "Type of service requested"
        required: true
    body_template: |
      {
        "customer_phone": "{caller_number}",
        "customer_id": "{customer_id}",
        "date": "{date}",
        "time": "{time}",
        "service": "{service_type}"
      }
    return_raw_json: false
    output_variables:
      confirmation_number: "data.confirmation_id"
      appointment_time: "data.scheduled_time"
    error_message: "I wasn't able to book that appointment. Would you like to try a different time?"
```

With `return_raw_json: true`, an in-call HTTP tool returns the endpoint's JSON
document in `data`, including objects, arrays, strings, numbers, booleans, and
null. Google Live and modular pipelines include this data in the model's tool
response, subject to the existing item, nesting, and byte limits. Large responses
can be truncated or omitted; use `output_variables` to select the fields the
model needs. Internal notifications continue silently without exposing response
data in these paths.

---

## Post-Call Tools (Webhooks)

**New in v4.2** — Post-call tools run after call ends, enabling webhook notifications to external systems.

### Post-Call Overview

Post-call tools are fire-and-forget—they execute after cleanup and don't block the call flow. Use them to:

- Send call data to CRMs (GoHighLevel, HubSpot)
- Trigger automation workflows (n8n, Make, Zapier)
- Update external databases
- Generate AI-powered call summaries

### Generic Webhook Tool

The `generic_webhook` tool sends HTTP requests with call data to external endpoints.

**Configuration Example (n8n Webhook)**:

```yaml
tools:
  n8n_call_completed:
    kind: generic_webhook
    phase: post_call
    enabled: true
    is_global: true              # Run for ALL calls
    timeout_ms: 10000
    url: "https://n8n.yourserver.com/webhook/call-completed"
    method: POST
    headers:
      Authorization: "Bearer ${N8N_WEBHOOK_TOKEN}"
      Content-Type: "application/json"
    payload_template: |
      {
        "call_id": "{call_id}",
        "caller_number": "{caller_number}",
        "called_number": "{called_number}",
        "caller_name": "{caller_name}",
        "context": "{context_name}",
        "provider": "{provider}",
        "duration_seconds": {call_duration},
        "outcome": "{call_outcome}",
        "start_time": "{call_start_time}",
        "end_time": "{call_end_time}",
        "transcript": {transcript_json},
        "summary": {summary_json},
        "summary_json": {summary_json}
      }
```

**AI-Powered Summary Generation**:

```yaml
tools:
  crm_update:
    kind: generic_webhook
    enabled: true
    is_global: true
    url: "https://api.crm.com/calls"
    generate_summary: true
    summary_provider: deepseek_llm # Enabled providers.<name> modular LLM key
    summary_max_words: 100
    summary_timeout_ms: 15000
    summary_prompt: |-
      Write a factual CRM note in {max_words} words or less. Include the
      caller's request, commitments, and final outcome.
    payload_template: |
      {
        "phone": "{caller_number}",
        "summary": {summary_json},
        "summary_json": {summary_json},
        "transcript": {transcript_json}
      }
```

When `generate_summary: true`, the tool invokes the exact configured `summary_provider` before sending the webhook. The transcript is passed as user content and `summary_prompt` is passed as the system instruction; `{max_words}` is the only supported prompt placeholder. If the selected provider is disabled, missing credentials, times out, or fails, the webhook still runs with an empty `{summary}` and records summary diagnostics in Call History. It never falls back to another provider, which prevents unintended transcript egress.

Provider API keys are configured under **Admin UI → Providers**, not on the webhook. Cloud modular LLMs support provider-scoped key uploads stored as owner-only files. Provider/credential changes require an AI Engine restart; tool prompt, provider selection, word-limit, and timeout changes hot-reload for new calls.

Existing webhook definitions that enable summaries but omit `summary_provider` keep the legacy `OPENAI_API_KEY` with `gpt-4o-mini` behavior for backward compatibility. Set an explicit provider to use the configurable path.

**Payload Variables**:

| Variable | Type | Description |
|----------|------|-------------|
| `{call_id}` | string | Unique call identifier |
| `{caller_number}` | string | Caller's phone number |
| `{called_number}` | string | DID that was called |
| `{caller_name}` | string | Caller ID name |
| `{context_name}` | string | AI context used |
| `{provider}` | string | AI provider (deepgram, openai_realtime, etc.) |
| `{call_direction}` | string | "inbound" or "outbound" |
| `{call_duration}` | number | Duration in seconds |
| `{pre_call_results_json}` | JSON string | Original pre-call lookup snapshot; never rewritten by corrections |
| `{call_metadata_json}` | JSON string | Final selected metadata values after any in-call corrections |

Individual selected metadata fields are also available by name. Their final
value overrides the same custom pre-call placeholder, while built-in call fields
always win. Call History supports exact field/value filtering and includes the
final object in CSV and JSON exports.
| `{call_outcome}` | string | Outcome (completed, transferred, etc.) |
| `{call_start_time}` | string | ISO timestamp |
| `{call_end_time}` | string | ISO timestamp |
| `{transcript_json}` | JSON | Full conversation as JSON array |
| `{summary}` | string | AI-generated summary (if enabled) |
| `{summary_json}` | JSON | AI-generated summary as a JSON string (safe for unquoted insertion) |
| `{campaign_id}` | string | Outbound campaign ID |
| `{lead_id}` | string | Outbound lead ID |

**Note**: `{transcript_json}` is inserted as raw JSON (not quoted), so place it directly in the template without quotes.

### Post-Call Example Configurations

**GoHighLevel Contact Update**:

```yaml
tools:
  ghl_update:
    kind: generic_webhook
    enabled: true
    is_global: true
    url: "https://rest.gohighlevel.com/v1/contacts/{lead_id}/notes"
    method: POST
    headers:
      Authorization: "Bearer ${GHL_API_KEY}"
      Content-Type: "application/json"
    generate_summary: true
    payload_template: |
      {
        "body": "AI Call Summary:\n{summary}\n\nDuration: {call_duration}s"
      }
```

**Make (Integromat) Webhook**:

```yaml
tools:
  make_webhook:
    kind: generic_webhook
    enabled: true
    is_global: true
    url: "https://hook.us1.make.com/xxxxxxxxxxxxx"
    method: POST
    payload_template: |
      {
        "event": "call_completed",
        "data": {
          "call_id": "{call_id}",
          "phone": "{caller_number}",
          "duration": {call_duration},
          "transcript": {transcript_json}
        }
      }
```

**Zapier Webhook**:

```yaml
tools:
  zapier_trigger:
    kind: generic_webhook
    enabled: true
    is_global: true
    url: "https://hooks.zapier.com/hooks/catch/xxxxx/yyyyy/"
    method: POST
    generate_summary: true
    payload_template: |
      {
        "caller_phone": "{caller_number}",
        "call_summary": "{summary}",
        "call_summary_json": {summary_json},
        "call_duration": {call_duration},
        "timestamp": "{call_end_time}"
      }
```

### Context-Specific Webhooks

Run webhooks only for specific contexts:

```yaml
tools:
  sales_webhook:
    kind: generic_webhook
    enabled: true
    is_global: false              # Not global
    url: "https://sales.example.com/webhook"
    payload_template: |
      {"call_id": "{call_id}", "outcome": "{call_outcome}", "summary_json": {summary_json}}

contexts:
  sales:
    tools:
      - transfer
      - hangup_call
      - sales_webhook              # Only runs for sales context
```

---

## Configuration

### Enable Tools in config/ai-agent.yaml

With deferred transfers enabled, the engine lets the handoff audio drain before
committing the transfer. During that commit it drops new full-agent provider
audio for the same pending transfer, preventing repeated handoff turns from
playing or extending the wait. Completion callbacks stay bound to the transfer
that triggered them: cancelled or replaced actions cannot start committing a
replacement before its own handoff completes. Timeout recovery clears the
pending transfer before requesting an apology, so the apology can play.
Local handoff playback and modular pipeline transfer prompts bypass this gate.

A deferred transfer normally commits when the agent's handoff reply finishes. If
the model sends no audio after the transfer tool result (seen with Vertex Live
models), no completion event ever arrives and the transfer would stay armed.
`tools.transfer.deferred_silent_commit_timeout_sec` (default 4, range 0-30,
0 disables) bounds that wait: if no reply audio has started by then, the engine
commits the armed transfer through the normal drain-and-commit path. The timer
starts once the provider has sent the tool result to the model or reports a
failed send via `handoff_result_sent(..., success=False)`. Successful delivery
is not required for the transfer to commit. For OpenAI
Realtime and Grok, sending follows the parent `response.done`. It holds while agent audio
plays, after which the transfer commits when that reply finishes, as before. It
also pauses while the caller is talking, because provider VAD holds the reply
until they stop, and restarts at the full timeout when they finish. Providers
that report no end of caller speech restart it on each sign of caller activity
instead. A barge-in that cuts the reply restarts it too. A reply that stalls
part-way with no barge-in and no completion event is not covered. Providers
whose first reply audio can take longer than the timeout (for example a local
model on CPU) should raise the value, or the transfer goes ahead without its
handoff line. It does not apply to transfers with a handoff
announcement, which use `handoff.start_timeout_sec`, or to modular pipelines,
which commit after their own announcement. When it fires the engine logs
`deferred_transfer_watchdog_commit` with the call id and action id.

Grok always sends the deferred blind-transfer result. If the completed, uninterrupted
parent response began with the full handoff message, Grok skips the follow-up
speech request and the engine drains the existing playback. This applies to
the default transfer message and custom announcements. A tool-first response,
partial match, or transfer error keeps the usual spoken reply.

Other providers can still generate the repeated turn, so their transcripts may show
the handoff twice. With opt-in Google Developer long-response playback, repeats
queued before the commit begins can still be heard.

```yaml
# ============================================================================
# TOOL CALLING CONFIGURATION (v4.1+)
# ============================================================================

tools:
  # ----------------------------------------------------------------------------
  # UNIFIED TRANSFER - Transfer to extensions, queues, or ring groups
  # ----------------------------------------------------------------------------
  transfer:
    enabled: true
    technology: "PJSIP"                    # Channel technology for direct extension dialing
    defer_until_playback_complete: true    # Speak handoff text before blind/live/attended transfer actions
    deferred_strategy: "drain_then_dial"   # Or "predial_then_bridge" to dial while handoff audio plays
    deferred_audio_drain_timeout_sec: 15   # Safety ceiling; timeout cancels the transfer and resumes the AI
    deferred_audio_drain_quiet_ms: 500     # Require this much quiet after the caller-facing queue drains
    deferred_silent_commit_timeout_sec: 4  # Commit if no reply audio starts after the tool result (0 disables)
    predial_bridge_wait_timeout_sec: 10    # Wait after handoff audio for a predialed destination answer
    predial_timeout_seconds: 30            # Asterisk originate timeout for predialed destination leg
    predial_wait_moh_class: "default"      # MOH class while waiting for predial destination answer
    extension_context: "from-internal"     # Default for extension destinations
    queue_context: "ext-queues"            # Default for queue destinations
    ringgroup_context: "ext-group"         # Default for ring group destinations
    destinations:
      # Direct extension transfers
      sales_agent:
        type: extension
        target: "2765"
        description: "Sales agent"
        dialplan_context: "from-internal"  # Optional per-destination override
        attended_allowed: true             # Allows attended_transfer (warm transfer) to this destination
      
      support_agent:
        type: extension
        target: "6000"
        description: "Support agent"
        attended_allowed: true
      
      # Queue transfers (using continue to ext-queues)
      sales_queue:
        type: queue
        target: "300"
        description: "Sales team queue"
        dialplan_context: "ext-queues"  # Optional per-destination override
      
      support_queue:
        type: queue
        target: "301"
        description: "Technical support queue"
      
      billing_queue:
        type: queue
        target: "302"
        description: "Billing department queue"
      
      # Ring group transfers (using continue to ext-group)
      sales_team:
        type: ringgroup
        target: "600"
        description: "Sales team ring group"
        dialplan_context: "ext-group"  # Optional per-destination override
      
      support_team:
        type: ringgroup
        target: "601"
        description: "Support team ring group"

  # ----------------------------------------------------------------------------
  # LIVE AGENTS - Human extensions used by live_agent_transfer()
  # ----------------------------------------------------------------------------
  #
  # These are NOT normal transfer destinations. They represent real human endpoints
  # (extensions) that the AI can hand off to when the caller explicitly asks for a
  # "live agent" / "human" / "representative".
  #
  # Admin UI: Tools -> Live Agents
  #
  extensions:
    internal:
      "6000":
        name: "Live Support Agent"
        dial_string: "PJSIP/6000"
        device_state_tech: auto
        description: "Live customer service representative"
        transfer: true

  # ----------------------------------------------------------------------------
  # LIVE AGENT OVERRIDE (Advanced/Legacy)
  # ----------------------------------------------------------------------------
  #
  # Default behavior: live_agent_transfer() routes to tools.extensions.internal.
  #
  # Advanced/legacy override: route live-agent requests via a normal transfer
  # destination key (queue/ringgroup/extension). Enable this only if you
  # intentionally want "live agent" requests to behave like a normal transfer
  # destination.
  #
  # transfer:
  #   live_agent_destination_key: "support_queue"
  #   destinations:
  #     support_queue:
  #       type: queue
  #       target: "301"
  #       description: "Technical support queue"
  #       live_agent: true

  # ----------------------------------------------------------------------------
  # ATTENDED_TRANSFER - Warm transfer with announcement + DTMF acceptance
  # ----------------------------------------------------------------------------
  attended_transfer:
    enabled: true
    moh_class: "default"              # Asterisk MOH class for caller during dial/briefing
    dial_timeout_seconds: 30
    accept_timeout_seconds: 15
    tts_timeout_seconds: 8            # Per prompt, for Local AI Server or tts_provider
    # tts_provider: google_tts        # Optional pipeline TTS component key; unset = Local AI Server
    # tts_options:                    # Optional, used only with tts_provider
    #   voice: "en-US-Chirp3-HD-Charon"
    #   language: "en-US"
    screening_mode: "basic_tts"       # basic_tts | ai_briefing (experimental) | caller_recording
    ai_briefing_timeout_seconds: 2.0  # Experimental Local AI Server LLM summary timeout; falls back to basic_tts on failure
    ai_briefing_intro_template: "Hi, this is Ava. Here is a short summary of the caller."
    caller_screening_prompt: "Before I connect you, please say your name and the reason for your call."
    caller_screening_max_seconds: 6
    caller_screening_silence_ms: 1200
    accept_digit: "1"
    decline_digit: "2"
    # {screened_caller_display} / {screened_reason_display} use caller_name / call_reason when given
    announcement_template: "Hi, this is Ava. I'm transferring {caller_display} regarding {context_name}."
    agent_accept_prompt_template: "Press 1 to accept this transfer, or 2 to decline."
    caller_connected_prompt: "Connecting you now."  # Optional
    caller_declined_prompt: "I’m not able to complete that transfer right now. Would you like me to take a message?"  # Optional
    # Announcement voice notes:
    # - tts_provider unset: every prompt uses Local AI Server TTS (unchanged)
    # - tts_provider set: every prompt uses that provider only; there is no fallback.
    #   The accept prompt (and the announcement in basic_tts / caller_recording) is
    #   synthesized before dialling; if that fails, nothing is dialled and the AI resumes.
    # - caller_recording: operators are responsible for meeting local caller notice/consent requirements
    #                     screening audio is used transiently for the transfer workflow, not as a retained recording feature
    # - ai_briefing (experimental): the summary text requires Local AI Server LLM capability
    #                               falls back to basic_tts if summary generation is unavailable

  # ----------------------------------------------------------------------------
  # CHECK_EXTENSION_STATUS - Availability checks for configured targets
  # ----------------------------------------------------------------------------
  check_extension_status:
    restrict_to_configured_extensions: true  # Recommended safety guardrail

  # ----------------------------------------------------------------------------
  # CANCEL_TRANSFER - Cancel in-progress transfer
  # ----------------------------------------------------------------------------
  cancel_transfer:
    enabled: true
    allow_during_ring: true            # Cancel while ringing
  
  # ----------------------------------------------------------------------------
  # HANGUP_CALL - Gracefully end call
  # ----------------------------------------------------------------------------
  hangup_call:
    enabled: true
    require_confirmation: false        # Don't ask "shall I hang up?"
    farewell_message: "Thank you for calling. Goodbye!"
    # Global end-of-call intent markers remain the default for every Agent.
    # Agents can inherit, extend, or replace them in:
    # Admin UI → Agents → Edit Agent → Tools → Hangup Guardrail.
  
  # ----------------------------------------------------------------------------
  # LEAVE_VOICEMAIL - Send caller to voicemail
  # ----------------------------------------------------------------------------
  leave_voicemail:
    enabled: true
    extension: "2765"                  # Voicemail box extension number
  
  # IMPORTANT: FreePBX VoiceMail app requires bidirectional RTP and voice activity
  # before playing greeting. Tool asks "Are you ready to leave a message now?" to
  # prompt caller response, which triggers voice activity and establishes RTP path.
  # Without this, there's a 5-8 second delay until caller speaks or timeout occurs.
  
  # ----------------------------------------------------------------------------
  # SEND_EMAIL_SUMMARY - Auto-send call summaries to admin
  # ----------------------------------------------------------------------------
  send_email_summary:
    enabled: true                      # Enable auto-send after calls
    provider: "auto"                   # auto | smtp | resend
    from_email: "agent@yourdomain.com"
    from_name: "AI Voice Agent"
    admin_email: "admin@yourdomain.com"
    # Legacy YAML routing maps (v7.4 operators normally configure email on Agents)
    # admin_email_by_context:
    #   support: "support@yourdomain.com"
    #   sales: "sales@yourdomain.com"
    # Legacy sender routing map
    # from_email_by_context:
    #   support: "support-bot@yourdomain.com"
    #   sales: "sales-bot@yourdomain.com"
    include_transcript: true
    include_metadata: true
    # Optional: subject prefix and legacy per-context overrides
    # subject_prefix: "[AAVA]"
    # subject_prefix_by_context:
    #   support: "[Support]"
    #   sales: "[Sales]"
    # Optional: include context tag like [support] in the subject
    # include_context_in_subject: true
    # Optional: override full HTML template (Jinja2). You can edit/preview in Admin UI → Tools.
    # html_template: |
    #   <html>...</html>
  
  # ----------------------------------------------------------------------------
  # REQUEST_TRANSCRIPT - Caller-initiated transcript requests
  # ----------------------------------------------------------------------------
  request_transcript:
    enabled: true                      # Allow caller transcript requests
    provider: "auto"                   # auto | smtp | resend
    from_email: "agent@yourdomain.com"
    from_name: "AI Voice Agent"
    admin_email: "admin@yourdomain.com"  # Admin receives BCC
    # Optional: route BCC by context
    # admin_email_by_context:
    #   support: "support@yourdomain.com"
    #   sales: "sales@yourdomain.com"
    # Optional: route sender address per context
    # from_email_by_context:
    #   support: "support-bot@yourdomain.com"
    #   sales: "sales-bot@yourdomain.com"
    confirm_email: true                # AI reads back email
    validate_domain: true              # DNS MX lookup
    # Optional: include context tag like [support] in the subject
    # include_context_in_subject: true
    # Note: by default, only the most recent confirmed email is used per call.
    # Set to true to allow multiple recipients (not recommended for most deployments).
    # allow_multiple_recipients: false
    max_attempts: 2                    # Retry attempts for invalid email
    common_domains: ["gmail.com", "yahoo.com", "outlook.com"]
    # Optional: override full HTML template (Jinja2). You can edit/preview in Admin UI → Tools.
    # html_template: |
    #   <html>...</html>
```

**Farewell completion:** The engine waits for caller-facing audio to drain before
hanging up. For Local AI,
`farewell_mode` and `farewell_timeout_sec` remain supported and have separate
purposes.

For native calls, terminal ARI hangup checks acceptance and makes at most three
idempotent DELETE attempts, with a three-second request budget and 250/750ms
retry pauses. A missing channel (404) counts as complete. Every attempt rechecks
the same call/channel/lock owner, cleanup state, and pending/active transfers,
including inside the bounded request task immediately before DELETE admission. Failed
or canceled attempts release terminal ownership so a later request can recover;
a confirmed hangup keeps its duplicate guard until cleanup. The inline retry
has no detached retry timer. Call cleanup cancels the existing terminal fallback
and prevents another retry. VICIdial keeps its separate finalization/recovery
contract; these native DELETE retries do not bypass it.

With Local AI `farewell_mode: asterisk`, the engine reserves the terminal
farewell before executing `hangup_call`. An older response's `AgentAudioDone`
cannot preempt it. The engine starts `sound:goodbye` with a unique ARI playback
ID, bounds the start request to three seconds, and waits up to eight more
seconds for that playback's terminal `PlaybackFinished` event. Asterisk
reports normal completion, stopped playback, and canceled playback as `done`;
the engine logs that the playback finished, without claiming uninterrupted or
audible delivery. A failed start, `failed`/unknown state, or timeout is reported
as unconfirmed. Terminal cleanup still proceeds so the caller is not left on
dead air; engine-initiated termination is recorded as `agent_hangup` in lifecycle
logs and post-call tools. Call History retains its existing normalized outcome
classification (for example, `completed`). An audible farewell must be verified
on the caller leg.

The bounded farewell finalizer belongs to the call, so replacing a Local AI
listener during reconnect does not cancel it or release the stale-audio guard
early. Caller teardown still cancels the finalizer through normal call cleanup.

Reference: [Asterisk 20.17 playback state mapping](https://github.com/asterisk/asterisk/blob/20.17.0/res/res_stasis_playback.c#L196-L215).

The modular pipeline also handles a spoken farewell without a `hangup_call`
tool invocation when both caller end-of-call intent and an assistant farewell
are recognized. It plays the response, drains audio, and hangs up. This fallback requires the response to be recognized as a closing.

**End-call STT correction:** Local AI, Deepgram's farewell fallback, and modular
pipeline hangup checks share light transcription normalization. "Hand off" is
not rewritten to "hang up." The ambiguous "and call" / "and the call" correction
is limited to a whole utterance with optional leading "please," trailing "now"
and/or "please," and terminal punctuation (for example, "Please and the call
now."). "I was on hold and the call dropped" and "and call me back" are not
corrected into end-call commands. The correction preserves the optional words
and punctuation so a custom marker such as "end call now" still matches.
Genuine "end the call" and supported "hand up"
STT artifacts still match the configured markers. Existing global and per-Agent
marker lists keep their normal matching behavior; an explicitly configured
phrase can still match ordinary speech, so choose custom markers carefully.


### Optional transfer announcement waiting (#743)

With Grok, caller speech does not flush a completed response's buffered handoff
while its blind transfer remains pending (#909). This applies with announcement
waiting enabled or disabled and includes platform VAD/TalkDetect interruptions.
Audio still drains under the existing bounded transfer deadline. Explicit
`cancel_transfer`, transfer failure, and call cleanup release this protection;
normal barge-in resumes when the pending action is cleared. Speech still being
generated retains xAI server-VAD interruption behavior. This protection does not
prove that the caller heard the announcement.

Under **Tools → Transfer**, enable **Wait for transfer announcement** and enter
an announcement. Destinations and Live Agents can inherit that sentence, disable
waiting, or use a custom sentence. The setting supports Google Live, OpenAI
Realtime, Grok, Deepgram Voice Agent, ElevenLabs Agent, Local, and modular pipelines.
It requires deferred transfer; it does not change destination access policies.

```yaml
tools:
  transfer:
    defer_until_playback_complete: true
    handoff:
      enabled: true
      message: "We are closed. Please leave a message."
      start_timeout_sec: 4
      finish_timeout_sec: 20
    destinations:
      reception:
        type: extension
        target: "6000"
        handoff:
          mode: custom  # inherit (default), disabled, or custom
          message: "I will connect you to reception now."
```

Live Agent overrides use the same `handoff` block under
`tools.extensions.internal.<extension>`. A custom override can enable the
announcement for that target while the global announcement is disabled.
**Save & Apply** affects new calls; active calls retain their configuration snapshot.
Disabling the setting restores the existing #702 suppression and drain behavior.

For provider-generated speech, the engine waits before activating the #702
commit gate. A completed, uninterrupted originating response starting with the full
normalized sentence (on a word boundary) releases immediately. Otherwise the engine waits for a
response whose audio starts after the tool result was successfully sent. It has
4 seconds to start and 20 seconds from its first audio to finish by default.
The respective configurable limits are 10 and 60 seconds. Provider idle timers,
partial audio segments, and interrupted responses do not establish completion.
ElevenLabs deployments should enable authoritative `agent_response_complete`
events; without one the bounded timeout remains available.

Speech ownership and playback selection use the same normalization of
`local_handoff_audio_providers`, preserving case-insensitive provider names,
comma-separated strings, lists and legacy boolean handling. This prevents
configuration spellings from assigning both a provider and local speech owner.
Deepgram's configured local handoff and modular pipeline handoffs have one TTS
owner and use the resolved announcement directly. Pipeline synthesis, playback
startup and completion share the finish budget; configured engine-owned local
playback startup is also bounded. If startup is cancelled, its exact playback
reference and capture gate are cleared after a confirmed stop. An uncertain stop
retains an exact-playback retry owner across transfer cancellation/replacement.
Each stop request is bounded to one second; after five retry attempts, the AI
call enters the existing terminal cleanup lifecycle. Local refs, files and gates
are retired as the call closes, without claiming that an unconfirmed remote
playback finished. Elapsed gating timers cannot release uncertain output. An attended caller-recording
transfer retains its name/reason instruction after the configured sentence.

After readiness or timeout, later provider responses are suppressed and the
existing caller-facing audio drain runs before transfer. Drain failure still
cancels the transfer and recovers to the AI. These waits are cumulative: the
announcement deadline does not replace the configured audio-drain deadline.

This is best-effort speech delivery, not proof that a required sentence was
heard. Translations cannot match the originating sentence, and completion of a
later response does not verify its wording. On timeout the engine continues the
existing transfer process. Runtime logs record action ID and readiness reason
without adding announcement text. In-memory waiting state is discarded on call
cleanup/restart; cancelled actions are never recreated from timing evidence.
If an adapter's preparation event is missing, the engine waits up to the start
window for it, then cancels the exact action and returns the caller to the AI;
this internal failure does not silently leave a transfer pending.


#### Prompt guidance and verification

Keep the announcement in Tools configuration rather than duplicating its wording
in a normal Agent prompt. After a successful deferred-transfer tool result, the
Agent should follow the returned speech instructions, say the configured sentence
once, and avoid follow-up speech while the transfer is pending. Respect
`ai_should_speak=false` for engine-owned audio. Availability checks and Agent
resource restrictions still apply. Restoring a pre-test Agent prompt does not
reset the separately saved Tools announcement.

Verify both a filler/tool turn followed by the announcement in a later response
and an announcement contained in the originating response. In the runtime logs,
expect `Transfer announcement readiness` with `reply_completed` and
`origin_sentence_matched`, respectively, followed by caller-facing audio drain
and one successful transfer commit. These reasons describe event evidence; a
later response's wording is not verified by the coordinator. Also cover
cancellation, missing audio/completion deadlines, destination failure, cleanup,
and announcement-disabled behavior when qualifying a deployment.

The [#743 validation record](baselines/golden/transfer-announcement-743-validation.md)
separates Google Live call evidence from automated coverage for other providers
and pipelines. A successful provider readiness check is not a live transfer test.

### Optional structured transfer recovery (#931)

Some models, local ones especially, sometimes say they are transferring the
caller ("I'll put you through to sales now") without calling `blind_transfer`.
The call then stays with the agent after a promise it did not keep. Modular
pipelines whose LLM uses the OpenAI-compatible Chat Completions adapter (a
provider of type `openai`, including one pointed at a local OpenAI-compatible
server through `chat_base_url`) can recover once. Other LLM adapters are
unchanged. This is off unless enabled:

```yaml
tools:
  transfer:
    structured_recovery:
      enabled: true          # default false
      timeout_sec: 8         # bound on the one recovery request
      clarification: "Sorry, who would you like me to put you through to?"
```

A turn qualifies only when all of these hold:

- the transcript has verified source-audio provenance. Engine-tagged PCM frames
  of at most 20 ms retain their speech generation through chunked STT buffering,
  segmentation and queueing. Plain streaming STT finals, early-flush strings,
  legacy input and larger unverified audio batches remain on ordinary dialogue
  and normal tool handling; they do not authorize automatic recovery. Both
  serial and streamed **LLM responses** are supported on verified STT input;
- transfer deferral is enabled and `deferred_strategy` is `drain_then_dial`
  (the default). Other transfer strategies retain ordinary tool handling;
- the reply completed normally (`finish_reason: stop`) with no tool call;
  malformed/dropped original tool entries also suppress recovery;
- a sentence of the reply commits to a transfer now ("I'll put you through to
  sales", "Transferring you to sales"), not a question, offer, refusal,
  condition or report of an earlier attempt, and names exactly one configured
  destination, by key, description or alias (see below), as the complete target
  of the transfer verb. An incidental mention ("to a supervisor while Sales reviews your
  account") does not qualify, nor does a conditional promise ("to Sales if a
  representative is free");
- only simple polite wording may surround the reply's direct commitment;
  reported/quoted promises and substantive surrounding sentences make it
  ambiguous for recovery. Around the caller's request, only simple polite
  wording, greetings or a short self-introduction are accepted. This prevents
  script recitations, "Scratch that" or a withdrawn promise from
  authorizing a transfer. Condition/refusal words inside an exact configured
  destination (for example "After Hours") are destination names, not intent;
- the caller's own utterance in that turn names the same destination and no
  other, and asks to be connected to it in the same sentence (the one exception
  is a complaint about an unkept promise, described below) ("put me through
  to sales", "can I talk to sales", "transfer me to sales"). "Please", "I need"
  or a bare destination ("Sales please") isn't enough, and a refusal ("don't",
  "not", "avoid", "rather") or a question about the destination ("when is sales
  open?", "tell me the sales opening hours") never qualifies. The agent's
  promise alone never authorises a transfer. Conditional or delayed requests
  ("if someone is free", "once they are available", "tomorrow") do not qualify.
  Recovery accepts direct requests whose complete destination phrase is an exact
  configured key, description or alias, with optional greeting/politeness wording.
  Embedded reports ("Yesterday I asked to speak to Sales") and information
  requests ("Get me the Sales report") remain ineligible;
  "Will I speak to Sales?" and questions asking the agent to speak to Sales
  are not requests to connect the caller. Configured Unicode destination names
  and qualifiers are preserved during exact matching;
- `blind_transfer` is allowed for the call.

A destination is named by its key, its `description`, or any of its optional
`aliases` (a string or a list), each also without a leading "the". Speech
recognition sometimes splits a one-word name ("Jor dan"), so two or three
adjacent words joined also match a one-word name:

```yaml
tools:
  transfer:
    destinations:
      jordan:
        type: extension
        target: "6002"
        description: Jordan
        aliases: ["Jordy", "the boss"]   # optional, used only for recovery matching
```

A renewed attempt ("Let me try again to connect you to sales", "I'll try to put
you through to sales") is a commitment like any other. When the caller only
complains that the transfer hasn't happened ("You still haven't put me
through", "It didn't transfer"), with nothing but polite words or a greeting
around it and no other destination named, that complaint stands in for the
request, but only if the assistant's previous reply already committed to the
same destination under the same rules, and the caller's latest earlier turn
that names any destination named that one and no other. A promise the caller
never asked for (they asked for billing, the agent promised sales) is therefore
never retried on a complaint. A complaint phrased as a question ("You haven't
put me through?") does not qualify.

The engine then sends one non-streaming request with the turn's own messages and
tools that requires `blind_transfer` (`tool_choice` naming the function). Keeping
the tools unchanged lets a self-hosted server such as llama.cpp reuse its prompt
cache instead of reading the whole conversation again. The result runs through the
normal pipeline tool path, with its allowlist, deferred transfer and announcement
handling, only if it is exactly one valid `blind_transfer` call whose destination is
that same key, its description or one of its aliases (not merely text containing
it), and the argument matches no other configured destination. The original reply is not repeated and
the caller turn is not recorded twice.

Anything else fails closed: a refused or failed request, a timeout, no call, more
than one call, or a different destination. The agent then says the short
clarification instead (after the reply when it was streamed, in place of it
otherwise), and nothing is retried. Providers that reject a named `tool_choice`
take this path; the adapter's usual retry without tools is not used. A result
that arrives after the caller spoke again, hung up, after cleanup began, or
while another transfer or terminal action is pending is dropped without any
speech; on the serial path the unspoken promise is dropped with it. An accepted
barge-in invalidates recovery immediately, including while playback is stopping
and before STT produces a final transcript. A
listening TALK_DETECT event or accepted caller PCM above the configured
`barge_in.pipeline_energy_threshold` also invalidates recovery before STT
finalizes. Existing transport/echo gating still applies; continuous silence
does not invalidate it. Protected post-TTS echo is excluded from the speech
counter without changing STT routing. The speech snapshot travels with the
queued transcript and survives aggregation or an earlier turn's TTS wait, so
speech received before this turn starts can still invalidate it.
The unspoken recovered serial promise uses the same
startup/history fence as clarification and requires confirmed playback completion
before dispatch; empty synthesis, failed startup or an unconfirmed end prevent
the recovered transfer. Speech already started remains in history. A
recovered transfer is also dropped if the caller speaks while the reply is
still playing, before the transfer starts. Both recovered tool dispatch and
clarification wait for the streamed reply's audio to finish. If the bounded wait expires,
the engine stops the promise and confirms the stop before starting clarification.
An unconfirmed stop (including a remote WebSocket abort) skips clarification,
even if the local stream has disappeared. New caller input or interruption during
clarification synthesis/startup also suppresses it, in both streaming and serial
response modes. Call History records a
clarification only once playback actually starts; unconfirmed playback completion
does not erase speech that already started.
Running turns started by the aggregation timer remain owned by the dialog
worker; call cleanup cancels and awaits them before releasing the adapters.
Recovery speech has an eight-second synthesis/startup deadline independent of
deferred transfer handoff deadlines. Stalled synthesis/startup releases the
dialog worker without recording speech that never started.
If the recovered `blind_transfer` itself returns failure or raises, the agent
attempts a fixed caller-facing failure response without retrying. Routing
diagnostics remain internal, and this response follows the same ownership and
playback-start history rules. Excessively nested JSON arguments fail closed
with the normal clarification.
The recovered action retains its speech, transcript and interruption fence
through announcement and audio drain, then through the shared atomic handoff
claim and final ownership check. New accepted input before dispatch retires the
pending action. An already-submitted PBX handoff retains the existing
accepted/rejected/indeterminate ownership protocol.

Logs: `Reply stated a transfer without a tool call; requesting a structured
blind_transfer`, then `Transfer recovery produced blind_transfer`, `Transfer
recovery failed closed; asking the caller to confirm`, or `Transfer recovery
result discarded: the call moved on`.

### Optional keypad turn for modular pipelines

In a modular pipeline the caller's next turn starts when STT hears speech. Keypad presses make no speech, so
after a tool or the agent asks the caller to type something (an account number, a PIN), the call waits in
silence until the caller speaks again. With `tools.keypad_input.enabled: true` (off by default), the engine
watches ARI `ChannelDtmfReceived` events on the caller channel of a pipeline call. When the caller presses `#`,
or stops pressing keys for `pause_sec` seconds, it queues one caller turn with this note:

> (The caller has finished typing on the keypad. If you asked them to type something, get the result now.)

The digits are never put in the note, the transcript or the logs, since they may be a PIN. Full-agent providers
are unchanged.

AVA does not collect the digits; the tool that asked for them does. Dialplan `Read()` cannot run while the call is
in Stasis, so an MCP or HTTP tool server that asks the caller to type something reads the keys itself over ARI:
it connects as its own ARI application, subscribes it to the caller channel (`applications/<app>/subscription`
with `eventSource=channel:<channel id>`, where the channel id is the caller channel, which is AVA's call id) and collects the digits from the
`ChannelDtmfReceived` events. The keypad turn only tells the model the caller has finished, so it calls the tool
step that returns the result.

```yaml
tools:
  keypad_input:
    enabled: true
    pause_sec: 3      # quiet time after the last key (0.5-30 s); '#' starts the turn at once
```

### Optional message recovery

Some models, local ones especially, answer "I've noted that, I'll let Jordan
know" without calling the message tool, so nothing is saved. Modular pipelines
whose LLM uses the OpenAI-compatible Chat Completions adapter can recover once.
This is off unless enabled:

```yaml
tools:
  message_recovery:
    enabled: true            # default false
    tool: take_message       # required: the Agent's message tool (built-in, HTTP or MCP)
    timeout_sec: 8           # bound on the one recovery request
    max_tokens: 160          # cap for the recovery answer (a tool call is short); overrides the pipeline's max_tokens and max_completion_tokens
```

A turn qualifies when the reply completed normally (`finish_reason: stop`) with
no tool call and was not taken up by structured transfer recovery, a sentence
of the reply says the message is saved, noted or will be passed on ("Message
saved", "I've noted that", "I'll pass that on", "I'll let Jordan know") and is
not a question, offer or refusal, the configured tool is allowed for the call,
and that tool has not already succeeded on this call. The reply alone is never
enough: the current or an earlier caller turn must ask to leave a message
("Can I leave a message?", "take a message for Sam", "tell Sam that...", "let
Sam know..."; not "let me know", not reported speech such as "Sam asked me to
leave a message", not a refusal such as "I don't need to leave a message", and
not withdrawn by a later sentence or turn such as "never mind", "actually, no"
or "forget it/that/the message"; a withdrawal in the same clause as a request
with its own wording is a known limitation and is not recognised, so "Please
take a message for Sam but forget the message" still saves, while "Please take
a message for Sam. Forget the message." does not; after a content lead-in ("The
message is:") only a correction word that opens a clause right before the
withdrawal ("actually, never mind") withdraws, so an apology inside the message
("The message is: sorry I missed you, ...") is content; "don't forget it" is not a withdrawal, nor is a negation inside the
message itself such as "tell him I can't make it Friday" or "take a message for
Sam explaining I can't make it"; a negation joined straight to the request with no
subject of its own beyond a pronoun still refuses it, as in "I wanted to leave a
message and now I don't need to" or "... but I'm saying not to", and so does a
bare "but actually don't" that ends the sentence (but not "but don't call his
mobile");
other replies such as "No thanks" do not cancel the request), so a booking turn
whose reply says "I'll let you know once that is booked" saves nothing. Each call
gets at most one recovery, even if it fails. A result whose status is
`success` but whose text is a JSON object with `"ok": false` (a server that
refused the message in its own content) does not count as a success.

The engine then asks the LLM once more with the same request, forcing the
configured tool with `tool_choice`, in the background: the turn, its playback
and the caller's next turn are never held up. If the answer is exactly one
well-formed call to that tool and the tool still has not succeeded on the call
meanwhile, the tool is executed with the arguments as given, so its own checks
decide what is saved, and the result is recorded in the call's tool history.
The tool's `user_input` is the caller's own words from the request onward, for
a tool that records what the caller said. Nothing extra is said when the
message is saved. When it is not (no call, several calls, another tool, bad
arguments, a timeout, or a tool that fails or refuses), the engine queues a
caller turn with this note, so the agent tells the caller and can offer to take
the message again:

> (The caller's message was NOT saved. Tell the caller it was not saved and offer to take it again.)

The background step is not cancelled when the caller hangs up, so a caller who
hangs up right after "it's saved" can still have the message saved. This is
best effort: the forced request uses the pipeline's LLM client, which closes
when the call ends, and an HTTP tool refuses to start delivery once the call is
being cleaned up, so a hangup before delivery starts can still lose the
message. If recovery sees that the call has moved to another conversation (for
example back from an IVR under another Agent) before it runs the tool, it saves
nothing and says nothing. It cannot cancel a tool call already sent: a save
already in progress when the conversation changes can still complete, and the
"not saved" note is then not queued.

Logs: `Reply claimed a saved message without a tool call; requesting it`, then
`Recovered message tool ran`, `Message recovery skipped: the message was saved
meanwhile` or `Message recovery failed; telling the caller`.

### Enable Tools per Context / Pipeline (Allowlisting)

Tools are allowlisted per **context** (and optionally per **pipeline**).

Additionally, some tools can be marked **global** (enabled by default) and then selectively disabled per context using `disable_global_in_call_tools`.

**Context example**:
```yaml
contexts:
  support:
    provider: google_live
    tools:
      - attended_transfer   # warm transfer
      - live_agent_transfer # explicit: caller asked for a live human agent
      - cancel_transfer
      - hangup_call
      - request_transcript
    disable_global_in_call_tools:
      - check_extension_status   # optional: disable global availability checks in this context
```

**Recommendation**: for deterministic transfer behavior, enable either `transfer` or `attended_transfer` in a given context/pipeline (not both), unless your prompt explicitly distinguishes when to use each.

### Environment Variables (.env)

```bash
# Resend API (for email tools)
RESEND_API_KEY=re_xxxxxxxxxxxx

# SMTP (optional): local mail server for email tools
SMTP_HOST=smtp.yourcompany.com
SMTP_PORT=587
SMTP_USERNAME=your_user
SMTP_PASSWORD=your_password
SMTP_TLS_MODE=starttls  # starttls | smtps | none
SMTP_TLS_VERIFY=true
SMTP_TIMEOUT_SECONDS=10
```

**Best Practice**: Only `RESEND_API_KEY` goes in `.env` (secret). Email addresses go in `ai-agent.yaml` (configuration, not secret).

---

## Dialplan Setup

### Prerequisites

For tools to work, you need proper FreePBX/Asterisk configuration.

### 1. Create AI Agent Virtual Extension

**IMPORTANT**: The AI needs its own extension for CallerID when making transfers.

**In FreePBX**:
1. Navigate: **Applications → Extensions → Add Extension**
2. Extension Type: **Virtual Extension** (no physical device needed)
3. Configure:
   - Extension Number: **6789** (or customize in `ai-agent.yaml`)
   - Display Name: **AI Agent**
   - User Extension: **No**
   - Voicemail: **Disabled**

**Why is this needed?**
- When the AI transfers calls, it originates a new channel with this CallerID
- Without a valid CallerID, transfers may show as "Anonymous" and get rejected
- Agents see "AI Agent <6789>" on their phone display, identifying the transfer source

**Customize in `config/ai-agent.yaml`**:
```yaml
tools:
  ai_identity:
    name: "AI Agent"    # Change display name
    number: "6789"      # Change extension number (must match FreePBX)
```

**Verify in Asterisk**:
```bash
asterisk -rx "dialplan show 6789@from-internal"
```

### 2. Create Transfer Destination Extensions

Tools like `transfer` and `attended_transfer` need extensions (and/or queues/ring groups) to transfer **TO**:

**In FreePBX**:
1. Navigate: Applications → Extensions → Add Extension
2. Extension Type: Generic SIP Device or Virtual Extension
3. Configure:
   - Extension Number: **6000**
   - Display Name: "Support Team"
   - Destination: Ring Group or actual SIP device

**Repeat for departments**:
- 6001: Sales Team
- 6002: Billing Team
- 6003: Technical Support

**Verify in Asterisk**:
```bash
asterisk -rx "dialplan show 6000@from-internal"
```

### 3. Basic Dialplan (No Tools)

```asterisk
[from-ai-agent]
exten => s,1,NoOp(AI Agent - Basic)
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()
```

### 4. Dialplan with Context Selection

```asterisk
[from-ai-agent-support]
exten => s,1,NoOp(AI Agent - Support Line)
 same => n,Set(AI_AGENT=support)             ; Support Agent slug
 same => n,Set(AI_PROVIDER=openai_realtime)  ; Fast provider
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()

[from-ai-agent-sales]
exten => s,1,NoOp(AI Agent - Sales Line)
 same => n,Set(AI_AGENT=sales)
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()
```

### 5. Channel Variables

| Variable | Description | Example |
|----------|-------------|---------|
| `AI_CONTEXT` | Select custom greeting/persona | `support`, `sales`, `billing` |
| `AI_PROVIDER` | Override provider for this call | `openai_realtime`, `deepgram` |
| `DIALED_NUMBER` | Called number (internal calls) | `3000` |
| `CALLERID(name)` | Caller's name (auto-available to AI) | Any string |
| `CALLERID(num)` | Caller's number (auto-available to AI) | Phone number |

**Called Number Capture**: The AI engine automatically captures the "called number" (the DID or extension that was dialed) and makes it available as `{called_number}` in tools and prompts:
- **External calls**: Captured from `__FROM_DID` (set by FreePBX for inbound DID routes)
- **Internal calls**: Set `DIALED_NUMBER` in dialplan before Stasis (e.g., `Set(DIALED_NUMBER=3000)`)
- **Fallback**: If neither is available, defaults to `"unknown"`

See [FreePBX Integration Guide](FreePBX-Integration-Guide.md) for complete dialplan documentation.

### 6. Template Variables in Prompts

Context prompts support template variables for call-specific data. This is especially useful for MCP tools that need caller information.

| Variable | Description | Default |
|----------|-------------|---------|
| `{caller_name}` | Caller ID name | `"there"` |
| `{caller_number}` | Caller phone number (ANI) | `"unknown"` |
| `{called_number}` | DID or extension that was dialed | `"unknown"` |
| `{caller_id}` | Alias for `{caller_number}` | `"unknown"` |
| `{call_id}` | Unique call identifier | (always set) |
| `{context_name}` | AI_CONTEXT from dialplan | `""` |
| `{call_direction}` | `"inbound"` or `"outbound"` | `"inbound"` |
| `{campaign_id}` | Outbound campaign ID | `""` |
| `{lead_id}` | Outbound lead/contact ID | `""` |

**Example**:
```yaml
contexts:
  customer_support:
    prompt: |
      The caller's phone number is {caller_number}.
      Use the lookup_customer tool with this number to find their account.
    tools:
      - mcp_crm_lookup_customer
      - hangup_call
```

See [MCP Integration Guide](MCP_INTEGRATION.md#template-variables-for-prompts) for detailed documentation.

---

## Testing

### Test Transfer Tool

**1. Prerequisites**:
- Extension 6000 configured in FreePBX
- `tools.transfer.enabled: true` in config
- `tools.transfer.destinations` contains a destination (example: `support_agent`)

**2. Make Test Call**:
```
You: "I need to speak with support"
Expected: AI says "I'll transfer you to support"
Expected: Call transfers to extension 6000
Expected: Bidirectional audio after agent answers
```

**3. Verify in Logs**:
```bash
docker logs ai_engine | egrep "Transfer requested|Unified transfer tool"

# Expected output:
# [INFO] Transfer requested ... destination=support_agent
# [INFO] ✅ Extension transfer initiated ...
```

### Test Attended Transfer (Warm Transfer)

**1. Prerequisites**:
- Local AI Server running, or `tools.attended_transfer.tts_provider` set to a provider shown as ready in the Admin UI (Announcement voice). `ai_briefing` also needs Local AI Server LLM capability.
- `tools.attended_transfer.enabled: true`
- Destination configured with `attended_allowed: true`:
  - Example: `tools.transfer.destinations.support_agent.attended_allowed: true`
- Context/pipeline enables `attended_transfer` tool (recommended to disable `transfer` for deterministic behavior)

**2. Make Test Call**:
```
You: "Please transfer me to support"
Expected: Caller hears MOH while agent is contacted
Expected: Destination hears announcement + DTMF prompt
Expected: Agent presses 1 → caller bridged to destination; AI audio removed
Expected with FreePBX pickup groups: a different group phone may answer the ringing destination with the configured pickup feature code; that pickup phone receives the same announcement and must still press the configured acceptance digit before bridging
```

**3. Verify in Logs**:
```bash
docker logs ai_engine | egrep "Attended transfer requested|ATTENDED TRANSFER COMPLETE|Channel DTMF received"
```

### Test Email Tool

**1. Prerequisites**:
- `RESEND_API_KEY` set in `.env`
- `request_transcript.enabled: true` in config
- Valid `from_email` configured in Resend dashboard

**2. Make Test Call**:
```
You: "Can you email me a transcript?"
AI: "What email address should I use?"
You: "john at gmail dot com"
AI: "That's john@gmail.com - is that correct?"
You: "Yes"
AI: "Perfect! I'll send the transcript there."
```

**3. Check Email**:
- Check inbox for transcript email
- Verify admin received BCC
- Check Resend dashboard for delivery status: https://resend.com/logs

**4. Verify in Logs**:
```bash
docker logs ai_engine | grep "request_transcript"

# Expected output:
# [INFO] 🔧 Tool call: request_transcript({'email': 'john@gmail.com'})
# [INFO] ✅ Email validation passed: john@gmail.com
# [INFO] ✅ Email sent successfully to john@gmail.com
```

---

## Production Examples

### Warm Transfer Flow (Deepgram)

**Call ID**: `1762731796.4233` (Nov 9, 2025)

**Timeline**:
```
00:43:12  Caller enters AI conversation
00:43:45  Caller: "I need help from support"
00:43:46  AI detects intent → Deepgram sends FunctionCallRequest
00:43:46  Tool executes: transfer(destination="support_agent")
00:43:46  Resolved: support_agent → 6000
00:43:49  Agent answers (extension 6000)
00:43:49  AI cleanup sequence:
          1. Remove UnicastRTP from bridge (<50ms)
          2. Stop Deepgram session (<30ms)
          3. Add SIP/6000 to bridge (<20ms)
          4. Update session metadata (<10ms)
00:43:49  Result: [Caller ↔ SIP/6000] direct audio
00:44:27  Call continues 38+ seconds (stable)
```

**Technical Achievement**: No Local channels = perfect bidirectional audio

### OpenAI Realtime Transfer

**Call ID**: `1762734947.4251` (Nov 9, 2025)

**Key Difference**: Same tool code, different provider adapter

**Event Sequence**:
1. OpenAI: `response.output_item.done` (function_call detected)
2. Adapter: Parses `item.name="transfer_call"` (legacy alias) and maps it to the canonical `blind_transfer`
3. Registry: Routes to unified tool
4. Tool: **Exact same execution** as Deepgram (504 lines of shared code)
5. OpenAI: Receives function output, speaks confirmation

**Validation**: Provider-agnostic architecture confirmed ✅

### Email Transcript Request

**Call ID**: `1762745321.4286` (Nov 10, 2025)

**Conversation Flow**:
```
03:28:45  Caller: "Can you email me the transcript?"
03:28:46  AI: "What email address should I use?"
03:28:50  Caller: "test at gmail dot com"
03:28:51  Email parser: "test at gmail dot com" → "test@gmail.com"
03:28:51  DNS validation: MX records found for gmail.com ✅
03:28:52  AI: "That's test@gmail.com - is that correct?"
03:28:54  Caller: "Yes"
03:28:55  AI: "Perfect! I'll send the transcript there."
03:29:20  Call ends
03:29:20  Tool executes: request_transcript({'email': 'test@gmail.com'})
03:29:21  Email sent via Resend API ✅
03:29:21  Admin BCC sent ✅
```

**Features Validated**:
- ✅ Speech-to-email parsing
- ✅ DNS MX validation
- ✅ Confirmation flow
- ✅ Deduplication
- ✅ Admin BCC

---

## Troubleshooting

### Transfer Not Working

**Symptom**: AI says "I'll transfer you" but nothing happens

**Checks**:
```bash
# 1. Verify extension exists
asterisk -rx "dialplan show 6000@from-internal"

# 2. Check tool enabled in config
grep -A 20 "transfer:" config/ai-agent.yaml

# 3. Check logs for errors
docker logs ai_engine | grep -i "transfer"

# 4. Verify SIP endpoint reachable
asterisk -rx "pjsip show endpoint 6000"
```

**Common Issues**:
| Issue | Solution |
|-------|----------|
| Extension doesn't exist | Create virtual extension in FreePBX |
| Wrong SIP format | Use `SIP/6000` not `6000` or `SIP:6000` |
| `tool.enabled: false` | Set to `true` in config |
| Destination not mapped | Add to `tools.transfer.destinations` in config |

### Email Not Sending

**Symptom**: AI confirms but email never arrives

**Checks**:
```bash
# 1. Verify API key set
grep RESEND_API_KEY .env

# 2. Check Resend dashboard
# https://resend.com/logs

# 3. Check logs
docker logs ai_engine | grep -i "email"

# 4. Verify from_email in Resend
# Must be verified domain
```

**Common Issues**:
| Issue | Solution |
|-------|----------|
| API key missing | Add `RESEND_API_KEY` to `.env` |
| `from_email` not verified | Verify domain in Resend dashboard |
| Invalid recipient | Check DNS MX records for domain |
| Tool disabled | Set `enabled: true` in config |

### Audio Lost After Transfer

**Symptom**: Transfer succeeds but no audio between caller and agent

**This should NOT happen** with v4.1's direct SIP origination. If it does:

```bash
# 1. Check bridge type (should be simple_bridge)
asterisk -rx "bridge show <bridge_id>"

# 2. Verify no Local channels involved
asterisk -rx "core show channels" | grep Local

# 3. Check logs for cleanup sequence
docker logs ai_engine | grep "cleanup"
```

**Diagnostic**:
- ✅ **Correct**: Bridge contains [Caller, SIP/6000] only
- ❌ **Wrong**: Bridge contains Local channels or 3+ channels

### AI Can't Parse Email

**Symptom**: AI can't understand email address from speech

**Solutions**:
1. Add common domains to config:
```yaml
request_transcript:
  common_domains: ["gmail.com", "company.com", "outlook.com"]
```

2. Train callers: "Please say your email slowly, for example: john dot smith at gmail dot com"

3. Implement retry logic (already in v4.1):
```yaml
request_transcript:
  max_attempts: 2  # Retry if first attempt invalid
```

---

## Architecture

### Unified Tool System

```
┌──────────────────────────────────────────────┐
│      Tool Registry (Write Once)              │
│  • transfer       • attended_transfer        │
│  • request_transcript                        │
│  • hangup_call    • send_email_summary       │
└──────────────┬───────────────────────────────┘
               │
    ┌──────────┴──────────┬
    ▼                     ▼
┌───────────┐      ┌─────────────┐
│  OpenAI   │      │  Deepgram   │
│  Adapter  │      │   Adapter   │
│ (215 lines)│     │  (202 lines) │
└───────────┘      └─────────────┘
     │                    │
     └────────────────────┴──────────────┐
                         │                │
                         ▼                ▼
              ┌──────────────┐  ┌──────────────┐
              │  ARI Client  │  │ Email Service│
              │  (Telephony) │  │  (Business)  │
              └──────────────┘  └──────────────┘
```

### Key Files

**Core Framework**:
- `src/tools/base.py` (231 lines) - Base classes and abstractions
- `src/tools/context.py` (108 lines) - Execution context
- `src/tools/registry.py` (198 lines) - Singleton registry

**Provider Adapters**:
- `src/tools/adapters/deepgram.py` (202 lines) - Deepgram integration
- `src/tools/adapters/openai.py` (215 lines) - OpenAI Realtime integration
- `src/tools/adapters/grok.py` (266 lines) - xAI Grok integration (OpenAI-Realtime-compatible function schema + `extra_tools` escape hatch for xAI-native tools)

**Tools**:
- `src/tools/telephony/unified_transfer.py` - Unified transfer tool (registered as `blind_transfer`; aliases: `transfer`, `transfer_call`, `transfer_to_queue`)
- `src/tools/telephony/attended_transfer.py` - Warm transfer (`attended_transfer`)
- `src/tools/telephony/cancel_transfer.py` - Cancel transfer tool
- `src/tools/telephony/hangup.py` - Hangup call tool
- `src/tools/business/request_transcript.py` (475 lines) - Transcript request tool
- `src/tools/business/email_summary.py` (347 lines) - Email summary tool

**HTTP Tools (v4.2+)**:
- `src/tools/http/generic_lookup.py` - Pre-call HTTP lookup tool
- `src/tools/http/generic_webhook.py` - Post-call webhook tool
- `src/tools/context.py` - PreCallContext, PostCallContext dataclasses

**Integration**:
- `src/engine.py` (lines 433-440) - Tool registry initialization
- `src/providers/deepgram.py` (lines 807-857, 1137-1151) - Deepgram tool integration
- `src/providers/openai_realtime.py` (lines 1107-1120) - OpenAI tool integration

### Tool Execution Flow

1. **AI Detection**: Provider detects intent and generates function call
2. **Adapter Translation**: Provider-specific adapter converts to unified format
3. **Registry Lookup**: Tool retrieved from registry by name
4. **Validation**: Parameters validated against tool definition
5. **Execution**: Tool logic executes with context (ARI, session, etc.)
6. **Result**: Success/failure returned to provider
7. **AI Response**: Provider speaks result to caller

**Total Code Duplication**: 0 lines ✅  
Tools written once, work with any provider.

### Design Principles

1. **Write Once, Use Anywhere**: Same tool code for all providers
2. **Type Safety**: Strong typing with dataclasses and validation
3. **Provider Agnostic**: Adapters handle format translation
4. **Extensible**: New tools require minimal code (~100-500 lines)
5. **Production Ready**: Validated with real call traffic

---

## Related Documentation

- **[FreePBX Integration Guide](FreePBX-Integration-Guide.md)** - Dialplan setup and channel variables
- **[Configuration Reference](Configuration-Reference.md)** - All YAML settings
- **[Architecture Deep Dive](contributing/architecture-deep-dive.md)** - System design and components
- **[Tool Architecture Case Study](contributing/milestones/milestone-16-tool-calling-system.md)** - Design decisions and implementation details

---

## Support

**Found a bug?** [Open an issue](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues)  
**Have questions?** [Start a discussion](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/discussions)

---

**Last Updated**: October 2026<br>
**Version**: 7.7.5<br>
**Status**: Provider-specific qualification (see setup guides)


### Attended-transfer failure recovery

For Google Live, an attended transfer that ends without connecting sends an
explicit engine event to the active provider. The agent explains the failed
connection in the caller's language and follows its configured fallback behavior;
it is instructed not to redial automatically. This recovery response does not
require Local AI Server TTS. A configured `caller_declined_prompt` is supplied to
Google Live as the preferred failure response. Other providers speak `caller_declined_prompt`
with the announcement voice: `tts_provider` when set, otherwise Local AI Server.

If the destination answers and then hangs up before pressing the accept digit
(during the announcement, the screening clip or briefing, or the accept prompt),
AVA now treats it as a decline. Previously this ended the caller's call. MOH
stops, the caller stays connected, the AI resumes, and Call History records
`Transfer failed (target-hangup).` If the destination pressed the decline digit
before hanging up, it is recorded as `declined` instead. Recovery runs once,
even when the leg's end arrives as more than one channel event.

If AI briefing generation completes during or after recovery, its result is
discarded. Ownership is checked again after saving the briefing, so caller
cleanup or a newer transfer during that save cannot restart the old announcement
or interfere with recovery releasing caller capture.

Recovery follows the same provider split as other failures. Google Live receives
the failure event; other providers speak `caller_declined_prompt` with the
configured announcement TTS provider (Local AI Server by default), as they do
for `declined`, `timeout`, `no-answer` and `dial-timeout`.

Once the destination has accepted, behavior is unchanged: a hangup on that leg
ends the call. Known limit: a hangup after the accept digit but before the
bridge still counts as an accepted leg ending, so the call ends. That window
includes `caller_connected_prompt`: its TTS and playback can take up to five
times `tts_timeout_seconds` (40 seconds at the default of 8), so a long
connected prompt widens it.

Call History records **Transfer initiated** separately from **Transfer failed** or
**Transfer completed**. Initiation and terminal outcomes retain the
provider tool invocation ID for both deferred and immediate transfers. Initiation
success means the request was prepared, not that the destination answered. Older
records without these stages retain their original display. Failure reasons such
as `no-answer` describe the recovery path; they do not establish SIP cause or prove
that all operators are busy. This change adds no strict transfer-attempt budget;
a prompt instruction alone is not an enforced runtime limit.

The provider event uses Google's documented history-bearing `clientContent`
message with `turnComplete: true`, after the original tool response has been
acknowledged: https://ai.google.dev/api/live#bidigeneratecontentclientcontent .
This requests an immediate recovery response; it is not a second function result.
Failure events wait for the originating Google tool response to finish sending
within the existing recovery deadline. Failed/aborted sends suppress the event.
Queued failure events recheck the exact active attempt after acquiring the
provider send lock. Superseded attempts cannot interrupt a newer transfer.
Configured failure prompts resolve the attended caller/screening/destination
variables in both provider and local playback paths. Background caller-recording
screening/origination failures use the same owned recovery and terminal history
path, even when no destination channel was created.
If the provider has disconnected or event delivery fails, recovery logs the
failure and still restores caller capture and clears the ended action. It does
not retry notification or dialing automatically. Real-call validation must cover
failure announcement playback and a subsequent caller turn as well as successful
handoff. Bridge failures after provider/media teardown still require the existing
provider/media recovery mechanisms; this patch does not restart a stopped provider.

### ARI lifecycle validation boundary

The voicemail/hangup/pre-call hold recovery regressions in
`tests/test_ari_lifecycle_recovery.py` use synthetic ARI responses and temporary
Call History SQLite databases. They cover explicit rejection, indeterminate
handoff, deleted mailbox scope, retries, transfer precedence, cancellation,
cleanup and late playback start. `tests/test_voicemail_deferred_handoff.py`
adds adapter/Engine announcement correlation, audio queued beyond 800 ms, native
provider callbacks, pipeline TTS completion, and pre/post-request cancellation.
These offline checks do not establish audible PBX acceptance.
For deployed acceptance, use a disposable inbound Agent and mailbox, verify hold
stops before greeting, farewell audio completes, and accepted voicemail leaves
Stasis without an engine caller DELETE. Keep ARI failure injections synthetic;
do not break a shared PBX or create real voicemail/campaign traffic to simulate
409/503 responses. See the official [channel API](https://docs.asterisk.org/Latest_API/API_Documentation/Asterisk_REST_Interface/Channels_REST_API/)
and [playback API](https://docs.asterisk.org/Latest_API/API_Documentation/Asterisk_REST_Interface/Playbacks_REST_API/)
for the continue, DELETE and playback-ID contracts.


## Conversation completion and IVR return

`hangup_call` optionally accepts `next_step` to route after the farewell. For optional surveys, offer first, select the approved survey key after acceptance, and explicitly select `hangup` after a decline. Use `blind_transfer` with a configured dialplan destination for a mid-conversation return to an IVR. See [Conversation completion](Conversation-Completion.md) for UI setup, scoped configuration, prompts and recovery.
