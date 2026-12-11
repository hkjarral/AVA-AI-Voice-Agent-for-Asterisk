# Outbound Calling — Outbound Campaign Dialer

Outbound calling is available through **Admin UI → Call Scheduling**. The v7.5.0
release retains AAVA-managed scheduling for FreePBX and generic Asterisk deployments.
VICIdial deployments must use the separate
[VICIdial Remote Agent integration](Vicidial-Setup.md), which keeps campaign and
terminal-state ownership in VICIdial.

This feature adds a simple, AI-native outbound dialer inspired by Vicidial-style campaigns, but designed to stay aligned with AAVA’s **ARI-first** architecture and Admin UI model.

## What You Get (v1)

- **Campaign scheduler** (campaign timezone + daily window)
- **Lead intake via CSV, Excel (`.xlsx`), or manual entry** using an active Agent slug (safe default: `skip_existing`)
- **Pacing + concurrency** (`max_concurrent` caps campaign activity; the safety ramp starts at most one new lead per scheduler tick)
- **Asterisk AMD voicemail detection** (`AMD()`)
- **Voicemail drop** (play a pre-recorded message and hang up)
- **Consent gate (optional)**: play a consent prompt and capture DTMF (`1` accept / `2` deny)
- **Recording library**: upload once, reuse across campaigns

## Key Assumptions

- Your **outbound trunk(s)** and **outbound routes** are already configured in Asterisk/FreePBX.
- AAVA originates outbound calls using your configured **outbound identity extension** (default `6789`), so FreePBX routing and caller-ID rules apply consistently.
- This is a **single-node** design.

## Architecture (High Level)

- **Control plane**: scheduler + SQLite state (stored alongside Call History DB).
- **Media plane**: once answered, the call attaches to the existing AAVA session lifecycle.
- **AMD**: the engine sends the answered channel into dialplan via ARI `continueInDialplan` to run `AMD()` and return to Stasis with an outcome.
- **NOTSURE** is treated as MACHINE by default to avoid burning AI sessions.

## Environment Variables

See `docs/Configuration-Reference.md` for the full list and semantics. The most common:

- `AAVA_OUTBOUND_EXTENSION_IDENTITY` (default `6789`)
- `AAVA_OUTBOUND_AMD_CONTEXT` (default `aava-outbound-amd`)
- `AAVA_OUTBOUND_ATTEMPT_STALE_SECONDS` (default `120`, minimum `10`; shared by startup and runtime cleanup)
- `AAVA_MEDIA_DIR` (default `/mnt/asterisk_media/ai-generated`)

## Agent Routing

- New campaigns and CSV files should select an active Agent **slug** from the Agents page.
- The downloadable sample CSV uses the preferred `agent` column. The older `context` column remains accepted as a deprecated compatibility alias.
- Excel imports use the first worksheet and the same columns and validation as CSV. Keep phone numbers and extensions formatted as text when leading zeros matter; numeric cells with an explicit all-zero number format are preserved.
- Manual entry, CSV, and Excel all share the same validation, Agent fallback, timezone fallback, and per-campaign duplicate rules.
- Outbound origination sets `AI_AGENT` as the canonical routing variable and also carries `AI_CONTEXT` through the AMD dialplan hop for v7.4 compatibility. When both are present, `AI_AGENT` wins.
- Existing database/API field names such as `default_context` and `context_override` remain unchanged in 7.4.1 to avoid a breaking schema or automation migration; their values are treated as Agent slugs in the UI and runtime.

## 7.4.1 Number and Scheduling Semantics

- For scheduled outbound HUMAN calls, both `caller_number` and `called_number` expose the lead/customer number to prompts and tools. This preserves the existing outbound `caller_number` behavior and fixes pre-call URLs such as `?phone={called_number}`.
- Invalid IANA timezones, malformed daily `HH:MM` values, malformed/reversed absolute windows, and unexpected validation errors fail closed: the campaign does not originate a call.
- Daily start and end values must use zero-padded 24-hour `HH:MM`. Equal values continue to mean a 24-hour window; cross-midnight windows remain supported.
- An active outbound HUMAN call is counted once against `max_concurrent`, even while its in-memory attempt correlation remains active.
- The scheduler intentionally leases at most one new lead per tick. `min_interval_seconds_between_calls` can further slow origination but does not increase the configured concurrency ceiling.

## Setup Steps (FreePBX-friendly)

1. Update to AAVA `v7.5.0` and start `admin_ui` + `ai_engine`.
2. In Admin UI, open **Call Scheduling** and create a campaign.
3. Configure (optional):
   - Consent gate
   - Voicemail drop
   - AMD tuning
4. Open the campaign **Setup Guide** tab and copy the generated dialplan snippet into:
   - `/etc/asterisk/extensions_custom.conf`
5. Reload dialplan:
   - `asterisk -rx "dialplan reload"`
6. Import leads via CSV/Excel or add them manually. Use the preferred `agent` field and an active Agent slug, then click **Start**.

### Lead intake limits

- CSV and `.xlsx` files are accepted; legacy `.xls`, macro-enabled `.xlsm`, and other spreadsheet formats are rejected.
- `.xlsx` reads only the first worksheet, up to 64 columns and 10,000 lead rows by default.
- Uploads default to a 10 MiB limit, and compressed workbooks may expand to at most 50 MiB.
- Operators can tune the upload and worksheet row limits with `AAVA_OUTBOUND_LEAD_IMPORT_MAX_BYTES` and `AAVA_OUTBOUND_LEAD_IMPORT_MAX_ROWS`.
- The downloadable sample CSV remains the canonical column reference: `name`, `phone_number`, `agent`, `timezone`, `caller_id`, and `custom_vars`.

### Per-lead context (`custom_vars`)

- `custom_vars` must be a JSON object. AAVA serializes it canonically and limits
  the complete serialized value to 8,192 bytes before dialing.
- Nonempty values are delivered to the selected Agent as a read-only
  `## Lead Context` JSON block. The Agent prompt may describe how fields such as
  `task` or `account_id` should be used, but lead data does not override the
  Agent's higher-priority safety and tool policies.
- Do not store credentials, authentication tokens, or other secrets in
  `custom_vars`. The value is carried through an Asterisk channel variable and
  is sent to the configured AI provider as prompt context.
- AAVA verifies nonempty context again after answer and before the AMD hop. If
  the exact value cannot be confirmed, the attempt fails closed with outcome
  `error`, the lead moves to `failed`, and no AI session is started.
- If an engine restart clears in-memory state while a call is still ringing,
  AAVA reloads the unfinished attempt and lead from SQLite. An answered call is
  rejected if that authoritative metadata cannot be recovered.
- Oversized or non-serializable context also fails before ARI origination. AAVA
  records an actionable error without logging the context value.

### Post-answer safety-net verification

After an outbound call answers and `AAVA_CUSTOM_VARS_JSON` (when nonempty) is
confirmed, AAVA refreshes channel variables before handing the channel to the
`aava-outbound-amd` dialplan context. Every write is classified as confirmed
(actual HTTP 2xx), rejected (actual HTTP 4xx or a known pre-dispatch transport
failure, which may report status 503), or indeterminate (actual HTTP 3xx/5xx or
response loss after dispatch). Indeterminate writes use read-back and at most
one bounded retry, without logging variable values. Initial POSTs retain their
existing ARI transport deadlines.
After each required variable's POST, its follow-up read-backs and the one retry
POST share a two-second elapsed budget. Recoverable and optional writes before
AMD instead share one two-second elapsed window, starting with the first
non-required write; later read-backs and retry POSTs use only its remaining time.
Expiry leaves the state unconfirmed without another read-back or retry. HTTP `404` alone does not prove channel loss: a read-back must
confirm that the channel is missing before channel-disappearance cleanup applies.

HUMAN attachment and MACHINE actions require an atomic claim of the current unfinished attempt and active, unleased lead. If cancellation or replacement wins first, the engine stops the old call without attaching AI, playing voicemail or rewriting the canceled/replacement lead. Once an action claim commits, operator cancellation is refused and stale cleanup protects the claim within its database transaction. An unavailable admission store fails closed.

The claim records the actual channel and transfers to the registered session or terminal-persistence owner. Restart recovery never replays an uncertain claimed action. A claim belonging to another Engine boot remains protected while its channel is live or its existence is uncertain; cleanup requires independently confirmed absence of that exact claimed channel and a transactional token/channel match. Ambiguous live ownership may require an operator hangup or drain; cleanup still requires independently confirmed absence of the claimed channel before reclaiming capacity. Classified writes and read-back logs omit response bodies and exception details. Read-back error text stays internal for channel-loss classification.

Deploy claim-aware Engine and Admin Store code together. When Engines share an
outbound database, pause campaigns and drain outbound calls on every Engine
before changing versions. Older processes do not honor action claims, so an active
mixed-version rollout does not provide this cancellation and cleanup coordination.

The variable tiers are:

- **Required** (must confirm or reconcile; fails closed with `outcome="error"`,
  `lead_state="failed"`, and idempotent hangup without calling
  `continueInDialplan` or starting an AI session):
  - `AAVA_OUTBOUND` (`"1"`) and `AAVA_ATTEMPT_ID`
  - Agent routing variables (`AI_AGENT` + `AI_CONTEXT` for `ai_agent`; `AI_CONTEXT`
    for legacy `ai_context`)
  - `AAVA_VM_ENABLED` (plus strict campaign lookup and decoding of
    `voicemail_drop_enabled` and `consent_enabled`)
  - When `consent_enabled` is enabled: `AAVA_CONSENT_ENABLED="1"` (with explicit
    read-back confirmation), `AAVA_CONSENT_TIMEOUT`, and `AAVA_CONSENT_PLAYBACK`
- **Recoverable** (warns with variable name and HTTP status only on rejected or
  unconfirmed writes; aborts fail-closed only on confirmed channel disappearance):
  - `AAVA_CAMPAIGN_ID`, `AAVA_LEAD_ID`, and `AAVA_OUTBOUND_PHONE`. Missing
    values and the attempt ID are seeded from the current local action owner
    before registering a claimed HUMAN session, even if the outbound-flag GET
    fails. Other outbound attach paths can hydrate missing values from attempt
    metadata or SQLite when attach-time variable reads complete. If a read raises
    (for example, malformed JSON in a successful ARI response), that later fallback
    can be skipped; attach can continue without fields that were not seeded.
- **Optional** (warns without raw values on rejected or unconfirmed writes;
  aborts fail-closed only on confirmed channel disappearance):
  - `AAVA_LEAD_NAME`, `AAVA_AMD_OPTS`, and `AAVA_CONSENT_ENABLED="0"` /
    `AAVA_CONSENT_TIMEOUT` when consent is disabled.

When the channel returns from AMD (`outbound_amd`), AAVA also recovers attempt
and campaign routing metadata from SQLite if an engine restart occurred during
AMD, enforces enabled consent fail-closed (blocking `"skipped"` or empty
`consent_result` from attaching to AI), verifies `AAVA_OUTBOUND` and Agent
routing writes before HUMAN attach, and routes `continueInDialplan` rejections,
`consent_denied`, and `consent_timeout` through idempotent terminal completion
with forced-hangup retries.

The additive `outbound_attempts.agent_routing_method` snapshot migration and
unfinished-attempt backfill, plus the nullable `outbound_attempts.action_owner`
column, must succeed before the store is ready and leads can be leased.
Transient SQLite initialization locks receive bounded retries. If
initialization still fails, outbound storage remains unavailable; a later store
lookup can retry initialization on the same cached configured store.

## Testing Checklist (New User)

Use a local extension (e.g., `2765`) and an external number (E.164) to validate:

- Consent enabled: press `1` to accept → AI connects; press `2` → call ends; no input → `consent_timeout`.
- Voicemail enabled: let it ring out or go to voicemail → voicemail drop plays; attempt outcome recorded.
- HUMAN path: correct Agent/provider chosen; tools (e.g., `hangup_call`) work.
- Lead context: add a distinctive non-sensitive value such as
  `"validation_token":"issue613-7f3a"`, ask the Agent to repeat that field,
  and compare the returned value exactly with the supplied token rather than
  accepting a general behavior change as proof. Also confirm the attempt fails
  rather than calling without context when `AAVA_CUSTOM_VARS_JSON` cannot be
  restored.

## Where to Look When Something Breaks

- Admin UI → **Call Scheduling**:
  - Lead “Last Error”, “Outcome”, “AMD”, “DTMF”, and “Call History” modal
- Engine logs:
  - `docker compose logs -f ai_engine`
- Asterisk console:
  - `asterisk -rvvvvv`
- First-line setup fixes:
  - `sudo ./preflight.sh --apply-fixes`
  - `agent check`
  - `docs/TROUBLESHOOTING_GUIDE.md`

## Reference Implementation Notes

- Full milestone design + implementation notes:
  - `docs/contributing/milestones/milestone-22-outbound-campaign-dialer.md`
