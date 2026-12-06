# Agents

An **agent** is the v1a evolution of a "context": a named configuration bundle that defines what an AI caller hears, how it sounds, and what it can do. Each agent packages:

- **Provider** — which AI backend handles the call (e.g. `deepgram`, `openai_realtime`, `local_hybrid`)
- **Prompt** — the system-level instructions and persona
- **Greeting** — the first thing the agent says when it picks up
- **Connection audio** — optional caller-only ringback/comfort media while the provider or pipeline initializes
- **Voice** — per-agent voice override (v7.3.0+): pick a voice for this agent, or leave empty to use the provider's default voice. Multiple agents can share one provider, each with its own voice. See [Voice Selection](VOICE_SELECTION.md)
- **Audio profile** — telephony format / sample-rate profile (e.g. `telephony_ulaw_8k`)
- **Tools** — optional callable tools plus per-agent resource policies for transfer destinations, Google calendars, Microsoft calendar accounts, and voicemail mailboxes. Global configuration owns inventory and hard disables; an agent can only narrow it.
- **Hangup intent markers** — optional per-Agent end-of-call phrases that inherit, extend, or replace the global `hangup_call` markers for newly started calls.

Agents are managed in the Admin UI **Agents** tab and stored in `agents.db`. v7.4 removes Contexts from navigation and runtime routing. Visiting the old `/contexts` URL shows a one-time migration notice and then opens Agents.

---

## Source of truth: agents.db

### Inbound inactivity fallback

Under **Agents → Advanced → Caller Inactivity Overrides**, choose an **Inbound
timeout action**. **Hang up** retains the existing default. **Transfer to
destination** requires a configured extension, queue, or ring group within this
Agent's transfer destination scope. Configure inventory in Tools first; the
transfer service must be enabled. This engine-owned action does not enable an
AI-invoked transfer tool or widen the Agent's resource permissions.

The fallback runs after the initial silence period, configured check-ins and
reply grace. Caller activity during the final announcement cancels that timeout.
Transfer mode has a separate **Transfer message**; blank uses its default and
does not replace the Agent's saved hangup message. Save takes effect on new calls.
Existing calls retain their captured policy and tool generation.

Settings persist in `extra_json.no_input` as `timeout_action` (`hangup` or
`transfer`), `fallback_destination` (an exact destination key), and optional
`transfer_message` (1–500 characters). This is a per-Agent, inbound-only action;
outbound watchdog opt-in remains supported but still ends inactive calls.
Missing action fields and older engines retain hangup behavior. A rollback to
an older engine does not implement the fallback, so restore the intended
operator behavior before downgrading.

Invalid settings are rejected by the UI and API. An unavailable destination or
explicitly rejected handoff ends the call through normal cleanup. A missing key
is never fuzzy-matched to another route. An uncertain response retains ownership
protection: AVA does not repeat the transfer or automatically delete the caller.
Bounded current-channel checks can confirm the target or observe channel removal;
otherwise the engine logs that manual PBX inspection is required. A handoff that
was still unconfirmed when cleanup froze the record reports an error, not a
successful transfer. Call diagnostics retain the timeout action and result.

Fax detection and repeated-tone watchdog hardening are separate. A fallback
cannot run while activity keeps the watchdog from reaching its deadline.

### Caller inactivity and acoustic bursts

For inbound calls, raw audio VAD and Asterisk TalkDetect pause inactivity timing
while input is active. A detector active-input interval shorter than one second resumes the
remaining idle or reply-grace budget instead of buying an entirely new timeout.
That budget also survives overlapping output, processing, or suspension pauses.
TalkDetect barge-in during a watchdog prompt uses the same acoustic policy.
There is at least a one-second recognition opportunity after a short burst
(capped by the configured timeout/grace). Repeated fax-sized bursts therefore
do not continually renew the full inactivity window or reset check-in attempts.

Sustained acoustic input of at least one second and authoritative provider or
pipeline activity still reset the policy. Sustained input is recognized even if
it ends during a pause. Transcripts are not the sole way to protect callers:
the watchdog never counts idle time during active input.
Brief input during the final warning gets another reply grace; unconfirmed
bursts do not cause that warning to repeat indefinitely. A recognized response
starts a fresh policy cycle. This is not fax detection and does not identify a
sender or provision a receiver. Outbound watchdog opt-in retains its previous
reset behavior.

`Caller inactivity state changed` INFO events report pause/resume/reset reason,
activity source, phase, check-in count, remaining time and processing/output
state. They contain no audio or transcript and are emitted on state transitions,
not individual media frames. Use these events to distinguish acoustic resets
from processing, output or lifecycle pauses before changing detector thresholds.

### v7.7 workspace and integration access

Searchable cards/list views lead to a routed General, Conversation, Tools and
Advanced editor. Appearance presets/images never choose a voice. Nullable SQLite
columns preserve images; YAML export is not an appearance backup. See [rollout](AGENTS_EXPERIENCE_ROLLOUT.md).

Calendly requires explicit tool assignment before per-Agent appointment access
(inherit, selected keys, or none). Empty/stale selections fail closed. Named
Pushover tools use normal phase selectors/global opt-outs. Configure credentials
in Tools; Agent policies narrow rather than expand authority.
See [Calendly](Calendly-calendar-tool.md) and [Pushover](Pushover.md).

| Path | Location |
|------|----------|
| Inside container | `/app/data/operator/agents.db` |
| Host (relative to repo root) | `./data/operator/agents.db` |

`agents.db` is a WAL-mode SQLite database. The Admin UI owns normal CRUD and optional legacy reconcile actions. The AI Engine owns the one-time startup import safety gate and reads the selected Agent per call — no restart is needed after editing an Agent.

Each time the Admin UI opens the store, it sets `agents.db` to mode `0600` (owner-only) and does the same for `agents.db-wal` and `agents.db-shm` when they exist, where chmod is permitted. On a brand-new store the sidecars are created with SQLite's default `0644` with the umask applied (`0644` under umask `022`) while the schema is created, and they are set to `0600` before the Admin UI returns the open store. If chmod is refused, they keep that mode.

Symlinked database paths are resolved once for each open. SQLite and permission updates use that resolved target, even if the configured link is retargeted during the open; a later open resolves the link again.

Permission updates open files without following symlinks, verify the regular-file type, and change the mode through that same descriptor. Replacing a sidecar path with a symlink after verification cannot redirect the mode change to its target. File descriptors close even when a mode change is refused.

### Host backup access policy

Keep the live `agents.db`, `agents.db-wal` and `agents.db-shm` owner-only (`0600`).
There is no supported group-read mode setting; an operator's manual `chmod 0640`
is reset on the next Admin UI store open. Admin UI and the engine use the same
service UID in the shipped images. Verify the actual numeric UID and bind-mount
ownership on your host instead of assuming the host account name matches.

Run host snapshots as that owning UID, or root, with read access to the resolved
database and its existing WAL/SHM files and traversal access to their directories.
Use SQLite's online backup API: independent copies of live DB/WAL/SHM files are
not a coherent snapshot. Keep the snapshot file `0600` in a trusted `0700`
directory. A different backup account may receive a separate completed snapshot;
grant it access to that artifact rather than widening the live files' permissions.
Snapshots contain Agent prompts and tool configuration and need private storage.

Follow the tested [host backup and restore procedure](PRODUCTION_DEPLOYMENT.md#backup-and-disaster-recovery),
including explicit mapping for `AGENTS_DB_PATH` overrides and a restore drill.
The creation-window and refused-chmod limitations above still apply; this policy
does not change startup permissions or guarantee private-from-creation behavior.
Configuration export requires a verified snapshot of an existing Agents database;
a failed snapshot returns an error without a ZIP. A genuinely absent database is
reported explicitly in the export manifest, README and Admin UI warning. See
[configuration export status](ADMIN_UI_GUIDE.md#configuration-backup-exports).

On v7.4 startup, a headless-safe compatibility bridge atomically imports legacy YAML Contexts into `agents.db` when the store is empty. A populated Agent store is never overwritten. After startup, runtime routing reads Agents only and fails closed if the database is absent or unreadable.

---

## Selecting an agent from the Asterisk dialplan

### AI_AGENT (preferred)

```asterisk
[from-ai-agent-sales]
exten => s,1,NoOp(AI Agent - Sales)
 same => n,Set(AI_AGENT=sales)
 same => n,Stasis(asterisk-ai-voice-agent)
 same => n,Hangup()
```

The wizard creates `receptionist`, `sales` and `support` on fresh installs.
`default` is not a special slug; omit `AI_AGENT` to use the active database default.
Generated snippets use the effective Stasis application from base + local YAML.
See [First successful call](FIRST_CALL.md) for PBX routing and verification.

Set `AI_AGENT` to the agent's **slug** (the identifier shown on each agent card in the Admin UI). The engine resolves the full configuration from `agents.db` and uses it for the call.

An agent imported from a portable JSON file starts inactive. Enable it in **Agents** before routing calls to it. With a unique imported slug, an explicit `AI_AGENT` call fails while the agent is inactive, even when an active default exists. If that slug was already the display name of another active agent, the existing display-name lookup still reaches that active agent.

### AI_CONTEXT (deprecated compatibility alias)

`AI_CONTEXT` continues to resolve migrated Agents display-name-first in v7.4, so existing dialplans keep working while operators move to `AI_AGENT`. The engine emits one deprecation warning per process. New dialplans must use `AI_AGENT`.

```asterisk
 same => n,Set(AI_CONTEXT=sales)   ; legacy form, still accepted
```

### Priority when both are set

If both `AI_AGENT` and `AI_CONTEXT` are present on the same channel, `AI_AGENT` wins.

### Combining with AI_PROVIDER

`AI_AGENT` and `AI_PROVIDER` are independent. You can set both:

```asterisk
 same => n,Set(AI_PROVIDER=deepgram)
 same => n,Set(AI_AGENT=sales)
 same => n,Stasis(asterisk-ai-voice-agent)
```

`AI_PROVIDER` overrides which provider/pipeline handles the call; `AI_AGENT` selects the greeting, prompt, tools, and (v7.3.0+) the agent's voice. If `AI_PROVIDER` is not set, the engine uses the provider field stored on the agent itself (or `default_provider` from `ai-agent.yaml` as the final fallback).

Historical release evidence may still show `AI_CONTEXT`; current operator examples use `AI_AGENT`.

---

## Fresh-install starter set

Completing the setup wizard on a genuinely empty installation creates exactly three general-purpose Agents: **Receptionist** (default), **Sales**, and **Support**. They include conservative prompts and `hangup_call`, but no invented transfer routes. Existing installations and populated Agent stores are unchanged.

## Add-Agent templates

When you click **Add Agent** in the Admin UI, you can pick one of five starter templates. Each pre-fills the prompt and greeting:

| Template | Slug suffix | Use case |
|----------|-------------|----------|
| Receptionist | `receptionist` | General inbound reception, transfers, and FAQs |
| After Hours | `after_hours` | Closed-office message, callback capture |
| Appointment Booker | `appointment_booker` | Schedule / confirm / cancel appointments |
| Order Status | `order_status` | Look up and relay order or shipment status |
| Support Triage | `support_triage` | Classify issues and route or log tickets |

Templates are a starting point; edit the prompt and greeting to match your use case before saving.

---

## Per-agent tool access and reloads

The Tools page remains the global inventory. Under **Agents → Edit Agent → Tools**, enabling a resource-backed tool reveals its Agent access policy:

- **Transfer family** — inherit all destinations, select destination keys, or deny all destinations. The shared policy governs blind/attended/live-agent transfer and extension-status checks.
- **Google Calendar** — inherit configured calendars, select calendar keys, or deny calendar access.
- **Microsoft Calendar** — inherit configured account/calendar bindings, select account keys, or deny calendar access.
- **Leave Voicemail** — inherit the global default mailbox, select one mailbox, or deny voicemail access.

Each policy supports:

- **Inherit** — use every globally configured destination (the backward-compatible default).
- **Selected** — expose only checked destination keys. Empty or stale selections fail closed.
- **None** — expose no transfer destinations.

Empty or stale selections fail closed. Existing single-calendar/account installations continue as the `default` resource. Existing `tools.leave_voicemail.extension` configuration remains the `default` mailbox; adding multiple mailboxes on the Tools page creates a named inventory and requires a global default for inheriting Agents.

The same effective snapshot governs provider schemas, prompt guidance, execution, deferred transfer, and audit metadata. A global disabled tool always wins. Tool names and Call History records remain unchanged (`google_calendar`, `microsoft_calendar`, and `leave_voicemail`), so existing tool-usage filters and aggregation remain compatible.

**Tools → Save & Apply** builds an isolated generation for built-ins and managed HTTP tools. New calls capture the new generation; active calls keep their previous registry and configuration until they end. Build/validation failure leaves the previous generation running. Python code, environment/credential changes, provider/VAD changes, and MCP process configuration still require an engine restart.

### Per-Agent hangup intent markers

Under **Agents → Edit Agent → Tools → Hangup Guardrail**, choose how the Agent recognizes caller end-of-call intent:

- **Inherit global markers** is the backward-compatible default.
- **Extend global markers** adds Agent-specific phrases, such as localized confirmations, while preserving the global list.
- **Replace global markers** uses only the Agent list. At least one marker is required.

Enter one normalized phrase per line. Very short or single-word markers can match ordinary conversation, so the UI warns about them; use distinctive phrases where possible and test both expected and false-positive utterances. Saving an Agent affects new calls only. Active calls keep the effective marker snapshot they started with.

The Agent row stores this nullable first-class value in `hangup_policy_json`. Legacy YAML imports may use the equivalent form:

```yaml
hangup_policy:
  strategy: extend
  end_call:
    - да
    - нет
```

Global enable/disable and execution settings still belong to **Tools → Hang Up Call**. A per-Agent marker policy does not enable a globally disabled tool.

---

## Headless compatibility import

An engine-only installation may still upgrade from legacy `ai-agent.yaml` or `config/contexts/*.yaml`. Before accepting calls, the engine validates all merged Contexts and creates `agents.db` through a same-directory temporary database, integrity check, file lock, and atomic replace. Invalid legacy data blocks startup rather than partially importing. Once imported, edit Agents through the API/Admin UI or provision `agents.db`; YAML is no longer a live runtime persona source.

---

## Agent stats

Each agent card in the Admin UI shows:

- **Calls (30d)** — call count over the rolling 30-day window
- **Last call** — timestamp of the most recent call

Both figures come from `call_records.context_name` in `call_history.db` joined on the agent slug. Because the engine records the **resolved** slug into `context_name` regardless of whether `AI_AGENT` or `AI_CONTEXT` was used to trigger the call, stats join correctly for both variable names.

---

## Related

- [OPERATOR_MIGRATION.md](OPERATOR_MIGRATION.md) — one-time YAML→agents.db migration, recovery, and rollback boundaries.
- [Configuration-Reference.md](Configuration-Reference.md) — legacy YAML schema and current global configuration.
- [FreePBX-Integration-Guide.md](FreePBX-Integration-Guide.md) — dialplan setup and channel variable reference.


## After conversation

Under Agent Tools, **After conversation** inherits or narrows the global completion destinations and default. The shared transfer resource policy still applies. Optional surveys require caller acceptance and an explicit `hangup_call.next_step`; explicit `hangup` disconnects after the farewell. Agent changes apply to new conversations. See [Conversation completion](Conversation-Completion.md).
