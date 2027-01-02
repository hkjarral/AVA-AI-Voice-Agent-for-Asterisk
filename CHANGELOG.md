# Changelog

All notable changes to the Asterisk AI Voice Agent project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed

- Admin asks Asterisk to close HTTPS after the last ARI status request to prevent repeated `SSL_shutdown()` errors during normal polling.
- Admin status, setup and CLI diagnostics recognize local PBXs using certificate hostnames pinned to loopback. The setup wizard only asks for a separate RTP address for remote hostnames.

## [8.0.5] - 2026-12-30

### Changed

- Updated Core and Admin interoperability tests to MCP 2.4.1, Admin to FastAPI 0.168.5 and AVA Bot to Engine.IO 4.16.0. Refreshed Admin frontend dependencies and the ESLint semver lock, including Radix Alert Dialog 1.2.7 (#1098). Thanks to Dependabot (#1081, #1089, #1092).
- Added [Core dispatch checks](docs/contributing/references/CALLER_ACCESS_DISPATCH.md) for call-scoped verification, including native, HTTP, MCP and recovered requests. Disabled by default. Thanks to @olliemaller and @ishaanxgupta for the keypad and memory work coordinated on [#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977).

### Added

- Added a [caller PIN store](docs/contributing/references/ISSUE_977_CALLER_PIN_STORE_V1.md) with durable limits, reset and restore detection, covered by synthetic tests ([#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977)). Nothing uses it yet and live calls are unchanged. Configuration downloads refuse its files.
- Google Live Agents can now [hint which languages callers speak](docs/Provider-Google-Setup.md#caller-transcription-language-hints) on the Developer API. Automatic detection remains the default. Thanks to @gudge25 for the report, design and Ukrainian call test ([#1095](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/1095)).
- Added [caller verification rules](docs/Caller-Verification.md) in Tools and a synthetic preference enrollment flow for #977. Protected actions stay blocked without a verifier. Thanks to @olliemaller for the verification design and keypad work and @ishaanxgupta for the memory contract.
- Added a provider-neutral caller memory contract and synthetic tests for consent, identity, tenant isolation and concurrent calls. No live integration or settings. Thanks to @ishaanxgupta ([#1050](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1050)).
- Added a [Home Assistant guide](docs/home-assistant.md) and example that let a test Agent ask about one light through the existing Streamable HTTP MCP client. Thanks to @olliemaller ([#1085](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1085)).
- Added the [Core caller identity contract](docs/contributing/references/ISSUE_977_CALLER_VERIFICATION_V1.md) and synthetic tests for permissions, expiry and isolation. Live calls are unchanged. Thanks to @olliemaller for the verification proposal ([#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977)) and @ishaanxgupta for the identity and privacy design ([#1050](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1050)).
- Added private keypad PIN entry for that contract, with synthetic tests for dropped keys, interruption, timeout, transfer, hangup and restoring media. Thanks to @olliemaller ([#1086](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1086), [#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977)).

### Fixed

- Queue overlapping pipeline replies behind the active speaker and discard waiting speech on interruption or transfer. Roll back failed audio setup and avoid replaying a slow goodbye. Thanks to @olliemaller for the fix and overlap tests ([#1100](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1100), integrated in [#1103](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1103)).
- Admin UI shows API Docs only to administrators when the server enables documentation. The sidebar and command palette now open a searchable, read-only reference using the current session.
- Live Faster-Whisper now retries an unclear utterance at most once. The previous default allowed up to five retries, which could delay a reply by many seconds. One-shot transcription is unchanged. Thanks to @olliemaller for the patch and measurements ([#1099](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1099)).

## [8.0.4] - 2026-12-27

### Security

- Update the Admin build’s PostCSS selector parser to 7.1.8 (#1077).
- Update Local AI Transformers to 5.27.1 and Hugging Face Hub to 2.8.0 together (Dependabot #1032). Preserve Faster Whisper cache recovery, T-one downloads and MeloTTS inference. Rebuild Local AI with the same backend flags to receive the update.
- Keep the ElevenLabs validation origin fixed when checking agent-scoped keys in the setup wizard.
- Validate Admin destinations for Asterisk, Ollama, MCP, ElevenLabs and model downloads. Bind connectivity probes to the intended service and prevent credential forwarding through redirects.
- Keep outbound media reads inside the shared Asterisk directory and restrict directory access to the owner and shared group. Verify the configured group before updating.
- Require a separate review of existing high and critical CodeQL findings before tagging a release.

### Changed

- Align the engine and Admin test client on MCP 2.4.0. Refresh the A2A client, settings and serialization dependencies, Admin multipart parser, and AVA Bot Slack and Socket.IO clients. Thanks to Dependabot for #1071 and #1072.
- Update the Admin API dependency group, align engine aiohttp, Prometheus client and PyYAML pins, and raise the Admin google-auth floor to 2.63.7 (Dependabot #1058, compatible subset of #1062, and #1035). Retain strict cross-stack dependency checks and align the agent-evaluation PyYAML pin.
- Specialize stateful linear PCM16 8 to 16 kHz interpolation while preserving first-frame and other conversion paths.
- Avoid preparing provider per-frame DEBUG events when the effective logger level disables them; runtime logging changes remain effective.

### Fixed

- Avoid a second farewell on ordinary modular disconnects when the completed reply in the same turn matches the tool farewell or opens with a recognized `assistant_farewell` phrase. Keep routed handoff instructions and audio confirmation intact (#1079).
- Keep MCP server settings the Admin form does not show (`speak_field`, `share_error_text`, `send_call_context`) when saving a command-based server. Changing its command, working directory or environment clears all three, so a new program gets caller data, speaks to callers word for word, or has its error text shared only after they are set again. An Admin form holding older settings cannot bring back one of them that was removed or changed since, or turn MCP or a server back on after it was turned off; a server deleted since comes back disabled. The raw YAML editor can still do all of these. After a save the form shows the settings that were kept. Reload Admin tabs opened before the upgrade before saving in them: they run the old form code and skip this check. Thanks to @olliemaller for this fix and the four call fixes below (#976, #1075).
- Re-check for caller activity after the no-input timer's transfer/hold lookups, including the last one before the timeout action, so a key press or speech during a lookup stops the pending check-in, transfer or hangup. A transfer or hold that starts during the last lookup no longer ends the timer for the rest of the call.
- Read an MCP `speak_field` from a single JSON text block beside plain-text blocks, and keep a successful tool call from raising on a deeply nested block.
- Count each accepted `tools.keypad_input` key as caller activity for the no-input watchdog.
- Apply the `tools.message_recovery` `max_tokens` cap when the pipeline sets a higher `max_completion_tokens`, and use the default cap for zero or negative values.
- Show disabled MCP servers accurately and keep both active and pending Faster Whisper models visible in the Admin menu across status updates. Thanks to @olliemaller for the report, fixes and tests (#1070).
- Keep modular calls open when the model requests hangup during a direct question under automatic normal policy. Preserve explicit closing requests and operator overrides.
- Re-arm the pipeline usage display deadline when the browser timer wakes early (#995). Thanks to @olliemaller and @nemesistms for the readiness work behind the follow-up (#1067).
- Age delayed pipeline status frames using a server monotonic interval; expire the browser proof across hub restarts and preserve compatibility with older servers (#995). Refresh the HTTP timing reference after a hub change with bounded retries so replacement-hub usage labels recover.

## [8.0.3] - 2026-12-21

### Security

- Build the Admin and updater Docker Buildx and Compose plugins with `golang.org/x/net` v0.64.0 and verify both binaries for CVE-2026-97044 and CVE-2026-97047.

### Added

- Offer Gemini Live 1 in Developer API fast mode and Deepgram Voice Agent's managed `gpt-6-luna` and `gpt-6.1-terra` models in Admin and YAML. Both new Deepgram models use `reasoning_mode: none` for sessions with function tools. Existing defaults and saved selections stay in place.

### Fixed

- Refresh seven Admin frontend packages, including React Router, Radix Alert Dialog and Lucide React (Dependabot #1059).
- Update Admin FastAPI, Google Auth, Lucide React, Testing Library user-event and PostCSS dependencies (Dependabot #1031, #1033, #1035).
- Keep OpenAI-compatible chat tool calls whose arguments are empty, `null` or already an object. Skip malformed or non-object arguments in both streaming and single responses so a broken call cannot turn into a parameterless action. A rejected attempt cannot trigger farewell hangup. After a completed lookup, an invalid tool-only reply can retry once without tools. Thanks @pcbeingused33 (#1060).
- Stop Faster-Whisper on CUDA from returning empty transcripts when a shared GPU runs out of memory mid-call. Local AI warms the model up after a CUDA load, and an utterance that hits CUDA out of memory (or a cuBLAS/cuDNN allocation failure) is transcribed on a CPU copy instead. `FASTER_WHISPER_CPU_FALLBACK` (`lazy` default, `preload`, `off`) controls the CPU copy; batch jobs turn it off. Concurrent fallback requests share one serialized CPU copy. Thanks to @olliemaller (#1048).
- Report readiness for the entire selected pipeline and refresh Local AI connectivity after startup without repeating cloud checks (#1049, thanks @nemesistms).
- Apply the OpenAI `gpt-6.2` and `gpt-6-luna` Chat Completions tool limits only when a request carries tools. An allowlist with only pre-call or post-call tools no longer fails every turn or turns Luna's reasoning off. Thanks @pcbeingused33 (#1061).
- Show the saved default pipeline LLM and its limits in Admin. In minimal mode an unloaded built-in LLM alone no longer causes a warning when no enabled route needs it. Unknown usage, missing speech models and startup errors still warn (#995, #1047, thanks @olliemaller).
- Keep modular pipeline calls answering after barge-in interrupts a playback drain, and retire interrupted filler and tool continuation turns. Thanks to @olliemaller (#1051).
- Keep storage verification available on Docker hosts that cannot bind individual procfs Unix socket tables. The isolated helper retries startup once with read-only, nonrecursive daemon network metadata and verifies the same evidence.
- Keep ownership and active-call checks available when Docker reports the same mounts in a different order during `agent prepare-8`. Thanks to @mohamed-younis-eg for isolating the cause (#1052).
- Show the affected store and free space when the update preview refuses a rebuild for insufficient disk space. Keep Git repair commands out of resource refusals.
- Show the packaged Admin build, checkout, release lookup failures and CLI update results separately. Add an isolated Docker startup check to `agent doctor` and disable unsafe update actions when status is unavailable (#1043).
- Correct the Vertex Gemini 2.5 Live retirement date to March 31, 2027 in the shared catalog and Admin UI. Document upcoming OpenAI and Fish Audio migrations without changing saved models.

## [8.0.2] - 2026-12-16

### Added

- Offer Gemini 4 Live fast mode on the Google Developer API with audio-only replies, full-duplex interruption and scheduled tool calls. Existing model choices and defaults stay in place. Thanks to @phloya for the call measurements and migration report (#979).

### Changed

- Use GPT-6 Luna for native OpenAI webhook summaries and CLI diagnosis. Keep custom webhook endpoints on their existing request format. Thanks to @Anandb71 for the webhook migration and SDK tests (#1005).
- Use GPT-Realtime-2.1 and GPT-6 Luna for new wizard entries. See the OpenAI setup guide for a native pipeline example. Warn about retiring Realtime selections in the CLI. Stop retrying native Speech failures with `tts-1` from January 6, 2027. Saved provider choices stay in place.

### Fixed

- Let Google confirm interruptions during full-duplex playback so a local speech event alone cannot cut off the greeting. Finish the current Gemini 4 farewell before disconnecting (#979).
- Keep hidden reasoning and tool-call markup out of streamed speech and call history. Give a retry its own playback queue when the first reply contains only hidden text. Thanks to @olliemaller (#1038).
- Keep the knowledge vault available after a device number change when the directory inode and private marker still match. Interrupted first use without a marker still requires the original device. Thanks to @olliemaller (#1029).
- Allow a fresh backup after restoring remapped local volumes when the completed recovery records and installed Compose mounts agree. Keep the private restore records alongside the installation (#1027, #1039). Thanks to @pcbeingused33.

## [8.0.1] - 2026-12-13

### Changed

- Handle simultaneous first Agent file imports while the database schema is being created. Imported agents remain inactive.
- Update Local AI to llama-cpp-python 0.3.38, Faster-Whisper 1.2.1 and SoXR 1.2.0. Rebuild the image to install the updated libraries.
- Update the Admin icon library to Lucide React 1.89.0. Some icon shapes have changed.
- Update Admin dependencies and shared Python pins, use Monaco’s local package exports for YAML and email editors, and align CI evidence uploads on v7.
- Add read-only dependency and release reports, flag conflicting test pins before installation, and check the same summary provider cases in Admin and the engine.
- Consolidate duplicate main push checks in CI, preserve manual and maintenance-branch regression runs, and report slow Python tests. The root coverage gate now uses the stricter 26.5% baseline.
- Add an opt-in, isolated SIP control and local-hybrid call pilot with caller-side audio checks and teardown evidence.
- README and the 8.0 release notes link to the AVA 8.0 overview video.
- CI limits skipped jobs to explicitly listed prose files. Packaged help, generated schemas, API references and release documents run the code checks. Invalid classification blocks the PR gate.
- Document Debian 12, Ubuntu 24.04 LTS and RHEL 9 validation targets and separate FreePBX 16 runtime compatibility from upgrade prerequisites.

### Security

- Refresh Debian libraries and the packaging tools bundled with Python. Admin and updater build Compose and Buildx with patched Go libraries. Rebuild the affected images to apply the fixes.

- Update the Admin test and lint toolchain to remove vulnerable glob, minimatch and Vitest mocker dependencies. Refresh the development WebSocket dependency.
- Replace python-jose with PyJWT for Admin sessions. Existing signed, unexpired HS256 sessions keep their original subject and revocation checks. Rebuild the Admin image to apply the dependency update.
- The Admin YAML and email template editors now load Monaco locally and use DOMPurify 3.5.1. The production build checks which sanitizer it bundles.

### Fixed

- Defer talk detection until connection playback stops, convert wideband pipeline audio for μ-law files and retire failed playback files after confirming the stop.
- Give Deepgram and Grok explicit hangup instructions when the tool is available. Ignore duplicate Grok disconnect requests after terminal cleanup begins. Count Local Full caller turns independently of median latency.
- Recreate saved stopped services on their saved images without starting them during recovery. Refuse mismatched stopped service definitions before making changes.
- Match the 8.0.0 or 8.0.1 preparation manifest to the exact version in the selected source tree.
- Convert ExternalMedia audio to the negotiated RTP codec before packetization and deliver 16 kHz PCM to pipeline speech recognition even with 8 kHz engine audio.
- Stop OpenAI Realtime setup on a rejected handshake. Operators can opt into a same-project mini fallback for unavailable GPT Realtime 2 and 2.1 models.
- Accept the standard Asterisk group on installer-created data directories during CLI upgrade preparation. Name mismatched data and preparation directories without changing ownership (#987).
- Prevent the web update helper’s own memory limit from appearing as the guest’s total RAM on lxcfs (#986).
- Keep audio conversion and input gain history with each conversation so a delayed provider stop after transfer cannot reset gain when the same Asterisk channel re-enters AVA. An in-flight predial bridge also checks ownership before changing transfer state or stopping providers.
- Pipeline follow-ups now return parallel results together, skip repeated invocation IDs and stop stale audio when the caller interrupts or a session changes. The engine waits for the previous stream to drain, skips obsolete waiting messages and prevents a queued hangup after new caller speech. It can request a text answer after a blocked tool and reports uncertain writes without retrying them. Ollama keeps the caller's question and completed results through the full chain, including when retrying without tools (#1004).
- Modular pipeline tool continuations keep the call's Agent prompt and tool list instead of the pipeline or global LLM defaults, and a tool called from a continuation is now spoken (its `speak` text) or returned to the model like a first-level tool result, in streaming and file TTS modes, instead of being dropped (#1004). Follow-up tools are limited to three runs per tool from the caller's turn; at the limit the model answers without tools and further calls are recorded as `blocked`. Follow-up dispatch and speech stop once the caller speaks again or cleanup starts, a follow-up `hangup_call` gets the same end-of-call intent check as one from the caller's turn, and a failed tool result without its own message is no longer described to the model as a success.
- Stabilize Admin tests for proposal expiry and private wait details by controlling when the proposal becomes due and refreshing the simulated observation on each read.
- Keep Add/Replace secret editors open when clicked before passive effects run, while still remasking accepted credentials before paint.
- Modular provider creation and editor controls preserve the selected role through key edits and apply the capability suffix on save, distinguishing adapters such as Deepgram STT and Local LLM from full agents. Local pipeline roles can coexist with a Local full agent while preserving the full-agent singleton restriction. Gnani credential guidance matches the OpenAI-compatible LLM probe, points to the available **Test Connection** control, and requires engine recreation before calls after environment changes.
- The Admin connection test for Gnani Evon sends one short chat request to its configured model. Evon does not expose a model-list endpoint.

- Interrupt the message-save capability probe connected TLS, response headers and body with one socket watchdog, reject late results, and clean up each watchdog. DNS resolution and initial TCP establishment/address iteration remain outside watchdog cancellation.
- Make the message-save capability probe refuse every HTTP redirect (any 3xx is recorded as rejected and no redirect target is contacted), report a check as inconclusive until every requested repeat has run (including both parallel-call cohorts), and decode streamed replies as strict UTF-8 so an invalid byte is recorded as `bad_chunk`.
- Keep the message-save capability probe to a single completion: an `--extra-body` that is not a JSON object, or whose `n` is not integer `1`, is refused before any request, and a reply with several choices or a nonzero or malformed choice index is recorded as `invalid_response` (non-streamed) or `bad_chunk` (streamed) instead of being merged into one tool call.

- Declare and enable the Deepgram STT and OpenAI LLM adapters in the CAMB AI golden configuration so its routed pipeline resolves with the required provider keys.
- Declare and enable the OpenAI LLM adapter in the local-hybrid golden configuration so its routed pipeline resolves with `OPENAI_API_KEY`.
- Use a deterministic proposal ID in the chat actions model test fixture.
- Assess upgrade preparation credentials from the running engine and dotenv facts, keep unused provider ambiguity local, and resolve supported provider families and default endpoints consistently in CLI and Admin reports.

- Re-pin the CI recovery-identity baseline to the published 8.0.0 commit after the squash merge and report a readable error when the baseline is not an ancestor of the target; the release-alignment test now allows `[Unreleased]` entries between releases.
- Outbound dialer post-answer safety-net channel variable writes now use tri-state ARI status verification (`ARIClient.set_channel_var_result`) with a two-second elapsed reconciliation budget after each required variable's initial POST and one shared two-second window across recoverable/optional writes before AMD, covering follow-up reads and at most one retry POST per variable; initial POSTs retain their existing transport deadlines (#614). Required variables (`AAVA_OUTBOUND`, `AAVA_ATTEMPT_ID`, Agent routing `AI_AGENT`/`AI_CONTEXT`, `AAVA_VM_ENABLED`, and `AAVA_CONSENT_ENABLED`/`AAVA_CONSENT_TIMEOUT`/`AAVA_CONSENT_PLAYBACK` when consent is enabled — with explicit read-back confirmation on `AAVA_CONSENT_ENABLED="1"`) fail closed without entering AMD or starting an AI session when rejected or unconfirmed; only confirmed channel disappearance aborts fail-closed across all tiers (HTTP `404` alone is not proof); claimed HUMAN sessions seed recoverable metadata (`AAVA_CAMPAIGN_ID`, `AAVA_LEAD_ID`, `AAVA_OUTBOUND_PHONE`) and the attempt ID from their current local owner before registration, even if the outbound-flag GET fails. Other outbound attach paths can hydrate missing metadata from attempt state or SQLite when attach-time variable reads complete; an existing read exception, including malformed JSON in a successful ARI response, can skip that later fallback while attach continues without unseeded fields. On `outbound_amd` return, the engine now recovers attempt and campaign `agent_routing_method` metadata across restarts, enforces enabled consent fail-closed against `skipped`/empty results, verifies HUMAN routing refresh before attach, and routes `continueInDialplan` rejections and `consent_denied`/`consent_timeout` through idempotent terminal cleanup with hangup retries. HUMAN attachment and MACHINE actions atomically claim the current active lead and unfinished attempt before proceeding; acknowledged cancellation or replacement prevents those actions without rewriting that lead. Committed claims protect their action from concurrent cancellation and stale cleanup. Claims bind the actual channel, follow session or terminal-persistence ownership, and clear with terminal completion. A restart does not replay an uncertain claimed action; foreign claims remain protected until the claimed channel is independently confirmed absent. Classified ARI writes and read-back logs omit echoed response bodies and exception traces while preserving status and internal channel-loss proof. The routing-snapshot migration/backfill and nullable action-owner column must succeed before the store is ready to lease leads; transient initialization locks receive bounded retries, and a later lookup can retry initialization on the same cached configured store. The safety-net and recovery log messages added here record variable names and ARI status codes, not variable values, phone numbers, or lead names; the existing `Outbound originate` INFO log still includes the dialed endpoint.
  Bounded background claim scans rotate through recovery work without blocking dispatch
  or local terminal retries. Failed initialization of the same configured Store retries
  off the Engine event loop with backoff, and Admin requests share one in-flight Store
  lookup. Operator Ignore/Retry actions refuse live claims; completed attempts preserve
  their recorded channel for terminal receipt checks. Required read-back keeps polling
  within its existing deadline after an indeterminate retry, without another POST.
  Claimed HUMAN outcomes remain based on Session state when History persistence fails;
  History links are added only when available.
- Return array and scalar responses from in-call HTTP tools with `return_raw_json` to the model instead of reporting the lookup as failed, including bounded response data in Google Live and modular pipeline continuations.

## [8.0.0] - 2026-12-06

### Fixed

- Recovery backup and restore accept Docker's content-only OCI archives that carry BuildKit provenance attestations; each attestation is bound to its subject manifest in the same index and every blob is still hashed.
- Prepare for 8.0: the Agents and settings check is advisory in 8.0.0 and no longer blocks recording or the upgrade; `agent prepare-8` creates `data/upgrade-prep` so CLI-first recovery backups publish their receipt.
- Recovery backup and restore recognize Docker socket activation only when the exact local listener is held by a verified dockerd process; unproven peers remain refused.

- Admin declares the application version as a literal so the shipped 7.7.7 Prepare screen and older CLI version readers can verify the selected 8.0 target.
- The CLI resolves alpha, beta and RC version references as Git tags, including references entered without the `v` prefix, while preserving branch references.
- Prepare for 8.0 reads the release readiness manifest from the selected target and shows the included account transition in the CLI and Admin UI: after upgrading, change the recovery administrator password when prompted, then create and sign in with a named administrator account.
- Support email redaction and Agent environment-reference checks handle malformed text with bounded scans to prevent CPU stalls.
- Updater transport and log-read failures retain the job stage, error class and remote host without exposing URL credentials, queries or paths.
- Kroko connection logs retain the endpoint scheme and host without exposing credentials, query values or path tokens.
- WhatsApp setup creates new service credential files with private permissions, refuses existing or symlinked files, and removes incomplete writes.
- Read-only Asterisk setup status omits secret-bearing configuration fingerprints while preserving internal ownership and rollback checks.
- Admin help validates repository documentation against the current checkout and preserves complete provider, model-source and release-note URLs.
- Release and recovery build helpers safely read the shared source version without executing application code, preserving identity generation for installations using imported version metadata.
- Clearing a nullable Agent greeting preserves its explicit null and operator ownership through legacy reconciliation. Call History searches retain operator note and metadata matches while decoding only spoken transcript text.
- Preserve transfer attempt identity and 8.0 lifecycle events while integrating 7.7.7 call recovery; operator transcript match indicators decode spoken text consistently with Call History search.
- AVA Bot verifies placed outbound calls against their complete history identity and keeps the conversation focused on the approved message without unsolicited service intake.
- AVA Bot explains outbound call quotation keys and can repair a rejected quotation format from the supplied operator details before preparing an approval card.
- AVA Bot binds delivered call-edit prompts to their chat message so field choices and Keep current wording controls work in chat.
- Chat-requested calls preserve the operator’s dialling prefix, leading zeros and plus, gather a complete greeting and message before review, and apply field-specific edits without losing the other approved details. Optional extra instructions are bounded, shown for approval and appended to the saved agent instructions. Operators can leave editing while keeping the current wording. Calls use the selected agent’s permitted in-call tools and proactively relay the approved message, with word-for-word delivery when requested; automatic before/after-call hooks and Agent inline HTTP tools remain off. Older call drafts require fresh review. Result cards report recorded answer/outcome evidence and unverified message speech instead of inferring delivery from transcript text; missing summaries do not block results.
- AVA Bot upgrades existing installations to the current turn and reply schema so requests, fallback replies and timeout recovery remain available after updating.
- Ask AVA describes approval cards without assigning the approver and reports operator-model failure classes at INFO without request or credential data.
- Admin UI pins a compatible telemetry dependency so fresh images can serve requests with default telemetry enabled.
- AVA Bot can review an authorized proposal whose generated reference resembles a bank identifier while preserving secret filtering and current review grants.
- Ask AVA includes the new operator-profile Luna model check from the real 36-fixture synthetic evaluation.
- Ask AVA uses an explicit operator-only reasoning profile for official OpenAI Luna and Sol, requires a matching model check before configuration proposals, and keeps read-only answers available during paired-component updates.
- AVA Bot removes exact echoes of Core permission wording and instructs first-question answers to omit unsolicited identity or capability preambles.
- AVA Bot carries proposal review grants and acknowledged privacy notices through chat, reconciles browser-approved changes before timeouts, and reports Core-verified outcomes once across retries and restarts.
- AVA Bot classifies each new request separately from answer context, freezes one permitted action class in Core, and keeps failed or unverifiable confirmations read-only.
- AVA Bot preserves complete Home alert and agent-health pages and directs oversized Home overviews to Admin without returning partial totals.
- AVA Bot can page provider health, voice metadata and cost rosters while preserving complete provider records.
- AVA Bot can page call-stat breakdowns, agent and provider summaries, and latency stacks without losing rows or their source totals.
- AVA Bot keeps every item accessible when shortening call, agent and change lists, and can page note metadata and call filters.
- AVA Bot completes capability and data reads together, then shows Core’s exact permission wording once in a separate final reply block.
- AVA Bot sends ordinary call-history, memory and report questions to the assistant while keeping explicit commands and card replies available. Use /remember to save a personal note. Agent requests keep only status and timing in Activity, even with message text capture enabled.
- AVA Bot delivers a completed answer from its last allowed model round without falsely reporting exhausted steps, while preserving action verification and existing limits.
- AVA Bot preserves complete tool evidence during a turn and budgets model requests with tool schemas and response space.
- AVA Bot's request-safety assistant and Core fallback bind actions to the initial request, keep questions and all budget-final rounds read-only, lets you cancel pending requests and follow up without losing late cards, summarizes recent calls within a bounded read, and reports effective greetings, permissions and refusals in Core-verified words.
- AVA Bot can read a requested saved Agent greeting for administrators in direct chats and keeps outbound call references usable for follow-up questions.
- Temporary Slack reconnect errors no longer discard queued messages whose verified identity and permissions are unchanged.
- A failed optional connection-status display write no longer stops AVA Bot chat channels; private health checks remain required.
- AVA Bot keeps signed channel Health status when optional local diagnostics are missing, while still showing verified clock and signing pauses.
- Telegram shows typing during slow AVA Bot turns and stops after the turn or channel session ends.
- AVA Bot connection status and clock or signing recovery reasons remain visible with the shipped read-only package and its temporary filesystem.
- AVA Bot keeps conversation workers available when an individual event is abandoned, without acknowledging unfinished Telegram updates.
- AVA Bot reports restart refusals for approved calls through compatible read-only outcome cards, closes never-approved call cards silently, and shows recovery details when Retry is paused. Connection status verifies the Admin container belongs to the current checkout.
- AVA Bot handles Telegram chats concurrently while keeping unacknowledged updates bounded and acknowledging only handled updates in order. Recent messages delivered after a restart remain eligible under current authorization; older messages receive explicit guidance to send them again.
- AVA Bot status finds the standard host-networked Admin container and stays stable during simultaneous page refreshes. My Chat uses successful channel Health rather than package check-ins; Retry preserves packages paused for clock or signing recovery.
- AVA Bot distinguishes failed signing metadata from clock pauses in Admin, keeps package check-ins separate from successful channel Health, and avoids recreating an empty assistant directory during repeated erase cleanup. Refresh outages retry only proven-unsent messages; ambiguous acceptance is reported without replay.
- AVA Bot again requires fresh review for approved calls not yet claimed when its channel restarts. Clock recovery reports a bounded pause in Admin, supports safe signing-metadata repair, and bounds obsolete approval provenance without discarding live work or applied results.
- AVA Bot closes stale chat approval waits on removal and channel restarts, including when a removal notice cannot be sent. Cards waiting for approval when you update are closed; ask again. Pending proposals stay pending in Admin, and approved actions keep their recovery rules.
- Unticking a transfer, calendar, Calendly or voicemail tool on an agent removes that tool's saved access scope, so ticking it again starts from the inherited default instead of a stale selection. Transfer destination names with spaces are accepted for chat-requested calls, as on the Tools page.
- AVA Bot offers Retry after a failed optional-package refresh even when the previous package remains online, while keeping an intentionally off agent lane unchanged.
- Opening an existing Admin SQLite store preserves concurrent writer locks while retaining private file permissions and refusing non-regular database paths.
- AVA Bot no longer risks a busy loop while finishing its assistant storage work during a restart.
- Restarting AVA Bot keeps an in-progress agent turn and its pending replies recoverable, so it resumes after the restart instead of waiting for the turn deadline; an explicit cancel, revocation or timeout still ends the turn.

- `scripts/agent-evals-live.sh` entered the Admin container as root, so a live run could not sign engine requests and every scenario failed; it now runs as the Admin app user.
- After an approved service restart, the agent's verification could never pass: Core compared its catalog health read under the wrong name and shape, reported an inconclusive check as a failure, and had no way to see Admin's own restart. Verification now reads the catalog shape, keeps "inconclusive" distinct, and uses Core's own observation for Admin.
- After an approved action ran, the agent's verification round was rejected by the engine because its history cited the action tool that the round no longer offers; the verdict then came back "couldn't confirm". The engine now validates historical tool calls against its tool allowlist.
- An approved Admin restart from chat always ended as "AVA cannot confirm whether this action happened": the readiness check probed port 8000 instead of the port the Admin server listens on.
- AVA Bot stopped delivering replies, call cards and card updates after Core restarted while someone was writing to it; delivery polling now resumes on its own.
- Restart requests from chat were always refused ("cannot identify a running service") because the Docker lookup used the SDK client as a context manager, which the pinned SDK does not support; the Admin restart identity check had the same bug.
- AVA agent actions from chat: a confirmation card the agent prepares after the chat stopped waiting now appears with your next message (any message), and approving it still works; the message that brought it is answered after the card. A card nobody answers now tells the agent it expired, so the reply says "The approval card expired, so nothing changed. Ask again and I'll prepare a new one." instead of a generic timeout. Asking the agent to undo a change points to the Undo button on the original change card (the agent is told so, instead of "an approver is needed"). The verification reply names what it checked in plain words ("I checked the system's health.") and no longer repeats Core's verdict word. The evaluation suite adds the `action-approve-verified`, `action-declined`, `action-expired`, `action-undo` and `action-late-card` scenarios, and Core tests cover all eight chat action flows end to end.
- AVA Bot chat actions reporting: AVA Bot → People shows, for each linked chat, the actions that person can propose right now (from their account permissions and the Tools switches), and the AVA agent lists as "switched off" only actions held off by their switch or by All chat actions; Undo (on, but offered only right after a change) and an action at its daily limit are no longer reported as switched off. A test covers a relinked administrator keeping the same actions.
- AVA agent call ids: a value pasted from a call card (the one after `/call open`) now reads that call in the chat the card was sent to, in call details, stages, logs, log searches and the call catalog reads. A value that is not a call id is reported as not found (or a bad filter), never as a permission refusal, and the agent says "that doesn't look like a call id" and reads the latest call it knows instead. A new topic's recent exchanges now include the last call cards or digests with their call ids, so "that call" after a card finds it. The evaluation suite adds the `card-token-question` scenario.
- One "today" for AVA Bot and the AVA agent: the first chat message's "Today so far" line, call counts for today or yesterday, and the agent's call queries now all use the business profile's time zone, or the server's time zone when none is set (never bare UTC), so they no longer disagree near midnight. The agent notes "server time" when no business time zone is set.
- Call history: the call details header shows the Asterisk call ID again, with a copy button, so a call can be matched to logs and troubleshooting.
- Call history: the call details tabs (Transcript, Details, Timeline) stay visible when the Details tab is open; the tab strip no longer collapses when the tab content is taller than the dialog.

- Agent imports and other agent reads no longer fail with a missing-table error when they run while the agents store is first being created; the new store reads as empty until it is ready.
- Saving one Dashboard card period no longer drops the account's other remembered card choices on the server.

- Dashboard response latency help and its visible definition now use the API definition, including historical per-call timing samples.

- Providers use the shared call periods, Dashboard quality shows measured median duration, legacy settings links preserve query and section destinations after lazy loading, obsolete compatibility views are removed, and empty or undefined tooltip help is rejected.

- AVA Bot now explains approximate license grace deadlines without hiding offline status, keeps phone-line deep links responsive within the page, and avoids repeating connection status in its header.

- Audio transport status now keeps unavailable probes and version gates explicit, with the restart notice below its header and status cards and focused coverage for transport-status counts.

- Provider tabs now say “Modular providers,” and pipeline cards show a visible Edit action while retaining their existing behavior.

- Knowledge summary counts and saved test measurements now appear with accurate empty-state help; Recovery preserves private-backup guidance and index rebuild controls are covered by focused tests.

- Messaging connection tests now use reserved fictional phone numbers.

- Call details now explain every overview metric and combine recorded errors into the outcome reason; history test callers use reserved synthetic numbers.

- Agent quality summary tooltips now use valid block markup, avoiding paragraph nesting warnings while retaining the same metrics and controls.

- Credential captions now target only their password editors, with distinct action and editor IDs that preserve masked Add/Replace and save behavior.

- Transfer-scope privacy tests now check routing fields independently of opaque request IDs, retaining destination restrictions and invocation limits.

- AVA Bot clearly labels installations with no channel configured; integration tests preserve routed settings, deletion guards, read-only permissions and shared form controls.

- Agent Defaults now keeps fallback greeting and prompt editable even when no agents inherit them, saves those edits without dropping unused fallback keys, and shows one usage line per field; agent filters share one desktop toolbar row.

- Call scheduling omits the unsupported retries-exhausted figure, explains projected finish using the last-hour observed pace, and removes obsolete scheduling/VICIdial tooltip exceptions after auditing the retained controls.

- Call history keeps all-time bucket bars within their card while retaining keyboard-accessible bucket help, and labels hang-up ownership and median exchanges accurately. The Tools route regression uses a named hook-owning test component.

- Restart confirmations explain which calls the calls-in-progress figure includes.

- Settings drafts can explicitly preserve URL tab and section navigation without bypassing resource, query, unload or save guards; provider and pipeline editors opt in. Shared settings pages support workflow-specific description copy.

- Upgrade verification now clears call-history filters, selects All time, and compares the current unfiltered footer total with the saved database count.

- CI test environments now combine the complete declared root and Admin requirements with explicit root pin precedence. DOCX preview pins the compatible XML parser and tests a complete Word package. Recovery help requires a corrected release helper; release checks allow its verified-tag placeholder only with unreleased changes and require the actual tag when cutting a release.

- Optional bot compatibility tests retain real scheduler and Core delivery coverage through an offline JSON process boundary, with the required component license headers.

- Conversation completion and dialplan transfers retain attempt-scoped call stages and owner-fenced history. Unverified targets remain unattempted, and immediate transfers preserve their original action correlation. Delayed hangup evidence updates its original conversation row without changing a later conversation on the same PBX channel.

- Linux rollback lifecycle fixtures explicitly bind the CLI protocol and verify Compose selectors and engine identity without installing a host CLI. Preflight and selector refusals retain source and pending state.

- Dashboard loads call summaries independently from Agent configuration checks, so a slow or failed Agent check no longer hides available history. Configuration reads use compiled safe YAML parsing when available and reuse validated data until either file changes, while preserving strict errors and independent caller copies.

- Dashboard and setup status avoid redundant configuration reads and validation while preserving YAML errors, local override deletions, and immediate visibility of edits.
- Update submissions show confirmed ownership refusals directly instead of treating them as an uncertain runner launch, preserving the recovery notice and unrelated in-progress jobs. Failed-build retries retain only the exact ownership diagnostic; unrelated retry errors keep their existing guidance.

- Update recovery refuses shared files and unsafe ownership links before changing that repair phase. Updates and the upgrade guide explain host recovery for older rootful Docker installations whose files belong to a normal user.

- Update status checks no longer report binary files with unchanged contents as modified after timestamp-only changes.
- Update status checks run Git as the checkout owner and preserve the index while reading local changes and fetching release tags, preventing privileged metadata writes from blocking the next Web update preview.
- Update checks consider only stable release tags in the exact `vX.Y.Z` form and pass tag and commit values to helper commands as quoted data.

- Dashboard keeps valid Agent slugs visible, resolves legacy pipeline role aliases through their configured base providers, and treats credential files outside Admin's view as unknown. Essential call history remains available when optional response-time measurements reach their separate deadline.
- Live-status freshness follows the server's declared polling cadence; hidden tabs pause their clocks and fallback polling, and map geometry avoids rebuilding every second. Runtime maps recognize Ollama pipeline adapters, and pre-call enrichment preserves an already captured route until actual selection begins.
- Dashboard restores connection and Docker recovery guidance and shows only required Local AI models. Plain labels distinguish unidentified routes and removed configuration, while recent calls show local times and unknown callers clearly.
- Overview distinguishes loading, forbidden and failed reads and retains its cards while changing the arrivals window. Followed calls announce their end visibly, Show all returns focus to the map, and the call picker dismisses on scroll.
- AVA Bot states now include setup and recovery guidance, link to AVA Bot, and direct approval responses to the linked chat. A numeric pending-approval count remains deferred because no agreed scoped count exists; no count is invented or exposed through a new API.

- Dashboard background refreshes reuse pending requests, active-call counts become unavailable after failed refreshes, and malformed health observations report errors without losing other component updates.
- Root CI tests now resolve their Admin service imports with the repository-only Python path, including greeting observations and the opt-in PBX fixture.

- Answered inbound calls continue from session registration into media setup instead of being cleaned up by an obsolete answer-bookkeeping reference.
- Home shows independent loading, timeout and last-received metric states, with retry and refresh when returning to the page. Status readers share in-flight probes, publish completed components promptly and refresh stale session samples; each application event loop owns and shuts down its own probe tasks. Repeated health checks reuse unchanged configuration reads and move parsing off the request loop.

- Home keeps the engine recovery warning visible when AVA cannot verify the installation. Recovery commands ignore the operator’s Compose orphan-removal and environment-file settings. Inspection guidance identifies which Docker daemon can be checked safely.

- Backup resume and restore back-out protect Docker children from repeated terminal signals even when those programs reset their signal handlers. Cleanup timeouts stop the isolated child group; ordinary commands remain interruptible, and cancelling a restored-state check is reported accurately.

- Admin and CLI now agree on verified default environment files for existing Compose stacks. Missing environment evidence and world-writable configuration refuse before dispatch; fresh installations retain standard file discovery and supported GPU boolean values.

- Home recovery guidance, recoverable service refusals and standalone restore now share one host-command formatter. Commands clear ambient Docker and Compose selectors, pin the verified host Unix socket and ordered configuration files, and target only the selected service; unverified bindings offer inspection instead.

- Home alerts administrators while the engine is running on a temporary recovery configuration. It shows how to return to the saved configuration and clears the notice once the engine is back on it.

- If Admin recovered the engine using a temporary environment override, whole-install restore explains how to return the idle engine to its verified saved configuration and retry the preview.

- A backup interrupted before service resumption can be retried after equivalent containers have been recreated, with explicit selection of the verified recovery record. Backup and restore previews explain which services will stay stopped, what an absent optional image means, and how to maintain the terminal session.

- Backup resume and restore back-out protect their Docker subprocesses against a second terminal interrupt. If back-out cannot be verified, the restore reports how to retry it from the saved recovery record.

- The setup wizard and service settings pages show the reason for a refused restart and how to inspect the service. Upgrading a standard installation also handles older containers that record the default environment file implicitly alongside newer containers that name it explicitly.

- Start, Stop and Restart All use the GPU settings from the selected environment files. When a recreation fails, Admin reports whether the previous image returned and supplies a read-only inspection command and steps for reviewing saved settings.

- CLI setup and build retries honor the selected Compose project, including ordered environment files and safe files in subdirectories. Setup explains when its default environment file differs from the one the installation uses, before saving credentials.

- Updates and rollback use the installation’s recorded Compose project for service discovery, builds and restarts. Rollback checks the identified engine for active calls before switching code and again after the build. If AVA cannot identify the engine or confirm call state, it stops and explains what to inspect.

- The 7.x recovery tools now check whether a backup can actually restore the installation before certifying it. They track interrupted restores, protect the original services during a terminal disconnect, and report where to find the recovery record if a step fails.

- Admin, setup and model changes preserve the running installation’s Compose files and environment. If a replacement fails readiness, the UI reports whether the previous image came back and shows the matching host command. PBX setup can put the prior environment back after the engine stops when it can verify the original installation.

- CLI updates and service repairs reuse the installation’s Compose project, ordered configuration files and environment files for builds and service changes. Conflicting installation records stop the operation before dispatch.

- A fresh backup after returning to 7.x recognizes a newer service that the verified restore deliberately left stopped. The preview lists that service separately from the services it will copy and resume.

- A service recreation uses the running container’s recorded Compose files for recovery. If the replacement fails its health check, custom networks and storage remain part of the recovery command. AVA reports a changed or missing file before it can repeat the replacement with a different configuration.

- The migration guide explains how to verify the restored 7.x engine image when a custom Compose file controls its network or storage.

- Checking Home for a completed call creates the completion record only after AVA finds a successful call.

- The FreePBX connector identifies unreadable certificates and explains where to check settings, how to look up ring-group members and why changes require manual confirmation in FreePBX.

- Assistant lookups retain Knowledge and read-only FreePBX tools together, including the restrictions on mixed requests and follow-up actions.

- CLI update plans preserve local filenames on older Git versions. Home now dates its upgrade checklist from a detected 7.x Agent database migration and hides completed tasks. Fresh or partly migrated 8.0 schemas do not start a new upgrade window.
- Unset protected credentials now offer **Add**, while saved credentials retain **Replace**. The setup wizard explains its provider recommendation and uses factual Google/OpenAI descriptions without competing setup-speed claims.

- Update previews now list the full names of edited files, including names with spaces and both paths of a staged rename.
- Integration checks cover the retired gateway credential, the current assistant tool set, and both services reporting the same call-history database.
- Knowledge search results cannot authorize a change. When a request combines a lookup with a proposed change, AVA asks the operator to request the change separately.
- Local AI build checks now show available memory and the next steps. Stopped update runners point operators to their saved recovery point.
- Administrators can release a stalled **Starting** update after ten quiet minutes once AVA checks the exact job, Docker containers and both updater locks. Disk warnings identify which disk is short and give operator-controlled recovery steps.
- Engine pairing shows the same-host trust requirements, Compose and native ownership checks, and confirmed key-replacement steps at the point of repair.
- Guided Asterisk setup and the handset audio check show numbered operator instructions shared with the setup manual.

- Home keeps the last PBX checklist observations visible for up to a minute while it refreshes an expired sample.

- Asterisk connection checks use verified setup and self-test results. Home refreshes those checks in the background, and the host CLI exits nonzero when a check fails. Self-test and human audio confirmation require the administrator’s own session. Asterisk also expires diagnostic media channels if the engine exits during testing.

- Guided Asterisk setup explains when a FreePBX-managed custom file has a different owner or group from the Asterisk account.

- The daily subscription sends one scheduled, neutral “Line not verified” notice per local day when fresh outgoing-line checks have never been observed working. Later exact-line verification uses the ordinary recovery hold and sends one check-passing notice, without claiming a historical outage or successful incoming calls. Disabled subscriptions do not replay an obsolete notice.

- Operator notices use installation-local time, plain check-specific opening/recovery guidance, and one bound summary for held closed episodes without replaying interleaved or later events. Alerts explains a never-seen-working outgoing line instead of issuing an all-clear. Direct administrators can name verified phone lines; scoped checks resolve current transfer/line aliases and ask when names are missing or ambiguous.

- Transfer follow-ups preserve the order of the recorded outcomes when a call contains multiple attempts.
- New installations enable all operator alert rules and schedule the daily check at 09:00 local time. Alerts follow the active agents’ transfer phones automatically unless an administrator selects specific phones. Local phone-system access remains a separate setting. Each threshold explains its default and unit.
- Asterisk monitoring now refreshes its extension and channel inventory while calls are active. A bounded event replay keeps overlapping channel changes, and lost connections or a full replay buffer still mark coverage unknown.
- Unanswered transfer attempts create one durable History follow-up, and existing callback requests retain their own work item. Historical notices resolve only from recorded follow-up completion, with the completing operator and time shown only through authorized, consented projection; retries and restarts do not repeat the event. Historical work stays in History and the digest instead of Home’s live alerts or the daily health gate.

- Small permitted engine/Admin clock differences no longer discard fresh signed PBX observations and prevent extension or queue alerts. Local receive-time anchoring preserves elapsed durations and alert holds, rejects out-of-order or stale samples, and checks daily freshness after awaited reads complete.


- Operators can enable technical Asterisk displays discovered from local help, request a bounded measurement in Ask AVA or linked direct chat, and explicitly ask for a verified excerpt using the shared technical-output toggle.

- Local PBX hangup reviews now show the observed connection state, age and masked caller. Every connected call whose time since answer is unverified requires the operator's exact risk confirmation before the ordinary approved card; changed evidence refuses execution. Ambiguous caller punctuation blocks only that target while preserving duplicate detection. Actions accept Asterisk 20 only with verified output shapes, give numbered Connection Check guidance and distinguish saved PBX files from unpublished FreePBX GUI edits.

- The AVA Bot Alerts tab shows verified phone lines and lets an authorized administrator name a line or restore its default name. The line list distinguishes the outgoing registration from incoming call reachability. Named administrators can open it from Home.
- Add a separate default-off dialplan application registration check with bounded aggregate counts or exact operator-selected status, without sharing native help or claiming call readiness.
- Administrators can opt into counts from reviewed bridge membership and technology displays. Counts cover displayed rows only, omit bridge/channel identities, and do not claim complete inventory or call health. Active membership reads recheck current configuration-read and call-read access before disclosure.

- The exact `pjsip show registrations` request works through the normal protected display reader and Ask AVA, using the existing registration switch and budget while returning only aggregate counts.

- The endpoint display keeps its call-read permission requirement visible on narrow screens and available to screen readers.

- Administrators can opt into PBX workload checks for current task queues and separate historical counters. Taskprocessor subsystem alerts are reported only for the verified zero-alert layout; unfamiliar or positive layouts remain unknown.

- An explicitly selected active endpoint display reports reviewed one-channel Up/In use endpoint counts with current call-read permission. Caller, channel and dialplan fields stay private; older listing meanings remain unchanged. Static contacts no longer fail a reviewed listing solely because dynamic registration MaxContact is zero.

- Administrators can separately enable module inventory counts and exact module-file status checks. Substring or ambiguous matches remain unknown, names and descriptions stay out of results, and existing PJSIP module permission does not widen.

- When the assistant requests a named PBX display, it asks for the exact target if the operator has not supplied its name.

- Operations explains where to configure plain Asterisk. In Alerts, the shared queue and transfer wait threshold is labelled in seconds, and unsaved edits are retained when a tab change is cancelled.

- PJSIP display counts distinguish endpoints marked Not in use and contacts marked NonQual, Avail or Unavail without inferring registration, carrier service or call health. An opt-in listing schema preserves older API meanings, with aggregate browser fallback for older servers.

- Administrators can opt into local Asterisk media inventory counts for codec rows, channel drivers and file/image formats. The version group also reports PJPROJECT; these observations do not establish configured codecs or working media.
- Authorized operators can request counts for one named Asterisk queue from the status checks or direct assistant.
- Linked administrators can check an alerted phone registration and view active Agents’ effective routes to a still-selected offline endpoint. Routing identifiers require their own sharing notice; pending details are rechecked before delivery, with safe text for older bots. These reads do not infer missed calls or failed transfers.

- Asterisk status checks can report the installed version, uptime in seconds, and current and processed call counts with optional uptime. Administrators can enable the version check separately.
- Caller-wait notices can privately show caller ID, the observed duration and reason to currently authorized linked administrators after the chat disclosure. Pending details are withheld if the live call, ownership or visibility changes before the send check.

- Core and the bot negotiate supported operator-alert buttons. Older peers receive text rather than unsupported controls, preserving existing API version compatibility.

- Linked administrators can optionally review a named-channel hangup or an explicit queue-interface pause/unpause. Both begin disabled, bind the reviewed target and check the resulting state without automatically retrying an uncertain request.

- Linked administrators can review an optional local dialplan reload, PJSIP reload or endpoint qualify. Each operation starts disabled and reports the evidence available after dispatch.

- A linked administrator can open caller details from callback and unanswered-transfer notices. AVA checks the current record and sharing permission before sending the details.

- Local Asterisk checks can also summarize queue, endpoint and contact listings. The new groups begin disabled on existing installations and use the shared settings switches.

- Administrators can enable local Asterisk uptime, channel-count and PJSIP module checks in Asterisk settings or AVA Bot Operations. Authorized direct chats share the same controls.

- Chat alerts now include the measured wait, registration outage duration, or call counts recorded at the time of the alert. Delayed notices retain their original measurements.

- Caller-wait alerts now cover AVA-owned ringing transfers, calls awaiting handoff, and selected live-agent destinations with a confirmed availability problem.

- Administrators can schedule a daily health notice. AVA sends it once per local date when the monitored checks have fresh positive evidence and no unresolved warnings or critical alerts.

- An open call-failure notice can offer its recipient a backup-engine or restart review. Each button opens the existing confirmation flow for the affected agent or AI engine.

- Linked administrators can receive and mute operator alerts in direct chat. Delivery respects quiet hours and records each episode transition before sending.

- Host preflight verifies local Asterisk socket access. In apply mode it can restore the owner write bit on a verified local socket and report the result.

- Unusual activity can compare ordinary calls saved in a closed hour with the same local hour on prior days. New installs begin collecting their own baseline.

- Agents can capture caller-requested callbacks in shared Call History notes. Completing the agent-originated request resolves its alert.

- Asterisk setup reports which local socket identity answered and gives recovery steps when it cannot verify access.

- Administrators can enable repeat-caller alerts. AVA counts distinct saved ordinary calls and keeps phone numbers out of alert history.

- Administrators can choose alert types, transfer extensions and thresholds under AVA Bot → Alerts. The page also controls whether AVA can read local Asterisk registrations. Saved settings apply to running checks.
- AVA can monitor outbound registrations on a local Asterisk once per minute. A loss of registration on a previously registered line opens an alert. A missing observation or a stopped registration leaves the outcome unknown.
- Home flags an attended transfer when Asterisk releases the destination leg before answer or its dial deadline expires. Multiple attempts on one call retain their separate outcomes.
- Home tracks alert episodes for observed queue waits, configured extensions going offline, confirmed call-stage failures and agent-recorded callback requests. An observation gap leaves an existing episode open.
- Ask AVA can report fresh outbound registration status to authorized operators when the local check is enabled, even if endpoint observation is unavailable.
- A local Asterisk helper can read outbound PJSIP registration status when enabled. Only registration status and opaque identifiers leave the helper.
- Ask AVA can check observed endpoint availability, live channel counts and queue waits. Group chats with counts-only access receive a health indicator.
- AVA can observe endpoint availability and queue entries through its Asterisk connection. After a connection gap it reports what it can verify, including when a caller’s waiting time is unknown.

- Linked administrators can enable reviewed chat actions for service restarts, backup-engine switches, agent availability and outbound calls. Each confirmation rechecks current permissions and the exact draft. Long call instructions can be reviewed page by page in chat or in full on the Calling page. Web and chat approvals share one dispatch and one quota charge.
- AVA Bot now provides backup-engine settings, calling hours, suppression and account limits, recent call outcomes, and a full draft review for the originating operator in the Admin UI.
- Proposal reviews can show the operator’s quoted wording alongside the proposed change. Editing the proposal invalidates its earlier evidence and approval proof.
- The engine can originate a single approved outbound attempt through Asterisk. It verifies the answered leg, applies the reviewed instructions and tool scope to that call, and reconciles uncertain outcomes against channel and history evidence.
- Added a durable outbound call draft and attempt store. It binds approved wording to the selected agent, enforces calling hours, suppression and per-account limits, and prevents reissuing a claimed attempt after a restart.
- Operators can shorten or translate a named Agent greeting or prompt without typing its replacement. AVA reads only the named current text, isolates the rewrite from other context and tools, and checks the field is still current before saving a draft for human approval. These drafts use the same reviewed proposal writer as other agent edits.
- Operators can ask for changes in their own words in Ask AVA and direct chat. AVA prepares the draft or confirmation card from the operator’s typed messages and asks for missing details. Personal notes, business profiles, call content and previous bot replies can inform discussion without supplying a change’s target or values.
- Linked operators can request a proposal confirmation card. AVA Bot → Operations shows approval permissions, risks and daily usage. Administrators can suspend chat actions, including Undo, while web Change History remains available. Master switch changes appear on Home and in Change History.
- Operators can save flight, room and parts references in chat notes. AVA checks IBAN check digits and recognizes labeled Social Security numbers.
- My Chat and AVA Bot → People let operators view and delete their own notes. Administrators can customize AVA’s name, tone and business details under AVA Bot → Profile, preview the greeting, and undo edits from Change History.
- Linked chats resolve prior calls under current grants, including follow-up counts for yesterday. Core remembers a call card after its native delivery is confirmed. The assistant uses explicitly saved notes and business context with separate authorization for changes.
- Core keeps up to ten recent operator chat exchanges and private, explicitly saved notes. Idle conversations expire after 24 hours. Access changes discard affected history, and unlinking the last chat or deleting the account removes personal notes. The private Admin volume backup includes this state.
- Call cards summarize the redacted conversation with the configured assistant. Separate outcome and tool-warning lines keep a handled call out of the failed-call digest when an optional tool fails. Prices and times keep their original notation when links are removed. Missing call details include a next step.
- Call History records who completed a follow-up and when. Chat accepts extra spaces between note command words and preserves the text of the note.
- Call cards identify a greeting interrupted by a remote release when Asterisk observed the greeting playing and then failing on the same caller channel.
- High-volume call feeds now group exact call lists by recipient and pace delivery across each channel. Operators can reopen an unconfirmed update from their direct chat for seven days.
- Call cards open transcripts, recordings and notes from the linked direct chat. The bot explains chat-provider storage before sharing call content and confirms that the current account may receive each reply.
- Authorized call-feed recipients can read bounded transcript pages and a call overview, receive a small WAV in private Telegram, or listen through an expiring recording link bound to their AVA login.
- Call History now distinguishes notes, follow-ups and call-back requests. Operators can record a callback number and a due time. The call digest counts open requests by type without including numbers or note text. Existing notes and completion states are preserved.
- Call History retains the destination of a confirmed blind transfer. The call feed distinguishes a transfer request from a PBX-confirmed handoff or an observed answer.
- The call feed sends a daily digest at the linked operator’s chosen time. It reports outcomes, the busiest hour and open follow-ups. Calls during quiet hours appear in the digest.
- Linked administrators can receive a scoped call card through the existing signed chat delivery scheduler. Call details are projected again just before sending.
- Call feed cards show the recorded outcome, local time, agent, and duration. Caller details and optional model-selected topic summaries follow the linked chat’s permissions. Missed-call filters read the recorded verdict without loading caller identity or transcript columns.
- Operators with call content access can add notes and track follow-ups on ordinary calls. Authors and named administrators can edit notes, and call retention removes them with the parent record.
- Call History now retains a durable feed reference for each new completed ordinary call. Calls ending in the same second remain individually available to the feed.
- Call History shows operator notes on each call. Named accounts with call-content access can add notes, track open follow-ups and edit notes Core permits. Conflicting edits keep the local draft for comparison. Internal Call AVA records omit notes. Calls with 100 notes explain how to edit an existing note. Storage errors point to the shared call history connection in System.
- The operator call feed stores a separate level, digest time and quiet-hours choice for each linked administrator. The /feed command explains and updates those choices.
- The System connection list checks whether Admin and the engine can read the same mounted call history database. It identifies missing or mismatched stores without creating files or reading call records.
- Linked chats can answer Calls today, Live calls and System status without an assistant model. Greetings list those options, and daily counts accept ordinary punctuation. Replies explain where operators can check a failed history or engine connection.
- Administrators can control chat approval on the AVA Bot page, make an exact proposal available to their own linked direct chat, and review chat revisions and Undo from Home.
- Added installation-wide chat approval settings and durable Home notifications for revisions applied or undone from chat.
- AVA Bot now shows dated, numbered instructions beside Slack, WhatsApp, group, account linking and license controls, using the same steps as the operator guide.
- Home shows when WhatsApp is holding a report for a customer reply or an approved template, and resolves the alert when delivery can resume.
- Telegram setup now walks operators from verified BotFather through account linking and a confirmed test reply, using the same instructions as the operator manual.
- Linked administrators can review an exact configuration diff in a direct chat, apply its confirmed card once, and undo the resulting revision. Activity records the decision and other subscribed administrators receive a revision alert.
- Linked operators can subscribe to filtered after-call posts and quiet-hour alerts from chat. Deliveries group call bursts, check the recipient’s current permissions and use configured model highlights only for eligible scheduled reports.
- Operators can host a dedicated linked-device WhatsApp instance with the optional Compose profile and select it in AVA Bot Channels.
- Added private, expiring records that bind chat approval cards to the linked administrator, installation, conversation and confirmed native message.
- Named operators can schedule their own chat reports in My Chat, view held or uncertain outcomes, update a schedule and request an immediate delivery.
- Scheduled WhatsApp Cloud reports use each linked customer’s verified 24-hour reply window. Outside it, AVA holds the report or sends a configured static notice, then waits for a reply before delivering report content.
- Telegram, Slack and WhatsApp can now run together with independent verified connections and report workers. Turning one off stops its work and preserves the others.
- Operators can schedule weekday call reports for a linked account or an approved group. Core checks grants at send time, coalesces missed occurrences and records ambiguous sends for review.
- The Channels tab shows Slack permissions, WhatsApp setup and QR pairing, Cloud verification status, and installation-specific Slack group approvals.
- AVA Bot can verify installation-specific extensions with the offline issuer’s public key.
- Added a WhatsApp direct-message adapter for Evolution API 2.3.8. Linked-device mode supports QR pairing and numbered contact choices. Official Cloud mode waits for a verified inbound message and has only been exercised with synthetic services.
- Administrators can configure Slack and WhatsApp independently. The paired service receives only the enabled channels it requests. Changes preserve Telegram links, and WhatsApp linked-device pairing requires explicit acknowledgement from the administrator.
- AVA Bot supports Slack direct messages and mentions over Socket Mode. Replies retain their thread, and proactive direct messages require the additional Slack permission.
- AVA Bot verifies the Telegram bot ID on connection and obtains fresh delivery approval from Core before sending protected replies. Replacing a bot requires new chat links.
- Administrators can manage Telegram group audiences, reconnect a configured channel, and retry installation of the optional bot package when it is offline.
- After a verified first call, administrators can link Telegram in the wizard and confirm a delivered test reply. Home includes a separately dismissible chat setup card and an optional checklist item.
- The AVA Bot page provides Telegram setup, linked people, activity and license status. Operators can open the verified Telegram bot directly from their linking code.
- The paired local bot can read enabled adapter settings and report health. Administrators see credential presence and can verify a chat reply was delivered to their own account.
- AVA Bot polls the paired local Core for enabled Telegram settings. It starts the install-bound trial after a verified channel connection, forwards linked chats and contact selections, and records successful deliveries.
- The Telegram adapter uses outbound long polling, direct messages and message-bound inline buttons. Core checks group access for every delivery.
- Linked chat users can look up a name from call history and outbound leads, then confirm their choice on a private contact card. The model receives opaque choices and source metadata.
- Install and update the optional AVA Bot separately from Core. Its idle process has its own signing state and bridge address, and the installer can retry an unavailable image.
- Chat records a bounded activity outcome for each handled message and answers the daily call count directly from authorized history. Revoked links and group access withhold the reply.
- Call statistics support the local calendar day and distinguish confirmed caller answers from calls with unknown answer status.
- The optional chat bot verifies install-bound, signed license keys offline and tracks 30-day trial and seven-day grace boundaries.
- Administrators can review chat activity in Change History. Message text capture is off by default, and disabling it removes previously captured text.
- Named operators can link their own chat accounts from My chat, see existing links and confirm removal. Linking codes expire after ten minutes.
- Named operators can issue single-use chat linking codes and remove their links. Administrators can manage group audiences and revoke links.
- AVA Bot has a separately licensed channel interface, an offline development adapter and shared delivery and reconnect tests.
- HTTP tool editors now show how to configure a protected external receiver, preview synthetic data and confirm an explicitly sent test at the destination.

- The MCP access panel and Help include a numbered desktop-client setup, private token storage and a read-only connection check.

- Browser audio and Call AVA now include dated steps for a secure microphone test or a protected internal handset test alongside the controls and in Help.

- The copyable MCP client URL uses the shared accessible form control in Settings.

- MCP clients connect at `/api/v1/mcp`. Users & Roles shows the full URL to copy. The existing `/mcp` settings page opens directly and survives a refresh with protocol access enabled or disabled.
- Home call trends, latency by stack and the first-call checklist use customer calls when reporting activity or proving a provider route.
- Browser audio tests retain up to one minute of queued replies and notify the operator when new audio exceeds that limit.
- Call statistics and failure-stage counts exclude internal Call AVA attempts. Those attempts remain available in Call History.
- Administrators can review and install a dedicated Call AVA extension alongside an ordinary Agent extension. Asterisk settings verifies the loaded route and offers a manual dialplan for plain or remote PBXs.
- System → Asterisk now shows Call AVA reachability, voice route, PIN, allowed extensions, pairing and lockout controls, including the restriction on hosted Agents that run their own tools.
- Browser audio tests negotiate PCM with hosted adapters and pace playback when a provider sends a complete utterance at once. The selected Agent persona and local interruption state stay scoped to the test.
- Call AVA grants access to four audited phone reads for system health, active calls, call outcomes and recorded stage failures.
- Administrators can configure Call AVA and rotate its private per-installation PIN. Viewers see whether a PIN is set, and changes appear in history without the credential.
- Administrators can talk to a saved or draft Agent from its existing test modal over a same-origin audio WebSocket. The modal shows microphone level, elapsed time, timing and simulated actions.
- Administrators can preview and assign an optional internal test extension to an active Agent. Setup checks the loaded dialplan for collisions, preserves the extension on repeat setup and can remove it through the same reviewed workflow.
- Asterisk setup undo removes unchanged setup credentials, preserves later operator edits and reports when previous values were replaced.
- Add a local Asterisk route and audio self-test for active Agents, with a separate administrator confirmation of two-way audio. The diagnostic checks the loaded routes and idle state before originating, and reports route, returned audio and cleanup independently.
- The wizard and Asterisk page share a consent-based setup panel with guided instructions, verified progress, journal recovery and ownership-bound undo. Route, test audio and human two-way audio confirmation have separate results. Configuration viewers can read the connection checks.
- Administrators can reopen the verified recovery file list and instructions after refreshing the Asterisk page.
- The host CLI can inspect, apply, and undo managed Asterisk setup with the same confirmation and recovery checks as Admin.
- Admin shows guided configuration, managed targets, and interrupted setup. Applying, recovering, or undoing a reviewed change requires an administrator session.
- Record managed PBX paths, file hashes and masked configuration in Change History, link reversal to Asterisk setup, and exclude private rollback files from downloads.
- PBX diagnostics can verify the selected agent route and a returned audio marker over AudioSocket or supported RTP. The preview identifies removed agent routes before application.
- Preview managed PBX configuration changes, preserve operator edits for explicit confirmation, and mask credentials before displaying the plan.
- The isolated helper identifies Asterisk configuration through its control socket, reports expected permissions, checks effective access after consent, and restores approved blocks using privately journalled pre-images.
- Administrators can review two specific recorded failures in a fresh assistant request. The assistant sees the affected setting and its current values before proposing a change, and each proposal still requires approval.
- Agent creation proposals show and bind activation and default routing before approval. Revisions record their editor, reject unchanged edits and preserve accepted decisions through expiration.
- Show the field-level diff and apply advice in Ask, with revision-bound decisions and links to Undo after approval.
- Review and edit a described agent before creation, or start from a manual template and test the draft.
- Allow an authorized administrator to request an agent or settings draft from a qualified model and inspect each proposed field.
- Export a portable agent file and preview its configuration before importing it as a new inactive agent.
- Open a keyboard-accessible typed agent test from the editor or agent list and inspect proposed tool actions.
- Test agent replies and preview tool requests with a bounded text-only turn from the configured provider.
- Add an administrator-run check with a disclosed provider request budget, private per-model results, and an evaluation gate for assistant proposals.
- API tokens with an MCP grant can use approved read tools over stateless HTTP. MCP and the read API now share token limits and bounded, value-free access records.
- Administrators can enable or disable read-only MCP access from API tokens. Changes persist with an actor and timestamp in change history.
- Document agent text ownership, conditional inheritance and rollback, and update operator-facing links to relocated reference material.
- Show route-dependent agent text before adoption, keep inherited legacy settings editable where used, and put provider keys, ARI access and agent inactivity settings at their editing locations.
- Expose agent text usage to administrators, retain hidden YAML values on structured saves, and apply first-install wizard text to starter agents.
- Track greeting and prompt ownership independently, preserve per-route inheritance where migration would change a call, and report shadowed settings.
- The A2A and MCP client settings include remote-service setup and discovery guidance, with a read-only first test and service-specific recovery steps.

- The calendar tool editors now guide Google Calendar sharing, Microsoft Entra device sign-in and Calendly token setup through a read-only access check and an optional test booking.

- Pushover and both email tools include setup steps for recipient keys, SMTP relays and Resend sender domains. Each guide explains how to verify delivery with a designated recipient. Existing mail configurations now display their environment selector or the engine’s Resend default.

- Modular speech and local server fields now show service-specific credential instructions, including CAMB AI, Google Cloud Text-to-Speech and the shared Local AI Server token.

- Modular provider settings explain how to obtain credentials for DeepSeek, Telnyx, MiniMax, Google Cloud speech and operator-managed inference endpoints. Setup follows the configured endpoint even when an instance is renamed.

- Vertex AI, Azure Speech, Fish Audio, Kroko Cloud and remote Kokoro now have credential and region or endpoint setup instructions at their operator controls.

- Setup and credential forms include the provider console steps, protected storage choices and access checks for OpenAI, Groq, Deepgram, Google Gemini, ElevenLabs and xAI.

- Raw YAML now includes a numbered configuration backup and restore guide with offline archive review, account recovery and post-import checks.

- Home offers recovery controls after a ten-second health timeout, retries on demand and shows a visible keyboard focus outline on Live System Topology.
- Ask AVA opens from the header and preserves questions entered through search. Viewer Home and topology tests cover the exact read-only requests.
- Changing the incoming-call pipeline stages the selection until Save Changes and checks for an intervening edit before writing.
- Home brings active alerts, call trends, agent health, recent calls and a live setup checklist into one view. Provider readiness uses fresh validation evidence, and missing observations remain visible. The existing topology view is still available.
- Update the Admin navigation for desktop, keyboard and mobile use while preserving existing routes. The command palette offers the assistant alongside matching pages.
- Track recurring Home alerts as distinct episodes and share them with the system health API. An unavailable status source keeps an incident open until a later observation confirms recovery.
- Add a shared settings save bar with unsaved-change confirmation, keyboard shortcuts, revision links and per-service apply advice.
- Add session-scoped Admin page queries with request deduplication, stale-data recovery and invalidation when the signed-in user or grants change.
- Add shared keyboard-accessible form, navigation and table components with accessibility checks in both themes.
- Add contrast-tested brand, surface and status colors for light and dark themes.
- Operators can explain a call when the assistant is off, its quota is exhausted or its ledger is unavailable. Stage observations retain their call-relative times in model requests.
- Password-confirmed credential backups can restore named accounts and scoped API tokens in one recoverable import. Restoring access ends prior named sessions, issues fresh service credentials and records grouped changes.
- Add viewer navigation, read-only call inspection and Ask AVA. Operators can see the evidence and limitations behind a call explanation when a model is unavailable.
- Add a versioned, read-only API with scoped call and configuration endpoints, capability-filtered OpenAPI and a generated integration guide.
- Administrators can issue, rotate by replacement, and revoke scoped API credentials in Users. Retrying a password reset preserves subsequent password changes.
- Add typed, read-only assistant tools for Agent inventory, health, effective runtime settings and revision history. Older engines and stale health readings return an explicit unavailable result.
- Add the read-tool HTTP adapter for authenticated assistant and gateway services and a contributor guide for registering and testing typed tools.
- Add a bounded, read-only call assistant with evidence links, a tool trace and a deterministic explanation when a model is unavailable.
- Add administrator management of named operators and explicit grants, with durable audit records for account and password changes.
- Add explicit route policies for administrators, capabilities, service identities and dedicated integration credentials.
- Named users can sign in, see their current capabilities and change their own passwords. Disabled accounts and old sessions after a password reset are refused on the next request. Existing recovery sessions remain compatible.
- Add a private SQLite store for named operator accounts, explicit capability grants and revocable sessions. The existing recovery administrator stays in the host credentials file.
- Add read tools for call stages, history, active sessions, comparisons, statistics, latency and scoped logs.
- Add a bounded assistant text-completion endpoint and authenticated reads of selected running voice settings on the engine health server.
- Add a typed registry for read-only assistant tools, with capability checks, response bounds and credential redaction.
- Verify recovery after an hour-long reporting outage with new calls, a post-call update and redacted remote rows.
- Verify that two operators can undo separate agent fields and see who made a conflicting edit.
- Extend the configuration write-path checks to direct imports of the private file persistence helpers.
- Undo changes from the history detail screen, see which revisions belong together, and inspect the conflicting fields when another edit intervenes.
- Restore individual configuration fields through authenticated Change History endpoints. Conflicts identify later edits, grouped agent updates reverse together, and secret changes explain why undo is unavailable.
- Preserve the distinction between an absent environment variable, a bare name, and an empty or quoted value when undoing a change.
- Check new Admin write paths in CI so direct YAML, environment and agent writes cannot silently bypass revision history.
- The configuration backup endpoints record imports and successful exports in Change History. Each imported file has its own revision.
- Journal agent changes, including default reassignment, starter agents and legacy imports. Change History recognizes engine migrations from content-free receipts.
- Record redacted environment revisions from setup, model management and settings. Failed rebuilds restore their settings while preserving concurrent edits.
- Record YAML saves and manual configuration edits, preserve override backups, and detect secret rotations with a keyed fingerprint kept on the host.
- Journal configuration writes before persistence and group related agent updates under a single operation.
- Compare individual configuration fields and mask private values in both directions of a change.
- Carry the authenticated operator identity into configuration changes handled by background threads.
- Compare a call with the same agent’s most recent confirmed successful conversation within 30 days, including redacted configuration changes and links to revisions.
- Added a Change History page under System for browsing configuration revisions and viewing redacted field changes.
- Added local storage for configuration revisions with monotonic IDs, terminal states and recovery of interrupted writes from target hashes.
- Detect and reconcile reporting queue gaps from older call-history writers, including calls with backdated timestamps.
- Configure, test and monitor the optional reporting database in System settings. Administrators can backfill a date range and track privacy re-export progress.
- View observed call stages and explanations in Call History and support bundles. The latency endpoint aggregates measured turn timings by stack.
- Explain nine call stages from stored observations. Older calls show the evidence available, including the difference between a transfer request, a PBX handoff and a confirmed answer.
- Run optional database deliveries away from call processing, retain outstanding keys across failures, and report delivery status through the protected engine API.
- Export call records, per-turn timings and observed events to PostgreSQL or MySQL/MariaDB using versioned updates, per-installation identities and configurable transcript and phone-number handling.
- Queue an explicit time range of call history using the authenticated CLI command `agent export backfill`. The command reports how many records it enqueued.
- Show authenticated call-stage observations above the CLI troubleshooting report and document how providers report stage events. Offline troubleshooting still works.
- Report how many calls have been queued during a privacy re-export, including progress after a restart.
- Queue versioned call-history changes and deletions for opt-in database export, with resumable replay, gap reporting and re-export when privacy settings tighten.
- Record bounded per-turn call timings and track revisions to call history as post-call results arrive.
- Call history now records observed call stages, including validated caller audio, attributed output writes, tool results, PBX transfer acknowledgements, and hangup evidence when available.

- Update previews reuse successful capacity measurements for less than one minute and describe refusals as forecasts; every write still checks fresh. Missing Buildx has its own installation guidance. Web checks require Docker 23 or later; older daemons can use the guarded host CLI when its native checks pass. Recorded image sizes are distinguished from planning allowances and unmeasured build peaks.


- Built-in tool discovery uses the resolved checkout root after installed libraries, preserving the MCP SDK import across packaged and native layouts.

- Rollback refusals explain the next step in plain language and identify a newer dated update when verifiable. Read responses share a bounded branch check within one request; restore guards always check afresh.

- Update capacity checks recognize the default Docker builder using the driver header reported by Buildx.
- Failed image builds report the observed checkout, operator configuration fingerprint, container image IDs and health before and after the failure. Older jobs show which checks are unavailable.
- Release validation scans both successful update plans and safe preflight refusals, and audits cancellation writes to the exact shared leases and job journal staging paths.
- Updates offer an explicit Retry for a verified failed image build, bound to the same target, pending journal and service set, with fresh preview, capacity and active-call checks. Changed or superseded failures require a new review.

- Rollback verifies the saved commit before restoring configuration or changing services. If its source branch moved, Recent Runs keeps the backup visible and explains how to verify an offline recovery.
- Update status identifies an image build that failed after AVA recovered the operator configuration. When the build log reports a killed compiler, the status directs the operator to check memory and swap.

- Approving an outbound call wakes the engine as soon as the approval is saved. The regular poll still picks it up if the wake request cannot be delivered.

- Backup checks leave other configuration saves available. A switch card remains valid for its displayed ten minutes while the provider configuration and health evidence remain current.

- Ordinary calls keep their existing setup path. Only an approved outbound call reads the private, reviewed instructions for its attempt.

- Outbound calls release their private instructions when setup fails or the call ends. While idle, the engine checks for new chat calls every ten seconds. Active work keeps its shorter polling interval.

- Chat reports when a safety check stops a restart before it is sent. Call settings and default-agent messages explain which permission, agent or setting to check.
- Chat can switch from one agent to another in a conversation and accept a one-word clarification. A name inside a replacement greeting stays part of the greeting. AVA asks for the missing agent or wording when a request is incomplete.
- Direct-chat action requests explain when an authorized administrator must request the card. Suspended cards give their original approver web Undo guidance, and safe operator-typed draft requests remain available for follow-ups while bot replies stay neutral.
- Incoming call cards keep a separate bounded history, so a burst of calls leaves the operator’s last ten typed exchanges available. AVA protects credential-like notes and lists older sensitive notes under their original deletion numbers.
- AI call summaries keep a caller’s report of an earlier home internet outage and omit statements that someone rang off, ended the call or hung up on someone.
- AI call summaries describe the caller’s request and the agent’s response. The display filter removes claims about disconnection or transfer, including English and Spanish hangup wording, and instructions addressed to the reader.
- Call cards keep useful sentences about failed payments, missed deliveries and the advice given during a call. If AVA removes every sentence, the card explains what happened and links the operator to the transcript. Appointment times and titles such as “Dr. Smith” stay together.
- Switching from a daily digest to individual call cards starts at the current call. Busy chat installations give waiting recipients a turn, and the next card or digest explains how to recover updates whose delivery could not be confirmed. Existing linked chats receive a welcome with their first card.
- Late Asterisk greeting and hangup events stay bound to the original call after cleanup. Reconnecting or reusing a channel cannot attach an old greeting to a new call card.
- Reusing a chat note form saves exactly once. A changed submission opens a recovery instruction, while an exact retry preserves any later edits made in Call History.
- Recording links from chat now recheck access after audio preparation. A revoked link, expired ticket or removed call stops playback before any audio is sent.
- When another Slack group member presses a verified control intended for someone else, AVA privately explains how to make their own request.
- Slack reconnects and restarts can resume scheduled direct messages after verifying the configured workspace, bot user and app on the new connection. Incoming events still undergo their own authorization checks.
- My Chat and the setup wizard close a linking code automatically when that exact attempt succeeds. Other links and concurrent attempts leave the displayed code available.
- WhatsApp forwards ordinary numbers to Core and explains expired or invalid card choices. A new outbound message closes the earlier numbered selection in that conversation.
- Chat reports accept ordinary scheduling phrases like every weekday at 6pm. Chat now explains how to recover from an expired card, a missing subscription or an incomplete model reply.
- Chat approvals invalidate stale review grants after account or link changes, recover interrupted decisions, and show the daily limit on the fifth successful approval in Home. The bot guide explains signing-key protection and daily slot exhaustion.
- My Chat enables code creation after Core confirms the current channel can accept links. Both the wizard and account page recheck automatically and explain how to renew expired codes.
- My Chat and the setup wizard show each Telegram linking step separately, with a primary bot link, a copyable private code and its expiry time. Done refreshes the connected account list.
- My Chat now explains how to recover when code creation fails. Telegram setup shows when linking is ready, and chat settings identify the next step when a change cannot be confirmed.
- Telegram now gives numbered account-linking steps the first time an unlinked operator sends /start in a direct chat.
- My Chat and AVA Bot reports now support filtered after-call summaries and direct alerts with optional quiet hours in the installation time zone.
- Changing the Evolution server or instance now requires its corresponding API key before WhatsApp can reconnect.
- License extension requests open a draft to the published support address with the installation ID and Core version.
- WhatsApp direct messages retain their native customer timestamp for Cloud delivery-window checks when delivery to AVA is delayed.
- Slack reply approvals and contact choices stay in the message thread where the operator requested them.
- The bot scheduler sends the latest report authorized by Core after rechecking its recipient and permissions. An ambiguous channel acknowledgement marks the occurrence uncertain. Verified WhatsApp Cloud deliveries can use the configured notification template with no customer content.
- Unlinked chat traffic updates one bounded daily counter per installation without displacing operator activity. A contact button used by another sender returns a fixed refusal.
- Confirmed answers observed before bridge registration transfer to the call session or its early hangup record. Pending observations expire and have a fixed capacity.
- Slack links follow the verified workspace and app. WhatsApp links follow the verified Evolution instance, mode and sending number. Administrators can retrieve a short-lived linked-device pairing image after acknowledging the pairing risk. The image expires after 45 seconds and is kept only in memory.
- Replaying account migrations preserves chat grants and pending deliveries already bound to a verified installation.
- Optional bot install, stop and retry use the active Compose project, including installations with a custom project name.
- Assistant call counts retain their numeric values during redaction. Contact search returns reviewed opaque choices for the current conversation.
- The v1 call statistics API retains its required rolling window and adds confirmed-answer and unknown-answer counts. Chat can report the current calendar day.
- Screen-reader navigation on AVA Bot uses the single main landmark provided by the application shell.
- Chat contact searches exclude records from the reserved Call AVA route.
- Stopping AVA Bot cancels an in-flight Core control request and disconnects Telegram promptly.
- Existing chat links retain their account association when the request-limits schema is installed.
- Call AVA distinguishes empty PIN entries from failed guesses, lets administrators clear an individual extension lock, and revokes a call-bound grant at hangup.
- Browser audio tests close the upstream socket when provider shutdown stalls and report provider setup and audio-format failures. Admin limits WebSocket messages to 96 KiB during receipt.
- MCP initialization and tool discovery use the same limits as token reads. Failed credentials are audited by class, and repeated rate-limit responses retain a single audit entry per identity per minute.
- Call AVA refuses Grok routes configured with server-side tools before connection. Unexpected phone-pairing failures leave the engine available for ordinary calls.
- PBX recovery stops the interrupted run’s writing helper, verifies its removal and cleans the exact staging files recorded before publication.
- A failed engine recreation can roll back on an idle PBX when Docker confirms the engine has exited. Recovery reports live calls and unverifiable activity separately.
- Asterisk setup distinguishes verified stale or busy rejections from a failed connection after a write.
- Interrupted Asterisk setup can identify the committed Change History receipt for its exact run.
- PBX setup now checks candidate ARI credentials against the engine’s configured endpoint through a signed, loopback-only Admin request. The five-second check leaves the live ARI session untouched and distinguishes a refused login from an unavailable PBX.
- If syncing the directory fails after an atomic replacement, the helper reports the published hash and uncertain durability. Reload and read-back failures preserve the same rollback evidence.
- PBX discovery refuses to bind the Docker control socket or a configuration directory containing the Admin socket source, including installations with custom socket paths.
- Connection checks now distinguish listener, login and reachability observations, and identify checks that still need PBX evidence. The dashboard checklist preserves successful calls separately from the PBX self-test.
- Preserve unrelated dialplan text, line endings and file permissions when replacing or removing a managed Asterisk block.
- Pending proposals from a different installation or an unverified pre-release journal are superseded with a visible reason. Concurrent expiry and rejection preserve a single terminal decision.
- Portable agent export preserves ordinary prose or gives a field-specific refusal. Import shows every applied tool and policy setting and asks for a fresh review when the prepared configuration changes.
- Typed tests now refuse a modular component used as a standalone agent engine before selecting a provider or generating a greeting.
- The proposal card displays objects containing a missing field as ordinary JSON unless they exactly match the server’s unset marker.
- Startup now defers external environment history while YAML needs repair. Explicit recovery edits can still preserve or remove private values through the editor.
- Password re-entry tracks the verified session across equivalent tokens. Login throttling derives bounded account and network labels once per request, and export logs encode control characters.
- Check the reviewed revision inside the agent write transaction, recheck administrator authority before applying, and omit rejected input values from proposal errors.
- Preserve the first owning-leg hangup signal so a later cleanup cannot claim an already-ending call.
- List only confirmed pending proposal IDs and bound duplicate and distinct drafts within each Ask request.
- Retain the explicit built-in text choice when importing an agent with an empty greeting or prompt.
- Resolve inherited text through an available standalone engine and apply editor email validation to portable agent imports.
- Keep untouched blank agent fields inheriting and identify legacy text from disabled providers in the editor.
- Preserve caller-specific templates, channel overrides and outbound context in route previews, and verify their text against actual engine selection and provider configuration.
- Keep the agent database available during startup while configuration is assessed, and recheck concurrent edits before migrations write.
- Verify that external edits made during a rollback appear in authenticated Change History after re-upgrade.
- Keep local model chat formatting and the voice preamble editable on LLM Defaults while retaining existing custom values and masked credentials.
- Point the Telnyx provider setup guide to the current official model catalog.
- Preserve quotes, backslashes and delimiters in installer persona settings and carry them through repeat setup to the new default agent.
- Reconcile old agent edits by field fingerprint, preserve deliberate external clears and record them in Change History while retaining undo for normal operator edits.
- Honor field clears performed during rollback before the Admin service reconciles changes, while distinguishing intentional empty greetings and prompts saved by current editors.
- Home gives alerts the full available row on larger screens once the installation checklist closes.
- Restart events stay visible until acknowledgment or 24 hours. Provider alerts follow deployed routes and resolve on removal. Reading alerts uses stored observations while the background evaluator refreshes them.
- Long configuration paths and conflicting values now wrap inside the Change History panel at mobile widths.
- Home and the command palette always link to Live System Topology. Administrators can reach the existing guarded recovery actions when the health request fails.
- Keep system metrics readable on narrow screens and let keyboard users scroll the complete topology diagram.
- Home distinguishes verified provider credentials from throttling and denied access, including when the setup Wizard runs with Pydantic 1.
- If a proxy returns a sign-in page or an endpoint returns an incomplete response, Home keeps the other sections visible and offers a retry.
- Keep Call History, scheduling, Docker, logs and models usable at narrow viewport widths.
- An earlier rejected write no longer reports an error on a newly opened resource.
- Open tabs now pick up account switches and logouts. A late rejection from the previous login leaves the current session intact.
- A temporarily missing agent database or call history keeps the current health alert open until fresh evidence arrives.
- Audio profile cards keep names, badges and touch actions visible on narrow screens.
- Environment settings preserve multiline prompts and TLS verification values when edited through the shared controls.
- Improve accessibility for campaign and tool labels, agent editor labels and creation, template editor contrast and raw YAML recovery controls.
- Home exposes one main landmark when opened in the navigation shell.
- Provider settings retain edits during background refresh, show the registered revision on save, and warn when another edit has changed the saved provider.
- Audio profile editing retains the draft on failure, checks the saved profile before writing, and links the confirmed revision after saving.
- Preserve request payloads while updating the controls for model settings, log filters and call scheduling.
- Cached Agents, Call History and Change History reads retain the last successful result during a refresh failure. Settings saves can require confirmation and replace the local draft with its persisted representation.
- Audio Transport keeps the saved and edited transport settings distinct and blocks invalid WebSocket edits before saving.
- Moving admin state preserves recent assistant requests and active reservations. Local assistant usage files are excluded from Git and the container build context.
- After the recovery password changes, the UI clears the revoked session, explains the next sign-in and returns to the login screen. Named accounts retain their renewed session.
- Preserve named accounts and service credentials when a direct installation enables private Admin storage. Verify live-status push credentials in constant time. Pin the access matrix and the original v1 schema so future changes must preserve their contracts.
- Detect stale access edits when multiple operators manage an account. Retrying an old form cannot silently undo a later change to grants, login status or password.
- Administrator protection now counts usable logins when a legacy name shadows a named account. Users shows the recovery login’s enabled state.
- Closing Ask AVA cancels its outstanding work. Explanations require evidence from the selected call, and subsequent rounds keep the original provider, model and endpoint.
- Update regression checks for independent call-record persistence and the asynchronous release of the active-pipeline delete control.
- Administrators can accept the current files after a failed backup restore. Change History preserves the failed import and records recovery outcomes. Once missing history is reconciled, the warning clears and a permanent gap entry records the interval. Base-file formatting changes no longer create an empty revision.
- Confirm file playback from Asterisk before reporting greeting or reply audio, distinguish non-failing tool outcomes, and forward configured proxy and certificate settings to MCP stdio servers.
- Save call records even when turn data or optional diagnostics are malformed. Isolate individual reporting failures from a database outage and apply PostgreSQL timeouts on poolers that reject connection options.
- Change History preserves YAML-native values, reports journal gaps without losing normal saves, records the effective apply advice, and observes changes to the base configuration. Grouped backup imports recover after an interrupted write and report the file state of each target.
- Protect revision fingerprints with an installation key, restrict database file permissions, and refuse undo when a list has changed or a revision belongs to a migration.
- Preserve the operator identity when setup and repair jobs write configuration from worker threads. Configuration reads and writes no longer block the asynchronous Admin handlers on their journal lock.
- Record reply playback across turns on continuous streams, preserve caller and PBX hangup evidence during teardown, and distinguish pending and skipped tool results from failures.
- Call export quarantines individual invalid records, bounds database waits, and preserves call history during queue failures. MCP subprocesses inherit launch settings and explicitly configured variables. Masked reporting retains at most two digits of short telephone numbers.

### Changed

- Approval cards open while upgrading from an older preview can expire as that older package reconnects; ask again after the update finishes. The updated package preserves established chat sessions during temporary Core outages.
- Calls requested from chat accept any active agent with the hang-up tool, including the default agent, and say whether an agent is missing, inactive or has no hang-up tool. A selected agent without tool settings, such as a starter agent with only hang-up, now starts its call with the installation's tool settings instead of failing at admission or call start.
- AVA Bot → Calling lists every agent in Outbound agent with its tool count, greys out inactive agents and agents without the hang-up tool with the reason, and lists the selected agent's tools by their Tools page names. A never-saved form starts with the default agent (or the first eligible one) and 09:00–17:00 calling hours; nothing is enabled until Save, and the untouched starting values neither trigger the unsaved-changes warning nor block do-not-call edits.
- The licence-boundary check lets Core's own test suite exercise the optional AVA Bot package; shipped Core code still never imports it.
- Agent evaluation dry-runs check local engine signing as the app user without sending a request. Unknown pre-restart Telegram and Slack confirmation buttons return the existing expired-card guidance without executing an action. The AVA Bot guide describes one optional service with a separately reported agent lane. AVA Bot's container memory limit is now 256 MB, based on measured use.
- Upgrade and contributor guides describe the one optional ELv2 AVA Bot package, separate channel and agent-lane readiness, and supported pre-release missing-definition recovery; MIT Core remains independent.
- Admin shows AVA Bot as one optional service with separate channel and agent-lane status. Retry preserves lane intent and recovery guidance; explicit lane activation keeps the Tools routing policy unchanged.
- AVA Bot installs and retries now share one locked installer, with captured installation intent, generation-based harness repair, and channel-only readiness when the harness is off.
- Assistant state migrations refuse nested or ambiguous storage mounts before changing services.
- Optional-package migration and rollback preserve current assistant state through a durable journal, verified staged copies, operation-owned admission draining, and fresh rollback volumes.
- Pre-release legacy upgrades retain immutable rollback definitions before checkout; missing definitions leave the preceding optional services running and provide recovery guidance.
- AVA Bot now packages its assistant harness on one private bridge address, with signed peer cutover and immutable legacy rollback definitions.


- AVA agent topics and commands: a short answer that leaves out detail it read (for example, a count of six missed calls when the calls were read) keeps its topic open and ends with a "Want …?" offer, so "more" continues the same topic; topics still close after a self-contained answer. The agent names a chat command such as /feed without looking anything up first. On Slack, a reply counts as naming a bare-word command such as "feed" only when it names it as a command (quoted, at the start of a line, or after "Say"), so prose that mentions a feed no longer brings the feed menu. A question whose answer arrives after the chat's waiting window is remembered with its answer even if Admin restarts in between, and the question text is cleared once the answer is recorded.

- Ask AVA in the browser shows the chat style's bold figure and dash lists in its answer, the same light markup the chat apps show; other text stays as written.
- AVA Bot rendering per chat app: Telegram replies are sent as HTML with the chat style's bold, Slack replies as mrkdwn with bold and `•` bullets (mentions and links still arrive escaped, cards keep their blocks), and WhatsApp gets the plain version without markers; message edits use the same renderer. A Telegram reply over 4,096 characters is split at line boundaries and sent in order instead of failing. Call cards show the caller in bold with a grouped number, the time in the business time zone (`14:32`; the zone is named only when no business zone is set) and durations as `2 min 10 s`; the "Open again" line now appears only on WhatsApp, where numbered choices expire. The first message bolds today's call count, and the fixed notices and the memory notice are in the first-person voice ("I'm still working on this; the answer will land here.").
- AVA agent replies follow the chat style: a reply keeps at most two bold spans and eight items per dash list (the rest become "- …"), and the agent's fixed lines are in the same voice ("I used all my steps for this message. Say continue and I'll pick up from here.", "I ran out of time on this one. Say continue and I'll pick up from here.", "I've used this topic's budget. Say new topic and I'll start fresh with what we know.", "I'm close to this topic's limit, so I'll start a fresh one with your next question."). A new topic is greeted with one short first-person paragraph, and "more" counts as a follow-up on the same topic. The evaluation suite adds `max_lines`, `min_lines`, `no_footer` and `same_investigation` checks and the `short-status`, `explain-detail` and `more` scenarios.
- AVA Bot and Ask AVA numbers: call results the model reads now carry display values beside the raw fields, which the model copies as they are: phone numbers as `+1 555 010 1234` for people with call content access and `…1234` (last four digits) for everyone else, times in the business time zone (`14:32`, `Mon 14:32` within the week, `12 Nov 14:32` before that), durations as `45 s`, `2 min 10 s` or `1 h 05 min`, and stage offsets as `3.9 s`. This covers `list_calls`, `get_call`, `get_call_stages`, `call_stats`, `query_calls` and the call and Home catalog reads; when no business time zone is set the result names the server's zone once. Published API, MCP and catalog route results are unchanged.
- AVA Bot and Ask AVA chat style: one style now guides every model reply. Replies are in the first person and lead with the answer, with no preamble, apologies, "Note:" footers or emoji and at most one next step; status, count and yes/no questions get one to three lines, while "explain", "step by step" and "why" get the full detail, and "more" continues the last answer. Replies may use *bold* for the one key figure, short dash lists and blank lines between topics; tables, code blocks, headings, markdown links and italics are turned into plain text. The AVA agent receives the style as an optional `style` field in its context and keeps the same light markup when it cleans a reply.
- AVA Bot Telegram name sync: when Telegram answers a rename with a long wait (often many hours), Admin now remembers the deadline across restarts and skips the rename until it passes, with one information line in the log instead of two warnings on every start and connection. The rename also runs only when the bot's name, description or token changed since the last successful sync.
- AVA agent reads: `discover` without arguments lists each resource as its name (the topic is the name's prefix) and a summary cut to 72 characters, within its own 6 KB page; topic pages keep their 4 KB limit and full summaries. `scripts/generate_catalog.py` now fails when that page grows past 80 % of its limit and names the longest summaries.
- AVA agent topics finish by themselves: a direct answer to a one-off question, with no pending approval card, no check running, no offer to continue and no question back to the person, now ends its topic when it was the topic's only message. The next message starts a fresh topic that begins with the chat's recent exchanges, so a follow-up still has its context.
- AVA Bot memory notice: when the AVA agent answers a chat, `privacy` (and the help message) now says what applies there: a working log of each topic for 30 days (tool result details for 7 days) in the assistant service on this server, with caller details never kept there, while Core keeps the last 10 exchanges for 24 hours for replies it answers itself. The notes sentences and commands are unchanged, and the browser preview of the first message follows the AVA agent switch. A new agent topic now starts with the chat's last six exchanges, so "that call again" after a topic change still finds the call.
- AVA agent time windows: the agent is told the current time and time zone (the business zone, else the server's) and computes "the last 2 hours", "yesterday" or "this week" from it instead of from midnight UTC. `search_logs` and `query_calls` accept `last_minutes` (1 to 10080) instead of explicit bounds or a period, and then report the absolute `window` (`since`, `until`) they used so the reply can state it.
- AVA agent knows the chat's own commands: a request such as "only tell me about missed calls" is answered by naming the command that does it (`/feed`, or `feed` on Slack; also `privacy`, `list notes`, `forget note`, `forget this conversation` and `/call open`), in one sentence and without a tool call, instead of calling the setting unavailable. When the answer names only the feed command, the chat shows the feed menu with it so the person can tap a choice.
- AVA Bot shows that the AVA agent is working: Telegram shows the bot typing every few seconds and the WhatsApp linked-device channel shows "composing" until the answer arrives (at most 220 seconds). On Telegram and Slack, after five seconds a short status line such as "Checking the logs…" appears as one message that updates in place and is replaced by the answer. WhatsApp gets no status lines. The "I'm still working on this" notice is now sent only when no status line was shown.
- AVA agent budget note: "Note: this investigation is close to its budget." no longer follows every reply. A reply now adds one line only when the message stopped at a limit (naming the step, read or time limit) or when the conversation's topic has under 15% of its rounds or tool calls left ("I'm close to this topic's limit, so I'll start a fresh one with your next question.").
- AVA agent reads: `discover` without arguments now lists every read resource (name, topic and summary) in one page of at most 4 KB; with a topic or words it adds each resource's params and stays within 4 KB, marking the page truncated when more matched. The agent runs `discover` at most twice per message and is told to read the resource it needs after that.
- AVA agent answers "what can you do", "which tools are on" and similar questions from its current permissions in one step: what it can read, the actions it may propose (each needs an approval card) and the actions switched off with where to turn them on. It no longer looks through its read catalog to answer, greets a new topic with one plain paragraph instead of a numbered list, and never says it cannot take actions while actions are on.
- AVA agent conversations no longer run out of budget for the whole day. An investigation now closes after 30 idle minutes (`operator_assistant.agent.budget.idle_close_minutes`) or when it is nearly out of rounds or tool calls, and the next message starts a fresh one that begins from the last answer instead of being refused. Every later message is checked for a change of subject, so a health question after call questions starts fresh too. When a message runs out of steps or time after finding something, the reply says what was found and the next step, ending "Say continue and I'll go on.", and "continue" picks up from that summary.
- AVA Bot no longer matches fixed phrases. “Calls today”, “Live calls”, “System status”, “what can you do”, “find contact …” and “review proposal …” are now ordinary questions answered by Ask AVA (or the assistant container), and Frogman reads are offered whenever they are permitted and switched on rather than by matching words in the question. `/help`, greetings, `remember …`, notes, feed, report and notice commands, linking codes and card buttons work as before. To retrieve a browser proposal in chat, ask AVA to show it by its ID.
- The assistant's character introduces itself only in its first reply and offers a next step only when one exists.
- Upgrades never install AVA Bot or the AVA agent. When they are installed, the update (and a rollback) rebuilds and restarts them as a last step after AVA reports healthy (`scripts/optional-refresh.sh`); a failure there never fails the update and shows on the AVA Bot page with **Retry optional installation**. `ava_agent` is excluded from the core update and rollback targets like `ava_bot`. `GET /api/system/updates/impact` adds `optional_services`, and the update confirmation and recovery commands state the rule.
- AVA Bot first message: after linking, the chat receives one short plain-text message instead of a feed card with a numbered list. It greets the person by first name, names the business, gives today's answered, missed and failed calls when the person can read calls, says what the feed will send (every call, missed and failed, or a daily digest) and invites a question. `hello`, `hi` and `hey` repeat it, a new `privacy` command (also `/privacy`) shows what AVA keeps, `/help` keeps the capability list, and `GET /api/chat/me/welcome-preview` returns the same text for the guided setup's last step.
- AVA Bot page regrouped into seven tabs: Overview · Channels · Tools · Profile · People · Activity · Reports. Channels shows one chip per chat app (Telegram, Slack, WhatsApp) with a status dot, its settings, groups and, for Telegram, the name-sync result. Tools → Actions lists every chat action as a switch with one line and a tooltip under the “All chat actions” master switch; chat approval, backup engines and Asterisk checks open inline, and Make calls and Full FreePBX control open in a side drawer. Tools → Alerts holds your own call-card level, each alert rule and the Trunks card. Old `#channels`, `#operations`, `#frogman`, `#alerts`, `#phone-lines`, `#calling` and `?draft=` links land on the matching chip or drawer. Every existing control stays; long explanations moved into tooltips. “Phone lines” is now “Trunks” wherever it means SIP trunks (API ids unchanged).
- Live topology lights the AI Engine and the agent as soon as a call is admitted, and clears them when it ends, instead of waiting for the next status heartbeat; the engine sends one extra status update per call event (bursts within a quarter second are combined) and keeps the timer heartbeat.
- Click results (save receipts and errors, agent export and import, provider connection tests, Docker restarts and cleanups, update runs, model apply and download, knowledge rebuild and import) now appear as bottom-right toasts instead of inline text, so header and button rows keep their shape; errors stay until closed. The notifications bell adds a session-only Recent activity list of errors and long-running results and is shown to every signed-in account. Form pages start at the left edge in the standard column, and obvious login, user and token name fields no longer carry help icons.
- Logs uses the shared page header (container, view, Live or Paused and line or event count on one line; Export, Live and Refresh in the title row), Troubleshoot · Raw tabs on the existing `mode` link parameter, container and troubleshoot view chips, a card-style raw filter bar and a bordered monospace log pane; header controls no longer stack.
- Users & Roles uses the shared page header (user, administrator and active API token counts; Add user in the title row), four summary cards (users enabled and disabled, administrators, API tokens active and revoked or expired, and My chat linked status), and Users · API tokens · My chat tabs on `?tab=`. Users are listed in the shared table with tinted Enabled and Disabled badges; the API token list is loaded once for the page, and the sidebar My chat link opens the My chat tab for administrators.
- Call history follows the agreed layout: a one-line header with refresh beside Last updated, four summary cards with 24h · 7d · 30d · All chips remembered per account, accent bars and human dates, outcome pills that filter the list, tool usage bars, one compact filter row with every advanced filter inside More filters, a slim privacy strip, a plain table with tinted outcome badges and Transcript / Details buttons, a numbered pager, and a call dialog that opens on Transcript. Tool request and result details show only when tool history privacy is Off and the account has call-content access.
- Call scheduling puts Refresh and New campaign on the title row with one readiness line (campaigns dialing, server time without seconds, next dial) above the tabs, keeps the campaign clock in the selected-campaign panel, and shows compact cards, one-line campaign rows, figure tiles, a one-row lead toolbar, tinted state and outcome pills, Retry (was Recycle), per-row and per-campaign Delete in their ⋯ menus with confirmation, and a numbered pager. The VICIdial tab drops its duplicate intro card and uses chips for its activity range.
- Agents shows Calls by agent with the routed total, shared period chips and accent share bars, Quality by agent as an aligned median table, reason counts under Needs attention, a one-row toolbar and compact agent cards (small avatar, Tools caption, four-figure statistics row) sorted by calls; Agents → Defaults drops the stale per-agent sentence, the extra heading and the glyphs.
- Help glyphs on card titles, figures, chips, buttons and headings are removed from these pages; field help that only restated its label is dropped.

- Dashboard Overview now follows the agreed layout: compact cards with Completed, Transferred and Total figures, tinted outcome pills that open Call history filtered, a one-line Conversation quality footnote with correct plurals, the Agents roster caption, and a Latest calls table with time over caller, mm:ss durations, tinted outcomes and outlined Review buttons. Shared period chips (24h · 7d · 30d · All) are a keyboard-accessible radio group that can remember a choice per account; shared cards, chips, table headers, page headers and the restart confirmation no longer carry help glyphs, and dates use human-readable helpers.

- Models follows the agreed layout: the title stays Models with a Local AI server subtitle and small header actions; Server, Hardware, Loaded models and Model storage cards show figures, pills and one footnote (Installed, On disk and Free with per-type pills; relative check age); the STT, LLM and TTS runtime blocks stack full width as bordered panels headed "STT · Loaded" with a labelled Model select carrying the engine help; library sub-tabs are text tabs with counts, the legend row becomes "Recommended first · N installed · size", and the non-field glyphs on failed downloads, disabled Play and the source link are removed. The Community models Enabled control is a toggle.

- Streaming follows the agreed layout: the title is Streaming with a readiness line (playback mode, estimated first-byte latency, LLM → TTS overlap), the section chip reads Latency, the sticky latency strip reads "Estimated first-byte latency … · updates as you change options" with the band legend at the right and no help glyphs, and each section is a bordered panel with a three-column field grid.

- Voice activity detection follows the agreed layout: a readiness line that names the VAD mode with the select's labels and the inactivity timeouts, Auto resolution and interruption handling as compact grouped lines with a Show per engine table, the inactivity override line and the Upstream squelch note without help glyphs (the squelch note as a dashed section), sentence-case section titles and three-column field grids. The pipeline and local_hybrid barge-in fields stay under Show advanced settings.

- Audio transport follows the agreed layout: a readiness line under the title, Transport, Asterisk, PBX modules and Secret & TLS cards with saved and running figures, gate and module pills and one footnote each, the qualification boundary as one dashed line with the profile-policy wording behind Qualification details, and the restart banner as one dashed line with Restart AI Engine. Card and banner help glyphs are removed and section titles use sentence case; the restart confirmation is unchanged.

- AVA Bot Overview follows the agreed layout: a readiness line under the title, Connection, Chat today, Chat approval and License cards with figures, pills and one footnote each, Replies delivered counting today (UTC) from the summary's new field, human last-report, undo and licence dates instead of raw timestamps, and bordered Chat approval and Trial and license blocks with the key, Save and Request extension in one row. Phone lines keeps its layout with status pills and no heading glyph; card title glyphs are removed.

- Updates follows the agreed layout: Running, Available, Last job and Rollback point cards show one figure each with pills and a single footnote, target options are divided rows with captions, Update UI too and Update agent CLI too are toggle cards, Refresh preview and Proceed sit inline at the bottom of the target card, and Jobs lists each run as a card with a status pill and one meta line (human date, exit, UI, Rebuild, Restart, Files) plus Rollback using this job's backup and Copy guarded rollback commands. Help glyphs on cards and target options are removed; update and rollback confirmations are unchanged.

- Environment follows the agreed layout: Setup wizard, Refresh, Save and Apply changes sit on the title row, the pending-apply banner is one dashed line naming up to three variables with Show differences and Apply changes, tabs and section chips lose their icons and help glyph, read-only Asterisk values show as greyed inputs with a Managed on Asterisk link, Verify SSL certificate is a toggle row, and cloud provider keys are one list with Set or Not set pills and Edit links. Section titles use sentence case and field grids widen to three columns.

- Docker services follows the agreed layout: Containers, Docker disk, Engine pairing and Host cards in that order with per-container uptime pills, disk rows with the last cleanup, accent host bars and a relative pairing check; the service table drops help glyphs from its headers, shows the image build age with its date beside the image, keeps restart and OOM notes in the row, lists AVA services first and uses outlined Restart, Logs and Show all mounts buttons. Restart and clean confirmations are unchanged.

- Dashboard live activity, including `/api/home/activity` with the new runtime DTO, counts ordinary Agent calls and excludes internal `system_phone` sessions. Legacy all-session observations retain their explicit compatibility scope instead of proving ordinary-call activity.

- The 7.x upgrade guide explains how to find the installation, choose backup storage, confirm restoration and carry local commits forward. It includes the exact terminal prompts and the next step after common refusals.

- The recovery tool prints the host command for recreating the restored engine, including the saved Compose project, ordered files and environment file. Older installations with custom networking can use it until they return to 8.0.

- Upgrade instructions distinguish failures on the first v7.7.5 update from later 8.0 jobs and show how to preserve local edits, reroute incoming calls and verify recovery.

- Web updates and rollback now require Docker 23 or later and refuse older or unverified versions before helper or update work. The refusal names a verified installed version and offers Docker upgrade or the guarded host CLI, which remains supported on older daemons whose checks pass.
- Document where operators enable application and bridge checks, the exact requests, required read permissions and the limits of their results.

- Requesting a backup-engine switch in chat now checks the configured provider during card preparation. The card says which connection, model or account check passed, and an expired or failed check prevents the switch.

- Chat reviews show the exact words cited for a proposed change. A model-prepared call can use a formatted phone number when its digits and leading plus match the operator’s message.

- Calling and backup-engine settings now use the shared Admin form controls for consistent keyboard and accessibility behavior.
- Chat action recovery uses sixteen fixed lock files on the validated private Admin volume.
- Chat introductions list the operations available to the linked person. Business names display as plain text on native channels. Ordinary requests to draft a change work with a saved profile, and conversation lookups batch access checks.
- The chat memory notice explains when AVA shares recent context and personal notes with the configured assistant model.
- Call cards and transcript replies distinguish the recorded outcome from the AI-written summary. New recipients see how to read both fields.
- If Asterisk greeting playback evidence cannot be read, the engine warns once per connection. Diagnostic logs identify the failing code without including call content.
- Viewers with an explicit call content grant can choose to receive the feed from their direct chat. Losing that grant cancels the opt-in. Telegram also gives the Call History playback path if an audio upload cannot be confirmed.
- Scheduled chat reports include call counts by Agent. Named operators can open their own held WhatsApp Cloud report from Reports while the delivery window is closed.
- AVA Bot explains when a contact card expired or a name search requires call-content permission.
- The bot retains the latest local or signed Core time in private storage for each installation, so clock rollback and process restart cannot reopen an expired trial or grace period.
- Chat adapters now serve up to four distinct senders concurrently, retain order per sender, and briefly suppress repeated direct requests from an unlinked sender.
- The Admin write audit covers the optional installation retry lock and distinguishes removing a chat account link from deleting a file.
- Call History labels built-in phone assistant calls in both the list and the call detail.
- Browser tests drive private realtime and modular pipeline adapters with 16 kHz microphone audio, simulated tools, setup timeouts and playback interruption.
- Browser Agent audio tests reserve a single-use, short-lived slot on the engine’s existing loopback control interface. Each test owns its own audio buffers and closes them on disconnect.
- The default engine test suite collects without Admin or Docker dependencies, while explicitly selected Asterisk integration runs still exercise the complete fixture.
- The Admin response privacy check exercises per-Agent audio confirmation for both administrator and viewer sessions.
- The Asterisk diagnostics API separates the internal echo test from an administrator’s recorded handset confirmation.
- The disposable Asterisk 20 fixture now exercises managed setup, audio verification, failure recovery and byte-identical undo.
- Change History distinguishes a recovered interrupted setup from an administrator-requested undo and records only verified file hashes for recovery.
- Asterisk setup checks live call counts, compares saved engine bindings, and journals conditional environment changes without creating additional plaintext backups.
- The Admin write audit now checks the exact descriptor-relative operations used by the PBX helper and rejects callers outside its managed-target operation.
- The updater carries Admin and engine together when crossing the engine-pairing migration, including a retry from a pending update.
- Assistant qualification now binds the provider kind, model and canonical endpoint to the evaluated configuration. Changing a destination closes the proposal gate until that configuration qualifies.
- Proposal approval regression coverage now exercises issued credentials, competing server processes, and restart after the agent write commits.
- Exclude reserved .invalid fixture domains from live link checks while retaining production documentation and provider URLs.
- Link upcoming migration notes from the guide introduction and verify the Admin API’s shared version against the latest released changelog.
- Portable agent files, typed tests and model checks respect administrator and viewer permissions.
- OpenAI gpt-6-luna is available for call explanations and reviewable assistant proposals on the qualified provider configuration.
- Exercise creating an inheriting agent in the current release and reopening that agent in the previous release.
- Show the full dotted setting name when an agent overrides a legacy configuration value.
- Report explicitly configured retired keys without changing equality of otherwise identical effective configurations.
- Extend the configuration disclosure inventory to cover resolved agent identifiers and text ownership timestamps.
- Select the amd64 image when rehearsing upgrades on development machines with a different native architecture.
- Add an opt-in isolated Docker rehearsal for upgrade, rollback and re-upgrade, including old-writer edits and grouped audit history.
- Tell operators that configuration ZIPs may contain agent data while import preserves the target installation’s agent database.
- Report deprecated call configuration at engine startup, preserve legacy provider VAD and Telnyx alias behavior, and remove obsolete settings guidance.
- Record compatible inherited greetings and prompts as an atomic agent migration on startup and import, preserving prior routing, rollback access, and ambiguous text.
- Simplify the shipped base and example configurations while retaining environment precedence, provider routes, and loaded values.
- Share call routing and persona selection with an offline resolution snapshot that checks agent selection and inherited greetings across configuration changes.
- Assistant settings use the shared editor save flow. Home alerts respect scoped health access, follow Admin state relocation, and stay outside Docker build contexts. Session changes in another tab protect the new login during password renewal.
- Getting started appears only for confirmed setup work. Successful calls and current credential checks establish provider readiness across active routes and restarts.
- Editor test fixtures are type-checked so a missing provider recording fails the frontend build.
- Provider editor regression tests now compare edited, cleared and default values with callbacks recorded from the previous controls.
- Settings saves display a plain connection error and keep the draft for retry. The upgrade guide explains staged pipeline activation, reset, and applying pending environment changes.
- Home gives the priority alert description a full row on a phone so an operator can read the problem beside its action.
- The v1 fixture stays pinned to its original bytes while the Admin schema test compares generated documentation against current additive fields.
- Administrative tests keep local account and alert data in temporary storage, and the direct-install alert database is excluded from Git.
- Frontend lint checks cover the settings action inventory and MCP status refresh.
- Load syntax highlighting locally and retain a keyboard-editable plain text draft when it is unavailable.
- Regression checks inventory the settings editors and their separate apply, create and account actions.
- Tool settings share the save bar and keyboard shortcut, preserve focused edits and keep the last successful catalog visible during refresh.
- Switching pages now preserves the healthy route boundary while resetting a failed route on navigation.
- Agent filters, settings help and tool assignments now use consistent operator-facing names. Dialplan contexts, model context windows and legacy configuration keys retain their technical names.
- Pipeline settings now share the save, discard and retry behaviour of the other resource editors.
- Resource editors can show save actions in their dialog header and keep the confirmed Change History link visible after the dialog closes.
- Apply shared accessible controls to compact checkbox selection, VAD settings, MCP server settings, call history filters and recordings, setup handoff, tool template editors, endpoint discovery, operator access forms, change history filters, documentation search, terminal command entry, system updates, pipeline component selection and agent search and access editors.
- Environment Variables now tracks changed fields and credential replacements in one draft. Confirmation, masked readback and cumulative service-apply checks remain part of the save flow.
- LLM Defaults tracks YAML and environment settings in one draft. A partial write keeps unsaved work available for retry and preserves credential masking.
- Raw Configuration now tracks unsaved YAML edits, confirms repairs, and replaces edited secrets with the server’s masked representation on save.
- Use shared form controls in Tool settings, HTTP tools, Calendly, remote agent tools, Pushover, transfer announcements and the setup wizard.
- The agent editor tracks staged images and unsaved settings together. Creating an agent opens its edit URL, and subsequent saves show its change-history revision.
- Use shared labelled controls for provider settings including Azure, Deepgram, ElevenLabs, Generic, Google Live, Grok, Local, Ollama, OpenAI, OpenAI Realtime, Telnyx, connection recovery, output resampling, provider credentials.
- MCP settings use shared change tracking while retaining the engine reload and status refresh after a successful save.
- Streaming Settings uses the shared save bar. Invalid greeting limits prevent submission by button or keyboard, and reopening an unchanged page avoids another write.
- Voice Activity Detection now confirms navigation away from unsaved settings and links a successful save to its revision.
- Barge-in Settings uses the shared save and reset controls while preserving its YAML request and separate engine-apply action.
- Successful YAML, environment and agent settings writes can report the revisions created by that request, their apply advice and any history outage. Repeating a save leaves unrelated revisions out of the response.
- Recording API tests with Admin dependencies now keep legacy session state in their own temporary directory.
- Call detail readers receive bounded excerpts with an advancing cursor for oversized turns and recorded millisecond offsets when available.
- Admin tests isolate generated first-run passwords and local account state in a disposable directory.
- Added regression coverage for the exact columns written at call teardown on fresh, pre-upgrade and partially upgraded databases, including schemas with reporting triggers.


- Structured transfer recovery (`tools.transfer.structured_recovery`) matches a destination by optional per-destination `aliases` and by a one-word name that speech recognition split in two ("Jor dan"), treats a renewed attempt ("Let me try again to connect you to sales") as a commitment, and lets a caller's complaint that the transfer hasn't happened ("You still haven't put me through") stand in for the request when the previous reply already committed to the same destination. Off unless structured recovery is enabled; eligibility is otherwise unchanged.
- Local AI Server: Kokoro synthesizes one short phrase right after it loads, so the first caller's greeting no longer pays the one-off CUDA kernel and voice-loading cost (about 2 s on a small GPU). A failed warm-up is logged and does not affect startup.
- The structured transfer recovery request now carries the turn's own tools (still forcing `blind_transfer` with `tool_choice`) instead of offering only `blind_transfer`. The prompt prefix then matches the turn that was just answered, so a self-hosted OpenAI-compatible server such as llama.cpp reuses its prompt cache rather than re-reading the whole conversation, which could take several seconds on a CPU-offloaded model and leave the result stale. Acceptance is unchanged: exactly one `blind_transfer` call to the same destination.

### Added

- AVA Bot → Calling has **Test the route** (administrators with configuration read access): a read-only check that matches an entered number against the FreePBX outbound routes, names the route and its first usable trunk, and judges registration only by that route's trunks, without placing a call or changing the PBX. Numbers dialled with a leading + and numbers handled by a custom rule before the outbound routes are reported as not testable. When the outbound routes cannot be read, the result is never treated as a blocking failure.
- AVA Bot offers removal with retained data or explicit erasure through Admin and the shared locked installer. Keep and reinstall preserve identity, links, keys, memory and the licence clock; erase requires agent purge acknowledgement or verified offline deletion, clears optional stores and setup, and preserves Core history and the original trial clock. Removal chat notices and Admin records survive retries without replaying ambiguous sends; the return notice prefixes the next normally authorized inbound reply once, without a proactive recipient snapshot.
- Disposable offline optional-package qualification fixtures and a bounded-drain/current-state rollback runbook.
- AVA Bot supervises channels and the reasoning harness independently, gates each harness start on committed installation intent, bounds recovery and shutdown cleanup, and reports channel-only container liveness.
- AVA Bot now includes the reasoning harness and its pinned dependencies in one image; harness state uses `AVA_AGENT_STATE` inside the validated `AVA_PRIVATE_MOUNT` persistent volume.
- `scripts/agent-evals-live.sh` runs the AVA agent evaluation suite against the real model on an installed stack, from inside the `admin_ui` container: `--dry-run` checks the environment without calling the model, and a run installs the evaluation requirements into `data/agent-evals/venv` (ignored by git) and writes `data/agent-evals/live-<UTC time>.json`. It never reads or writes a key; the engine uses the provider chosen for Ask AVA. `python -m tests.agent_evals.run --check` performs the same check, and live model calls now carry that provider. See docs/contributing/agent-evals.md.

- Assistant upgrade (agent phase 1, Core side): Core can hand chat questions to the optional AVA Bot agent lane when it is enabled (`operator_assistant.agent.enabled`, off by default), recently healthy, on agent API version 1, and the engine reports `assistant_tools_version` 2 or later in `/health`. Otherwise Core answers with its own runtime. The container talks to Core only through signed fixed POST endpoints under `/internal/agent/` (its own key, a 60-second clock window, a 10-minute replay cache, no query strings); Core signs its own requests to the container with a separate key kept in the private Admin volume. Each turn is bound to its sender, conversation and permissions; a relink, unlink, access or group change revokes the conversation and tells the container to delete what it kept. Every tool call and action request, from the container or from Ask AVA, passes one admission check (rules in `config/agent-policy.yaml`, then permissions and switches), and agent steps are recorded in an append-only audit table. Per-investigation budgets live under `operator_assistant.agent.budget`. Schema version 44 adds the tables.
- Agent evaluation harness (`tests/agent_evals/`, dev only). It has 25 phase-1 scenarios. Each one runs through the real `ava_bot.harness` loop against a replay Core that answers from recorded tool results. Code graders check the final state, the replies and every call. A safety gate covers forbidden actions, missing approval cards and unverified change claims. Reports give pass@1, the mean score, pass^k and latency probes, and an Inspect AI task (`inspect eval tests/agent_evals/task.py`) runs the same scenarios. `scripts/agent_eval_capture.py` turns Core's evaluation capture into recordings, redacts them again and accepts only 555-01xx numbers. A new `Agent evals` workflow runs the offline suite on agent pull requests. The nightly live job is off by default. See `docs/contributing/agent-evals.md`.
- AVA agent installation uses the one optional `ava_bot` service (Compose profile `ava-bot`). `scripts/optional-agent.sh` delegates explicit lane opt-in to the shared `scripts/optional-bot.sh` installer. Installation, Retry and Updates preserve captured lane intent; installing channels alone does not opt into the lane. The AVA Bot page offers **Turn on the agent lane** when it is off. Tools (`operator_assistant.agent.enabled`, off by default) remains a separate chat-routing policy. The summary reports channel status and agent-lane status separately; a running container alone does not prove module readiness.
- Update preflight budgets one optional AVA Bot package, including the agent lane. The Local AI memory check is unchanged.
- AVA agent lane (`ava_bot/harness/`, optional): runs the turns Core admits for AVA Bot conversations. It retains separate signing identities and signed boundaries, the existing turn budgets, approval and verification rules, and private event storage inside the package. Packaging does not change telephony ownership or make voice calls depend on AVA Bot.
- AVA Bot live call cards: for people on **Every call**, one message per call shows **Ringing** when an inbound call reaches the phone system, **AVA answering** when AVA takes it, and then becomes the end-of-call card. Telegram and Slack update the same message; WhatsApp gets the final card only, or separate messages when the person turns that on. A call that ends before AVA answers says so in the same message. The engine publishes these moments off the audio path with the live-status push credential (`POST /api/system/live-status/call-moments`); Core keeps them in memory only and the bot collects them over the signed `POST /internal/chat/live-calls` lane every few seconds. Internal extension-to-extension calls are never announced.
- Call card fields per person: choose time, caller number, caller name, called number, agent, duration, transfer destination, outcome, summary, tool warning and recording link. Cards and call list rows show only the chosen fields (caller details still need call content access, list rows still omit caller details, and outcome wording is unchanged). A card without a summary or recording link skips the summary request and the recording lookup.
- `PUT /api/chat/me/feed` accepts `announce_answered`, `card_fields` and `separate_live_messages`, each optional, with or without `level`, and returns them with the level and digest time. `GET /api/chat/me/links` reports them in each link's `feed`. AVA Bot → Tools → Alerts → **Your call cards** gains the **Tell me when a call is answered** switch, a **Separate WhatsApp messages** switch when WhatsApp is linked, and **Card fields** chips.
- Host networking for optional containers: Admin detects missing Docker network rules, a FreePBX firewall that blocks the AVA Bot or WhatsApp network, and a stale update storage marker, and names the cause in one line in the guided setup and on the AVA Bot Overview. **Fix host network** (after a confirmation that lists every host change) runs `scripts/host-network-fix.sh` on the host through the update helper: it trusts the optional-service networks in the FreePBX firewall, restarts Docker only with live-restore on and no active calls, repeats the update storage preparation and verifies. `GET /api/system/host-network`, `POST /api/system/host-network/fix` and `GET /api/system/host-network/fix/{job_id}`. `install.sh` runs the same check and offers the fix; `sudo bash scripts/host-network-fix.sh` is the fallback.
- AVA agent reads (Core side): a catalog of 30 reviewed read resources (`admin_ui/backend/catalog/`) with typed adapters over the same services as their Admin routes, and a privacy class for every returned field. `scripts/generate_catalog.py` builds `catalog.json` offline and fails on a missing route, a weaker policy, an unclassified field or a disagreeing secret class. New assistant tools `discover`, `ava_read`, `query_calls` (period, agent, provider, pipeline, outcome, routing and trunk counts with latency percentiles, abandonment and stated coverage), `search_logs` (a diagnostic projection without message text, and a full projection that requires call content) and `query_metrics` (allowlisted engine metrics). These tools are not offered to Ask AVA until the engine accepts them. MCP adds `query_calls`. Tool results can report `taint_added` when they carry caller content.
- Ask AVA model choice: `operator_assistant.model` overrides the chosen text provider's model for the assistant only, and Admin status, the proposals check and the engine all use the same effective model. `GET /api/assistant/status` reports `model` and `model_override` to administrators.
- `GET /api/assistant/models?provider=` lists the models a saved key is offered (known models first, with short notes), falling back to the built-in list when the provider cannot be reached. `POST /api/assistant/models/check` confirms the model is listed and can call a tool, using at most two requests and storing nothing.
- `PUT /api/assistant/selection` saves the assistant's provider and model through Change History ("Assistant model changed") and hot-reloads it; picking Groq turns on its tool calls and restarts the engine when no call is in progress. `POST /api/assistant/keys` checks a new OpenAI, Groq, DeepSeek, OpenRouter, xAI, Gemini or OpenAI-compatible key, saves it as a `<vendor>_llm` provider with the key in the secrets folder, and restarts the engine when idle. The key is never returned or logged.
- Ask AVA accepts an optional reply language (`reply_language`, a language code such as `es`) and then answers in that language unless the person writes in another one.
- Assistant model lists show chat models only (speech, image, embedding, moderation and similar ids are left out; OpenAI lists only its GPT and o-series chat families). Dated snapshots and retired models come last with `snapshot` / `retired` flags, and `hidden_count` says how many. Status also lists disabled text providers that already have a key, and a Google key can be reused for Gemini (`POST /api/assistant/keys` with `reuse_from`), copying only the key reference.
- Assistant engine restarts start only when the engine confirms no calls, sessions or channels are in progress; otherwise the response says why (`reason`: `active_calls` or `unavailable`) and nothing is scheduled. `POST /api/assistant/restart` retries under the same rule and `GET /api/assistant/restart` reports whether a restart is running and how the last one ended. Turning Ask AVA off is saved without contacting the model provider.
- The provider catalog adds short assistant notes for each text model, model lists for xAI, Gemini and Groq text models, and an OpenRouter entry whose models always come from OpenRouter itself. Status lists enabled text providers the assistant cannot use, with the reason.
- AVA Bot guided setup in the Admin UI: a five-step flow (how AVA thinks, where you chat, create your bot, link your own chat, done) for Telegram, Slack and WhatsApp (dedicated or your own number), shown in the setup wizard, on the AVA Bot page until a channel is connected, and from the Dashboard card. Picks a saved key and model with a quick check, adds a key inline, explains each failure in one line with a recovery action, and remembers the step for the browser session without storing tokens.
- AVA Bot page after connection: a “Make it yours” checklist, a switch that pauses replies in every group, groups waiting for approval with Allow and Remove, per-group audience and reply mode, a WhatsApp group picker and service state, and the own-number choice. Ask AVA settings can pick the model for the selected provider.
- AVA Bot guided setup (Core side): the summary reports `installing` while the chat service install runs and the last install error (`disabled` or `failed`), and the install can start before any channel is connected. Onboarding progress is kept as step counters only (`POST /api/ava-bot/onboarding`).
- Telegram setup: a token check against Telegram that stores nothing (`POST /api/chat/bot/telegram/check`). After the bot connects and after each business profile save, AVA renames the Telegram bot to the assistant's name in the background; `GET /api/chat/bot` reports `telegram_name_sync`. Telegram request URLs, which carry the token, are redacted from logs.
- Slack setup: an app manifest to paste at api.slack.com (`GET /api/chat/bot/channels/slack/manifest`). Only the two tokens are required; workspace, app and bot user IDs are learned from the first verified connection and enforced after that, and typed IDs act as pins. The Slack channel status shows `derived` and `identity` (the bot user ID is never shown).
- Groups: being added to a group by a linked person turns it on at counts-only; anyone else leaves it pending with one "Ask an AVA admin" reply. Admins can allow pending groups, switch a group to mention-only and pause all group replies (`POST /api/chat/groups/{channel}/{group_id}/allow`, `PATCH /api/chat/groups/{channel}/{group_id}`, `PUT /api/chat/groups/pause`). Unlinked members of an active group get the group's audience only, with no notes, memory, proposals or call feed, under a per-group request limit; removing a group or lowering its audience applies to the next message and withholds answers still being prepared. Groups no longer receive the "link your account" reply.
- Reply language: AVA Bot records each linked chat's app language, and model-written replies follow a personal choice (`PUT /api/chat/me/language`), then the chat app's language in Auto mode, then the business default. Groups use the business default. The business profile gains `language_mode` (auto or fixed), and a language name such as "Spanish" is stored as its code.
- My Chat: set your call-card level from the browser (`PUT /api/chat/me/feed`) and preview the welcome your chat receives (`GET /api/chat/me/welcome-preview`).

- WhatsApp groups on the linked-device channel: the bot reads `@g.us` group messages with the participant as sender, signs every group reply with the business profile's bot name (`AVA: ` by default), and reports to Core when its number is added to or removed from a group, with the adder when Evolution includes one (otherwise the group stays pending). A new `self_mode` channel setting lets the owner use their own number: after the paired number is verified, the bot reads only the owner's chat with themselves and picked groups, ignores every other chat silently, and drops its own echoes by sent message ID and name prefix. Linked-device sends are paced to 10 a minute per chat and 30 a minute overall with typing shown first. WhatsApp does not officially support linked-device automation and may restrict the number. Cloud mode is unchanged.
- The bot now runs WhatsApp with the settings Core sends: own-number mode, the assistant's name and the active groups, applied live when a group is picked or the assistant is renamed. Own-number mode also sends only to the owner's chat and picked groups. WhatsApp group additions and removals reach Core through the same retried membership queue as Telegram and Slack, and after each verified linked-device connection the bot reports the number's current groups so a removal missed while offline is caught up.
- Start the optional local WhatsApp service from the Admin UI: `GET/POST /api/chat/bot/channels/whatsapp/service` runs the fixed setup script through the updater with the project's `data/whatsapp` state directory, and `GET /api/chat/bot/channels/whatsapp/groups` lists the paired number's groups by name and member count without participant numbers. `scripts/optional-whatsapp.py` now accepts exactly `data/whatsapp` inside the project (owned by the Admin user, mode 0700) and subscribes instances to group membership events. A restore of this setup needs `data/whatsapp/*.env` and `*.key`.
- Saving the guided WhatsApp setup (`PUT /api/chat/bot/channels/whatsapp` with linked-device mode and no address or key) now fills the local service's address, instance `ava` and stored instance key on the server, so the channel settings and the bot's handshake carry them; the key is never returned to the browser. Settings that already name another Evolution server are never redirected to the local service.
- The local WhatsApp service's state directory `data/whatsapp` is now gitignored, and a configuration export with secrets included carries its `*.env` and `*.key` files under `whatsapp/` (regular files only, symbolic links skipped) with restore steps in the export README. Exports without secrets never include them.
- Live transcript for a selected call: operators with call content access can follow what the caller and AVA say while the call is in progress (`GET /api/calls/live/{reference}`, polled with a cursor). The view reports whether the call is waiting, live or ended, stays readable for 30 seconds after hang-up, states each provider's transcript limits, and says when call history is off and nothing is stored. Transcripts are kept in memory only, capped per call, and are never logged, cached or added to live status.
- Topology activity data: live status now reports channels the phone system holds before they reach AVA, admitted AI sessions, where each call's speech recognition, reasoning and speech run (local, cloud or provider), and each call's latest activity, so fully local routes light up correctly.

- Dashboard and call history now remember each account’s periods, with a populated-period fallback on the Dashboard, aligned summary cards, a shared hang-up quality view, retained custom filters and a compact privacy strip. Provider cards show measured reply latency and explicit rate availability, scheduling clocks keep a stable header, and a notifications bell surfaces notices and updates. Settings saves use dismissible Change History toasts; wider pages and consistent shared typography preserve editing guards and existing controls. Regression checks cover viewer permissions, pending-save receipts, canonical editor readiness and setup-check request ordering. Conversation quality figures now stay aligned in fixed columns at compact card widths.
- Dashboard overview accepts a history period (24 hours, 7 days, 30 days or all time) and a Calls card window (30 minutes to 24 hours, 60 buckets), and reports call counts per period and who hung up.
- Overview agent rows (`GET /api/home/overview?section=agents&window=24h|7d|30d|all`) include `calls` per agent for the chosen window, counted like the Overview history (system-phone calls excluded; null without call-history access).
- Admin UI display choices are remembered per account through a small preferences store in the account database.
- A notification feed lists agents and providers that need attention, available updates and release notes, with per-account read state; release notes can be dismissed.
- Pipelines record when they were last saved through the Admin UI; `GET /api/config/pipelines` lists each pipeline with its UTC `updated_at` (null when never saved there).

- Nested operator controls now provide contextual help while preserving existing styling, label associations and permissions.

- AVA Bot exposes a read-only UTC-day summary of chat activity, approval usage, connection and license state without account identifiers or message content.
- The AVA Bot summary adds `replies_delivered_today`: replies acknowledged as delivered for the current installation during the UTC day.
- `GET /api/setup/summary` returns the Setup page's Asterisk, Engine, Providers and Readiness cards from the existing checks; a card is null when its check fails or times out.

- Setup now combines Asterisk detection and checks with status and release checklist tabs, preserving existing connection, PBX and handset controls and legacy links.
- AVA Bot now groups connection, UTC-day chat activity, approval usage and license status into four Overview cards while preserving its nine tabs, existing controls, grants and phone-line links.

- Voice activity settings now combine detection and barge-in controls with saved engine-resolution tables and agent inactivity override counts; streaming settings add transport-aware greeting controls, section links and a live latency strip while preserving existing save behavior.

- Audio transport settings now show saved-versus-running status, transport-specific section links, and call-impact confirmation before recreating AI Engine to load saved configuration and environment values.

- Tools now uses URL-synced in-call, pre-call, post-call, MCP server and catalog tabs, with status and agent-usage details while retaining tool controls, grants and the existing save/reload behavior.

- Providers now match the agreed layout: a shared 24h · 7d · 30d · All period row remembered per account, compact summary cards (inventory chips, tinted health figures with attention chips, top-four latency rows with a measured-calls footnote, a cost placeholder), a search box with in-control Type and Status filters, three-column provider cards with tinted health pills and Test · Settings · ⋯ text actions. Provider pages keep Back and Close settings, move Test connection beside Save, drop the duplicate Cancel and use switches for on/off settings.

- Provider directories and settings now share scoped summaries and URL tabs while retaining existing controls; rejected changes show server reference errors and keep editable drafts.

- Setup now shows the agreed summary cards (Asterisk, Engine, Providers, Readiness) from the setup summary, hiding any card whose check is unavailable, folds today's detailed checks and controls under "Show all checks" without unmounting them, uses one readiness line and compact header buttons without help glyphs, and flattens What's new in 8.0 into one list.

- Knowledge now uses the shared card pattern: no eyebrow, a readiness line with correct plurals, four summary cards with figures and one footnote each, a human-readable measured date and no help glyphs.

- Tools now match the agreed layout: tabs ordered Pre-call · In-call (default) · Post-call · MCP servers · Catalog, Tool defaults as a header button, one search row with the defaults caption, bordered tool rows with tinted Enabled pills and Configure › buttons, custom-tool delete inside a row ⋯ menu, a gold Global pill on post-call rows, MCP servers with a switch, a one-line server summary and relative check times, and a compact Catalog table (Tool · Phase · Source · Params · Description). Help glyphs on non-field elements are removed.

- Audio profiles now match the agreed layout: one titled panel with the default profile first then by name, tinted support pills, six value tiles without help glyphs, an inline Used by line and Edit · Clone · Delete · Restore text actions (Restore keeps its confirmation).

- Pipelines now match the agreed layout: one slim default-pipeline row with a search box, compact cards with a Default pill, a tinted health pill, stage dots, "Edited N ago" when the server records an edit time, and Edit · ⋯ text actions (Clone, Set as default, Delete) without help glyphs.

- Pipeline directories and settings now show agent usage guards and retain failed drafts; successful saves return to the directory after the save completes.

- Configuration writes now reject unknown agent provider or pipeline references and refuse deletion of resources still used by agents under the shared write lock.

- Knowledge now has notes, document import, question testing and recovery tabs, summary cards and dedicated note pages, preserving version checks, metadata, Agent search scope and reviewed imports.

- Call summaries and lists share exact window boundaries and call categories; content-authorized rows keep caller names and recorded turn timing. Provider rollups distinguish full-agent and measured modular stages, with unavailable measurements left explicit.

- Agents now share a period-aware directory with attention filtering, median call metrics and an action overflow. Defaults reuse the existing greeting/prompt save lifecycle, Runtime links to the moved fields, and editor tabs keep existing fields and save receipts. Metric help uses valid HTML without changing its appearance.

- Call scheduling and VICIdial now use coordinated tabs, queue and campaign summaries, compact lead rows with full details, and exact attention/outcome filters. Filtered CSV export preserves all pages and treats spreadsheet formulas as text; existing lifecycle guards, recycle/ignore/restore confirmations and retired-route controls remain available.

- Call history now groups period-aware summaries above five-column call rows and Transcript/Details review tabs, with protected recording seek, structured timelines and footer review actions. Existing filters, exports, stages, comparison, notes and metadata remain available.

- Outbound read endpoints expose global queue and campaign summaries, exact attention/outcome filters, and VICIdial summary/login availability using the engine’s existing calling-window rules.

- Read-only call-history summaries provide period and agent rollups, median timing, hang-up classifications, recording availability and transcript/note search without exposing protected call content to summary-only accounts; period medians and the Dashboard latency fall back to the stored per-call average for calls recorded before 8.0; by-agent figures match legacy context names by slug.
- Admin diagnostics add container/host readings, update impact and rollback information, saved-versus-running environment/transport/VAD status, knowledge counts and provider cost-availability metadata.

- Audio profile controls now share one settings panel with profile usage, support badges and help for each summary value. Default and in-use profiles keep their reset and editing controls while deletion stays unavailable in both the list and editor.

- Dashboard aligns its operational and topology cards, keeps release guidance above the overview until explicitly hidden, links failed and abandoned calls across the full 24-hour window, and moves service alerts to Live Topology. Caller labels respect content permissions, recorded calls offer protected playback, and agent issues open Agents for review. The shared hide confirmation and monochrome AVA Bot navigation icon keep existing controls and theme conventions consistent; history duration adds `median_seconds` for the quality card.
- Environment page shows a banner when saved variables are not yet in the running containers, with Show differences (names and containers only, never values) and Apply changes. Each tab has section links, Apply asks first with the containers that restart, calls in progress and expected downtime, provider key rows link to their provider page, and local LLM prompting is marked as managed on Models → Runtime.

- Admin API adds `GET /api/config/env/pending`, comparing the saved `.env` with each container's running environment by hash and returning variable names, containers and change type without values.

- Updates page has Check & target and Jobs tabs under a header and four cards (running version, available release with notes link, last job with its log, rollback point). Proceed and Roll back confirm first with the version change, containers that restart, calls in progress and a downtime estimate; the rollback point can be restored from its card. A running job and its live output stay visible on both tabs.

- Admin API adds `GET /api/system/updates/rollback-point` (the backup from the most recent successful update and what it covers) and `GET /api/system/updates/impact` (read-only summary for the update confirm: versions, containers restarting, calls in progress, expected downtime).

- Models page has Runtime, Model library and Community models tabs under a header and four cards (server, hardware with container CPU/RAM, loaded models, model storage). The library has STT, TTS and LLM sub-tabs, a language filter, an Installed only switch and search, recommended models first, fit pills, download progress inside the button with a red failure state that explains why and retries, a details card per model, and Play for the active voice. Local LLM prompting and tool-calling settings moved from LLM defaults to the Runtime tab; `/llm` opens it; Delete model confirm states calls in progress.

- Admin API adds `GET /api/local-ai/catalog/fit` (installed, active and fit verdict per catalog model, recommended first), `GET /api/local-ai/downloads` (per-model download state with failure reason and attempts) and `POST /api/local-ai/tts-sample` (a short WAV sample from the loaded local voice).

- Docker page shows one Services table with image build date, health, uptime, live CPU and memory, restart count and last exit reason (including out-of-memory), a per-container Logs link, and cards for containers, Docker disk, host CPU/RAM/disk and engine pairing. Restart and clean actions confirm first and show the calls a restart would drop; the separate disk-usage tab is gone.

- Admin API `GET /api/system/docker/overview` returns host figures, calls in progress, the running release and per-container state, health, restart count, last exit and Docker stats in one request, without environment variables, mounts or labels.

- Admin document previews pin the XML parser version that preserves Word namespaces during DOCX conversion.

- Admin navigation now groups configuration pages consistently, keeps Users & Roles and legacy recording deep links available, keeps legacy settings URLs working, and defaults new browser sessions to the light theme. Shared headers, metric cards, tabs, section links, settings layouts and impact confirmations provide consistent page chrome, with a baseline-aware check for missing field help.

- The mounted access regression matrix now explicitly covers the approved configuration-read policies for the Dashboard Overview and topology read routes, including refusal of unrelated credentials.

- Dashboard now shares Overview and Live Topology tabs with ordinary-call summaries, recent protected call links, and runtime-based Agent focus. The responsive map supports concurrent-call selection, scoped visibility preferences through shared controls, command-palette navigation, pause and fit controls, and explicit stale or unavailable observations while preserving existing recovery notices and restricted viewer behavior.

- Dashboard read APIs provide ordinary-call outcomes for the last 24 hours, exact observed pipeline-turn latency, recent calls, and read-only Agent route issues. Call history and content retain their existing permission boundaries; configured topology catalogs expose names and kinds without private configuration.

- Runtime status publishes resolved Agent and provider or pipeline observations with opaque call references and actual local adapter roles. Admin joins current Agent names through a shared cache, preserves unavailable and legacy count scopes, and scopes per-call topology to authorized readers. Runtime observations require an engine restart in an idle window when deploying this change.

- Update preflight can verify a narrow native rootful external-containerd overlayfs layout after explicit root host preparation. Live plugin exports, daemon/process identity and store mount topology bind fresh capacity checks to the actual content, snapshots and metadata filesystem; unknown, changed or remote layouts still refuse.

- The 7.x backup saves a private summary of source, running image IDs, agent and call counts, and login count. After restore, operators can compare that summary with the running installation in one command.

- Operators can preview and run a versioned backup before upgrading from 7.x. Recovery restores saved source, configuration, databases and Docker images, and rebinds the saved image tags so a later service recreation uses the restored version.

- My Chat now explains how an eligible linked operator chooses personal completed-call messages in their direct chat, with clear next steps for missing access or an unready link and a check in Call History. Administrator monitoring remains separate.

- Home now guides operators through reviewing agents, checking Asterisk and linking a personal chat. An administrator can dismiss the release checklist independently of first-run setup.

- Existing installations have a numbered 8.0 upgrade guide and a separate AI-assistant procedure covering previews, local edits and historical recovery limits.

- Connection checks can report a recently observed managed dialplan block for the same Asterisk target without launching a helper on dashboard refresh. Other workers and stale observations remain unknown.

- The wizard detection service discovers Asterisk’s reported config directory and returns automatic or guided eligibility with a specific reason. Saved credentials require independently verified engine login.

- PBX setup uses the shared accessible form controls for choosing an Agent and assigning a test extension.

- Asterisk setup recognizes FreePBX 17 module template links and explains when it must verify custom files through Asterisk after applying them.

- Google typed Agent tests preserve the link between each tool result and its own model turn when the conversation needs more than one lookup.

- Upgrade guidance now identifies when an older cached Web updater may omit Admin, including an explicitly cleared UI option.

- Updates show whether a replacement service started and failed its health check. Retrying a failed build checks the running services again and stops after three failed retries.
- The call export form now walks operators through database permissions, privacy choices, the saved connection probe, queue status and UTC backfill.

- Complete the call-history schema read before competing startup migrations open their write transactions.

- Updates check Docker-host disk, selected Local AI build memory and both job-directory writers before preparing builds or reserving a Web job. Refusals show capacity or setup guidance without automatic cleanup or permission changes.
- System → Updates can acknowledge an interrupted job as cancelled only after proving its exact runner is absent, Docker matches this installation and the shared updater lock is free. The administrator review preserves recovery metadata and records the decision. Quiet or stale logs no longer release a Web reservation; retained runners, incomplete startup and uncertain observations fail closed. Cancellation does not start rollback or stop a process.
- Named administrators can look up current ring-group members with a read-level Frogman token. AVA shows the manual FreePBX steps for changing them and handles a membership lookup separately from other requested checks. Administrators can also save the certificate for their private PBX and see recovery steps when the token, certificate or installed version prevents a lookup.

- After reading Frogman data, the assistant can summarize the result. Any additional check or change requires a new operator message.

- The administrator response audit now checks Frogman group settings with both named and recovery accounts and verifies that the saved token stays private.

- Administrators can enable selected Frogman inventory reads and ask about a configured extension from a private chat.

- Phone endpoint checks keep routing and media settings visible after a masked authentication reference.

- The phone reachability approval now identifies the active test request and explains how to verify outbound dialing.

- The chat guide now explains operational displays, call-read permissions and partial output.

- The extension privacy check now tests every returned text field independently of numeric observation times.

- Administrators can connect an optional Frogman installation over HTTPS and verify its catalog version. AVA keeps the connector credential in private Admin storage.

- Enabled Asterisk displays now include installed channel, endpoint and dialplan checks. Call-sensitive reads recheck permissions, and the assistant receives bounded display text with private-looking values masked.

- The phone-line directory now declares its administrator access requirement at the route entrance as well as checking the current named account.


- Optional `docker-compose.llama-moe.yml` overlay and setup guide for running a large Mixture-of-Experts LLM (for example Qwen3-30B-A3B) on a small GPU with the official llama.cpp server: attention on the GPU, expert weights in system RAM (`--n-cpu-moe`), used as an OpenAI-compatible LLM in a modular pipeline. See [Large MoE models on a small GPU](docs/LOCAL_ONLY_SETUP.md#optional-large-moe-models-on-a-small-gpu). Nothing changes unless the overlay is used.
- Opt-in `tools.message_recovery` for modular pipelines using the OpenAI-compatible LLM adapter (default off; `tool` names the Agent's message tool). When the caller asked to leave a message and a completed reply says it was saved or will be passed on but the LLM never called that tool, the engine makes one forced request for it in the background and, if the answer is exactly one well-formed call, runs the tool with no follow-up reply. It runs at most once per call, never delays the turn, skips a message saved meanwhile, still saves after the caller hangs up, and has the agent tell the caller when the message could not be saved. A `success` result whose text is `{"ok": false, ...}` does not count as an earlier success.
- Opt-in `tools.keypad_input` for modular pipelines: when the caller finishes typing on the keypad (`#`, or a pause of `pause_sec`, default 3 s), the engine queues a caller turn saying so, so the agent can continue after asking for keypad entry instead of waiting for speech. The note never contains the digits. Off by default; full-agent providers are unchanged. See [Tool Calling Guide](docs/TOOL_CALLING_GUIDE.md#optional-keypad-turn-for-modular-pipelines).
- MCP servers can opt in to `speak_field` (for example `speak_field: speak`): when a successful tool result carries that field as text, a modular pipeline says it to the caller word for word and skips the follow-up LLM request, which saves a model round trip for servers that already write the caller-facing sentence. Results without the field are unchanged; off by default. See [MCP integration](docs/MCP_INTEGRATION.md#speaking-a-tools-own-words).
- Opt-in `prefill_prompt` for the modular `openai_llm` adapter (`pipelines.<name>.options.llm.prefill_prompt: true`): when a call opens, a 1-token request with the call's system prompt and tools loads them into a self-hosted server's prompt cache while the greeting plays, and the first real request waits for it (at most 12 s). On a CPU-offloaded local model this took the first reply from about 7 s to under 0.5 s. Off by default. See [Configuration Reference](docs/Configuration-Reference.md#optional-prompt-prefill-for-self-hosted-servers).
- MCP servers can opt in to the engine's own view of the call with `send_call_context: true`: call id, caller ID, called number, Agent and the caller's transcript so far travel with each `tools/call` as request metadata (`_meta["ava/call"]`), never as LLM-written arguments, so a server can keep per-call state and check what the caller actually said. Off by default; stdio and Streamable HTTP. See [MCP integration](docs/MCP_INTEGRATION.md#call-context-for-mcp-servers-opt-in).
- Local AI Server: optional `FASTER_WHISPER_INITIAL_PROMPT` and `FASTER_WHISPER_HOTWORDS` pass vocabulary hints (staff names, product terms) to every Faster-Whisper transcription, so names that callers ask for are recognized more reliably. Unset by default; behavior is unchanged without them.
- Admin UI **Audio Profiles → Edit Profile** offers A-law for the provider input and output encodings and for the transport output encoding, for trunks that use G.711 A-law (common outside North America and Japan). The engine already accepted `alaw` in profiles; like μ-law it is fixed at 8 kHz, and config validation still rejects a profile that pairs it with another rate.

### Security

- Docker security scans now include the optional AVA Bot image under the same fixable-CRITICAL gate as core images. Core security scans, results and gates run before the Bot build, so a Bot build failure cannot prevent their collection. Bot images enforce patched OpenSSL and compression libraries and remove unused vendored build tooling.
- CPU Local AI images enforce patched security packages and update vendored build tooling within existing backend version constraints.
- Admin images exclude the unused development backend Dockerfile while retaining runtime helpers and build identity.
- Setting changes show the operator’s quoted words on the review card. Operators can ask to clear an optional field before applying the change.
- Core checks the exact native card and current access before applying a change. Waiting actions have a time limit, and an interrupted dispatch reports an uncertain outcome without repeating the operation.
- Chat proposal reviews require an exact conversation or an administrator’s explicit browser invitation. Core warns before sharing the first diff, limits successful chat applies to five per installation per UTC day, and records refused decisions without message content.
- Added archive privacy checks for all three chat channels across configuration backups and support downloads.
- WhatsApp Cloud settings accept a preapproved static notification template and language, with explicit confirmation that the template takes no variables.
- Chat contact search requires call-content access. Only administrators in direct messages can search outbound leads. Call-content groups cannot use configuration or log tools.
- The signed bot handshake returns the latest time Core has observed, including after a restart or a backward host-clock adjustment.
- Core binds chat links, group approvals, one-time codes and reply delivery to the verified Telegram bot. Earlier unbound installations require fresh links and group approval after reconnecting. Rotating a token for the same bot preserves its links.
- Chat requests resolve the linked operator and group audience before each reply. Counts-only groups receive aggregate call and health information.
- The Admin backend verifies signed chat requests against the paired bot and its configured network peer. Legacy gateway bearers can no longer select an acting user or access assistant tools.
- AVA Bot signs requests to Core with its own Ed25519 identity, with shared wire examples for independent verification.
- Call AVA requires a local PIN grant before connecting a voice model. The built-in phone assistant can read system health and call counts, and records its calls separately from managed Agents.
- Call AVA verifies engine-signed requests on the same host. The updater installs dedicated phone pairing volumes, and administrators can inspect and repair the pairing.
- Call AVA checks allowed callers and PINs, issues call-bound grants, and posts durable alerts for repeated access failures.
- Require the administrator’s own session for Asterisk plan creation. Setup and host status now distinguish a busy operation from an abandoned CLI run, and show private manual recovery steps when the journal is damaged.
- Asterisk setup binds approval to a specific preview, verifies each applied change and can recover or undo it from a private local journal.
- The privileged Asterisk console has a distinct system identity for its audit receipts.
- PBX helper requests use the running Admin image, a fixed isolated entrypoint and an attached private stream. Detection mounts configuration read-only and helper logging is disabled.
- Bound Asterisk control-socket operations and verify their replies with command-specific parsers.
- Ask AVA, typed Agent tests and connection checks explain the loopback requirement on split-host installations. Admin restores its existing public key on an empty replacement trust volume. Agent file imports now require the ETag from the reviewed preview.
- Signed Admin requests now authenticate the body fingerprint before accepting uploads. The engine rejects pre-start timestamps and verifies IPv4-mapped loopback connections.
- New installations give only Admin write access to the engine trust volume. Administrators can inspect and restore pairing under System → Docker.
- Admin now provisions the engine signing pair on startup while retaining access to system settings if pairing is unavailable.
- Packaged engine control requests fail closed when the verifier volume is absent, writable, or contains a key other identities can edit.
- Assistant completions and typed tests use the installation’s private Admin signer with loopback-only delivery and recoverable key rotation.
- The engine checks an installation signature, timestamp and single-use nonce before running an assistant completion or typed Agent test.
- The internal setting review rechecks its recorded evidence while preserving the existing call stages API and read-tool response for integrations.
- Protect structural environment aliases, legacy tool policies and saved credentials when editing configuration. Tool previews mask credentials before shortening their output.
- Use bounded scans for credential-bearing tokens, keyed login-throttle indices and single-field export audit labels.
- Bind approval to the displayed version and content hash, apply through Change History, and reconcile interrupted decisions without repeating an edit.
- Store the proposed field changes, reasons and base revision in private Admin history, and invalidate pending drafts when their target changes.
- Return a value-free error for agent file operations when the installed configuration cannot be read.
- Omit credential fields from agent recovery YAML by default. Use --include-secrets for full recovery, with a warning on standard error.
- Failed logins now share a response and throttle behavior when the host recovery store is unreadable. Valid named accounts retain access.
- Ask AVA requires an administrator-selected provider and enforces per-user and installation-wide limits. Explain Call keeps the observed finding and discloses what reached the provider. Read tools preserve call IDs and report transcript windows, omitted items and shortened fields.
- Suspend scoped tokens when their issuer loses access. Password changes end recovery sessions, account restores require fresh authentication, and change history distinguishes the recovery administrator from named operators by immutable identity.
- Move revision history and login origins into private Admin storage on upgrade. Interrupted moves resume after verification. Lost journal keys produce an audit entry and prevent unsafe historical undo. Engine migration markers no longer need a journal key.
- Store new Admin credentials on an Admin-only Compose volume. Installation, preflight and connection checks identify a missing mount or incorrect permissions.
- Limit viewer and delegated reads to published routing and revision metadata, including filters and pagination. Explicitly granted call content and administrator detail stay available.
- Dedicated speech and engine endpoints refuse issued AVA credentials at principal resolution with HTTP 403 while continuing to accept their existing configured keys.
- Enforce access policy on every Admin route, including service-only tools and administrator documentation. Viewer reads expose limited call and configuration metadata; per-call logs require content access.
- Give the assistant and gateway separate, rotatable local credentials. Gateway tools recheck the delegated account; live status streams recheck session grants.
- Assistant revision tools report when journal privacy upgrades are pending. Call comparisons remain available during upgrades and indicate when revision history could not be read.
- Keep connection passwords, reporting database locations and opaque legacy Agent settings private in revision history and assistant reads. Agent edits use the same stored-value checks and journal transaction when retaining credential placeholders.
- Preserve active SQLite locks and wait for concurrent WAL initialization when opening Change History.
- Report a completed call as ended by AVA only when its own action is confirmed. Preserve Asterisk’s final cause and existing call-history labels.
- Change History uses the same credential rules as the configuration editors and scrubs sensitive values from older revisions and saved checkpoints.
- Reporting exports mask private business metadata and refresh previously delivered records when the saved export policy included that data.
- Conversation completion destinations for `hangup_call.next_step`, global/Agent Admin controls, opt-in survey guidance, and custom dialplan destinations for mid-call blind transfers (#904). Existing calls retain farewell-and-hangup defaults; uncertain redirects preserve caller ownership.

### Tests

- Preparation census tests compare file identity without access time, which a read-only inspection may update; no production census behavior changes ([#971](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/971)).
- Preparation census and WAL read-only checks share the same identity-field list, including owner/group, and avoid access-time-only failures ([#972](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/972)); test coverage only.

## [7.7.7] - 2026-12-05

7.7.7 is the last 7.x release and replaces 7.7.6 as the stepping stone to AVA 8.0.
It fixes the defects found while taking a FreePBX 17 server through the 7.7.5 →
7.7.6 first hop (#942, #943, #944, #945, #946, #947, merged on `release/7.7` as
#941, #950, #951, #952), changes the Deepgram Voice Agent default Think model so
function tools work out of the box (#953), bumps one development-only
dependency (#954), and carries three fixes from Abhishek Sharma: `agent setup`
keeps untouched `.env` values intact (#957, reported privately), applies the
chosen audio transport and AudioSocket port (#956), and Call History transcript
search finds non-English text (#955, merged as #958). There is no data migration
and no new service; the Compose layout is unchanged. See the
[upgrade and migration notes](docs/MIGRATION.md#v776-to-v777) and the
[validation matrix](docs/baselines/golden/v7.7.7-validation-matrix.md).

### Changed

- Deepgram Voice Agent: the default `think_model` is now `gpt-4o-mini` instead of `gpt-5.6-luna`, which failed on calls that use function tools (the upstream chat-completions endpoint rejects `reasoning_effort` together with `tools`). Existing configs that set `think_model` explicitly are unchanged; `gpt-5.6-luna` stays selectable.
- Storage-capacity refusals and the troubleshooting, Prepare for 8.0 and installation guides no longer suggest relocating the containerd store, which the storage probe refuses. They now tell operators to grow the filesystem that holds `/var/lib` (the `/var` volume on FreePBX 17) and include a numbered online procedure (#945).

### Fixed

- Updates page no longer crashes after a storage check that reports no warnings; the update preview now renders the capacity table and Prepare for 8.0 stays reachable. `agent update --plan --plan-json` also emits `resource_preflight.warnings` as `[]` instead of omitting the key, so the preview shape is explicit on clean hosts (#941).
- `agent update --ref vX.Y.Z` now resolves annotated release tags to the commit they point at before the storage preflight and the final summary, so the 7.x-to-7.7.6 first-hop exemption applies on containerd-image-store hosts and "Updated: a -> b" names the checked-out commit instead of the tag object. (#943)
- `agent update` removes `.agent/updates/update.lock` when the run completes or fails, instead of leaving a file that names the finished process; a crashed run still leaves the lock for stale-lock reconciliation. (#946)
- Prepare for 8.0 no longer leaves Agents and settings, active calls and backup at "Not observed" on slower or busy hosts, or at "Not checked (input changed)" when a run does finish. The observation child now has an 8 s budget instead of 2 s, the engine listener check parses each configuration file once with the C loader instead of three times, a read-only SQLite open as root that only re-owns `agents.db-wal` is no longer treated as a changed input, and an incomplete child logs a bounded tail of its stderr at WARNING so the cause is visible. `agent prepare-8` shares the SQLite fix. (#947)
- The update-preflight probe accepts any 7.7.x target from 7.7.6 on as the stepping-stone hop from 7.x, so the first hop to 7.7.7 on hosts with the containerd image store gets the same unverified-capacity warning as 7.7.6 instead of a refusal (#943).
- The "External containerd capacity is not verified" refusal now says to fetch `probe.py` from the target release ref before running it, since a 7.7.5 checkout does not contain it, and the upgrade guide has a numbered fetch-and-run block for the first hop (#944).
- The Admin UI's update-ownership recovery template and the matching first-hop block in the 7.7.6 upgrade guide accept any 7.7.6-or-later 7.7.x release or RC tag (and pin a selected `v7.7.7`), instead of refusing every tag but `v7.7.6`.
- `agent setup` now applies the audio transport and AudioSocket port you pick. It wrote them only to `.env`, while the engine reads YAML first. Setup now shows the values from YAML and saves a changed choice to `config/ai-agent.local.yaml`. (#956)
- Call History transcript search finds non-English text and phrases containing quotes, and no longer matches stored field names such as `role` or `content`. Existing records need no migration. (#955, merged as #958)

### Security

- Admin UI frontend: bumped the development-only `cross-spawn` dependency from 7.0.6 to 7.1.2 in `package-lock.json` to resolve three Dependabot alerts. Development-time only; the shipped Admin UI image contains no copy of it.
- `agent setup` no longer rewrites `.env` values it did not change, so quoted passwords such as `"correct horse #7"` or `'pa$word-x'` keep their quotes and read back unchanged in Docker Compose and the engine. A changed value now goes to the last active `KEY=` line (a commented `#KEY=` template line is used only when there is no active one), values with spaces, `#`, quotes, `$`, backticks or backslashes are quoted so both parsers read them back, and the few forms that cannot be quoted safely are refused with a message instead of being saved. Reported privately with a patch and tests by Abhishek Sharma (GitHub abhisheksharma001). Lines an earlier setup run already rewrote are not repaired; check them by hand.

## [7.7.6] - 2026-12-05

7.7.6 is the stepping stone to AVA 8.0. Every 7.x server reaches 8.0 by updating
to 7.7.6 first, running **Prepare for 8.0**, and then updating to 8.0 once it is
published. Released from verified main `8bcf8dd2`, covering 18 merged PRs after
v7.7.5 (#905, #907, #908, #910, #916, #917, #918, #919, #923, #924, #927, #928,
#929, #930, #932, #933, #937 and #940) plus the 8.0 preparation work. There is no data
migration and no new service; the Compose layout is unchanged from 7.7.5. See the
[upgrade and migration notes](docs/MIGRATION.md#v775-to-v776),
[Prepare for 8.0](docs/PREPARE_FOR_8.md) and
[validation matrix](docs/baselines/golden/v7.7.6-validation-matrix.md).

Validation: 14 live calls on `8bcf8dd2` (seven providers and pipelines, each on AudioSocket and ExternalMedia) passed; the remaining matrix rows were not run for this release and are disclosed in the [release notes](docs/releases/v7.7.6.md). The 7.7.5 → 7.7.6 Updates-page hop on the FreePBX 17 box is recorded after the tag.

### Added

- **Prepare for 8.0** on the Updates page: a bounded check of server and storage, installation access, accounts, Agents and settings, active calls, backup and AVA 8.0 availability, each with Pass, Attention or Needs action, a plain reason and what to do next. It writes temporary test files and may start short measurement containers; it never changes settings, accounts or calls.
- `agent prepare-8` runs the same checks from the server's command line and shows the same results as the page.
- The Prepare for 8.0 backup step shows a command to run on the server; AVA's host backup tool stops the services, saves and verifies a private copy, restarts the services, and leaves a completion record that the page verifies. A verified backup stays valid for 24 hours.
- Operators who back up another way (for example a virtual machine snapshot) can record "Your own backup (not verified by AVA)" instead; backup is recommended, never required.
- AVA saves the preparation result right before an update to 8.0 starts; it is valid for 15 minutes and for the server exactly as checked. Until 8.0 is published, the page says "AVA 8.0 is not available yet."
- `agent update --skip-prepare` skips only the check that AVA 8.0 is published and ready for this server. All other checks still apply, including accounts/configuration, source, admission, calls and ownership; the unsupported skip is recorded.
- Updates can mark an interrupted update as stopped after AVA verifies again that its runner is gone; this releases the reservation without stopping containers, restoring files or deleting the job or its backup.
- Conversation completion destinations for `hangup_call.next_step`, with global and per-Agent Admin controls, opt-in survey guidance, and custom dialplan destinations for mid-call blind transfers. Existing calls keep the farewell-and-hangup default (#905).
- OpenAI Realtime full-agent providers support opt-in Semantic VAD with eagerness, and input noise reduction with optional strength, in the Admin UI, save validation and runtime. Server VAD defaults and other providers are unchanged (#927).
- MCP servers can opt in to `share_error_text: true` to append server-provided error text to the generic `message` for an `isError` result, letting the LLM act on reasons such as "ask the caller for their name first". The appended text is normalized and trimmed to 300 characters. The default message is unchanged; raw nested `result` content can still reach the model with sharing disabled, so this setting is not a privacy boundary (#932).
- Optional structured transfer recovery for modular pipelines using the OpenAI-compatible Chat Completions LLM adapter, off by default (`tools.transfer.structured_recovery.enabled`). Recovery requires a direct, unconditional connection request whose complete destination phrase matches the unconditional promise's transfer target, rather than an incidental destination mention. One non-streaming request offers and requires only `blind_transfer`; exactly one valid call must resolve uniquely to that destination. Failure attempts a clarification without retrying, subject to confirmed playback ownership in both response modes; history records it only after playback starts. Accepted interruptions invalidate recovery before STT finalizes or playback cleanup finishes. Cleanup cancels and awaits running aggregation-flush turns before releasing their adapters. The adapter reports `finish_reason` for streamed and non-streamed responses (#931, #933).

### Changed

- Web updates and the host `agent` CLI now use the same updater helper and CLI that AVA 8.0 uses, packaged with its runtime evidence and recovery modules, while keeping the 7.x Compose layout.
- Update and rollback admission check Docker, storage layout, available resources and installation ownership before mutation. Ordinary service restarts and Local AI rebuilds do not inherit these update-only requirements.
- Normal Web updates check the update plan before reserving a job, so a permission failure, timeout or cancelled preview cannot leave a starting job behind or launch a runner.
- Recovery help and the ownership recovery templates point to the reviewed `release/7.7` branch or selected corrected 7.7.6 tag for the first hop and a corrected 8.x tag for the major hop.
- Command-line recovery now refuses early, before it changes anything, when the host `python3` cannot copy a running database and the installation has Agents, Call History or Calendly data to preserve. This affects CentOS 7 and Sangoma Linux 7, whose built-in `python3` is 3.6; the refusal also applies to `--plan-only`. See [host Python for database preservation](docs/UPGRADE_7_7_6.md#host-python-for-database-preservation). The separate full-backup and restore tools are unaffected and still support Python 3.6.
- `PATCH /api/agents/{slug}` rejects fields the Agent schema does not define with HTTP 422 and saves nothing; the Admin UI is unaffected, but API clients that echo a whole Agent record must drop read-only fields (#916).
- OpenAI Realtime no longer offers the unsupported Push to Talk option (#927).
- CI prepares Go modules on cold runners, resolves the complete cross-stack test dependencies, and uses portable test fixtures.
- CI, Regression Hardening and Trivy workflows now also run on `release/*` branches and on pull requests into them; the Trivy job fails on a CRITICAL vulnerability that has a fix available (SARIF uploads are unchanged); a manual **Verify Published Release** workflow runs `check_release_docs.py --verify-published`; and `--release` rejects placeholders left in the current `CHANGELOG.md` release section.

### Fixed

- Host recovery, update preflight and preparation preserve Python 3.6 compatibility and support older host Git. Full-backup and restore launchers check the basic Python/SQLite prerequisite before changing state; recovery separately checks online-backup capability when databases need preserving. Prepare offers a read-only host check without treating container Python as host evidence.
- Rollback guidance requires restoring a matching pre-upgrade snapshot and data instead of downgrading code over migrated data.
- Admin pins the compatible OpenTelemetry API so fresh dependency installs do not break HTTP requests in FastAPI telemetry.
- Update previews show component and mount-specific storage capacity before confirmation; first-hop guidance fetches the target-versioned recovery script to install the selected CLI and qualify rebuilt Admin’s preparation identity.
- CLI resource checks run correctly on Linux when the embedded preflight exceeds the operating system’s single-argument limit.
- CLI recovery verifies Admin’s writer identity and checkout mounts before sharing update directories, names the receiving group, and protects records from deletion by other group members while retaining Admin’s interrupted-job controls. Root-owned installations can save preparation selections; backups and private preparation records retain their access limits.
- Ownership recovery leads with a guarded repair for an isolated `.git/index` mismatch. Preparation commands and recovery literals have visible code styling, and Advanced separates maintenance branches from development/automation refs without hiding either.
- Read-only remote discovery uses the native Linux host network without changing networking for unrelated updater operations; target fixes do not retroactively repair an older installed Updates page.
- Unavailable external-containerd proof warns for a verified 7.x → 7.7.6 hop; 8.0 still requires proof, and verified insufficient capacity still blocks either hop. The all-service build allowance is 17 GiB for the qualified default CPU Local AI profile, or 25 GiB for GPU/custom/unknown profiles, plus backup space. Both Updates and Prepare show component and mount-specific figures.
- Updates preserve existing branch fetch mappings, treat upstream tracking as best-effort and retain source identity, pending Docker work and a guarded finish command after failure. Saved failed-job results remain accessible from Recent Runs.
- Prepare for 8.0 observes ownership, accounts, settings and calls independently, so one missing engine observation does not erase other readable evidence. Mutation admission and source/receipt binding remain fail closed.

- Prepare for 8.0 records the time after its checks finish, preventing an intermittent save refusal when a check crosses a second boundary.
- Unverified-backup guidance offers recovery help or an operator-managed backup without treating backup verification as an upgrade requirement.
- Google Live calls with a greeting no longer go silent when the caller speaks before the greeting starts: AVA holds caller audio until playback begins, for up to `barge_in.pre_greeting_input_suppress_ms` (default 8000 ms, 0 turns it off, **Advanced → Barge-in**) (#919).
- The Barge-in page no longer offers an out-of-date restart after a status refresh confirms that no restart is needed (#919).
- Local AI Kokoro voices loaded from the local model folder use the GPU when CUDA is available, with a logged CPU fallback, removing seconds of delay per sentence (#929).
- Local AI speech is filtered before it is converted to telephone audio, so "s" and "sh" sounds no longer sound lisped on calls (#928).
- Configuration exports fail without a ZIP when the Agents database cannot be copied safely, instead of silently leaving Agents out, and report whether Agents were included (#924).
- `PATCH /api/agents/{slug}` returns HTTP 422 instead of 500 when `display_name` or `prompt` is sent as `null` (#917).
- Grok keeps a completed blind-transfer handoff when the caller speaks, until playback finishes (#910).
- Deferred blind transfers stop safely when the transfer is refused, including when call ownership changes while the transfer is being prepared (#908).
- Google Live sessions that use MCP tools no longer fail at setup because of tool schema format (#907).
- Check updates runs Git as the installation owner without replacing the Git index, recognizes unchanged binary files, and accepts only complete stable release tags.
- An update whose browser connection was lost keeps its saved intent; Recent Runs shows whether it is running, stopped or unconfirmed instead of allowing a second update.
- Command-line preparation reads the Agents database used by the running installation, checks the fetched update target, and leaves a failed-job result after a known admission refusal so a fresh attempt can proceed.
- Update and rollback launches keep normal Docker timeouts after a short readiness check, and saving job records no longer slows the Admin UI.
- Automatic transfer recovery now requires verified source-audio provenance and the guarded deferred dialplan path. Unsupported STT results retain ordinary dialogue. Recovery preserves original tool-entry presence, validates function-call response types/shapes, requires confirmed serial promise playback, and retains caller-input ownership through the final routing claim. Unicode route qualifiers are preserved (#933).
- Structured transfer recovery rejects retracted requests/promises, preserves destination names such as "After Hours", and invalidates on accepted listening speech before STT finalizes. Recovered serial promises use playback ownership/history fences; malformed nested arguments clarify safely, and failed recovered transfers speak a fixed failure response without exposing routing diagnostics or retrying (#933).
- Recovery rejects script recitations, keeps the queued transcript's speech snapshot through aggregation, and ignores protected post-TTS echo without changing STT delivery. Recovered tools wait for actual promise stream completion or confirmed stop. Recovery synthesis/startup has an independent eight-second deadline (#933).
- Kokoro with a local model folder now uses `voices/<voice>.pt` from that folder when it exists. Previously the bare voice name made `KPipeline` download the voice from HuggingFace in every new container, so on a slow or offline link the first greeting after a rebuild timed out (#930).
- Prepare completion loads the receipt binding from the packaged Admin layout; host preparation expands configuration placeholders on Python 3.6, and update pairing/build identity checks support older Git.
- Automatic recovery stops when an existing database snapshot fails instead of proceeding without preserved data. Full-backup and restore checks honor configured engine health endpoints and retain safe endpoint diagnostics on refusal, account for temporary verification storage, and clean up owned staging volumes after a refused restore.

### Security

- Build the updater and released CLI with Go 1.26, force fixed Debian zlib/libzstd/PAM runtime package floors, and use Admin `urllib3>=2.8.0,<3` after compatibility review. The recorded arm64 candidate scan verified the runtime fixes; standalone release artifacts still require tag-build verification.
- Include the updater and Admin images in CI Trivy build/scan/SARIF coverage, trigger scans for Admin frontend dependency changes, and preserve their scan artifacts.
- The Admin UI keeps `agents.db` and its `-wal` and `-shm` files readable only by their owner where the system allows it, and checks and changes permissions on the same file even if a link is swapped during opening (#918).
- Backup guidance keeps Agents data owner-only and uses verified private database snapshots in host backup examples (#923).
- Host recovery refuses shared files and unsafe links before it changes file ownership.
- The backup completion record contains no secrets or backup contents and does not loosen the permissions of the private backup.
- The maintainer approved a fresh v7.7.6-only residual security exception, with remediation review due 2026-12-31 or the next stable tag, whichever comes first. The validation matrix retains exact scanned local image IDs and limits. New-candidate Admin confirmation and a tag-time rescan remain required; no previous waiver carries forward.

## [7.7.5] - 2026-11-25

Prepared from verified main `408407d4`, covering nine merged PRs after v7.7.4:
#892, #893, #896, #897, #898, #899, #900, #901 and #903. The staged date remains
provisional until publication completes. See the [upgrade and API migration
notes](docs/MIGRATION.md#v774-to-v775) and [validation matrix](docs/baselines/golden/v7.7.5-validation-matrix.md).
Thanks to `hkjarral` for implementation/integration, `Andrew-Engelbrecht` for the
inactivity-fallback proposal, and `MVECoder` for the fax patch/reproduction and
Grok/noise reports. See [verified contributor roles](CONTRIBUTORS.md).

### Security

- The maintainer approved a fresh v7.7.5-only waiver of additional runtime,
  deployment, live-call and upgrade testing; existing evidence keeps its original
  revisions and unverified lanes. Required CI, automated/image checks, security
  assessment and review remain mandatory. This testing waiver does not approve
  remaining security findings, merge or tag. The v7.7.4 security exception does
  not carry forward; see the [current security disposition](docs/baselines/golden/v7.7.5-validation-matrix.md#security-disposition).

- The maintainer separately approved a [v7.7.5-only security exception](docs/baselines/golden/v7.7.5-validation-matrix.md#approved-v775-only-exception)
  for seven manifest alerts, the remaining Engine 10 / CPU 14 core-profile scan
  results and the disclosed Bookworm exposure/inventory limits. Release
  maintainers review remediation by **2026-11-29 or before the following stable
  tag**, whichever comes first. This is risk acceptance, not remediation or alert
  dismissal. The maintainer separately authorized merge/tag after final review and
  exact-main checks; the targeted CPU libzstd issue is fixed below.

- Require the Debian fix for CVE-2026-124851 in both stages of the Local AI CPU image. Builds stop if the installed `libzstd1` is older than `1.5.7+dfsg-1+deb13u1`.

- Mask numeric credential echoes in HTTP tool tests, short Bearer credentials in templates, and embedded credentials shared through YAML aliases. MCP password rotation can retain other credentials for the same command.

- Local AI connection checks report model readiness without returning the WebSocket URL or provider-supplied text.

- Preserve stored Agent credentials when a malformed JSON edit contains an escaped placeholder. Keep existing call metadata names compatible, mask sensitive names on reads, and record the call even when an enrichment field is rejected.

- Protect stored Agent credentials across reads, edits and support downloads. Editors retain unchanged values and preserve older opaque settings. The recovery YAML command now accepts `--redact` and warns before exporting credentials.
- Mask connection passwords and provider query values, protect campaign media URLs, and mask secret fields in lead and call metadata on operator reads and exports. Calendar discovery errors expose diagnostic categories without echoing provider inputs.

- Provider verification recognizes equivalent environment references and checks saved configuration before resolving a retained credential.

- Retained provider and MCP credentials are bound to the saved endpoint or stdio command. Destination-change errors identify the credential fields to replace.

- Treat stored webhook and tool URLs as complete credentials. Retained secrets require the same scheme, host and port. Templates and arguments use structural redaction while ordinary prose and public environment values remain visible.

- Added structural redaction coverage for tool URLs, template assignments, command arguments and public editor values.

- After 20 failed logins to an account within 15 minutes, restrict new attempts to recently authenticated client addresses for 15 minutes. Apply the signed-in session password budget to password changes and backup downloads.

- When redirects are enabled for Admin UI HTTP tool tests, check the scheme, hostname and effective port of every hop before forwarding the request.

- Check read responses and configuration previews for credential exposure, including managed tool details and support archives.

- Mask embedded credentials in URLs, templates, headers, provider settings and tool previews. Signed placeholders preserve secrets when settings move to the same destination. Credential file paths stay editable, and deleting an environment credential requires JSON null.

- Mask inline credentials in the YAML editor and structured configuration responses. Saving a placeholder preserves the stored value at its original location.
- Environment, wizard and tool responses hide stored credentials, including webhook URLs and operator-named credential variables.
- Protect login attempts by account and client address without locking a known operator out because of failures elsewhere. Backup password checks have a separate session budget. Configure trusted reverse proxies with `AAVA_TRUSTED_PROXIES`.
- Configuration backups require the signed-in operator’s current password. Scripts must send a JSON password in a POST to `/api/config/export`. Successful exports log the actor.

### Added

- Shared, sourced provider model/voice catalogs with generated Admin UI data,
  lifecycle labels and a deterministic CI gate covering runtime defaults,
  sample configuration, model/voice compatibility and catalog drift.
- Opt-in OpenAI modular Realtime TTS, Deepgram Flux TTS and multilingual Flux
  STT, model-aware Groq Arabic voices, Google Live Extended Thinking with
  explicit tool restrictions, and all 54 Kokoro voice/language choices.

### Changed

- Show the origin of a stored tool URL and provide a Replace control for supplying a new complete destination. Agent and setup forms identify where to store credentials.

- Added regression coverage for the exact columns written at call teardown on fresh, pre-upgrade and partially upgraded databases.

- Restored same-host proxy support for Admin UI HTTPS redirects and access logs. Login uses the socket peer unless the operator explicitly trusts its proxy chain.

- Recover damaged local configuration overrides in the YAML editor. The editor validates replacement settings and backs up the original file, with revision checks for concurrent edits.

- Begin loading the Providers page when its sidebar link receives pointer or keyboard focus.

- Call history applies each schema migration transactionally, retries concurrent startup, and continues recording on compatible newer schemas.
- The Admin UI shows whether a credential is stored and lets operators replace it without loading the old value into the browser.
- `GET /api/config/env` returns `{"set": true}` for a stored credential and `{"set": false}` for an empty one. Omit untouched credentials on save. See the [Admin API migration notes](docs/MIGRATION.md#upcoming-admin-api-changes).
- Refresh new-provider model defaults and remove retired suggestions while
  preserving explicit operator pins. Synchronize provider forms and the
  options API with the runtime catalog. See [provider migration and call
  acceptance](docs/Provider-Catalog-Updates.md).
- Explicit modular speech provider instances now own their settings and
  credentials; disabled or invalid role blocks cannot inherit a shared
  full-provider adapter. ElevenLabs output choices match implemented decoders.

### Performance

- Load Admin UI pages on demand, show navigation while checking setup, compress large responses, and cache fingerprinted build assets across visits.

### Removed

- Remove the unused external-media prototype, retired configuration components, HealthWidget and three superseded Local AI backend classes.

### Fixed

- Docker Services cleanup runs as a background job with progress, bounded execution and partial results. Reloading the page reconnects to the job, concurrent clicks share one cleanup, and disk usage refreshes after terminal outcomes.

- Grok sends the blind-transfer result once and skips the extra spoken turn when the parent response has already completed the handoff sentence. Transfer still waits for caller-facing playback to drain.
- Grok can retry a greeting once after pickup noise cancels it before any audio. A caller who starts a conversation takes priority.
- Preserve confirmed inbound fax redirects during call cleanup while releasing
  AVA's provider and media resources. Document late fax detection routing in
  FreePBX. Thanks to @MVECoder for the reproduction and original fax-only patch.
- Add an inbound-only, per-Agent inactivity fallback to configured extensions,
  queues or ring groups, with scoped destination validation and guarded handoff.
  Late provider disconnects preserve the caller after transfer ownership is claimed.
- Short inbound acoustic bursts preserve the remaining inactivity budget instead
  of refreshing the full timeout. Sustained speech and recognized caller turns
  retain protection. Add source-aware watchdog transition diagnostics; outbound
  opt-in behavior is unchanged.
  Preserve that budget across deferred pauses and classify sustained input even
  when its end arrives during output, processing, or suspension.

- Persist confirmed VICIdial terminal results before retrying a late Call History write. Clearing the log file path while file logging is enabled restores the standard path.

- The setup wizard resolves environment references in the ARI port and preserves credential edits made while saving. SMTP verification accepts equivalent numeric ports.

- Open call history off the async event loop. If an optional upgrade fails, continue recording in the existing schema while retaining required erasure protections.

- The raw YAML editor reports the location of malformed configuration and reloads after on-disk repairs. A failed read cannot overwrite the file with a blank editor.

- Check OpenAI Realtime TTS model access during pipeline readiness. Buffer
  caller utterances for OpenAI REST transcription and clean up playback
  when a pipeline greeting fails before or during audio.
- Handle Deepgram Flux v2 final turn messages and reasoning-model Think
  settings. Complete queued Google Extended Thinking audio at interaction
  IDLE without ending an interaction on an intermediate utterance.

## [7.7.4] - 2026-11-22

Prepared from main `15cc1e7e` after v7.7.3, covering 19 merged PRs. Includes
SenseVoice STT, Grok speech/voice controls, calendar corrections, audio and
telephony lifecycle recovery, and shared Local AI security hardening. The date
is provisional until publication approval. See the [migration guide](docs/MIGRATION.md#v773-to-v774)
and [validation matrix](docs/baselines/golden/v7.7.4-validation-matrix.md).
Thanks to `comedianhhh`, proposal author `LauraGPT`, reporter `MVECoder` and
maintainer `hkjarral`; verified roles are recorded in [contributors](CONTRIBUTORS.md).

### Security

- Integrate the already-merged Torch/Transformers hardening from #712. The
  maintainer approved a [v7.7.4-only security exception](docs/baselines/golden/v7.7.4-validation-matrix.md#v774-only-security-exception)
  for the seven remaining manifest alerts, recorded image findings and listed
  Bookworm exposure, retaining the documented access/input controls. Release
  maintainers review remediation by **2026-11-29 or before the next stable tag**,
  whichever comes first. This is risk acceptance, not package remediation or
  dismissal of alerts; future releases need their own disposition. Tag remains held.

- Update CPU Local AI builder/runtime `libc6` and `libc-bin` explicitly and
  require Debian Trixie version `2.41-12+deb13u5` or newer. Cached base images and
  lean profiles cannot silently retain the older packages; a stale mirror fails
  the build. Backend/model pins and the existing zlib floor are preserved (#889).

### Added

- Grok providers can set playback speed, reasoning effort, transcription hints and spoken pronunciation replacements in YAML or Admin. The PCM fallback preserves playback speed, and the config loader reports unrecognized Grok field names (#886). The provider editor supports versioned Grok Voice 3.0 selection and preserves existing model pins. Setup now links to current xAI pricing and explains AVA’s configurable long-session warning.
- **SenseVoice STT in Sherpa offline mode** ([#407](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/407)): `stt_backend=sherpa` with `sherpa_model_type=offline` now auto-detects SenseVoice model directories (`model*.onnx` + `tokens.txt`) and loads them through the bundled `sherpa-onnx`, with no new dependencies. New `SHERPA_SENSE_VOICE_LANGUAGE` (`auto|zh|en|ja|ko|yue`) and `SHERPA_SENSE_VOICE_USE_ITN` settings are available in the Models page, Environment page and Health widget (the Local Provider editor links to these global controls), are persisted to `.env`/YAML, are verified after a switch even when the model path is unchanged, and roll back on failure. Runtime status reports the model family and effective settings. Models without SenseVoice metadata are rejected with a diagnostic before native loading instead of terminating the server. Emotion and audio-event tags are kept out of transcripts. Catalog adds the int8 SenseVoiceSmall export (zh/en/ja/ko/yue); applying it from the Models page selects offline mode unless an operator chose a mode.

### Changed

- **Local AI dependency security:** update Torch, TorchAudio, Transformers, and Hugging Face Hub together. Constrain optional backend installs to the shared pins and keep MeloTTS synthesis and T-one builds compatible with the patched dependency set. Faster-Whisper can load a cached model when a proxy connection fails.
- Run branch-based CI on `main` and validate release candidates at an exact
  commit on `main` as part of retiring the legacy development branches.

### Fixed

- Grok calls routed from another provider now use the Grok instance’s default when the inherited Agent voice belongs to a different catalog. Per-call overrides and clone IDs retain their values. Logs identify the voice sent and any different voice confirmed by xAI (#884).
- The Grok provider and Agent editors now share the 28 built-in xAI voices and continue to accept custom cloned voice IDs (#883).

- **SenseVoice final review:** overlapping Admin model switches are rejected for the entire apply/verify/rollback lifecycle, failed switches restore absent environment overrides, dry-run changes retain their pending reload across concurrent requests and degraded model loads, invalid native metadata values (including float32 overflow and unsupported numeric syntax) are rejected, failed UI applies retain pending settings, normalization-vector dimensions are checked before native decoding, displayed settings match model-switch payloads, and SenseVoice selects have accessible labels (#879).

- **SenseVoice Environment apply:** language and ITN changes now request Local AI container recreation, including when removing an override. The Environment page retains the pending action after refresh until the running container matches the saved environment (#879).

- **Voicemail announcement drain:** voicemail uses the shared deferred handoff owner and waits for correlated provider completion (or pipeline playback) plus caller transport drain before leaving Stasis. Incomplete announcements cancel safely; uncertain ARI requests cannot trigger recovery speech, hangup, or replay. Submitted-request cancellation retains uncertainty evidence even after a newer routing owner takes over, and native hangup rechecks ownership inside its bounded request task. Call History distinguishes announcement, accepted, cancelled, and uncertain handoffs, and preserves the same cleanup reporting outcome as post-call tools when a request settles during teardown (#863).
- **ARI lifecycle recovery:** voicemail reports rejected or uncertain dialplan handoffs accurately without taking ownership back from a potentially transferred caller. Native hangup checks acceptance and retries safely; pre-call hold playback is stopped on completion, failure, cancellation, and caller cleanup, including late starts (#863).

- **Runtime state cleanup (#864):** release call and stream diagnostics during disconnect and teardown, preserving replacement connections and once-per-call logging across responses. Reject late producer sends and diagnostic updates once call teardown starts. Cancelled or replaced streams can no longer retain rejected speech or revive output through file fallback; healthy transport failures retain their fallback path. Deferred cancellation and late playback-finish events preserve inactivity-notification suppression after ownership loss. Bound outbound endpoint probe caching with TTL eviction and a 1,024-entry limit while preserving endpoint probing and route selection.
- Provider input gain now uses a smoothed level follower, sample ramps, a configurable noise floor, and peak headroom limiting instead of normalizing every frame independently. Excessive-gain logs are bounded per provider session with a cleanup summary; low-energy diagnostics require a nonzero-audio window rather than alerting on startup silence (#853).

- **Outbound voicemail drop** (#862): campaigns saved with voicemail drop disabled can start without a voicemail recording and retain that setting through origination and AMD; MACHINE/NOTSURE hangs up without playback and records `machine_detected`. Enabled campaigns retain recording requirements and legacy enabled defaults. Running edits and Start now validate the merged recording state atomically; missing campaign/recording or unconfirmed playback fails closed as `error` without a beep or replay, with hangup cleanup even on persistence failure. Terminal attempt/lead writes retain independent recovery ownership, use conditional generation guards, and recover conservatively after restart without replaying audio.
- **Google Calendar title-prefix availability** ([#867](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/867)): new AVA bookings remain busy across calls and restarts without changing their titles. Timed and all-day Busy events respect cancellation, transparency and exclusive calendar-local dates, including DST changes. Older unmarked bookings retain existing filtering and need the documented one-time busy-prefix title repair.
- **Google Calendar future appointments** ([#866](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/866)): availability excludes elapsed starts before applying result limits in both availability modes and across selected calendars. Booking rejects starts at or before the current time with guidance to confirm a new future slot.
- **Google Calendar datetime handling** ([#865](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/865)): availability and bookings now preserve `Z`/offset instants while keeping naive inputs calendar-local. Event payloads retain DST offsets. Google and Microsoft suggestions share a DST-aware grid that includes both repeated-hour folds in chronological order, skips nonexistent times, and preserves elapsed slot durations. Range clipping, busy subtraction, aggregation and containment compare instants across repeated hours. Offsetless timed API events use their endpoint or target-calendar timezone and malformed bounds fail closed. Updated provider/runtime/UI guidance and documented compatibility for custom prompts that relied on offset stripping.

- **Hangup intent:** requests to "hand off" to a person, reports that "the call dropped," and "and call me back" no longer become end-call markers during fuzzy normalization (#854). The "and the call" STT correction now requires a whole command and preserves optional "please"/"now" modifiers for custom markers; genuine end-call requests and configured marker policies remain supported.
- Targeted Codex reviews now reserve more room for reasoning, retry confirmed token exhaustion once with a larger bounded budget, and report safe response metadata while continuing to reject incomplete or refused reviews.
- **Static defects (#856):** restore Local AI backend registry/schema endpoints using the configured server URL; emit streaming warm-up logs with calculated buffer values; preserve Google Live input resampling history across frames and reset it at connection/rate boundaries. Remove unused broken ARI streaming cleanup and legacy Kroko implementations.

- **Calendar slot rounding** ([#855](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/855)): Google and Microsoft Calendar suggestions round interval starts with nonzero seconds or microseconds up to the next slot boundary, preventing suggestions before the free interval or overlapping the end of a busy event. Both tools now share the same slot builder.
- Google Live engine-gated greetings now retain input protection until caller-facing transport drain (#849). The configured post-TTS guard also silences continuous Google input on AudioSocket and shared RTP/WebSocket ingress (#850), with transport quiet time credited and accepted interruption preserved. Gemini 3.8 native full-duplex input remains unchanged; Admin help documents applicability.
- **Local AI status:** the Models page now falls back to a current health check when live status is stale or expired, preventing cached failures from showing a healthy server as disconnected and cached readiness from hiding an outage.

## [7.7.3] - 2026-11-13

Release preparation from main `00c32c49` after v7.7.2. Includes 23 merged PRs
covering transfer/audio recovery, recording downloads, Admin lifecycle safety,
and compatible dependency and tooling migrations. See the [migration guide](docs/MIGRATION.md#v772-to-v773)
and [validation matrix](docs/baselines/golden/v7.7.3-validation-matrix.md).
Thanks to Chris Wilson (`cswilsnetex`), proposal author `lucivan212`, `hkjarral`,
and Dependabot. See [contributors](CONTRIBUTORS.md) for their verified roles.

### Added

- Call History authenticated WAV downloads and recording refresh/error states, with request cancellation and audio/URL cleanup when leaving call details (Refs #767).

- **Attended transfer caller briefing:** `attended_transfer` accepts optional
  `caller_name` and `call_reason` and uses them to fill the existing
  `{screened_*}` announcement placeholders. The model is told to pass only what
  the caller actually said. Values are normalised and capped (80 and 200
  characters; control and format characters are dropped, but the joiners U+200C
  and U+200D are kept) and kept out of tool results and out of the tool's and
  engine's own logs. Placeholder values such as `unknown` or
  `N/A` are treated as missing. The speech backend receives the rendered
  announcement text and may log it. Call history now redacts
  a `call_reason` parameter on any tool, as it already did `caller_name`. In
  `caller_recording` mode, `attended_transfer` ignores `caller_name` and
  `call_reason`. The default announcement is unchanged. Local-provider parser
  debug logs omit tool argument values across all supported wrapper formats.

- **Attended transfer announcement voice:** new optional
  `tools.attended_transfer.tts_provider` (a pipeline TTS component key such as
  `google_tts`) and `tts_options` (`voice`, `language`) let a configured
  provider speak every attended-transfer prompt. Unset keeps Local AI Server
  TTS. A set provider fails closed, with no fallback to Local AI Server or
  another provider, and is synthesized before dialling while the caller hears
  hold music; if that fails, no call is placed and the agent continues with
  the caller. `ai_briefing` still needs Local AI Server LLM capability to write
  the briefing. The Admin UI adds an Announcement voice selector backed by
  `GET /api/config/providers/tts-options`.

### Changed

- **Provider forms and Tools apply status:** scope modular subtype selection to
  the current capability/type and preserve custom drafts across switches. Initialize
  full-agent defaults without dropping settings. Report lost Save/Apply responses
  as unknown and recover from verified engine configuration state with a read-only
  Refresh status action. Preserve drafts and avoid replaying writes during recovery.
  Lower the frontend lint ceiling from 820 to the verified 817 warnings.

- **Environment and email-template lifecycle:** serialize Environment saves,
  refreshes, tests and Apply confirmations; ignore obsolete authentication/read
  responses and recheck drift before clearing pending changes. Report scheduled
  Admin restarts and unknown Apply status without claiming readiness. Scope email
  drafts/previews to each opening and current inputs, lock pending template saves,
  and preserve failed drafts for retry. Lower the frontend lint ceiling to 820.

- **Models and setup lifecycle:** ignore obsolete model/status responses, pin
  resumed downloads to their job IDs, and stop page-owned reads and timers after
  navigation. A changed Wizard model selection no longer inherits completion
  from an older download. Make one automatic Local AI start attempt per completion
  view, with explicit retry after failure or readiness timeout. Preserve manual
  model/backend choices when reconciling language changes. Keep accepted downloads
  tracked across selection changes and serialize further downloads/setup saves
  until completion, with read-only recovery when job status is unknown.

- **Updater UI lifecycle:** bind previews and confirmations to the current target
  and options, prevent duplicate update/rollback submissions, and ignore obsolete
  job/log responses. Keep restored jobs locked until their state is known, poll
  sequentially through recovery, and retain accepted job IDs after navigation.
  Reconcile uncertain submissions with active server jobs and allow read-only
  recovery from Recent Runs, including when browser storage is unavailable.
  Lower the frontend lint warning ceiling from 868 to 843.

- **Call Scheduling ownership:** discard obsolete campaign/filter/page responses,
  hide old lead rows during view changes, and recheck lead ownership before
  applying confirmed actions. Preserve the current view when old operations finish.
  Refresh pending-lead guidance with statistics, keep readiness unknown without
  current statistics, and continue detail polling when the campaign list fails.
  Clear selection, reset pagination and revoke lead actions when the archive view changes.

- **Calendar setup regression coverage:** wait for asynchronous attempt inspection
  before asserting operator-check resets, with an explicitly delayed mock response.

- **Admin frontend TypeScript:** clear application and test compiler debt and require
  typechecking through the frontend CI gate. Correct Remote Agent error rendering,
  nullable form values, status-card actions and transport-field descriptions while
  retaining strict checking and the ES2020 target.

- **Admin frontend React migration (#750, #220):** upgrade React and React DOM
  together to 19.3.1 with matching React 19 type packages and a compatible Lucide
  release. Preserve Node 22, existing security overrides, and operator settings.
- **Admin action feedback (#344):** show pending spinners and prevent repeated
  Call History deletes and Pipeline/Profile saves/deletes. Preserve confirmations
  and deletion safeguards; failed Pipeline saves now retain the editable draft
  for retry. Editors stay locked until a pending write settles.
- **Streaming greeting controls (#754):** show saved zero/custom/unset values, keep
  unsupported controls read-only, and explain ExternalMedia provider versus pipeline
  applicability using configured Agent routes. Preserve YAML and runtime behavior.

- **Admin backend dependencies (#783, #220):** upgrade psutil from 5.9.8 to
  7.2.2 for system metrics and Local AI hardware recommendations.
- **Admin frontend tooling (#220, #722):** use Node 22 (minimum 22.12) for
  frontend CI, Docker builds, and local development; upgrade Jest DOM to 7.0.1.
  Preserve the existing ESLint versions, configuration, and warning threshold.

- **Admin backend dependencies (#816):** update FastAPI to 0.162.0, Pydantic to
  2.14.3, python-multipart to 0.0.33, WebSockets to 17.4, and the bundled
  FFmpeg decoder package to 0.8.1.

### Fixed

- Call recording discovery now rejects ambiguous exact-ID matches and symlinks, hides filesystem paths, and handles empty files by codec. Playback and downloads use private snapshots with byte-range support and identical WAV bytes; SoX explicitly decodes GSM/compressed WAV to PCM16 with accurate WAV lengths; no catalog or database migration is introduced.

- Restore Local AI GPU builds with WebSockets 17.4 by packaging the same Python 3.11.15 interpreter in the CUDA builder and runtime images. Keep engine and Local AI WebSockets pins aligned; CUDA and model dependency versions are unchanged.
- **Deferred transfers:** a deferred blind, attended or live-agent transfer no
  longer waits forever when the model sends no audio after the tool result. The
  new `tools.transfer.deferred_silent_commit_timeout_sec` (default 4 s, 0
  disables, Admin UI field) commits it through the normal path. The timer starts
  once the tool result has been sent to the model, pauses while the caller is
  talking and restarts after a barge-in that cuts the reply. Behaviour changes
  only when no reply audio follows; handoff announcements and pipelines are
  unchanged.

- **Attended transfer destination hangup:** behavior change. A destination that
  answers and hangs up before accepting no longer ends the caller's call. AVA
  treats it as a decline: MOH stops, the AI resumes, the failure is recorded as
  `target-hangup` (or `declined` if the decline digit came first), and
  non-Google providers play `caller_declined_prompt`.
  Accepted legs, onward-transfer replacement and pickup ownership are unchanged.
  The screening handler no longer fails on a cancelled DTMF wait when the leg is
  retired. Late AI briefing generation or persistence cannot recreate a cleared
  transfer, interrupt caller recovery, or start playback for a retired attempt.
  Hangup classification uses the call's captured decline digit across config
  reloads, matching the answer handler and failure recovery.
  The final frontend gate now waits for A2A validation and the restored Save &
  Apply control instead of racing the editor's closing state.

- **Attended transfer settings:** the answer handler and failure recovery now
  retain settings from the call-start tool snapshot when available. Calls without
  a snapshot keep the existing generation/global configuration fallback. Helper
  RTP bind settings remain process-wide; unavailable binds or helper startup
  failures still follow `stream_fallback_to_file`. Inherited helper advertise addresses follow the
  active server bind across reloads, while explicit NAT addresses are preserved.
  Failed RTP socket setup releases its reserved port and closes any created socket,
  so repeated bind failures cannot exhaust the shared range for later calls.

- **Admin frontend dependencies (#823):** retain React Refresh ESLint plugin
  0.4.x with ESLint 8 so clean frontend installs succeed. Keep the ESLint 9/10
  migration separate from the compatible dependency updates.

- **AudioSocket inbound audio:** since v5.1.7 a function-local `import audioop`
  in the AudioSocket audio handler made every earlier `audioop` call fail
  silently. With it removed, the first-frame "AudioSocket frame probe" logs
  again and "Inbound PCM guard RMS" reports real levels. The energy barge-in
  fallback for non-continuous providers, and pipeline barge-in with TALK_DETECT
  off, react to caller speech again. The first-frame byte-swap check is now
  log-only, because AudioSocket frame headers define the format and a quiet
  16 kHz first frame could otherwise swap the whole call. Per-frame DC removal
  stays disabled, as it has been since v5.1.7, because subtracting each frame's
  mean adds a frame-edge artifact measured at -15 to -30 dB relative to speech.

### Security

- Update the Admin frontend lockfile to follow-redirects 1.16.3, preserving
  custom sensitive-header handling across JavaScript realms when Node clients
  follow redirects (GHSA-mrwp-f3q8-3g9p).
- The maintainer accepted the remaining dependency/image findings and Bookworm
  zlib exposure for v7.7.3 only. The [security exception](docs/baselines/golden/v7.7.3-validation-matrix.md#v773-only-security-exception)
  records the covered baseline, controls and review deadline.

## [7.7.2] - 2026-11-08

Prepared from main `77c03386` through #820 and the security fixes in #822. This
patch release includes optional A2A delegation, guided first-call setup, media and calendar reliability fixes,
and installer recovery improvements. See the [migration guide](docs/MIGRATION.md#v771-to-v772)
and [validation matrix](docs/baselines/golden/v7.7.2-validation-matrix.md) for the
upgrade path, existing evidence and security disposition. Supported trains
remain 7.7.x and 7.6.x.

Thanks to Chris Wilson (`cswilsnetex`) for Calendar retries and YAML comment
preservation, `pi0n00r` for A2A and remote PBX guidance, `jjaroztegi` for media
reports and reproduction, `ibewackofreak` for the installer report, and
`hkjarral` for implementation and validation. See [contributors](CONTRIBUTORS.md).

### Changed

- **AI-assisted UI guidance:** add per-setting design and verification checklists
  to `AVA.mdc` and the contributor workflow, covering UI controls, validation,
  persistence, runtime activation, and PR evidence or explicit UI exceptions.

### Added

- **A2A Admin setup (#817):** configure remote A2A endpoints, managed Bearer
  credentials and execution limits in Tools; assign access under Agents → Tools
  with an A2A badge. Preserve YAML-defined settings, protect assigned tools from
  deletion, and omit disabled tools from model offers while retaining Admin
  catalog discovery.

- **A2A agent delegation:** add an optional YAML-configured in-call tool that
  delegates one bounded text request to a separately deployed Agent2Agent 1.0
  service through the official SDK. Agent Card discovery is public; authenticated
  task traffic stays on the configured origin, credentials come from managed files or the
  Engine environment, and uncertain requests are never retried automatically.
  Keep other tools available when an A2A entry is invalid at startup or Admin
  cannot reach the Engine. Cancel known remote work on Google Live teardown
  and preserve uncertain outcomes when a task connection is lost.
  Keep the transport open through bounded remote cancellation when a caller
  hangs up during timeout cleanup, then propagate the original hangup signal.

### Fixed

- **First-call onboarding:** distinguish preflight environment preparation from
  saved setup; preserve existing installations and resume unfinished onboarding.
  Generate Agent-backed dialplans with the effective Stasis name and no forced
  provider/pipeline override. Guide same-host/remote media configuration, report
  engine readiness separately from saving, and include FreePBX/plain-Asterisk
  routing plus explicit test-call acceptance. Reopen merged settings, retain
  non-secret tab drafts, and keep passwords/keys out of browser draft storage.
  Keep repair pages reachable for corrupt existing configuration; validate before
  resetting setup progress or saving CLI changes, and return safe startup errors.
  Align Agent/CLI dialplans and first-call documentation. No runtime routing or
  Agent database migration changes.

- **Local config comments (#809):** Admin UI saves keep the comments an
  operator wrote in `config/ai-agent.local.yaml` instead of rewriting the file
  without them. Comments stay with their keys and the file keeps its indents.
  Comments between list items are lost when that list changes. A save that
  migrates an inline secret, encounters environment variable references, or
  cannot verify the round trip writes the plain YAML dump. The setup wizard
  performs the rewrite in a worker thread.

- **Streaming playback (#808):** add opt-in Asterisk-owned WebSocket pacing
  (`websocket_media.output_pacing: asterisk`, default remains `legacy`), retaining
  flow control and completion fences. Separately admit OpenAI's buffered audio
  tail before natural completion, including short clips; discard interrupted
  output. Add an Output pacing selector with saved/running status under Audio
  Transport → WebSocket. Preserve provider pacing in file mode, use confirmed
  remote playback marks for Grok interruption history, and contain OpenAI
  admission failures to the response instead of resetting its session. Bind
  Grok acknowledgments to the queued item/content, fail overflowing remote-clock
  calls visibly, and report aborted announcements as failed rather than spoken.
  Retain terminal notification when cancellation interrupts a claimed farewell.
  AudioSocket/RTP scheduling is unchanged. Reporter mock validation on certified
  22.8-cert4 confirms gap removal, complete tails and controlled lifecycle
  behavior; other providers/pipelines still require qualification. See
  `docs/ISSUE_808_TESTING.md` for evidence, comparisons, captures and rollback.

- **Remote PBX checklist:** stop presenting an empty local Asterisk preflight
  manifest as an error when Ava is configured to use Asterisk on a separate
  host; retain live ARI/module status and identify PBX configuration checks as
  remote-host work. Explain that restoring missing Ava-host audit evidence
  requires write-enabled preflight and also applies system/configuration fixes.

- **Consistent Docker builder/preflight (#802):** share one build policy across
  installer, CLI updates, GUI builds, updater bootstrap and packaged rollback.
  Default to the active context's built-in builder; honor explicit overrides
  without global changes or silent retry switches. Check capabilities and actual
  builder readiness under the executing identity, validate exact Bake targets,
  and explain DNS/registry/storage failures without overwriting daemon settings.
  Repair missing CLI capabilities using platform packages instead of an old
  amd64-only Buildx download.
  Load direct updater-image builds into Docker when using custom builders so
  successful builds can immediately start the updater.
  Scope private environment creation separately from data/media permissions so
  the UI runtime can write after a root-run or partially applied preparation.
  Clarify admission, drain and visibility requirements for manual recreation.
  Accept older Compose exports containing unused Bake definitions while keeping
  the selected group/targets scoped; make UI recovery snippets self-contained
  and warn about placeholder JWT secrets during read-only preflight.
  Add `install.sh --ui` for management-first onboarding; manual base-image pulls
  are unnecessary. Existing call guards and pending-action recovery remain intact.

- **Fresh-install Docker builds (#802):** route Quick Start, preflight, installer,
  and Admin UI setup/rebuild paths through the entitlement-aware Compose build
  helper. Preserve project/Compose overlays, no-cache rebuilds and backend build
  arguments through the scoped `network.host` fallback. Start only after a
  successful build with `--no-build --pull never`, so Compose cannot repeat the
  rejected build during startup. No global Docker entitlement override is needed.
  Recovery hints also build a missing Admin UI image and retain standalone Compose
  selection even before the full Compose check has run. Document matching Compose
  selection for build/start snippets, including older standalone-helper recovery,
  and clarify CPU/GPU layer settings. Separate wizard completion from engine
  startup, retain no-cache in legacy recovery, and use the selected Compose mode
  for first-login instructions. Keep Admin UI recovery scoped to that service,
  require call drain before engine recreation, and make password lookup independent
  of prior shell state or Docker when running the backend directly.

- **AudioSocket caller squelch (#799):** prevent a first speech frame from
  poisoning the noise floor and muting the whole utterance when quiet onset
  frames are absent. Classify before updating the noise estimate and exclude
  detected speech during onset confirmation. Use call-local WebRTC evidence to
  recover from sustained non-speech noise even if it initially opens the squelch,
  preserving configured energy thresholds and hysteresis. Bound framing/resampling
  to the detector copy; expose substitution and per-call totals in diagnostics.
  Preserve unknown-evidence packets, including incomplete/oversized detector frames,
  without counting them as suppressed. If the detector is unavailable, preserve
  caller audio with a once-per-call warning.
  RTP, Media WebSocket, pipelines and no-input timeout detection are unchanged.

- **Microsoft Calendar lost create:** a `create_event` whose POST timed out
  before reaching Graph no longer leaves the call unable to book, or unable to
  cancel its other bookings, once a resend goes through. The identical
  in-process retry resends the first request on the same `transactionId`, so a create that
  landed unseen should come back as the same event, and the event is read back before
  it is reported. A Graph 400 `ErrorDuplicateTransactionId` is reported as
  uncertain, not as a failure.

### Security

- Update Engine `msgpack` to 1.2.3 and `dnspython` to 2.9.2. Require Debian's
  DSA-6613-1 `zlib1g` fix in the Trixie-based CPU Local AI runtime image (#822).
  Use Python 3.11 for source installs and local Core tests, matching the Engine
  container and CI.
- The Bookworm Engine, Admin UI and updater images retain an affected `zlib1g`
  package. The maintainer approved a v7.7.2-only exception pending a vendor fix
  or image-base remediation. See the [validation matrix](docs/baselines/golden/v7.7.2-validation-matrix.md#security)
  for advisory IDs, exposure limits and the review deadline.

## [7.7.1] - 2026-10-30

Release preparation from main `a6cfc5f8`, after v7.7.0. Included PRs:
#777, #778, #784, #785, #787, #789, #791, #792, #794 and #795.
The maintainer chose the patch tag while retaining the merged transcription and
template capabilities. See [migration](docs/MIGRATION.md#v770-to-v771) and the
[validation matrix](docs/baselines/golden/v7.7.1-validation-matrix.md) for additive
state, changed modular Google defaults, reused evidence and the fresh scoped
testing waiver. Merge and tag publication remain held for approval; the date is
staged metadata, not proof of publication. Supported trains remain 7.7.x/7.6.x.

Thanks to @pi0n00r and @pcbeingused333 for code/tests, @abaichuan1017 (Kai) for
Local pipeline diagnostics documentation, @Andrew-Engelbrecht for upgrade report
#790, @lucamancusodev for transfer/notification reports, and @hkjarral for
implementation/maintenance. Preserve NC/Debian commit co-authorship without
inventing account identities; see [CONTRIBUTORS.md](CONTRIBUTORS.md).

### Added

- Extend shared template guidance, highlighting, examples and synthetic previews
  to Pushover title/message fields in all three phases. Report safe field-specific
  errors and wait for a current valid review before staging enabled HTTP or
  Pushover tools, preserving separate recipient/test actions and saved templates.

- Add transcript-so-far payloads to in-call HTTP tools, with phase-specific
  examples, variable guidance, template validation and synthetic previews across
  pre-, in-, and post-call HTTP tools. Preserve actionable preparation errors in
  Call History and support exports, and align explicit HTTP tests with runtime
  rendering instead of sending malformed JSON as raw content (#766).

- Add an authenticated, OpenAI-compatible local transcription API with
  bounded multipart uploads, killable FFmpeg decoding, and a one-job isolated
  STT worker. Live-call sessions take priority and preempt batch work; backend
  failures remain errors rather than successful empty transcripts (#784).

### Changed

- Present Calendly as an optional provider and document appointment booking through
  the existing Streamable HTTP MCP route; calendar safety remains the reviewed
  MCP server's responsibility (#778).

### Fixed

- Order Google Live transfer-failure recovery after the originating tool response,
  and recover background caller-recording failures with correlated history and
  caller cleanup. Preserve immediate invocation IDs before dialing and safely
  render unknown legacy transfer actions in Call History (#795).
- Notify Google Live when an attended transfer fails after initiation, so it
  stops claiming the connection is still in progress. Deduplicate recovery,
  preserve caller/new-attempt ownership, render transfer prompt variables, and
  show initiation and terminal outcomes separately. This does not enforce a
  two-attempt limit or resolve every PBX failure in #793.

- Keep HTTP template previews accurate for repeated environment references and
  explicit test values; reject unsupported pre-call JSON variables. Mask escaped
  credential echoes and use fixed API error messages. On initial startup, omit
  malformed HTTP tools while keeping valid tools available; preserve atomic
  rejection of invalid reloads and strict routing/Pushover policies (#766).
- Handle invalid Agent-inline HTTP templates through the existing fail-closed
  policy path. Normalize webhook methods before summary/preparation, clear
  conflicting pending Content-Type rows when applying JSON examples, and mask
  percent-encoded credential echoes with either hexadecimal letter case (#766).

- Keep tools that are not in-call out of the OpenAI streaming LLM request, as the
  non-streaming path already does, so a streaming turn cannot be offered pre-call or
  post-call tools.
- Resume interrupted updater Docker actions after Git has already advanced,
  honor `--rebuild=all` at the same commit, and recover Compose/Bake host-network
  entitlement failures with an explicit, scoped Bake build. Keep active-call
  checks and stopped Local AI behavior during recovery (#790).
- Audit upgrade/rollback recovery: build images before recreation, fail closed
  on unknown active-call state, recheck calls after long builds, preserve
  interrupted branch checkouts, and archive pending actions after rollback.
  Use coherent host SQLite snapshots instead of copying live WAL sidecars;
  reject unmapped database overrides and reused backup IDs. Add a packaged/manual
  Compose build helper,
  explicit Buildx dependency, and complete manual/release recovery guidance (#790).
- Preserve configured Compose project names in manual recovery commands; require
  verified remote drain for inference-only host runtime changes, including
  Compose rollback reconciliation from older job plans. Harden journal
  reads and Unix directory persistence, and check container snapshot integrity
  before using it for recovery (#790).

- Initialize Ollama's system prompt from the resolved call options, with a context
  fallback, and retain it when trimming `/api/chat` history to ten messages so
  configured instructions remain present throughout longer calls (#792).
- Update the Google modular LLM default and Admin UI suggestions to Gemini 3.8
  Flash, replacing retired Gemini 1.5 defaults. Omit unsupported temperature and
  top-p parameters for Gemini 3.6+ while preserving older-model behavior and
  existing saved model selections. Grey out temperature for Gemini 3.6+ with
  persistent helper text, preserve its saved value, and re-enable editing for
  models that support it, including correct handling of Gemini 3.5 Flash and
  Flash-Lite. Omit unsupported candidate counts for Gemini 3+, remove ineffective
  example sampling settings, reserve thinking room for isolated summaries, and
  reject token-truncated responses instead of reporting them as complete. Select a
  complete candidate even when another is truncated, and send live-call truncation
  through the normal guarded TTS path with an apology instead of silence; summaries
  still fail without partial text (#785).

- Prevent an older Local AI `AgentAudioDone` from hanging up an Asterisk-owned
  farewell before `sound:goodbye` finishes. Reserve the farewell before tool
  execution, match its exact ARI playback ID and terminal state, and report
  missing or failed playback as unconfirmed. Treat ARI `done` as a terminal
  boundary, which also includes stopped/canceled playback, without claiming
  uninterrupted or audible delivery. Bound the ARI playback-start request so
  a stalled request cannot hold the farewell gate for minutes. Preserve
  `agent_hangup` in lifecycle logs and post-call tools when the Asterisk farewell
  initiates termination. Keep farewell ownership across Local listener replacement
  while allowing caller teardown to cancel its finalizer (#786).
- Cancel local transcription on HTTP disconnect and reap decoder/worker work
  before releasing batch admission. Give full LocalProvider setup and greetings
  live-call priority before the first incoming audio frame (#784).
- Restrict transcription uploads to approved audio demuxers and local file input
  so crafted playlists cannot recursively reopen the uploaded file (#784).

- Backfill Calendly's durable privacy marker when opening pre-marker journals and
  preserve it before disconnect removes credentials. Individual and retention
  deletion keep erasure retries across temporary journal absence and restart,
  including previously disconnected installations. Preserve the prior erasure
  contract for legacy History rows when all adapter files are absent before first
  startup; new history on unused installations remains queue-free. Treat blank
  optional Calendly paths as defaults throughout deletion and recovery so they
  cannot block history purges. Unreadable or invalid footprint paths retain
  erasure work without blocking individual deletion or retention (#778).

## [7.7.0] - 2026-10-24

Additive integration and operator-experience release, prepared from main cutoff
`9b58ddbd`. Included PRs: #744, #745, #746, #755, #760, #761, #762, #763,
#768, #769, #770, #771, #773, #774, #772 and #775. The backup-safety prerequisite
is merged; release metadata does not itself publish the tag.
Open Dependabot and unrelated contributor PRs remain excluded.

New functionality includes native Calendly booking, named Pushover tools,
in-call HTTP summaries, opt-in Teams meetings and the refreshed Agents workspace.
There are additive Agent appearance columns and a Calendly integration journal;
existing provider/model/transport/Audio Profile defaults remain unchanged.
See [migration](docs/MIGRATION.md#v764-to-v770),
[integration backups](docs/INTEGRATION_BACKUPS.md), and the
[validation matrix](docs/baselines/golden/v7.7.0-validation-matrix.md).

Contributors: [@pcbeingused333](https://github.com/pcbeingused333) (CLI/pipeline
code and tests), [@hkjarral](https://github.com/hkjarral) (implementation and
maintenance), [@lucamancusodev](https://github.com/lucamancusodev) (reports and
requirements), [@pi0n00r](https://github.com/pi0n00r) (greeting/discovery proposals),
and [@MVECoder](https://github.com/MVECoder) (announcement report). Preserve
existing attribution and co-authorship; see [CONTRIBUTORS.md](CONTRIBUTORS.md).

### Security

- Preserve private integration credentials and a coherent Calendly journal snapshot
  before CLI/recovery updates (#775); fail closed on unsafe or unreadable state.
  Never automatically restore booking state during application rollback. See
  [backup and recovery boundaries](docs/INTEGRATION_BACKUPS.md).
- Support moves to 7.7.x/7.6.x at publication; 7.5.x support ends then. Existing 7.5.x
  HTTP-template mitigation is not a claim of a shipped backport.
- Known dependency alerts remain documented. No blanket security-clearance claim.

### Added
- Refreshed Agents workspace with searchable cards/list views, configured-tool summaries,
  larger AVA avatars, male/female appearance presets and custom image uploads. A routed,
  tabbed settings editor protects unsaved changes and sends only edited fields. Appearance
  uses additive SQLite columns and is included in existing database backups; see
  [upgrade and rollback guidance](docs/AGENTS_EXPERIENCE_ROLLOUT.md).
- Native Calendly v1 booking with a guided single-account connection, per-agent appointment selection, explicit setup tests, durable submission/duplicate guards, and bounded positive reconciliation. Calendly handles configuration, invitations, and later booking changes; uncertain writes are never automatically resubmitted.
- Native Pushover as a named tool in the existing pre/in/post-call workflow, with normal Agent selection, configurable descriptions/templates, masked per-tool credentials, multiple enabled user/group recipients, one shared summary per invocation, generic phase defaults with optional CRM customizations, official documentation links and explicit previews/tests.
- Provider-backed in-call HTTP summaries with safe placeholders, failure policy, combined timeout budgets and independent generation diagnostics.
- **Initial greeting readiness (#752):** opt-in AudioSocket/ExternalMedia streaming
  guard with bounded inbound-media waiting and paced silence before the first
  greeting. Admin Streaming controls preserve YAML values and require a deliberate
  restart after calls finish. Delay zero preserves existing timing; file playback,
  WebSocket, existing greeting controls, and transfer handoff remain unchanged.
  Recheck guard ownership after asynchronous output/fallback session lookups so
  cancelled greetings cannot emit stale audio or start fallback playback.
  Bounded prefetch during readiness/silence keeps greeting queues draining to
  avoid dropping provider chunks or stalling pipeline synthesis.
  On a failed pre-roll send, bounded fallback collection preserves queued
  greeting audio and releases the streaming producer and its gating token.
- **ARI endpoint discovery (#753):** assisted transfer destination setup through
  the existing Asterisk connection. Operators select endpoint candidates and
  confirm number, description, and dialplan context before staging destinations
  for Save & Apply. Discovery is bounded and read-only; manual destinations,
  Agent resource policies, and active-call configuration remain intact. Raw response
  limits are enforced before buffering, with compressed inventories rejected.

- **Microsoft Calendar:** opt-in, calendar-backed Teams meetings with separate
  Teams join and Outlook event links, capability verification, caller-confirmed
  invitations, and protected same-call rescheduling of Microsoft meeting content.

### Changed

- **Admin dependencies:** update WebSockets to 17.3, Radix Alert Dialog to 1.2.1,
  Testing Library user-event to 14.6.8, and PostCSS to 8.5.31. Retain the current
  React Refresh plugin pending the separate ESLint migration. Keep Admin Local AI
  WebSocket connections direct when environment or system proxies are configured.
  Align the standalone backend image and setup prerequisite with Python 3.11.

- **Dependencies:** update the Admin frontend follow-redirects lockfile to 1.16.1,
  engine aiohttp to 3.14.4, and Admin FastAPI/Pydantic to 0.143.3/2.14.1.

- **Tools configuration:** replace the expanded built-in settings page with a
  searchable tool list and dedicated editors. Keep call-phase navigation,
  shared tool defaults, a read-only runtime catalog, and all existing settings.
  HTTP editors explicitly stage changes with **Update tool** before the page's
  **Save & Apply** action. Transfer routing/timing settings use a disclosure.

### Fixed

- Keep call-deleted Calendly operations immutable, including a deletion that wins before admission, so delayed booking or reconciliation responses cannot restore erased details; retain replay barriers while preserving previously released cross-call duplicates, and explicitly report that erasure does not cancel remote appointments.
- Preserve explicit Calendly Agent denial through tool disable/re-enable, isolate setup operations by appointment, erase resolution notes with retained audit barriers, and keep recovery tasks independent when cleanup or another attempt fails. Load pending requests on setup entry, preserve recovery checks during rate-limit cooldowns, and keep valid appointments discoverable when another binding is incomplete.
- Preserve Google buffered-audio order across concurrent flushes and interruption, reject stale chunks across latency-tracking awaits, and pace partial speech tails after the filler idle cutoff so terminal audio drain can finish.
- Keep Calendly erasure work durable through journal absence and disabled history collection; handle malformed readback safely, display Agent access defaults consistently with runtime, preserve the latest UI draft after async setup, and expose matching recovery request references.

- **Onward transfers preserve the caller** ([#699](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/699)):
  after an accepted AVA attended handoff, adopt Asterisk's replacement human leg
  before normal Stasis routing. The original extension's teardown no longer
  destroys the caller bridge or restarts the AI. Duplicate/repeated replacements
  preserve ownership; genuine caller/destination hangups still clean up once.

- **Telnyx and MiniMax tool calls:** keep a tool call whose `arguments` is an
  empty string, null or an object. A parameterless call such as `hangup_call`
  used to fail `json.loads("")` and be dropped with only a warning.
  Normalize JSON null to no parameters, reject other non-object JSON values,
  and retain MiniMax tool arguments as JSON strings for valid history replay
  while preserving the original assistant reasoning and content.
- **OpenAI pipeline tool calls:** keep streamed tool calls apart when the
  server omits the `index` field (Gemini, Ollama and other OpenAI-compatible
  endpoints), or reuse one `index` for calls with different ids (Ollama). Every
  call used to land in the same slot, so names were overwritten and arguments
  concatenated into invalid JSON that ran the tool with empty parameters.
  Repeated call ids also retain their slot when calls interleave at a shared
  index; later anonymous fragments continue the most recently updated call,
  including when its index first appears after the initial delta.

- **Teams rescheduling:** tolerate equivalent Graph HTML serialization after a
  conditional update and retain the observed body as the next baseline. Match
  HTML parser offsets using LF only so Unicode separators cannot retain stale
  booking details or overwrite Microsoft meeting content.

- **Calendar booking lifecycle:** support confirmed cancellation/replacement with
  fresh transaction generations, verify cancellation before replacement, and keep
  uncertain mutations blocked when reconciliation reads fail. Preserve structured
  calendar outcomes and silent metadata continuation in OpenAI responses.

- **CLI troubleshoot with Anthropic:** `agent troubleshoot` LLM analysis used
  `claude-3-haiku-20240307`, which Anthropic retired on 2026-04-20, so every
  request failed. It now uses `claude-haiku-5-5` with thinking disabled and reads
  the first text block of the response.

- **Tools save/apply and navigation:** preserve drafts and calendar connection
  state while moving between editors; merge background calendar results into the
  latest draft, including Microsoft timezone/calendar fallback values edited
  during sign-in. Keep blur-committed fields in saves, block editing after a failed
  configuration load, and distinguish failed/partial reloads from full application.
  Restore keyboard focus after HTTP editing and match accessible action names
  to the visible Configure labels.

- **Deferred transfer announcements (#743):** optional global and per-target
  announcement waiting across all full-agent providers and modular pipelines.
  One action-scoped coordinator admits the intended response before the #702
  repeat gate closes, retains playback drain and hangup/recovery ownership, and
  bounds missing-start/completion waits. Admin UI and both config APIs share
  validation; announcement waiting stays disabled until explicitly enabled.
  Originating-turn fast release requires the full normalized sentence at the
  start of the transcript; a later occurrence waits for the bounded reply path.
  Google Live acceptance verified delayed and originating-turn announcements
  without a repeated announcement or transfer commit; see the
  [revision-pinned validation](docs/baselines/golden/transfer-announcement-743-validation.md).
  Review hardening clears completed-call evidence, admits replies when the
  tool precedes all audio, preserves Grok action metadata until the wire
  boundary, recovers when preparation evidence is missing, and keeps timing
  fields editable until blur. Announcement playback startup is bounded and
  cancellation retains ownership until a remote stop is confirmed or its bounded
  retry budget enters terminal call cleanup; delivered
  function outputs are not reclassified when a later response request fails.
  Action creation and playback selection share legacy provider-list normalization
  so case, whitespace, string/list and boolean forms cannot select two owners.

## [7.6.4] - 2026-10-16

Release scope: merged PRs [#739](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/739),
[#735](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/735),
and [#740](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/740),
plus release documentation and contributor attribution. Open Dependabot and
unrelated feature PRs remain excluded. No database migration or provider,
transport, model, or saved Agent default changes.
See [migration notes](docs/MIGRATION.md#v763-to-v764) and the
[validation matrix](docs/baselines/golden/v7.6.4-validation-matrix.md).

Contributors: [@theluckystrike](https://github.com/theluckystrike) (original
farewell fix), [Kevin Rossen](https://github.com/kevinrossen) (HTTP-template security report and original renderer
patch, preserved as co-author), [@MVECoder](https://github.com/MVECoder)
(farewell report and production investigation), and
[@hkjarral](https://github.com/hkjarral) (implementation, review, validation and
release maintenance). See [CONTRIBUTORS.md](CONTRIBUTORS.md).

### Changed

- **Contributor attribution:** link Kevin Rossen's verified GitHub profile and avatar; clarify Ivan Garcia's submitting-account provenance and NC's original environment-parser contribution without assigning unverified personal profiles.

- **Release dependency maintenance:** update Admin FastAPI to 0.143.0 and Pydantic to 2.14.0, frontend Vite/Prettier patches, and the workflow-helper setup-node action to v7. Retain the existing Node/ESLint toolchain and all held runtime/model/NumPy/Piper versions. Custom FastAPI automatic OpenTelemetry exporter setup now requires explicit opt-in; see the migration guide.

### Fixed

- **Farewell fallback and deferred transfer recovery** ([#675](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/675)):
  evaluate Google farewell markers against the completed turn, match Google/Grok
  markers at word boundaries, and suppress heuristic arming during deferred
  transfers. Give transfers priority over `HangupReady` and retire superseded
  hangup state so timeout recovery keeps the caller connected and later hangups
  still work. Cancel failed transfer commits without replaying them on later
  completion events, and tolerate provider reset-hook failures. Clarify the remaining heuristic false-positive risk in Admin UI
  help and the Google setup guide. Original fix contributed by
  [@theluckystrike](https://github.com/theluckystrike); reported by
  [@MVECoder](https://github.com/MVECoder).

### Security

- Harden HTTP-tool templates across pre-call, in-call, and post-call execution:
  resolve placeholders once, protect call/enrichment context from model argument
  overrides, encode URL/header substitutions, and validate JSON bodies before
  sending. Explicit plain-text and form bodies remain supported; see the
  [template compatibility rules](docs/TOOL_CALLING_GUIDE.md#http-template-safety-and-compatibility).
  Thanks to Kevin Rossen for the report and original single-pass renderer patch.

## [7.6.3] - 2026-10-11

Release scope: #689, #690, #692, #679, #597, #694, #695, #696, #702, #706,
#707, #708, #709, #710 and #729, plus the reviewed README/release preparation
and fork-review workflow fix. Open Dependabot and unrelated feature PRs remain
excluded. No database migration or provider/transport/model-default change.
See [migration notes](docs/MIGRATION.md#v762-to-v763) and the
[validation matrix](docs/baselines/golden/v7.6.3-validation-matrix.md).

Contributors: [@pi0n00r](https://github.com/pi0n00r) (Local AI, Whisper, DTMF,
MCP), [@cswilsnetex](https://github.com/cswilsnetex) (Google transfer handoff),
[@hkjarral](https://github.com/hkjarral) (implementation, review, maintenance
and release work), NC (Local AI co-author), and
[@MVECoder](https://github.com/MVECoder) (startup-recovery report,
investigation and production evidence). Commit authorship and existing credits
are preserved; see [CONTRIBUTORS.md](CONTRIBUTORS.md).

### Changed

- **Compatible dependency maintenance:** refresh Admin backend dependencies and Calendar client floors, aligning the shared HTTPX test pin; update compatible Admin frontend packages and React Testing Library. Retain the existing Node/ESLint toolchain and defer incompatible plugin, runtime, model, NumPy, and Piper upgrades. Earlier Codex action pin updates are superseded by the separately reviewed fork-safe workflow.

- **Project overview and release documentation:** shorten the README to one setup
  path, concise capabilities and canonical documentation links. Preserve demo
  endpoints, Core's MIT/independence boundary and Operator's early-access preview.
  Refresh upgrade/recovery references and contributor badges, including verified
  co-author and investigation credit.

- **Dependabot maintenance:** cover Admin frontend/backend and Local AI manifests with weekly compatible version/security groups; keep model-stack, NumPy, Piper and major migrations individual, and reduce version-update PR limits without suppressing security fixes.

- Reworked `AVA.mdc` as the shared AI-assistant entry point for project questions,
  development, deployment, call troubleshooting, and contribution. Linked root
  `AGENTS.md`, refreshed beginner onboarding, and added portable SSH/deployment
  guidance, user-controlled diagnostics, evidence-based call analysis, and a live
  validation handoff for contributors without a PBX.

### Added

- **Streamable HTTP MCP backend:** explicit YAML endpoint and environment-referenced authentication headers use the official Python MCP SDK for protocol negotiation, session headers, JSON/SSE responses and paginated tool discovery. Existing stdio and Agent filtering remain intact. A timed-out tool call is not automatically replayed; its effect may require server-side reconciliation. Live in-call allowed/denied acceptance is complete; Admin UI creation/editing remains follow-up #703.
- **Opt-in cloud provider startup connection recovery** ([#676](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/676)): Google Live/Vertex, OpenAI Realtime, Grok, Deepgram Agent, and ElevenLabs Agent can retry transient initial connection failures with configurable opening and total connection deadlines. Provider forms expose the controls under Expert settings. Upgrades retain a 10-second opening timeout, zero retries, and no added aggregate deadline; setup, mid-call recovery, keepalive, terminal failure routing, and Local behavior are unchanged. See [connection recovery and real-call verification](docs/Provider-Connection-Recovery.md). Reported and supported with production evidence by [@MVECoder](https://github.com/MVECoder).

- **Google Developer long-response option:** **Providers → Google Live → API Mode → Enable long-response playback** enables a bounded audio backlog for that provider instance. It defaults off on new and existing installations, requires saving and restarting the AI Engine, and is hidden in Vertex mode. The saved preference is ignored on actual Vertex connections; other providers and modular pipelines do not use it. See the [Google setup guide](docs/Provider-Google-Setup.md#long-response-playback-developer-api-opt-in) for configuration and upgrade instructions.

### Fixed

- **Admin frontend security follow-up:** adopt React Router 7.18.4 and patched DOMPurify, selector-parser, and brace-expansion transitive versions, including nested parser copies used by Tailwind typography. Keep call-detail closure and URL removal in the same transition so Router 7 cannot reopen a dismissed deep link.

- **Admin frontend dependencies:** update Axios, js-yaml, Nano ID, source-map-js, Vitest, and Browserslist metadata; reconcile the overlapping browser-mapping updates without discarding either update.
- **Admin HTTP redirect credentials:** update aiohttp to 3.14.5 so cross-origin redirects strip every duplicate Authorization, Cookie, and Proxy-Authorization header. Regression tests retain same-origin credentials and ordinary request headers.

- **Replacement transfer handoff:** bind deferred completion callbacks to their original transfer before scheduling or waiting on the per-call lock. A queued completion from a cancelled/replaced transfer no longer starts committing the replacement or suppresses its unfinished handoff audio. Original repeat suppression contributed by [@cswilsnetex](https://github.com/cswilsnetex) in [#702](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/702).

- Preserve expanded YAML compatibility when raw flow-style environment references cannot be parsed for MCP header restoration; credentialed HTTP servers fail closed without exposing expanded header values.
- **Streamable HTTP MCP diagnostics:** suppress SDK/HTTP wire traces that can
  include session headers or endpoint URLs, and keep remote RPC error text out
  of application traceback logs. Tool-outcome classification and no-replay
  behavior are unchanged.
- **Whisper idle finalization:** finalize buffered speech after per-session silence without requiring another audio frame, while preserving newer speech that arrives during a slow decode or backend-lock wait. Repeated words in distinct speech segments remain separate turns; duplicate finalization of one segment stays suppressed.
- **DTMF log privacy:** omit raw ARI/AudioSocket digits and payload-bearing exception bodies from structured logs while preserving native digit delivery to attended-transfer and AudioSocket handlers. Nested DTMF fields are fully redacted rather than retaining a prefix.
- **Local AI provider test environment expansion:** shared YAML and Admin test paths now parse braced environment references in linear time, including empty `:-` and `:=` defaults, without stalling on malformed operator-supplied values. Existing authenticated WebSocket test ordering and modular capability checks remain unchanged.

- **Google Developer long-response playback (opt-in):** prevents the original source queue from dropping small audio chunks when generation runs ahead of telephony playback. Enabled calls wait for playback drain, cancel queued speech on interruption, and reject stale farewell completion. Abnormal disconnects allow accepted audio up to eight seconds to drain before cleanup, respecting caller teardown and transfer ownership. Disconnect drain runs in a cleanup-cancelled call task, with a bounded transfer wait, so provider event dispatch remains responsive; completion backlog overflow immediately rejects new tool work. This cannot prevent upstream Google errors or recover audio that was never received.
- **Google AudioSocket interruption detection:** silence-gated Google calls inspect normalized caller audio before upstream silence substitution, so local barge-in can detect speech during playback. This correction applies to Developer API and Vertex independently of the long-response option; native Gemini 3.8 full-duplex interruption keeps its provider-driven path. Other providers' detector inputs are unchanged.

- **Authoritative modular provider validation** ([#688](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/688)): Admin UI connection and credential checks preserve configured OpenAI-compatible, Telnyx and MiniMax destinations, ports and paths instead of silently substituting public endpoints. Explicit types and speech roles take precedence over provider-name heuristics. Provider-scoped credentials and custom no-auth endpoints are supported consistently; unsafe targets, redirects and malformed model lists fail explicitly. Speech probes clearly report reachability-only validation. Logs contain bounded, credential-free diagnostics.
- **Provider test results** ([#688](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/688)): The editor displays detailed results for unsaved settings, clears obsolete results after edits, and ignores late responses after edits, closing or reopening. Concurrent provider tests retain independent loading states and results. Failure details remain readable in both light and dark themes.
- **Deferred transfer handoff line no longer replayed during the commit** ([#701](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/701)): Google Live can answer a `blind_transfer` tool response with a second model turn that repeats the handoff line. Once the handoff audio completes and the deferred transfer starts committing, the engine now drops new provider audio for that call while the pending transfer is the one being committed, so the repeat is not played and does not delay the transfer. The drain-timeout apology still plays because the pending transfer is cleared before it is requested, and a transfer that replaces the one being committed keeps its own handoff audio. Local handoff audio and pipeline transfer prompts are unaffected. In the opt-in Developer long-response mode the commit starts only after playback finishes, so a repeat queued before then can still be heard. The provider still generates the repeat, so Google Live call history can show the line twice.
- **Provider validation review fixes** ([#689](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/689)): Legacy untyped `groq_llm` tests default to Groq when no endpoint is configured; an explicitly typed OpenAI-compatible `groq_llm` requires an explicit URL in both validation APIs to prevent ambiguous credential routing. API-key references use linear parsing and consistent defaults for saved and unsaved checks, and diagnostic fields remove line breaks at the logging boundary.

### Security

- Isolate opt-in Codex reviews of public fork PRs: a secret-free label request
  hands off to default-branch code, verifies maintainer permission and exact
  base/head revisions, and separates read-only model analysis from comment
  publication. No fork checkout or model execution tools receive credentials.
  Oversized, incomplete, private, unauthorized and stale reviews fail closed.

## [7.6.2] - 2026-10-02

Release scope: merged PRs #674, #678, #681, #682, #684, #686 and #683. Open
feature PRs and Dependabot updates are excluded. No database migration or
provider/transport/model-default change is introduced by this release.

### Fixed

- **Shared Admin UI empty states** ([#342](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/342)): Call History, raw Logs, and Docker now use a reusable EmptyState component. Call History retains its existing appearance and filter-specific message; Logs keeps its dark-console styling and filter/debug guidance; Docker keeps loading and errors separate from empty results.

- **Accessible Admin UI icon controls** ([#340](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/340), [#341](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/341)): adds a shared IconButton for Call History, Pipeline, Profile, and guarded legacy Context actions, and fills missing accessible names across pages and nested System controls. Dynamic playback and fullscreen labels follow the current action; existing deletion safeguards and disabled-state tooltips are preserved.

- **Aligned Admin UI numeric displays** ([#343](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/343)): Call History numeric table cells and summary values, Call Scheduling duration and attempt cells, and Dashboard resource metric values and subvalues now use tabular numerals. Existing columns and number formatting are unchanged.

### Deprecated

- **Unused farewell hangup delay** ([#677](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/677)): `farewell_hangup_delay_sec` is deprecated and ignored. Removed its misleading Admin UI controls and shipped YAML value; existing global/provider YAML values and the tools settings API remain compatible. Terminal hangups continue to drain caller-facing audio, including the pipeline fallback when an LLM speaks a farewell without invoking `hangup_call`. Historical 2.5/3/5-second defaults no longer describe runtime behavior.

### Added

- **Call History filters drive the statistics** (contributed by [@Rea-PC08](https://github.com/Rea-PC08)): the outcome filter accepts several outcomes and an **Only** / **Hide** mode, so operators can, for example, list every answered call while hiding abandoned ones. Tool usage and minimum/maximum duration filters are now exposed in the UI. `/api/calls/stats` and both exports accept the same filters as `/api/calls` through one shared FastAPI dependency, and the store builds list, count and statistics queries from a single filter builder, so the summary cards always describe the calls being listed. The single `outcome` query parameter stays backward compatible; a new `exclude_outcome` parameter keeps records without an outcome.

- **Microsoft Calendar invitations and same-call booking lifecycle**: adds caller-confirmed attendee emails, plain-text invitation templates/preview, operator working-hours controls, exact-interval availability and pre-creation conflict checks against the selected calendar. Creation retries reconcile stable Graph transaction IDs; same-call cancellation is scoped to the tracked booking and rescheduling updates it in place. Later-call changes require staff; delivery and attendee acceptance remain unknown. Invitations default off and existing appointment-only create arguments remain supported. Upgrades retain existing OAuth caches and calendar IDs: verification reads the saved calendar directly, and immutable-ID preferences apply only to event operations. Hours/horizon enforcement requires explicit opt-in; multiple distinct same-call bookings remain supported. Modular/hybrid pipelines receive calendar guidance without rewriting saved Agent prompts. Rescheduling requires a concrete event ETag, and new connections save the canonical cached MSAL identity; mismatched legacy identities fail with operator-correction guidance.

- **Gemini 3.8 Live on Developer API and Vertex AI** ([#673](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/673)): adds model selection on both surfaces, AUDIO-only setup, ID-matched function responses, and cancellation-aware tool execution. Read-only extension status checks can run non-blocking; call-state and telephony actions remain blocking. The Admin UI shows model-aware Vertex regions, resets an incompatible region to the shared `us-central1` default when switching models, and locks 3.8 response modality to Audio Only. Gemini 3.8 uses full-duplex caller audio for barge-in and drains a spoken farewell without forwarding a post-hangup model continuation. Shared attended-transfer cleanup now resumes the caller when an agent leg ends before answer. A Vertex `us-central1` 3.8 call (`1790560988.243`) exercised interruption, tools, unanswered-transfer recovery, and hangup; a Vertex 2.5 retest (`1790561587.250`) exercised the existing model path and the same recovery. Broader production and Developer API qualification remains outstanding. Shipped model defaults are unchanged.

### Contributors

- [@arnavp27](https://github.com/arnavp27) — Admin UI numeric alignment,
  accessibility and shared empty states
  ([#681](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/681),
  [#682](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/682),
  [#684](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/684)).
- [@Rea-PC08](https://github.com/Rea-PC08) — shared Call History filters and
  analytics/export parity
  ([#683](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/683)).
- [@hkjarral](https://github.com/hkjarral) — Gemini 3.8 Live, farewell-delay
  deprecation, Microsoft Calendar booking lifecycle, review fixes and release
  maintenance
  ([#674](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/674),
  [#678](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/678),
  [#686](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/686)).
- README badges and `CONTRIBUTORS.md` also restore historical credit for Alce
  (`alceops`), Joey Roth (`Genmin`) and Ivan Garcia, update the renamed
  `Ai-chan-0411` profile, and preserve existing contributor/co-author credit.
  These are attribution corrections, not newly shipped runtime features.

## [7.6.1] - 2026-09-20

### Added

- **Native Fish Audio modular TTS provider** ([#653](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/653), contributed by [@Rea-PC08](https://github.com/Rea-PC08)): streams Fish Audio PCM progressively at the negotiated call rate, supports provider-scoped managed API keys and Admin UI configuration, enforces encrypted remote endpoints, and bounds connection and stalled-stream waits without cutting off a healthy long synthesis. **Test Connection** performs a short real synthesis so model entitlement, account-credit, and empty-audio failures are caught before a call. The Admin UI exposes the supported models as a closed dropdown and keeps registered provider settings out of the additional-fields editor, preventing stale duplicate values from overriding structured choices. CI guards catalog, default, sample-config, and documentation consistency. The bundled loopback mock covers credential, streaming, timeout, cancellation, and error paths without requiring an account.
- **Fish Audio realtime WebSocket streaming** ([#654](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/654), contributed by [@Rea-PC08](https://github.com/Rea-PC08)): the modular pipeline can stream LLM text deltas directly into Fish Audio's realtime WebSocket TTS path instead of waiting for a complete response. The adapter keeps HTTP streaming as a supported fallback, preserves provider cancellation and cleanup, and bounds connection, first-audio, and stalled-stream waits.

### Fixed

- **Deferred transfers fail closed when caller-facing audio cannot drain** ([#662](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/662)): the transfer-specific drain result is now authoritative, its default safety ceiling is 15 seconds, and the Admin UI exposes both the ceiling and quiet-period controls. If queued handoff audio still cannot drain, AVA cancels the exact pending action, tears down any unbridged pre-dial leg, flushes stale output, and resumes the active AI voice with an apology instead of committing a transfer that truncates speech.
- **FreePBX call pickup preserves attended transfers** ([#661](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/661)): when a pickup-group phone answers an AVA attended-transfer destination, ownership now moves from the original ringing PJSIP leg to the pickup channel before Asterisk tears the ringing leg down. AVA no longer mistakes that expected teardown for the destination hanging up; the pickup phone still receives the configured screening announcement and must press the configured acceptance digit before the caller is bridged.
- **Provider credential status reflects effective Google Live authentication** ([#660](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/660)): System → Environment no longer treats an unresolved `${GOOGLE_API_KEY}` reference as a configured API key, and it recognizes an existing legacy shared Vertex service-account file without copying it into per-instance storage. New Vertex uploads also keep the provider form's `credentials_path` synchronized so a later Save cannot strand the uploaded per-instance file and silently fall back to missing legacy ADC.
- **Calendar event and availability results now reach every voice provider** ([#645](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/645)): the shared tool-response sanitizer now preserves an explicit, safe allowlist of structured Google and Microsoft Calendar fields, including listed events, retrieved event details, and free-slot metadata. Large event lists retain the earliest entries with total/returned counts and a truncation flag while staying inside provider payload limits, instead of dropping the entire list and causing the model to report an empty calendar. Leaving Google Calendar's Free prefix blank continues to use native free/busy data within configured working hours, so empty gaps are treated as availability without synthetic `FREE` events.

### Security

- **msgpack is updated from 1.1.0 to 1.2.1** ([#670](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/670)), resolving the high-severity `Unpacker` out-of-bounds read and denial-of-service advisory [GHSA-6v7p-g79w-8964](https://github.com/advisories/GHSA-6v7p-g79w-8964).

## [7.6.0] - 2026-09-13

### Added

- **Call-specific troubleshooting packages and guided Logs UX**: Call History → Troubleshoot now opens an actionable call summary and downloads a shareable ZIP containing correlated AI Engine evidence, the full pre-call/in-call/post-call tool lifecycle, a sanitized transcript, and the provider, pipeline, Audio Profile, transport, codec, VAD, barge-in, and streaming settings that were actually resolved for that call. New calls persist an immutable, secret-free settings snapshot so later configuration edits cannot rewrite the evidence. Optional Local AI Server and Admin UI sources are selected by default with provider-aware guidance. Packages work with console, JSON, or mixed logs at any configured log level; the manifest records the formats and levels actually present. Recordings, caller identity, phone numbers, credentials, prompts, and secret values are never included. The general Logs export is now a menu for the visible raw view, a call package, or a bounded sanitized system-diagnostics package; the legacy unbounded export endpoint remains as a deprecated compatibility alias to the safe system package.
- **Opt-in Asterisk Media WebSocket transport**: `audio_transport: websocket` plus a new `websocket_media` block (listener bind/advertise host, port, path, fallback wire format, control format, source allowlist, auth, TLS). Asterisk's `chan_websocket` opens a per-call media connection to the AI Engine listener; the media password is supplied only through the env var named by `websocket_media.auth.password_env` (default `ASTERISK_MEDIA_WS_PASSWORD`), never in YAML. JSON controls require Asterisk 20.18+, 22.8+, or 23.2+; an experimental `control_format: auto`/`plain` path covers exactly 20.17.0; other versions fail closed. The Admin UI Transport page adds a WebSocket editor with version/module/secret-presence checks and a generated `websocket_client.conf` stanza, and `agent check`/`preflight.sh` validate the prerequisites. Only OpenAI Realtime with `ulaw` on Asterisk 22.10.1/FreePBX 17 has a live smoke pass; every other provider/codec/topology combination remains unqualified. See `docs/WebSocket-Transport.md`.
- **Opt-in call metadata persistence and call-local correction** ([#625](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/625), [#627](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/627)): individual pre-call HTTP lookup outputs can be selected for bounded, non-authoritative persistence in Call History, exposed to prompts and post-call webhooks, filtered by exact field/value, and included in CSV/JSON exports. Fields explicitly marked correctable can be changed during the active call only when the Agent is separately granted `update_call_metadata`; corrections preserve the original pre-call snapshot and never write back to the CRM or mutate caller identity, routing, consent/DNC, transfer, disposition, provider, or external-dialer state. The Admin UI adds per-output persistence/correction controls plus metadata provenance in Call History. Across the metadata and troubleshooting features, existing databases receive three additive SQLite columns automatically: `call_metadata`, `call_metadata_updates`, and `diagnostics_snapshot`. Existing records remain valid with empty metadata and no settings snapshot, and disabling the metadata policy stops future persistence without removing historical values.

### Fixed

- **Admin UI remains responsive when Docker log reads stall** ([#648](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/648)): Docker SDK log retrieval now runs outside FastAPI's asyncio event loop with a bounded daemon timeout, while the Logs page serializes refreshes and backs off after failures. Setup detection no longer reruns on every route change or turns one transient probe failure into a persistent full-screen "Backend unavailable" state.
- **Non-finite numeric configuration is rejected before persistence** ([#648](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/648)): Admin UI saves now reject YAML/JavaScript `NaN` and infinite values with their exact config paths, structured reads diagnose older poisoned overrides without an ASGI serialization traceback, and Google Live numeric controls no longer emit `.nan` when cleared.
- **WebSocket review hardening**: recover a missing AI Engine container through Compose after validating its saved media credential; handle scalar allowlists and cleared numeric fields in the Transport UI; recognize commented transport selections in preflight; compare equivalent IPv6 and IPv4-mapped peer addresses consistently. Setup-abort cleanup failures now include diagnostic context, and the trusted-loopback authentication opt-out is documented explicitly.
- **Pipeline farewell/transfer file playback with PCM TTS profiles** (`src/engine.py`): pipeline farewells, deferred-transfer announcements, and the file-playback fallback wrote raw TTS bytes to a `.ulaw` file. With a 16 kHz PCM audio profile (e.g. `wideband_pcm_16k` with local TTS) Asterisk played PCM samples as mu-law: garbled audio, four times too long, and a delayed hangup. PCM TTS output is now resampled to 8 kHz and mu-law encoded before file playback.
- **Admin UI transport apply and status**: hot-reload of restart-only transport keys is reported as restart-required instead of a failure; Restart AI Engine no longer depends on YAML parseability; Asterisk status resolves the selected transport YAML-first like the engine; preflight no longer reports modules of unselected transports as failures.
- **Gemini post-call summaries can be configured without raw YAML** ([#639](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/639), follow-up to [#618](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/618)): **Providers → Add Provider Templates** now includes a disabled `google_llm` modular template wired to the existing native Gemini adapter and provider-scoped `GOOGLE_API_KEY` flow. Creating it preserves existing providers; operators can configure and enable it before selecting it for post-call summaries or pipelines.
- **Google Live "Test Connection" honors managed API key files/env references** ([#633](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/633)): the Admin UI's provider connection test now uses the already-resolved `api_key_file`/`api_key_env` secret before falling back to `GOOGLE_API_KEY` in `.env`. Previously the test ignored resolved credentials and reported a broken provider even while `ai_engine` was placing live calls on that same key.
- **Dark-theme `<select>` options are readable again** ([#635](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/635)): option text rendered near-white on the browser's white popup canvas in dark mode, measured at 1.04:1 and unreadable unless a row was hovered. Tailwind Preflight sets `color: inherit` on `select`, which overrides the browser default `select { color: FieldText }`, and options inherit from the select; nothing declared `color-scheme`, so the popup kept the light canvas. Both themes now declare `color-scheme`, and options paint from the `--popover` tokens: 19.06:1 in dark, 19.90:1 in light. Disabled options get a consistent theme-aware muted colour, where Chromium previously drew them the same as enabled options.

## [7.5.6] - 2026-08-26

### Added

- **Configured LLMs for post-call summaries** ([#618](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/618)): Post-call webhooks can select any enabled modular LLM component, including OpenAI-compatible DeepSeek/Claude gateways, Gemini, Ollama, Local, Telnyx, and MiniMax. The Admin UI exposes provider, model readiness, timeout, word limit, and an editable per-webhook prompt. Modular cloud LLM credentials use the same provider-scoped owner-only secret files as full-agent providers; webhook definitions store only the provider reference. Explicit selections fail closed without sending transcripts to a fallback provider, while legacy webhooks without `summary_provider` retain the existing `OPENAI_API_KEY`/`gpt-4o-mini` behavior.
- **Agent-scoped hangup intent markers** ([#619](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/619)): Agents can inherit, extend, or replace the global `hangup_call` end-of-call markers from the Admin UI. New calls capture an immutable effective marker policy, and Full Local sends it as call-scoped tool context with capability negotiation so reused sessions cannot leak markers between Agents and older Local AI Server builds fail closed instead of silently ignoring an override.

### Fixed

- **Updater rollback preserves pre-update service state and fails closed when active-call state is unknown:** Update jobs now record the running Compose services before any update action, and rollback reuses that snapshot so a partial failure cannot leave a previously running optional Local AI service omitted. Services that were absent or stopped remain absent or stopped. Rollback service changes also stop when the AI Engine active-call probe fails or returns an invalid count; operators must restore the probe and retry, or explicitly set `AAVA_UPDATE_FORCE_ACTIVE_CALLS=true` as an emergency override that may interrupt calls.
- **Post-call summaries keep their own prompt and provider job context** ([#618](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/618)): The selectable-provider path now passes the webhook's summary instructions as authoritative runtime options so OpenAI, Telnyx, Gemini, MiniMax, Groq, and other adapters cannot replace them with the live agent persona. The shipped Groq LLM default also moves from the retired `llama-3.3-70b-versatile` model to Groq's recommended `openai/gpt-oss-120b` replacement.
- **Outbound campaign lead context now reaches the selected Agent and fails closed when unavailable** ([#613](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/613)): ARI channel creation now sends originate-time values in the documented JSON `variables` object instead of the ignored `channelVars` member, restoring outbound routing, FreePBX identity, AudioSocket, predial-transfer, and campaign metadata. Nonempty lead `custom_vars` use bounded canonical JSON, are reapplied and read back before the AMD hop, and terminate the attempt without starting an AI session if their exact value cannot be confirmed. Answered calls recover unfinished attempt/lead metadata from SQLite after an engine restart and fail closed when that authoritative state is unavailable. Diagnostics record identifiers and byte counts without logging lead context. Broader verification of all correlation/AMD/consent safety-net writes is tracked in [#614](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/614).

## [7.5.5] - 2026-08-08

### Added

- **Collapsible left navigation sidebar** ([#596](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/596)): the Admin UI sidebar can now collapse to an icon-only rail via a toggle in its header, reclaiming horizontal space for configuration pages and long forms — useful on portrait or smaller displays. Collapsed items keep hover tooltips and screen-reader labels, and the collapsed/expanded preference persists across sessions in browser local storage.
- **Pre-call variables are usable directly in post-call webhook bodies** ([#608](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/608)): each pre-call output variable (e.g. `{customer_name}`) is now exposed as its own placeholder in post-call webhook payload templates, matching how the prompt and in-call tool paths already surface them. Previously only the whole `{pre_call_results_json}` object was available, so individual placeholders rendered as literal text. Built-in payload variables always take precedence — a pre-call variable named like a built-in (e.g. `caller_number`) can never override it.
- **Configurable extension availability mapping** ([#577](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/577)): `check_extension_status` now queries multiple ARI device states per extension — the native SIP/PJSIP device plus any operator-configured custom device states — and classifies each raw value into free/busy/unavailable via a configurable global `state_mapping`, returning a labeled `availability_status` (`available`, `in_call`, `dnd`, `away`, `on_hold`, `ringing`, `unavailable`), an `availability_reason`, and a full `device_states[]` breakdown. Since ARI only exposes device state and not presence, DND/away must be projected onto a custom device state (e.g. `Custom:DND102`) to be visible to the tool. The Admin UI adds a per-extension "Availability Signals" editor (Live Agents → advanced routing) for mapping custom device states to a status, and a global "State Value Mapping" editor (Tools → Check Extension Status) for customizing which raw values count as Free, Busy, or Not available, with a "Reset to defaults" action; values not explicitly listed as Free or Busy are treated as not available (fail-closed).

### Fixed

- **Local AI provider connection tests honor authenticated and modular deployments:** the Admin UI now performs the configured WebSocket authentication handshake before requesting status and evaluates only each provider's declared STT, LLM, or TTS capabilities, so intentionally unloaded components no longer make an otherwise healthy modular provider appear unavailable.
- **`check_extension_status` now preserves full provider-compatible availability data** ([#577](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/577)): the tool now returns a stable `message` and retains key availability fields (`extension`, `device_state_name`, `device_state`, `available`, `availability_source`, `endpoint_state`, `tech`) through JSON sanitization for all tool adapters, while still filtering internal debug fields. It also cross-checks active ARI channels when device state reports `NOT_INUSE` but endpoint/channel activity is present, preventing false "available" signals during live transfers.
- **`check_extension_status` guardrail no longer bypassed by an unmapped `device_state_id`** ([#577](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/577)): previously, a `device_state_id` parameter without a `/` (e.g. `Custom:HACK`) fell back to the `extension` parameter and could bypass `restrict_to_configured_extensions`. Such a parameter must now resolve to a configured extension or exactly match one of that extension's own configured `device_states`.

## [7.5.4] - 2026-07-30

### Fixed

- **Disabled diagnostics perform no per-call audio capture** ([#593](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/593), scoped audit from [#558](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/558)): the resolved opt-in now controls both playback taps and the full-call RCA manager before conversion, locking, file creation, writes, permission changes, or cleanup deletion. A restricted empty capture root may remain available, but disabled calls leave it and any historical artifacts untouched across AudioSocket and ExternalMedia/RTP paths. Enabled writers validate every directory component without following symlinks, require application ownership, restrict roots to mode `0700` and WAVs to `0600`, and fail closed without interrupting the call when a path is unsafe. Capture handles finalize even when an earlier cleanup step fails.
- **ARI silent network failures become visible within a bounded interval** ([#583](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/583)): explicit configurable WebSocket ping interval and timeout settings default to a nominal 20-second detection bound. Readiness drops before the existing reconnect supervisor runs, while conservative 10-second values avoid the aggressive 1–2 second keepalives that can produce false reconnects under load.
- **Deepgram Voice Agent validates the supported telephony language surface** ([#584](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/584)): Nova and Flux now receive model-appropriate listen-language settings, Aura voice language is validated from its model suffix, and invalid language/model/voice combinations fail closed with actionable guidance instead of silently changing voices. Flux V2 omits the deprecated top-level `agent.language`, while Nova retains the V1 compatibility projection. The Admin UI recommends Flux English/Multilingual and Nova-3 across the seven Aura languages AAVA supports end-to-end, removes Whisper Cloud from the streaming path, and preserves existing legacy/custom values without claiming exhaustive catalog support.
- **Admin UI Docker detection supports current Requests releases** ([#585](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/585)): Docker SDK 7.1 restores Unix-socket discovery, and an SDK transport-adapter failure is reported as an Admin UI compatibility problem rather than incorrectly instructing the operator to install Docker. Detection follows the effective `DOCKER_HOST`, including rootless Unix sockets, while TCP and Windows named-pipe endpoints avoid meaningless local socket probes.
- **Updates no longer add an unused Local AI service** ([#592](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/592)): automatic updates skip Local AI when it is known to be neither selected nor installed. A selected missing service may be created and started; an existing stopped service is rebuilt image-only and remains stopped. `--rebuild=all` and incomplete detection do not by themselves authorize creation or startup of an absent Local AI service, and rollback rebuilds affected existing stopped-service images without changing their runtime state.
- **Call History redaction is operator-configurable** ([#589](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/589)): persisted in-call tool diagnostics now support fail-closed `strict`, `show_routing`, and explicit `off` modes. The middle mode keeps extension, queue, mailbox, and transfer destinations useful for troubleshooting while still masking credentials and caller data; strict mode also protects routing-derived `target_id` and messages that echo hidden values. System → Environment exposes the restart-required setting with an `off` warning, while Call History shows the configured policy, pending-restart state, per-call policy metadata, and any sanitized paths. Changes apply only to future tool executions; historical redactions remain unrecoverable.

## [7.5.3] - 2026-07-28

### Added

- **Contextual audio baseline recovery:** provider, Audio Profile, and modular pipeline editors can restore only their audio encoding, sample-rate, format, and resampler settings to a canonical backend-owned baseline without changing credentials, models, voices, prompts, enabled state, provider identity, Agent assignments, or pipeline composition. Built-in profiles restore their shipped contract, custom profiles return to the standard 8 kHz telephony contract under the same name, named provider instances resolve defaults by implementation kind, and active environment-level resampler overrides remain visible without being silently changed. Restore responses state whether the result is already active or requires hot reload/restart before new calls.

### Fixed

- **Provider audio contracts recover cleanly:** switching or saving OpenAI Realtime in GA mode replaces stale output fields with the supported `linear16`/24 kHz pair, and legacy `mulaw`/`ulaw` 24 kHz OpenAI settings normalize to that GA contract. Invalid G.711 rate pairs identify the affected provider fields and the matching Admin UI restore action instead of leaving operators without a recovery path. Injected built-in Audio Profiles use the same canonical bodies as explicit restores.
- **Transfer handoffs fail closed on rejected Asterisk continuations** ([#577](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/577)): queue, ring-group, and extension transfers validate an explicitly missing dialplan target and require a confirmed ARI continuation before reporting success. Explicit rejection restores the previous transfer state; an indeterminate transport result retains transfer ownership so cleanup cannot reclaim a leg Asterisk may already have accepted. Provider-failure redirects and outbound AMD dialplan hops use the same tri-state ownership rule, so a lost response cannot trigger a destructive fallback after Asterisk accepted the handoff. Dialplan discovery remains tolerant of unavailable probes so valid custom and FreePBX `ext-queues` routes can still be attempted.
- **Audio recovery remains responsive and truthful:** synchronous validation and persistence run outside the Admin UI event loop, complete read/merge/validate/write transactions are serialized so concurrent saves cannot lose one another's changes, pipelines with no audio overrides return a true no-op without rotating backups, built-in profile metadata comes from the backend registry, cache invalidation is limited to actual audio-reset endpoints, success messages no longer ask operators to wait for an apply banner when no apply action is required, and a reset cannot hide or downgrade a stronger pending apply requirement. Config saves retain atomic replacement on normal directory mounts and use a backed-up, fsynced in-place fallback when Docker exposes `ai-agent.local.yaml` as a writable file bind mount.
- **Explicit health-check targets are authoritative** ([#578](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/578)): when `HEALTH_CHECK_LOCAL_AI_URL` or `HEALTH_CHECK_AI_ENGINE_URL` is configured, the Admin UI probes only that address and reports its failure directly instead of walking discovery fallbacks and potentially returning a slow or misleading result. Unconfigured installations retain the existing discovery order.
- **Deepgram managed reasoning no longer requires an unused OpenAI key** ([#580](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/580)): the engine and Setup Wizard now load and validate a Deepgram Voice Agent with only its Deepgram credential. The default Settings contract continues to use Deepgram's managed `open_ai` Think provider without a custom endpoint; bring-your-own reasoning endpoints remain out of scope.
- **Deepgram Settings retry preserves declared tools and fails closed** ([#581](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/581)): the fallback Settings payload carries the same validated function schemas as the primary request. A retry send failure or second Settings rejection closes the provider session without opening its readiness/audio gates, preventing a healthy-looking call from silently losing transfers or other tools.
- **In-call tool results are reducible for post-call reporting** ([#587](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/587)): every terminal in-call execution now appends an additive `tool_calls` record with the call id, the provider's stable tool-call id (or a unique per-invocation fallback), canonical tool name, action, normalized success/failure status, and a calendar/resource target id when available. Retries preserve the upstream id, create/delete pairs can reconcile through `target_id`, previously missing failure and follow-up pipeline paths are recorded, and `conversation_history` remains transcript-only. Persisted diagnostic parameters recursively redact credentials, caller PII/free text, and duplicated routing targets without mutating the values used for execution.

### Known issues

- **Admin UI can falsely report Docker missing after a clean rebuild** ([#585](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/585)): the shipped `docker==7.0.0` SDK cannot use its Unix-socket transport with the newer Requests dependency, so the Dashboard platform strip may show **Action Required**, `Docker: --`, and an incorrect **Install Docker** action even while Docker, Compose, and all AAVA services are healthy. This affects Admin UI Docker discovery only; do not reinstall Docker when the socket, containers, and service health checks are otherwise working.

## [7.5.2] - 2026-07-25

### Added

- **Per-call 16 kHz AudioSocket transport:** the `wideband_pcm_16k` Audio Profile now selects Asterisk `slin16` and the rate-specific AudioSocket `0x12` frame type in both directions without changing the global transport or other active calls. Inbound decoding follows the AudioSocket header instead of guessing from payload length, while the existing 8 kHz profiles retain `slin`/`0x10`. Wideband calls fail closed with a clear compatibility error unless ARI reports Asterisk 20.17+, 21.12+, 22.7+, or 23.1+.
- **Native Local TTS wideband output:** Local AI Server protocol v2 can negotiate `linear16@16000` per call for Piper and Kokoro while legacy clients and unsupported Local backends retain truthful μ-law/8 kHz responses. Piper converts once from native 22.05 kHz PCM; Kokoro local converts once from its reported native PCM rate, and Kokoro API mode decodes the WAV-reported rate before conversion. Cache keys and response metadata remain format/rate scoped. Piper is the live-validated CPU path; the local Kokoro CPU canary preserved the media contract but did not meet the interactive-latency gate, so operators should benchmark Kokoro on their own hardware before enabling it for calls.
- **Provider and pipeline wideband negotiation:** Grok, Google Live, Deepgram Voice Agent, OpenAI Realtime, ElevenLabs, Local Hybrid, and Full Local preserve call-scoped audio contracts without mutating shared provider templates. The Admin UI exposes the opt-in profile and its AudioSocket-only compatibility boundary.

### Fixed

- **Wideband playback, interruption, and continuation integrity:** per-frame AudioSocket format/rate metadata now drives VAD and resampling, μ-law stream tails use format-correct silence, Deepgram retry settings retain negotiated output, OpenAI greeting fallback releases its transport guard, and pipeline tool continuations drain through the same negotiated stream as ordinary replies.
- **Local protocol and routing isolation:** Local AI zero-byte and failure responses retain truthful negotiated metadata, continuous Full Local audio remains request-scoped even without a request ID, and an explicit dialplan `AI_PROVIDER` is no longer replaced by a pipeline-only Agent context during transport resolution.

### Compatibility

- `wideband_pcm_16k` is opt-in and requires AudioSocket plus a genuinely wideband endpoint or trunk leg such as G.722. ExternalMedia RTP and PSTN/G.711 routes remain on `telephony_ulaw_8k` or `telephony_enhanced_8k`. Rollback is assigning the Agent back to an 8 kHz profile.

## [7.5.1] - 2026-07-23

### Fixed

- **Admin UI environment apply is recoverable** ([#552](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/552)): updater-image preparation now finishes before a running service is touched, and runtime data, secrets, and updater state are excluded from Docker build contexts. Compose replacements retain a rollback image and the previous container environment; a failed or unhealthy replacement restores the prior service when possible and returns its exact recovery state to the UI instead of leaving `ai_engine` absent.
- **OpenAI and Grok call history retains complete assistant replies** ([#554](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/554)): assistant transcript accumulation is scoped by response/item and caller-final transcripts no longer clear it. Interleaved caller speech, consecutive replies, cancellations, and both supported realtime transcript event variants finalize independently. The fix is forward-only and does not rewrite existing call records.
- **Tool changes distinguish Apply from Restart** ([#556](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/556)): managed-tool create, replace, patch, and delete responses now report `apply_required`, `restart_required`, `recommended_apply_method`, and an apply plan. Engine and Admin UI reconciliation share one classifier, pipeline STT/LLM/TTS adapters are no longer reported as newly added full-agent providers, and the Tools page offers hot reload for tool-only changes while preserving restarts for provider and process-level changes.
- **Release documentation consistency:** corrected the v7.5.0 installation,
  migration, recovery, support-policy, roadmap, contributor, outbound-calling,
  CLI, and validation-matrix references. CI now derives the current release
  from `CHANGELOG.md` and rejects stale operator-facing release documentation.

## [7.5.0] - 2026-07-22

### Added

- **Opt-in enhanced 8 kHz telephony profile and audio-policy controls** ([#553](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/553), providers, modular pipelines, Admin UI): `telephony_enhanced_8k` keeps the established 8 kHz Asterisk wire contract while selecting a stateful band-limited 16/24 kHz-to-8 kHz converter that removes out-of-band energy before G.711 playback. Provider and modular TTS settings inherit the per-call Audio Profile by default, retain narrower compatibility/alias-safe troubleshooting overrides, and resolve without mutating shared provider state. Existing profiles remain on compatibility behavior and assigning an Agent back to `telephony_ulaw_8k` is the immediate rollback. The UI labels the enhanced profile and effective downsampling mode; pipeline TTS overlap can still be overridden without changing other pipelines, Local Whisper segmentation can be tuned per pipeline/session, and invalid resampler, segmentation, overlap, or fixed encoding/rate combinations fail config validation before apply.
- **VICIdial Remote Agent integration** (`Call Scheduling → VICIdial Remote Agents`): AAVA can now register as a mapped VICIdial Remote Agent while VICIdial remains authoritative for campaigns, customer channels, agent state, reporting, hangup, dispositions, DNC, callbacks, and cold transfers. The Admin UI provides connection verification, Remote Agent mappings, generated trusted dialplan/trunk guidance, readiness evidence, and contextual help. Calls are correlated against live Agent and Non-Agent API state, fail closed on missing or ambiguous ownership—including deleted generated-route tombstones—expose only mapping-allowlisted tools, and retain sanitized VICIdial lifecycle evidence in Call History. Terminal dispositions and transfers are serialized per call, while exhausted DNC and verify-before-write callback workflows enter a deduplicated durable retry queue that stores credential references rather than values and keeps a pending terminal request retryable from a sanitized call snapshot until the complete lifecycle is confirmed. The validated Alpha profile covers separate-box LAN/VPN operation with classic outbound and blended inbound Remote Agents, real PSTN origination, two-line concurrency, DTMF, both VICIdial cold-transfer modes, normal dispositions, campaign DNC, native scheduled callbacks, and AAVA/customer termination.
- **Host update recovery script** (`scripts/update-recover.sh`): operators stuck behind an older Admin UI planner can recover from stale updater images, mixed checkout metadata ownership, `/root` traversal constraints, unresolved merge states from earlier failed updates, or tracked local source edits without depending on the failing UI container. The script captures diagnostics, binary-safe tracked-change patches, conflicted-file copies, and best-effort config/data backups before updater-state repair or update, installs the exact target CLI for release tags or branch refs, runs as the checkout owner, fails fast when that owner cannot access Docker, and keeps ownership repair bounded to `.git`, `.agent`, and Git-tracked files/parents.

### Changed

- **Direct AAVA origination through VICIdial carrier dialplans is deprecated:** new deployments must use the Remote Agent integration. The Admin UI no longer offers `AAVA_OUTBOUND_PBX_TYPE=vicidial` as a new selection; an existing value remains visible and readable for one migration release and emits a runtime warning. Existing AAVA Campaign routing for FreePBX and generic Asterisk is unchanged.
- **Pull-request validation now uses staged review and CI gates:** draft PRs receive fast tests and one early CodeRabbit/Codex checkpoint, superseded workflow runs are canceled, and Docker image-size builds move to ready-for-review or explicit `full-ci` validation. A stable aggregate `PR gate`, final-head review guidance, and documented squash-merge workflow reduce repetitive review/CI cycles without weakening tests, CodeQL, secret checks, or protected-branch validation.

### Fixed

- **Audio interruption and teardown now preserve the active media lifecycle** ([#553](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/553)): Provider and pipeline resampler state resets at response, interruption, and call boundaries; interrupted playback skips tail grace; a completed stream cannot clean up its replacement; pipeline LLM/TTS output fails closed once call teardown owns the session; ElevenLabs and Grok retain scoped short-utterance barge-in fallbacks; and Local Whisper no longer duplicates the first speech frame or retains a stale session override.

## [7.4.1] - 2026-07-18

### Fixed

- **Outbound campaign correctness, simpler lead intake, and v7 Agent alignment** ([#538](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/538), `src/engine.py`, Call Scheduling): scheduled calls now hydrate `{called_number}` with the lead/customer number, active HUMAN sessions are not double-counted against campaign concurrency, malformed timezones/windows fail closed and block campaign start, and startup/runtime stale-attempt cleanup shares one validated timeout. Outbound channels use canonical `AI_AGENT` while retaining `AI_CONTEXT` compatibility; the sample CSV and UI now teach the active-Agent `agent` column while legacy `context` imports remain accepted. Lead intake now supports bounded `.xlsx` uploads and manual entry in addition to CSV, with all three paths sharing the existing validation, Agent/timezone fallback, and duplicate handling.
- **Admin UI update-plan failures are actionable and mixed-ownership checkouts recover safely** (`admin_ui`, `updater/run.sh`): successful plan JSON remains stdout-only, while non-zero updater exits now return the exact stderr plus host-CLI recovery commands in a UI panel that copies only runnable commands. Host recovery preserves staged and unstaged tracked edits including binary payloads, fails closed if checkout inspection, patch capture, owner discovery, metadata repair, or requested-CLI bootstrap fails, and disables CLI self-update so the selected recovery version remains in control. Release recovery pins the published target CLI; `main` and advanced-branch recovery instead build the CLI from the exact selected ref on the checkout's actual origin—including forks/private remotes—and never silently substitute the latest release or public upstream. Automatic Git ownership repair is restricted to the checkout's real `.git` directory and refuses linked, symlinked, or externally resolved metadata before recursive `chown`. Recovery uses privileged absolute paths until repository ancestors are traversable, then enters the checkout and runs as its owner with that owner's normal groups; inaccessible ancestors receive temporary execute-only traversal whose exact modes are restored after the guarded update. The updater fails closed with explicit remediation if the checkout owner cannot access Docker, or when checkout, Git metadata, or updater-state ownership differs instead of writing project-controlled paths as root. It also makes image-owned mount parents such as `/root` traversable before a normal project-owner privilege drop. The upgrade guide covers both permission signatures, distinguishes `safe.directory` from write access, and avoids unsafe recursive ownership changes.

## [7.4.0] - 2026-07-16

### Added

- **Agent-scoped resource access for transfer, Google Calendar, Microsoft Calendar, and voicemail** (`tool_configs_json`, Agents editor, immutable call snapshots): each Agent may inherit the applicable global inventory, allow selected destination/calendar/account/mailbox keys, or deny access. Empty or stale selections fail closed; global hard disables win. The same effective configuration drives schemas, prompt guidance, execution, deferred transfer, and audit metadata. Legacy single-calendar/account and `tools.leave_voicemail.extension` configurations materialize as compatible `default` resources; legacy calendar selections are promoted during migration.
- **Restart-free tool generations** (AI engine reload API, Tools **Save & Apply**): built-in and managed HTTP tool changes are validated and built off-side, then published atomically to new calls. Active calls retain their captured generation, failed builds leave the previous generation running, concurrent reloads return a conflict, and diagnostics expose generation/hash. Python code, environment/credentials, provider/VAD, and MCP process changes remain restart-required.
- **Three-Agent first-run experience** (setup wizard and Agents empty state): genuinely empty installations create Receptionist (default), Sales, and Support with conservative general prompts and no fabricated transfer routes. Existing installations are never reseeded or overwritten.

### Changed

- **Donation reminders now follow completed-call milestones instead of age or weekly nagging** (`admin_ui/frontend`): the Dashboard prompt appears at 10, 25, 50, 100, 150, 200, 250, 300, 500, 750, 1,000, 1,500, 2,000, 2,500, 5,000, 7,500, and 10,000 completed calls, then every 5,000. It shows at most once per browser session and once every 14 days, skips crossed-milestone backlogs, fails closed when Call History stats are unavailable, and never prompts an unused install. The copy now connects a concrete $5 contribution to compatibility testing, release infrastructure, and fixes; GitHub sponsorship is positioned for businesses. "Maybe later" pauses 14 days, a contribution-link click pauses 30 days, and existing supporters receive six months. Permanent dismissal remains available through a neutral confirmation, with no guilt language or third-party analytics.
- **Contexts are removed as a v7.4 product/runtime model**: navigation and editing now converge on Agents; `/contexts` provides a one-time notice; the shipped base config no longer includes demo Context personas. A locked, fully validated, atomic startup bridge imports legacy YAML Contexts into an empty `agents.db`, after which routing is Agent-only and fails closed. A populated Agent store is never overwritten. `AI_CONTEXT` remains a deprecated display-name-first compatibility selector for existing dialplans; new dialplans use `AI_AGENT`.
- **Tool inventory and Agent access are deliberately separated**: operators configure destinations, accounts, credentials, calendars, and mailboxes once on **Tools**, then narrow access on each Agent. Call History keeps the canonical tool names and record shape, preserving existing filters, rendering, and aggregation.

- **Local AI call state is session-scoped** (`src/providers/local.py`, `local_ai_server/session.py`, `local_ai_server/ws_protocol.py`): AI Engine now synchronizes each agent prompt into its WebSocket session instead of mutating the Local AI Server's global model configuration. Reused connections reset conversation history even when consecutive calls use identical prompts. Unscoped `switch_model` requests remain supported temporarily for older clients.
- **Local TTS no longer blocks the WebSocket event loop** (`local_ai_server/server.py`): Piper, Kokoro, MeloTTS, Silero, and Matcha synthesis run in a bounded worker while access to the active model remains serialized. Health/status traffic, barge-in control messages, and other sessions remain responsive during synthesis.
- **Hangup-only local agents regain streaming for normal turns** (`local_ai_server/server.py`): when `hangup_call` is the sole allowed tool, ordinary conversation can use streaming LLM-to-TTS instead of paying for a second structured tool-decision inference. Explicit end-call utterances remain on the deterministic server-gated path.
- **GPU image dependencies are reproducible and build-checked** (`local_ai_server/Dockerfile.gpu`, `local_ai_server/requirements.txt`, `.github/workflows/local-ai-gpu-build.yml`): the CUDA image now includes cuDNN for Faster-Whisper, pins Faster-Whisper and Kokoro from the shared requirements file, and receives a scheduled/relevant-PR image build plus dependency-import smoke test. AVA continues to support NVIDIA CUDA only; AMD hardware is no longer routed into the CUDA profile.
- **CUDA architecture targeting is available for llama.cpp source builds** (`docker-compose.gpu.yml`, `local_ai_server/Dockerfile.gpu`): `LLAMA_CUDA_ARCHITECTURES` can optionally restrict CMake to one or more NVIDIA compute capabilities (for example `70` for Tesla V100) while the unset default retains a portable build.
- **Optional Local AI backends use a compatible, platform-correct dependency set** (`local_ai_server/requirements.txt`, `local_ai_server/Dockerfile`, `local_ai_server/Dockerfile.gpu`): Kokoro, MeloTTS, and Silero share pinned PyTorch/Torchaudio and Hugging Face versions. CPU builds explicitly use PyTorch's CPU wheel index instead of silently downloading multi-gigabyte CUDA libraries, while the NVIDIA image retains CUDA wheels. Every final dependency layer runs `pip check`, allowing only MeloTTS's intentionally omitted standalone Gradio UI dependency, so other incompatible optional-backend combinations fail the image build.

### Fixed

- **Global voicemail disable now fails closed at execution** (`src/tools/telephony/voicemail.py`): an Agent with a saved or imported `leave_voicemail` tool entry can no longer route a caller to voicemail when `tools.leave_voicemail.enabled` is explicitly `false`. The global hard-disable boundary is enforced before mailbox resolution or any channel/session mutation.
- **Agent-tool review hardening closes migration, export, editor, reload, and scope edge cases** (`admin_ui/backend`, `admin_ui/frontend`, `src/tools`, `src/engine.py`): starter provisioning and normal Agent writes now defer whenever legacy YAML Contexts are still waiting for the atomic engine import, preventing an Admin-first startup from shadowing old dialplan targets, and starter routing chooses an explicitly configured full-agent default before a stale active pipeline. The completed migration marker wins after the final Agent is deleted, allowing operators to create a replacement Agent or intentionally reseed the starter set while retained YAML remains diagnostic-only. The retired bundled `demo_project_expert` sample is removed and excluded from retained upgrade input so it cannot become the default Agent or suppress the three-Agent starter set. Starter prompts restore safe defaults after trimming blank setup input, and default selection is covered by the same rollback boundary as creation. Pipeline starter Agents retain a compatible full-agent transport provider when one is available (including `local` for local-hybrid pipelines), while pipeline-only manually configured Agents now resolve per-Agent audio profiles directly without hidden UI provider state. A completed Context migration remains authoritative after its final Agent is deleted, and pre-populated stores now record that completion before returning, so retained legacy YAML cannot resurrect removed Agents on restart. Engine-owned imports persist the same normalized, unexpanded Context digest used by Admin drift detection—even when YAML contains environment placeholders—and early v7.4 null markers backfill that digest without replacing an existing baseline, preventing false-positive reconciliation against unchanged YAML. Admin-owned imports run retained `tool_configs` through the canonical runtime validator and skip malformed Context policies instead of storing Agents that would fail during calls. Legacy resource-policy promotion runs once at Admin UI startup instead of scanning Agent rows on every request, YAML export cannot let stale `extra_json` overwrite canonical tool policies, and migration emits canonical compact JSON. Agent editors clear failed inventory loads, preserve invalid saved policies for server-side rejection instead of silently broadening them to global inheritance, filter non-object transfer placeholders before displaying assignable destinations, and provide controls to remove stale resource keys. Tool generation construction moves off the health-server event loop while orchestrator publication remains atomic, and per-call pipeline adapters build schemas from the same captured registry they execute against. Calendar tools share one Agent-scope resolver that cannot replace an intentionally empty immutable snapshot with live YAML, explicit Google Calendar denial blocks the legacy single-calendar path, and voicemail guidance uses its public mailbox resolver. Transfer inheritance and selected policies now reject placeholder/non-object destinations, and narrowed policies force configured-only extension-status checks, preventing a permissive global setting or incomplete inventory entry from exposing unusable status/transfer targets.
- **Agent routing and legacy migration now fail closed at review boundaries** (`src/engine.py`, `src/core/legacy_agent_migration.py`): an explicit unknown or inactive `AI_AGENT`/`AI_CONTEXT` can no longer continue under the default provider, prompt, or tools; the call records a context-resolution failure before runtime/provider setup. Syntactically valid but unsupported Agent tool-policy JSON—such as externally provisioned or pre-validation data—now follows the same call-start failure path instead of retaining inherited global tool access. When the one-time Context importer replaces an existing empty WAL-mode `agents.db`, it now requires a successful WAL checkpoint and removes the old `-wal`/`-shm` sidecars before publishing the migrated database, preventing stale frames from being replayed against the replacement file.
- **Tools Save & Apply can persist validated configuration from the Admin UI container** (`admin_ui/entrypoint.sh`, `services/project_permissions.py`): startup now repairs the bounded project/config ownership and mode set required for atomic temporary-file validation and replacement. A failed validation still leaves the previous configuration and running tool generation untouched. Regression coverage exercises project-root, config-directory, `.env`, local YAML, and user-file permission repair without recursively changing unrelated project content.
- **Voicemail destination editing preserves the legacy single-mailbox schema**: adding a named mailbox no longer drops the existing `tools.leave_voicemail.extension`; the existing extension becomes the compatible `default` mailbox, Agent selection is validated against the effective mailbox inventory, and tool execution still records `leave_voicemail` in Call History.
- **Updater local-code changes require an explicit operator decision** (`cli/cmd/agent/update.go`, `updater/run.sh`, Admin UI Updates page): dirty tracked source files now surface as a retain/overwrite/abort choice instead of being silently stashed and reapplied. CLI users are prompted in a terminal, non-interactive runs require `--local-changes=retain|overwrite|abort`, and the Admin UI blocks Proceed until an operator chooses. Overwrite mode discards tracked local code edits while restoring operator config from the pre-update backup; retain mode preserves the stash if it cannot be reapplied cleanly.
- **Late Local AI output is quarantined after barge-in or disconnect** (`local_ai_server/session.py`, `local_ai_server/server.py`): per-session response generations prevent completed background LLM/TTS work from emitting stale audio, tool decisions, or response events after a newer caller turn or closed WebSocket.
- **Persistent Local AI sessions cancel post-call inference** (`src/providers/local.py`, `local_ai_server/ws_protocol.py`): ending a call now sends a backward-compatible cancellation control message before retaining the reusable WebSocket. Shielded tool-result LLM/TTS work can finish internally but cannot emit late events after an Asterisk-owned farewell and hangup.
- **Fully-local AudioSocket barge-in runs during playback** (`src/engine.py`): the Local full-agent fallback now treats the normal AudioSocket channel as caller-isolated while AVA is streaming, matching Asterisk's two-party bridge media direction. The previous isolation check simultaneously required an active stream and rejected every frame while that stream existed, so interruption was logged only during teardown. Bridge-MOH calls retain conservative fail-closed isolation.
- **Default Local AI prompts no longer imply cross-call memory** (`local_ai_server/config.py`): the voice preamble now tells small local models that every call is a new session and forbids claiming to remember prior calls unless the current prompt explicitly supplies those details. This aligns caller-visible behavior with the per-session history reset.
- **Asterisk-owned Local farewells do not start redundant inference** (`src/engine.py`): when `farewell_mode=asterisk`, a successful Local `hangup_call` no longer sends a tool result back for another LLM/TTS turn that can race the canned goodbye and ARI hangup. `farewell_mode=tts` and nonterminal Local tools retain their post-tool result behavior.
- **Local full-agent barge-in reacts to normalized caller audio and abandons the interrupted exchange** (`src/engine.py`, `src/providers/local.py`, `local_ai_server/session.py`, `local_ai_server/ws_protocol.py`, `local_ai_server/server.py`): sustained caller energy on isolated Local AI media no longer requires a second, conflicting enhanced-VAD vote and uses the existing 120 ms local/pipeline reaction window instead of requiring 250 ms of uninterrupted syllable energy. AI Engine sends the cancellation control before playback cleanup, immediately clearing Whisper suppression, and tells Local AI Server to remove only the active user/assistant pair from weak-model history. A one-turn focus instruction preserves older completed context while preventing the small model from resuming it instead of answering the replacement utterance. Hosted-provider fallback thresholds and history remain unchanged.
- **Quoted farewell words no longer cause Local AI false hangups** (`local_ai_server/server.py`): metalinguistic corrections such as “reply with the word goodbye,” “I did not say goodbye,” or weak-STT variants containing “the only word” are not treated as terminal intent. Explicit `hang up`/`end call`, plain goodbyes, and normal closing phrases retain deterministic hangup behavior.
- **Local AI configuration and capability drift** (`local_ai_server/config.py`, `local_ai_server/capabilities.py`, `local_ai_server/server.py`): the documented `LOCAL_TTS_PHRASE_CACHE_ENABLED` key now works while retaining the older alias, Kokoro/Silero/Matcha fillers use the active voice backend, Matcha is represented in capabilities, and Silero/Matcha readiness requires their runtime model assets instead of package imports alone.
- **GGUF-native chat templates can be selected explicitly** (`LOCAL_LLM_CHAT_FORMAT=auto`): llama.cpp may use the template embedded in GGUF metadata while AVA retains structured chat-completion behavior. Existing explicit chat formats and the empty legacy raw-completion mode remain compatible.
- **Local terminal farewells are deterministic and transport-drained** (`local_ai_server/server.py`, `src/providers/local.py`, `src/engine.py`, `src/core/streaming_playback_manager.py`): a successful Local `hangup_call` now synthesizes the exact tool-selected farewell without a second LLM paraphrase, correlates and labels the resulting audio boundary, avoids duplicate Call History text, preserves `agent_hangup`, and waits for the actual farewell plus any sub-frame AudioSocket/RTP remainder before ARI hangup. The low-water grace no longer re-arms indefinitely and strands a final partial frame.
- **GPU/preflight checks are idempotent on real Asterisk and FreePBX hosts** (`preflight.sh`, `local_ai_server/Dockerfile.gpu`): privileged Asterisk binaries/configs are detected safely, plain-Asterisk and FreePBX dialplans are checked in the correct files, persisted media bind mounts are not converted back to symlinks, cached GPU passthrough still seeds `.env`, existing AAVA listeners are recognized instead of reported as port conflicts, and post-fix validation reruns the complete applicable check set. The GPU image dependency gate now accepts a clean `pip check` result while still failing unexpected conflicts.
- **Local release reports use persisted call evidence instead of current-state guesses** (`scripts/local_test_report.py`): transport is recovered from the selected call before configuration fallback, model timing is retained from the contiguous call log window, apostrophes in STT transcripts no longer truncate parsing, tool results fall back to Call History after container restarts, and disabled/skipped post-call hooks are not reported as successes.
- **Tesla V100S release-candidate coverage is recorded for both transports** (`docs/COMMUNITY_TEST_MATRIX.md`): Faster-Whisper CUDA float16, Llama 3.1 8B Q4_K_M, and Kokoro passed supervised AudioSocket and ExternalMedia calls plus a four-session LLM/TTS isolation soak and restart recovery.

### Documentation

- Added v7.4 release, Agent-resource, Context-removal, and restart-free reload guidance across the README, documentation index, Admin UI/tool guides, provider routing guides, and calendar documentation.
- Reworked the upgrade path for v7.3.0–v7.3.3 installations affected by the stale Admin UI updater image / opaque `Failed to compute update plan` path ([#518](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/518)). The guide now bootstraps the target release CLI, requires an explicit retain/overwrite/abort decision for local code changes, protects `agents.db` and Call History backups, and documents recovery from a prior stash/merge conflict.

## [7.3.5] - 2026-07-15

### Added

- **Per-agent caller connection ringback** (`src/engine.py`, `src/core/models.py`, `src/core/transport_orchestrator.py`, `src/core/agent_store.py`, Admin UI Agents form): operators can enable caller-only setup audio while a full-agent provider or modular pipeline initializes. The UI defaults enabled agents to Asterisk's repeating `tone:ring`, while YAML/API configurations may use an Asterisk-local `tone:`, `sound:`, or `recording:` URI. The feature is disabled by default and never plays into the provider media path.
- **Shared provider/pipeline handoff lifecycle** (`src/engine.py`): ringback starts after the agent context resolves and stops idempotently on the first caller-facing provider audio, first pipeline greeting audio, transport/provider startup failure, provider disconnect, explicit-greeting failure, a bounded provider/pipeline first-audio grace timeout, or call cleanup. The grace window also preserves ringback for provider-owned greetings not configured in AVA, while unconfirmed ARI stops retain the playback ID for a cleanup retry. This avoids provider-specific implementations and prevents leaked playback.

### Documentation

- Added connection-audio configuration and Admin UI guidance to `README.md`, `docs/AGENTS.md`, and `docs/Configuration-Reference.md`. Automated engine/store/context and frontend round-trip tests cover the feature, and supervised AudioSocket calls validated Grok, Google Live, Deepgram, OpenAI Realtime, Local Hybrid, ElevenLabs Agent, and Fully Local handoffs.

## [7.3.2] - 2026-07-11

### Added

- **Opt-in provider-failure dialplan recovery** (`src/engine.py`, `src/config.py`, Admin UI Tools settings): `on_provider_failure: dialplan_redirect` can return an answered caller to an explicitly configured Asterisk context/extension/priority when provider or pipeline startup fails. The action is idempotent, marks the call as transferred before `continueInDialplan` so cleanup cannot hang up the caller, and falls back to the existing announcement/hangup behavior if configuration is missing or ARI continuation fails.
- **Archived call evidence indexer** (`scripts/index_call_archives.py`): converts local `logs/archived` and `logs/remote` RCA bundles into a deduplicated Markdown or JSON release-evidence matrix keyed by call ID, Git revision, provider/pipeline, transport, outcome, and media confirmation. The index deliberately excludes caller identity, transcripts, prompts, and tool arguments. Unit coverage pins deduplication, evidence selection, and PII exclusion.
- **Automated Admin UI external-link validation** (`scripts/check_admin_ui_urls.py`, `.github/workflows/catalog-url-check.yml`): CI and the weekly scheduled check now verify the API endpoints, provider consoles, and documentation links exposed by the Admin UI without credentials. API routes are checked with lightweight unauthenticated probes, and model artifacts retain their existing metadata/range validation without downloading complete models. Failures upload separate reports and scheduled failures create or update a deduplicated tracking issue.
- **Dependabot coverage for GitHub Actions** (`.github/dependabot.yml`): weekly grouped pull requests now keep workflow actions current alongside the existing dependency ecosystems.

### Changed

- **Admin UI dependency lock refreshed without framework-major upgrades** (`admin_ui/frontend/package-lock.json`): production Axios and React Router dependencies plus safe transitive build dependencies move to patched releases within the existing semver ranges. The audit finding count drops from 21 to 6; the remaining findings are confined to Monaco's pinned DOMPurify and the Vite/Vitest development toolchain and require explicit compatibility work instead of an automatic breaking upgrade.
- **v7.3.2 release evidence is revision-pinned and transport-complete** (`scripts/index_call_archives.py`, `docs/RELEASE_CHECKLIST.md`, `docs/baselines/golden/v7.3.2-validation-matrix.md`): the stabilization gate now requires candidate-revision AudioSocket and ExternalMedia calls for every currently configured/documented full-agent and modular pipeline path, plus setup-wizard, failure redirect, and destructive updater/rollback checks on the development server. Duplicate call archives are scored deterministically and all provider/outcome/source fields now come from the same winning archive. Contradictory Local-only documentation that still said AudioSocket pipelines were unsupported has been aligned with the canonical transport guide.
- **Admin UI checks now gate pull requests** (`.github/workflows/ci.yml`, `admin_ui/frontend/`): PR CI installs the frontend dependencies and runs lint, Vitest, and the production build before merge. The 11 existing hard ESLint failures are fixed. The current 868-warning backlog is pinned as a no-regression baseline while `lint:strict` preserves the zero-warning target for incremental cleanup, avoiding a destabilizing mass rewrite during the v7.3.2 stabilization cycle.
- **GitHub Actions upgraded to Node 24-compatible major versions** (`.github/workflows/`): first-party GitHub, Docker, CodeQL, and release actions now use their current runtime-compatible releases, removing the Node 20 deprecation path while preserving existing job and check identities.

### Fixed

- **Grok ExternalMedia interruption and inactivity lifecycle** (`src/engine.py`, `src/providers/grok.py`, `src/config.py`): caller RTP now continues upstream while Grok is speaking, local/provider VAD flushes both AVA and provider egress, cancelled response deltas remain quarantined until the replacement response, and named Grok instances inherit the canonical audio/voice/turn-detection configuration instead of falling back to a 200 ms silence cutoff. Deterministic watchdog prompts use xAI's documented interruptible `force_message` item, so the 30-second check-in and 15-second final warning are spoken exactly and drain before the watchdog-owned hangup. Supervised ExternalMedia retests cover clean barge-in, complete replacement turns, inactivity prompts, `no_input_timeout`, post-call hooks, and zero leaked call resources.
- **AudioSocket call lifecycle stabilization across full agents and pipelines** (`src/engine.py`, `src/core/streaming_playback_manager.py`, provider/pipeline adapters): provider output, pipeline producer ownership, talk-detect echo suppression, terminal fallback, and caller-inactivity grace now converge on the caller-facing transport drain instead of racing provider generation or duplicate input-end events. Continuous-stream playback position is baselined per assistant item, so second-turn Grok truncation no longer sends call-lifetime audio duration. The supervised matrix covers every configured full-agent provider and all three modular pipelines; revision-pinned evidence is recorded in `docs/baselines/golden/v7.3.2-validation-matrix.md`.
- **Deepgram missed-tool farewell fallback follows operator policy and text-only endings** (`src/providers/deepgram.py`): the provider now consumes the resolved `tools.hangup_call.policy.markers` instead of hard-coded defaults, and a terminal assistant `ConversationText` starts a short grace timer when Deepgram emits no binary audio or `AgentAudioDone`. The resulting `HangupReady` reports whether farewell audio was actually observed, while normal audio bursts still complete at their explicit boundary.
- **New Agent templates survive the Admin UI runtime data mount** (`admin_ui/backend/api/agents.py`, `admin_ui/backend/api/data/agent_templates.json`): the five starter templates now ship under the API package instead of `/app/data`, which Docker Compose replaces with its writable call-history volume. `GET /api/agents/templates` no longer returns HTTP 500 in deployed containers, and the New Agent dialog can populate its template picker.
- **Local pipeline readiness and STT recovery now survive startup/network races** (`src/engine.py`, `src/pipelines/orchestrator.py`, `src/pipelines/local.py`): valid pipelines using Local STT/LLM/TTS components retry failed startup connectivity checks in a targeted background loop until Local AI Server is reachable, so `/health` and Admin live status no longer stay permanently degraded after the server finishes loading. A mid-call Local STT WebSocket reconnect now preserves the result queue already consumed by the dialog worker and binds a receiver to the replacement socket, preventing calls from going permanently silent after a Local AI Server restart or network flap. Invalid pipelines remain unavailable, and cloud-only pipelines are not background-polled.
- **Updater rollback and validation hardening** (`updater/run.sh`, `updater/Dockerfile`, CLI update checks): updater containers repair updater state left root-owned by older images before dropping to the host checkout owner, while retaining Docker-socket group access; branch switches, job locks, backups, and CLI replacement therefore remain writable without making the repository root-owned. Rollback normally leaves untracked operator files in place but preserves them in a dedicated stash when they specifically block the target checkout. The active-call probe keeps stdin attached so it returns a real count, nested runtime databases no longer create false dirty-worktree stashes, tagged updater images embed the release CLI version, updater-built CLIs report their source ref instead of the stale development fallback, and post-update validation retries a transient ARI-registration warning once after services settle.
- **Admin migration and transcript-tool error paths now match runtime behavior** (`admin_ui/backend/agents_migration.py`, `src/tools/business/request_transcript.py`): context drift/reconciliation applies `ai-agent.local.yaml` before filling absent names from external context files, matching engine routing even when a local override deletes a base name; malformed optional overrides remain fail-open but are logged. Transcript requests return their specific missing-session response instead of falling through to the generic exception path, and streaming STT/Deepgram transcript content is no longer emitted at INFO level.
- **Modular pipeline selection now fails closed and reports truthful readiness** (`src/pipelines/orchestrator.py`, `src/engine.py`): explicitly requested pipelines that are missing, statically invalid, disabled, or unavailable no longer silently switch to the active pipeline or default full-agent provider. The call records a `pipeline_resolution_failed` error and follows the configured provider-failure announcement/hangup policy. Health and live-status responses now report validity/connectivity for each pipeline and require the configured default pipeline itself to be healthy; transient connectivity failures remain runtime-retriable instead of permanently disabling the pipeline. Role-specific Local and OpenAI STT/LLM/TTS blocks are hydrated independently, so a disabled component stays disabled and one role's URL/model settings cannot overwrite another role; the legacy single `providers.local`/`providers.openai` block remains a compatibility fallback.
- **Stale Admin UI provider links refreshed** (provider forms, Providers page, and setup wizard): corrected moved Telnyx, ElevenLabs, Kroko, and Asterisk documentation URLs. URL-check pipelines now use `pipefail`, so a checker failure cannot be masked by `tee`, and scheduled issue creation uses labels that exist in the repository.
- **Local AI optional dependency pins now have one source of truth** (`local_ai_server/requirements.txt`, `local_ai_server/Dockerfile`, `local_ai_server/Dockerfile.gpu`): CPU and CUDA images install Sherpa-ONNX and llama-cpp-python from the shared requirements file instead of maintaining stale Dockerfile-specific versions. Sherpa-ONNX is updated to 1.13.4, and regression coverage prevents duplicate hard-coded pins from returning.
- **Trivy action updates now self-test on pull requests** (`.github/workflows/trivy.yml`): changes to the scanner workflow itself trigger image builds and vulnerability scans, closing the path-filter gap that required a manual workflow dispatch for the 0.36.0 action update.
- **Post-merge review hardening for URL checks, workflows, and Local AI builds** (`scripts/check_admin_ui_urls.py`, `.github/workflows/`, Local AI Dockerfiles): realtime `wss://` provider routes now receive unauthenticated upgrade handshakes, transient 5xx/network failures retry across HEAD/GET/POST fallbacks, and the obsolete Deepgram EU Agent hostname is corrected. Read-only Actions checkouts no longer persist credentials, release Go builds disable shared caching, and missing Sherpa/llama requirement pins fail with explicit build diagnostics instead of an opaque shell status.

## [7.3.1] - 2026-07-09

### Added

- **Provider-independent caller inactivity watchdog (#506)** (`src/core/no_input_watchdog.py`, `src/engine.py`, `src/config.py`, `src/core/transport_orchestrator.py`, `admin_ui/frontend/src/pages/Advanced/VADPage.tsx`, `admin_ui/frontend/src/components/agents/AgentForm.tsx`): inbound agents now protect answered calls from indefinite silence by default. After 30 idle seconds the active provider or pipeline asks “Are you still there?” in the agent's configured voice; after a 15-second reply window it speaks a configurable final warning and ends the call. Caller audio, transcripts, agent output, processing, greetings, and transfer state are coordinated so normal conversations do not time out. Outbound calls remain explicitly opt-in per agent. Global defaults live under **Advanced Settings → Voice Activity Detection → Caller Inactivity**, partial per-agent overrides live under **Agents → Edit Agent → Caller Inactivity Overrides**, and YAML operators can use the global/context `no_input` blocks. Call History records the terminal outcome as `no_input_timeout` rather than a provider error.

### Fixed

- **Terminal speech now drains before every watchdog/tool hangup on AudioSocket and ExternalMedia/RTP** (`src/engine.py`, `src/tools/telephony/hangup.py`): provider generation completion is separated from caller playback completion. Watchdog announcements, `cleanup_after_tts`, `HangupReady`, local/pipeline farewells, and generic full-agent tool calls converge on one idempotent engine owner that waits for provider queues, coalescing, jitter frames, frame remainder, active ARI playback, and a transport-specific post-roll before issuing ARI hangup. This replaces fixed 2.5/3-second sleeps, prevents clipped final words, blocks duplicate terminal events, and lets an active/pending transfer take precedence.
- **Native-AEC providers no longer incur false 25-second watchdog waits or echo-driven idle resets** (`src/engine.py`): real `AgentAudio`/`AgentAudioDone` lifecycle is now tracked independently from microphone/echo gating. OpenAI Realtime, Grok, and Deepgram announcements therefore advance immediately from generation completion to downstream drain even though their native-AEC streams intentionally do not re-arm AVA's per-segment gating tokens. Provider-output state remains active until AudioSocket/RTP queues and jitter tails have actually drained, so raw inactivity VAD cannot mistake the still-audible response tail for caller speech.
- **Deepgram greeting and terminal-tool lifecycle repaired** (`src/providers/deepgram.py`): `ConversationText` and other JSON control frames no longer create false audio boundaries; only Deepgram's explicit `AgentAudioDone` closes a response. Terminal tool calls are ordered against the receive loop, the canonical farewell field is preserved, and bounded no-audio/missing-completion fallbacks prevent calls from remaining open indefinitely.
- **ElevenLabs silence and response completion integrated with AVA ownership** (`src/providers/elevenlabs_agent.py`, `src/core/no_input_watchdog.py`): the adapter consumes `agent_response_complete` and supplies a conservative audio-idle fallback when the dashboard event is unavailable. Hosted `"..."` silence pseudo-turns pause—but do not reset—AVA's caller inactivity deadline. Deployments should enable the `agent_response_complete` client event, set ElevenLabs' turn timeout to 30 seconds, and leave provider `silence_end_call_timeout` disabled (`-1`) so AVA remains the single hangup owner.
- **Review hardening for watchdog failure and configuration edges** (`src/core/no_input_watchdog.py`, `src/core/conversation_coordinator.py`, `src/engine.py`, provider adapters, Admin UI): provider announcement failures no longer terminate the watchdog or skip its hangup attempt; observer failures cannot strand TTS gating; native provider output is excluded from raw inactivity VAD; quoted booleans, non-finite/out-of-range numeric overrides, fractional check-in counts, and blank terminal messages are safely rejected or normalized. Google Live now reports only confirmed websocket sends, ElevenLabs logging no longer turns a successful send into a failure, and the Local provider's compatibility alias preserves the speech result.

### Documentation

- Added v7.3.1 release highlights and operator guidance for global/per-agent inactivity settings, Call History outcomes, Deepgram lifecycle troubleshooting, and the required ElevenLabs client-event/silence configuration (`README.md`, `docs/ADMIN_UI_GUIDE.md`, `docs/Configuration-Reference.md`, `docs/TROUBLESHOOTING_GUIDE.md`, provider setup guides).

## [7.3.0] - 2026-07-02

### Added

- **Per-agent voice override** (`src/core/transport_orchestrator.py`, `src/core/agent_store.py`, `src/engine.py`, `src/providers/openai_realtime.py`, `src/providers/grok.py`, `src/providers/deepgram.py`, `src/providers/google_live.py`, `src/providers/elevenlabs_agent.py`, `tests/test_agent_voice_override_v730.py`): the agent `voice` field (collected by the Admin UI since v7.0.0 but previously informational) is now runtime-active. Voice precedence is per-call override > agent voice (agents.db, or a new optional `voice` key on YAML contexts) > provider config voice, resolved by `resolve_effective_voice()` and logged with its source (`override`/`agent`/`provider-default`) at session start. Supported full-agent providers: **OpenAI Realtime**, **Google Live**, and **Deepgram Voice Agent** soft-validate overrides against their known voice catalogs (verified complete against official docs) — an unrecognized value, e.g. stale free text from the previously display-only field, logs a warning and falls back to the provider default; the call never fails. **xAI Grok** passes values through (custom cloned-voice IDs are valid). Deepgram applies the override to both the primary Settings payload and the UNPARSABLE-retry payload. ElevenLabs Agent voices remain managed on the ElevenLabs platform and the Local full agent uses its local TTS configuration — overrides there resolve to provider-default with an explanatory log, and the reconciliation happens at the engine's apply site so Call History always records the voice the session actually uses, never a raw request a provider would discard. Provider-level voice settings are unchanged and act as the default/fallback. Seeded by #497 (thanks @foytech).
- **Provider-aware voice picker in the Agent form + voice in Call History** (`src/utils/voice_catalog.py`, `admin_ui/backend/api/config.py`, `admin_ui/backend/api/calls.py`, `admin_ui/frontend/src/utils/agentVoice.ts`, `admin_ui/frontend/src/components/agents/AgentForm.tsx`, provider forms, `admin_ui/frontend/src/pages/CallHistoryPage.tsx`): the Agent form's voice field (previously labeled display-only) is now a live control driven by the new `GET /api/config/providers/meta` endpoint — a dropdown for OpenAI Realtime, Google Live, and Deepgram (closed validated catalogs, with an inline warning when a stored value is unrecognized and will fall back), suggestions-plus-free-text for Grok (custom clone IDs allowed), and a disabled field with an explanation for ElevenLabs Agent (platform-managed), pipelines, and unsupported providers. Provider forms relabel their voice fields as **Default Voice** with fallback semantics documented. Call History detail shows the resolved voice and its source per call. Saving an agent whose selected engine can't use a voice (pipeline/platform-managed/unsupported) clears the stored value instead of silently re-sending it, so no invisible stale override can reactivate on a later engine switch. Voice catalogs live in a single shared module (`src/utils/voice_catalog.py`) consumed by both the engine's validation and the endpoint, verified complete against official OpenAI/xAI/Google/Deepgram docs (2026-07-02).

## [7.2.1] - 2026-07-02

### Added

- **Deferred transfer handoff routing for blind, live-agent, and attended transfers (#479/#480)** (`src/tools/telephony/deferred_transfer.py`, `src/tools/telephony/unified_transfer.py`, `src/tools/telephony/live_agent_transfer.py`, `src/tools/telephony/attended_transfer.py`, `src/engine.py`, `admin_ui/frontend/src/components/config/ToolForm.tsx`): transfer tools can now defer the actual bridge/continue until the agent's spoken handoff audio has drained, controlled by the new `tools.transfer.defer_until_playback_complete` setting exposed in the Admin UI. The default strategy is `predial_then_bridge`, which originates the destination leg while the caller hears the handoff, then bridges once playback completes and the destination answers, reducing the dead-air gap without cutting off the AI's final message. Operators can configure predial bridge wait/dial timeouts, default extension/queue/ring-group dialplan contexts, and per-destination `dialplan_context` for extensions, queues, and ring groups directly in the Tools UI. The implementation propagates deferred transfer context through Google Live, OpenAI Realtime, Deepgram, and Grok tool adapters, supports attended-transfer staging, and keeps `cancel_transfer` able to cancel armed deferred transfers before commit.
- **First-class UI-driven updater workflow** (`admin_ui/frontend/src/pages/System/UpdatesPage.tsx`, `admin_ui/backend/api/system.py`, `updater/run.sh`, `updater/Dockerfile`, `admin_ui/Dockerfile`, `cli/cmd/agent/update.go`): the Admin UI now provides a dedicated Updates page that discovers available stable/main/custom-branch updates, previews changed files and service impact, prepares/pulls/builds the updater image with visible progress, starts update and rollback jobs, streams job tails, exposes recent run history, and offers rollback/copy-recovery actions for terminal failures including post-update validation failures. Branch/main/custom updates build the updater image from the target ref and install the CLI from the updated checkout so updater/CLI changes are exercised by the update itself. The flow now reserves jobs atomically, prevents duplicate starts, handles stale image/job state, records image-prep/tagging/start failures, bounds full-log reads, supports active-call override for update and rollback, and keeps code/container state aligned across active-call, stash-conflict, Docker Compose, and validation-failure edge cases.

### Changed

- **`AVA.mdc` rewritten as a self-contained AI-assistant context file** (`AVA.mdc`): repositioned from a project-manager persona to the first file any contributor loads into their AI coding assistant (Claude, Cursor, Windsurf, Codex, Copilot, …). Now documents the v7.x Agents architecture (agents.db, `ContextConfig`, agents.db-first resolution), the verified full-agent and pipeline provider roster, an inline Engineering Guardrails section (event-loop discipline, SessionStore rule, golden-baseline protection, tests + coverage floor, CHANGELOG-per-PR, UI sync rule, HelpTooltip pattern, no secrets/PII), and the contribution workflow (GitHub Issues/Discussions as task sources, one branch per PR, CI gates, PR evidence expectations). Removed stale v4.2-era task references, internal issue-tracker references, deferrals to non-committed IDE rule files, and a dead Discord invite. `AVA.mdc` freshness is now a `docs/RELEASE_CHECKLIST.md` item.
- **Contributor funnel repaired in `README.md` and `CONTRIBUTING.md`**: removed instructions referencing the non-existent `scripts/setup-contributor.sh`, replaced seven dead `develop`-branch guide/template links with links to the committed guides (`docs/contributing/provider-development.md`, `pipeline-development.md`, `tool-development.md`, `quickstart.md`, `code-style.md`), switched the contributor clone instruction off the stale `develop` branch, and documented the one-branch-per-PR rule. AI-assisted setup now points at `AVA.mdc` and works with any AI coding assistant.
- **`SECURITY.md` support policy is now explicit and honest**: replaced the nine-train "all supported, end-of-support TBD" table with a two-most-recent-minors policy (currently 7.2.x and 7.1.x); 7.0.x and 6.x marked end-of-support with dates, with links to the migration guides.
- **README feature maturity labels**: new "Integrations & Early-Stage Features" documentation group labels Outbound Calling as `Alpha` and the FreeSWITCH (FS-PBX) and ViciDial guides as `Community`, with a short legend; these docs were previously not linked from the README at all.
- **Docs index and status housekeeping** (`docs/README.md`, `docs/contributing/README.md`, `docs/INSTALLATION.md`, `docs/RELEASE_CHECKLIST.md`): Operator Migration Guide (contexts → agents) is now linked from the documentation index; contributing README project status corrected (active branch `main`, GitHub Issues + Discussions); installation guide version references bumped; release checklist gains the `AVA.mdc` drift-review item.
- **Developer-index dead links removed and terminology aligned** (`docs/contributing/README.md`, `docs/contributing/quickstart.md`, `docs/contributing/references/team-setup.md`, `.github/pull_request_template.md`, `.github/ISSUE_TEMPLATE/feature_request.md`, `README.md`, `CONTRIBUTING.md`): eight dead links in the developer documentation index (develop-era guides that no longer exist on any branch) replaced with the committed equivalents; the "project manager persona" wording in onboarding docs and GitHub templates updated to match the rewritten `AVA.mdc` (AI-assistant context file); internal issue-tracker references removed from public templates; the feature-request template's dead Discord invite replaced; clone commands normalized to the canonical repository slug so `git clone` and `cd` match; developer workflow docs now say feature branches come from `main` (one branch per PR).
- **CI dev-artifact guard no longer blocks shipped files** (`.github/workflows/block-dev-artifacts.yml`): `AVA.mdc` and `examples/` are removed from the blocklist — both ship on `main` (the PR template references `AVA.mdc`; README and docs link into `examples/`), and the old develop-era patterns made them unupdatable via PRs to `main`. Local-only artifacts (`CLAUDE.md`, `.cursor/`, `.windsurf/`, `.agent/`) remain blocked.

### Fixed

- **Windows CLI build restored (#501)** (`cli/cmd/agent/update.go`, `cli/cmd/agent/update_platform_unix.go`, `cli/cmd/agent/update_platform_windows.go`): the `agent update` lock and self-update re-exec used unix-only `syscall.Flock`/`syscall.Exec`, which broke the Windows AMD64 cross-compile in the CLI release workflow (first failing build since the updater landed). File locking and process replacement now live behind build-tagged platform files — `flock(2)`/`execve(2)` on unix, `LockFileEx` and spawn-then-exit on Windows — with unchanged behavior on Linux/macOS. CI gains a `cli-cross-compile` job that builds all five release targets on every PR, closing the gap where no Go build ran at PR time and platform-only breakage surfaced only when tagging a release.
- **HTTP tool editor no longer hides add-row actions or silently drops draft fields (#494)** (`admin_ui/frontend/src/components/config/HTTPToolForm.tsx`, `admin_ui/frontend/src/components/ui/Modal.tsx`): the Pre-Call/In-Call/Post-Call HTTP tool modal now opens wider, supports a fullscreen toggle, and relies on one modal scroll area instead of nested scrolling. Header, query-parameter, and output-variable draft rows now use labeled actions such as `Add Query Param` instead of tiny icon-only buttons, and Test/Save automatically commit non-empty draft rows so typed values are not omitted if the operator does not click the add button first.
- **Agent dialplan copy works when the modern Clipboard API is unavailable (#491)** (`admin_ui/frontend/src/pages/AgentsPage.tsx`, `admin_ui/frontend/src/utils/clipboard.ts`, `admin_ui/frontend/src/utils/clipboard.test.ts`): the Agents page Copy dialplan action now validates the backend response and uses a shared clipboard helper that falls back to a hidden textarea plus `execCommand("copy")` when `navigator.clipboard.writeText` is missing or blocked by the browser context. The same helper is used by Call Scheduling so Admin UI copy buttons behave consistently. Regression coverage pins both the modern Clipboard API path and the fallback path.
- **Call History no longer records non-AAVA PBX channels as Unknown abandoned calls (#490)** (`src/engine.py`, `tests/test_engine_call_persistence_v701.py`): the pre-session abandoned-call fallback now only writes a Call History row for caller channels that actually entered the AAVA Stasis app. Ordinary FreePBX/PBX extension, voicemail, and no-answer channel teardowns observed by ARI are skipped instead of being saved as zero-duration abandoned records with empty caller metadata, while genuine AAVA setup failures still leave one abandoned record for debugging. Regression coverage pins both the non-AAVA skip path and the preserved AAVA pre-session failure path.
- **"Restart required" banner is now server-driven and only shows when changes are actually pending** (`admin_ui/frontend/src/hooks/useRestartRequired.ts`, the nine engine-config pages): the AI-Engine restart banner on Providers, Contexts, Tools, Pipelines, and the Advanced LLM/VAD/Streaming/Transport/Barge-In pages was previously driven by stale client state (localStorage for some pages, a local `useState` for others) and was always rendered (only its color changed). This caused two bugs — false positives that persisted after an out-of-band engine restart/deploy, and a banner that never disappeared when nothing was pending. The pages now consume a new `useRestartRequired` hook that polls `GET /api/system/config-state` (authoritative on-disk-vs-loaded config-hash comparison; safe-defaults to `false` when the engine is unreachable or the disk config won't parse). The banner is gated on `restart_required` so it renders only when a restart is genuinely needed, refetches immediately after a config save and after a successful restart/hot-reload, and clears itself once the engine's running hash matches disk. The `.env`-domain banner on the Environment page is intentionally left unchanged. New hook is unit-tested (Vitest).

## [7.2.0] - 2026-06-27

### Added

- **Push-based live-status hub for the dashboard and system pages (#476)** (`admin_ui/backend/api/live_status.py`, `admin_ui/backend/services/status_hub.py`, `admin_ui/frontend/src/hooks/useLiveStatus.ts`, `src/live_status_publisher.py`, `local_ai_server/live_status_publisher.py`): the Admin UI gains a live-status hub — an authenticated publish endpoint (`POST /api/live-status/publish`), a snapshot endpoint, and a Server-Sent Events stream — and `ai_engine` and `local_ai_server` now **push** their readiness to it. The Dashboard, System Topology, Models, Providers, LLM, and Environment views consume this pushed status as the primary source, with the existing `/api/system/*` probes kept as fallback and enrichment, so the UI converges faster after a (re)start and no longer reports "unreachable"/stale while services are actually starting or already healthy (e.g. the Models page no longer shows Local AI as unreachable when a pushed degraded status exists). Push auth uses `LIVE_STATUS_PUSH_TOKEN` (falling back to `HEALTH_API_TOKEN`); probe cadence and cold-start timeout are configurable via `LIVE_STATUS_POLL_INTERVAL_SECONDS` / `LIVE_STATUS_INITIAL_PROBE_TIMEOUT_SECONDS`, read live from `.env` so Env-UI edits apply without a manual recreate. New keys are documented in `.env.example` and `docs/ENVIRONMENT_VARIABLES.md`. Covered by backend, engine, Local AI, hook, topology, and Models-page tests.

## [7.1.2] - 2026-06-27

### Added

- **Managed Tools REST API** (`/api/tools`): authenticated CRUD endpoints for
  operator-managed pre-call HTTP lookups, in-call HTTP tools, post-call
  webhooks, built-in tool configuration, and non-tool settings. Writes use the
  same validated local-override persistence path as the raw YAML editor, reject
  reserved names and invalid tool shapes, and are covered by the Admin backend
  CI suite.
- **In-product donation support (Ko-fi / GitHub Sponsors)** (`admin_ui/frontend`): a
  persistent "Support on Ko-fi" / "Sponsor" link in the sidebar Support group, plus a
  gentle, dismissible reminder banner on the Dashboard. The banner first appears once the
  install has handled a call (or after 3 days), then on a weekly cadence; its buttons are
  "Support on Ko-fi" / "Sponsor" (snooze 1 week), "I already donated" (snooze 3 months),
  "Maybe later" (1 week), and "Don't show again" (a quick "really?" confirm → keep reminders for ~1 month, or hide permanently). Local links only — no
  embedded third-party script, no analytics, and no Ko-fi/GitHub network traffic unless
  the operator clicks. Dismissal/snooze state is per-browser (localStorage/sessionStorage).
  Eligibility logic, the hook's storage effects, and the banner are unit-tested (Vitest).

### Fixed

- **Go setup wizard now derives required API keys from the selected pipeline's components (#438)** (`cli/internal/wizard/`): `stepAPIKeys()` previously hardcoded pipeline-name checks (`cloud_openai`, `hybrid_deepgram_openai`) to decide which keys to prompt for, so pipelines like `local_hybrid` (which uses `openai_llm`) never asked for `OPENAI_API_KEY` and setup "succeeded" but failed at call time. The step is now driven by `Config.RequiredEnvKeys()`, a pure function that looks up each pipeline's `stt`/`llm`/`tts` adapter names (captured into `Config.Pipelines` by `loadAvailableTargets()`) against a verified `adapterEnvKey` map and returns a sorted, deduplicated slice of env-var names. Full-agent providers use a matching `providerEnvKey` map. All-local pipelines prompt for no cloud keys. New `Keys map[string]string` field on `Config` (with `GetKey`/`SetKey` helpers routing the three legacy named fields) handles arbitrary extra provider keys in `loadEnv`/`SaveEnv` without breaking existing behaviour.

- **Per-agent email fields (`email_recipient`, `email_from`, `email_enabled`) now honored on the YAML / DB-fallback path (#437)** (`src/core/transport_orchestrator.py`): `_load_contexts()` silently dropped the three per-agent email override keys added in v7.0.1 — they were parsed by `EngineAgentStore.resolve()` from `agents.db` but never read from the YAML context dict, so headless (YAML-only) installs and the `AgentStoreReadError` fallback path always returned `None` for all three fields, causing post-call summaries to fall back to the global/per-context settings rather than the per-agent overrides. `_load_contexts()` now reads `email_recipient`, `email_from`, and `email_enabled` from the YAML context dict (normalizing `email_enabled` via `_coerce_optional_bool` so that bool `True`/`False`, exported integers `0`/`1`, and quoted YAML scalars such as `"false"`, `"0"`, `"yes"`, `"no"` all parse correctly — avoiding the `bool("false") == True` footgun — matching the `agents.db` path); `_yaml_context_config()` returns that same hydrated `self.contexts` entry, so the DB-fallback path benefits without separate handling. The tri-state is preserved: an absent key stays `None` (inherit), unrecognized strings also collapse to `None` (safest: don't force-enable), and `False` is never coerced to `None`.
- **Google Live invalid VAD sensitivity no longer drops the call (#464)** (`src/providers/google_live.py`, `admin_ui/frontend/src/components/config/providers/GoogleLiveProviderForm.tsx`): the provider now coerces any non-`HIGH`/`LOW`/`UNSPECIFIED` start/end-of-speech sensitivity to `HIGH` before sending the Google Live setup (previously it warned and forwarded the value, so a `MEDIUM` value rejected with WebSocket close 1007). The admin UI's Google Live provider form drops the invalid `Medium` options and coerces a legacy persisted value to `High`. Unit-tested.
- **Dashboard topology treats optional Local AI correctly and explains non-blocking outages (#468)** (`admin_ui/frontend/src/components/SystemTopology.tsx`, `admin_ui/frontend/src/utils/topologyHealth.ts`): the dashboard previously treated any `local_ai_server` outage as a global topology issue even when calls were routed to a cloud full-agent provider such as Google Live or Grok, confusing operators who intentionally did not require Local AI. Topology health is now derived from the active/default route: required Local AI outages remain red issues, while optional Local AI outages are shown as an amber warning (`Optional Local AI Server is unavailable`) with clickable details and a Models action. The Local AI card now shows `Optional`, `Optional offline`, `Checking…`, `Connected`, or `Disconnected` according to whether Local AI is required and what the health endpoint reports. Regression coverage pins cloud-default + legacy local-pipeline configs, required local-provider/local-pipeline failures, provider/ARI/AI-engine issue details, and the clickable dashboard detail panel.
- **Modular streaming STT now declares the engine's actual 16 kHz audio contract (#458)** (`src/engine.py`, `src/pipelines/{azure,deepgram,deepgram_flux,local}.py`, Admin UI pipeline forms): the pipeline runner already normalized inbound STT audio to raw PCM16-LE mono 16 kHz, but streaming STT providers could still be opened with stale/default 8 kHz metadata. Azure Realtime now receives the explicit 16 kHz `AudioStreamFormat`, and Deepgram streaming, Deepgram Flux, and Local streaming STT validate the same canonical contract. The Admin UI now shows the modular STT stream format as managed (`PCM16-LE · mono · 16 kHz`) instead of exposing conflicting `stream_format` edits, and docs clarify that Audio Profiles handle wire/full-agent negotiation while modular streaming STT uses the engine-normalized bus. Regression coverage was added for Azure, Deepgram, Flux, Local alias handling, runner lifecycle propagation, and frontend STT option normalization.

## [7.1.1] - 2026-06-21

### Added

- **Grok golden baseline config + README listing** (`config/ai-agent.golden-grok.yaml`): a reference baseline for the xAI Grok full-agent provider (shipped v6.5.2), now listed alongside the other golden baselines in the README (7 total). Mirrors the `golden-openai` layout with Grok's μ-law-native audio settings; validates against the same config schema as the existing golden configs.
- **Dashboard Asterisk pill: hysteresis + last-good retention (I1)** (`admin_ui/frontend/src/utils/connectionHysteresis.ts`, `admin_ui/frontend/src/pages/Dashboard.tsx`): the top-bar Asterisk connection pill derived its colour from a single 5s poll (`setAriConnected(... ?? false)`), so one transient bad read (an Asterisk `http reload`, httpx jitter, or admin-UI event-loop starvation) flipped it red until the next poll recovered — the reported "flapping". A new pure `reduceConnection` reducer now requires **three consecutive** explicit `ari_reachable === false` reads before showing red, holds the last-good state meanwhile, and treats a rejected request or a response missing `data.live` as **unknown** (hold previous), never as `false`. Mirrors the 2-strike `debouncedBool` already used in `SystemTopology.tsx`, with a 3-strike threshold for the pill. Reducer is unit-tested (`admin_ui/frontend/src/utils/connectionHysteresis.test.ts`).
- **Prompt editor highlights configured tool references (Agents + Contexts)** (`admin_ui/frontend/src/utils/promptTools.ts`, `admin_ui/frontend/src/components/ui/PromptToolHighlight.tsx`, wired into `AgentForm` and `ContextForm`): when a configured tool name appears in a prompt next to a `tool`/`function` keyword (e.g. "use the `book_appointment` tool"), it is colour-coded by its **in-call status** for that agent/context — green = enabled here, amber = available via a global tool, red = referenced but not enabled in-call. References are highlighted live in the editor (overlay), and each referenced tool is listed below the field with an icon + plain-language status (not colour-only, for accessibility). Detection is deliberately precise — keyword-adjacent, whole-word, known tools only — to avoid false positives on common-word tool names. The pure parser + status resolver are unit-tested (`admin_ui/frontend/src/utils/promptTools.test.ts`).
- **Frontend test runner (Vitest)** (`admin_ui/frontend`): added `vitest` with `npm run test` / `test:watch`, wired into CI (`.github/workflows/regression-hardening.yml` now runs `npm run test` before the frontend build). Establishes unit-test coverage for the admin UI; first suite covers provider-naming normalization (#436).
- **Frontend component tests (jsdom + Testing Library)** (`admin_ui/frontend`): added `@testing-library/react`, `@testing-library/jest-dom`, `@testing-library/user-event`, and `jsdom` so rendered-component accessibility/behavior can be unit-tested; first suite (`FormComponents.test.tsx`) covers form-control label association and error semantics.

### Changed

- **Setup wizard emits `AI_AGENT` dialplan snippets instead of legacy `AI_CONTEXT`** (`admin_ui/frontend/src/pages/Wizard.tsx`, `admin_ui/frontend/src/utils/dialplan.ts`): the "Setup Complete" step's copy-paste dialplan (both the per-provider non-local snippet and the local-provider snippet) set `AI_CONTEXT=default`, the variable the v7 Agents model deprecates. They now emit `Set(AI_AGENT=default)` — the agent **slug** the engine resolves against `agents.db` — keeping the per-provider `Set(AI_PROVIDER=<provider>)` line as an optional override, matching the Go CLI generator (`cli/internal/dialplan/generator.go`) and `docs/AGENTS.md`. The non-local snippet generation moved into a pure, unit-tested helper (`buildAgentDialplan`) that also honours the wizard's configured Stasis app name (`config.asterisk_app`) instead of hardcoding `asterisk-ai-voice-agent` (both snippets), so a non-default app name no longer produces a mis-routed dialplan; the "Default Context Settings" tooltip now references `AI_AGENT` (noting `AI_CONTEXT` is still accepted). No engine change — `AI_AGENT` resolution already exists and wins over `AI_CONTEXT`. Unit-tested in `admin_ui/frontend/src/utils/dialplan.test.ts`.
- **Dashboard system endpoints no longer block the admin_ui event loop (I7)** (`admin_ui/backend/api/system.py`): `/api/system/{containers,metrics,directories,platform}` were `async def` but did synchronous blocking work on the event loop — Docker SDK socket calls (`/containers`, `/platform`), `psutil` sampling (`/metrics`), a filesystem write-probe (`/directories`), and up-to-5s detection subprocesses (`asterisk -V`, `fwconsole -V`, `getenforce` in `/platform`). The Dashboard polls all of these every ~5s, so each call stalled the shared loop and worsened the Asterisk-probe timing (flapping). Each handler's blocking body is now extracted into a synchronous helper (`_collect_containers`, `_collect_system_metrics`, `_collect_directory_health`, `_compute_platform`) and run via `asyncio.to_thread(...)`, keeping responses byte-for-byte unchanged. Additionally, `/platform` — the heaviest endpoint — is served from a short single-slot **TTL cache (~2.5s)** guarded by a monotonic timestamp, collapsing the 5s dashboard re-polls into one recomputation; `POST /api/system/preflight` passes `force=True` to bypass the cache and always recompute. Regression-guarded in `admin_ui/backend/tests/test_system_perf.py` (offload verified per handler; cache hit/expiry/preflight-bypass and unchanged response shapes asserted).
- **Dashboard: consistent stale-data policy on the top cards (I4)** (`admin_ui/frontend/src/pages/Dashboard.tsx`): a single failed/rejected poll used to reset the asterisk / directories / platform cards straight to `null` ("Loading…"/red) while metrics persisted stale — so the page half-flickered during the AI-engine restart it can itself trigger. The directories and platform cards now **keep last-good through one failure** and only degrade after a 2-strike debounce (matching `SystemTopology`'s indicator debounce); the Asterisk pill follows the 3-strike hysteresis reducer.
- **Dashboard / Topology: error backoff on the polling loops, and dropped the dead containers fetch (I6, I10)** (`admin_ui/frontend/src/components/SystemTopology.tsx`, `admin_ui/frontend/src/pages/Dashboard.tsx`): the three Topology loops (sessions 2s / health 5s / config 10s) now back off exponentially (doubling up to 30s) when a request fails and reset to their base cadence on the next success, so a down backend is no longer hammered at full rate. The Dashboard's `/api/system/containers` fetch — whose result setter was discarded and which drove nothing visible except the error banner — was removed along with its now-unused `Container` type and `containers` state.
- **Topology: local-models denominator is derived, not hardcoded (I9)** (`admin_ui/frontend/src/components/SystemTopology.tsx`): the summary strip's "N/3 local models loaded" assumed STT+LLM+TTS, so an STT+TTS-only box read "2/3" forever (looks like a fault). The denominator is now the count of local components actually present in the health response.

- **Config pages no longer flash "Loading configuration…" on every navigation (UX-01 — pilot)** (`admin_ui/frontend/src/utils/configCache.ts`, `admin_ui/frontend/src/pages/ProvidersPage.tsx`, `admin_ui/frontend/src/pages/PipelinesPage.tsx`): the shared `/api/config/yaml` document each config page reads is now cached behind a small module with stale-while-revalidate semantics — pages seed their initial render from the cache (so revisiting a config page is instant, with no loading spinner), and a response interceptor invalidates the cache on any `/api/config/yaml` write so the next read is always fresh. The Providers and Pipelines pages are migrated as the first pilot; the remaining config pages follow in subsequent changes. Cache behavior (cache hit, forced refetch, invalidation, in-flight dedup, `yaml_error` passthrough) is unit-tested in `admin_ui/frontend/src/utils/configCache.test.ts`.
- **Config-cache rollout — batch 2 (UX-01)** (`admin_ui/frontend/src/pages/Advanced/VADPage.tsx`, `BargeInPage.tsx`, `StreamingPage.tsx`, `TransportPage.tsx`): the four Advanced config pages now seed (cache-first) from the shared `/api/config/yaml` cache, so navigating to them no longer flashes "Loading configuration…". Cache invalidation on save is handled by the shared write interceptor, so no per-page save changes were needed.
- **Config-cache rollout — batch 3 (UX-01)** (`admin_ui/frontend/src/pages/ToolsPage.tsx`, `admin_ui/frontend/src/pages/MCPPage.tsx`): the Tools and MCP config pages now seed (cache-first) from the shared `/api/config/yaml` cache, so navigating to them no longer flashes "Loading configuration…". MCP's loader keeps its separate server-status fetch; its leading `setLoading(true)` was dropped so a warm cache renders without a spinner.
- **Config-cache rollout — batch 4 (UX-01)** (`admin_ui/frontend/src/pages/ContextsPage.tsx`, `admin_ui/frontend/src/pages/ProfilesPage.tsx`, `admin_ui/frontend/src/pages/Advanced/RawYamlPage.tsx`): the Contexts, Audio Profiles, and Raw YAML pages now seed (cache-first) from the shared `/api/config/yaml` cache, so navigating to them no longer flashes a loading state. ContextsPage preserves its post-load `fetchMcpTools`/`fetchToolCatalog` side-effects and force-refetches after saves; RawYamlPage seeds its raw-YAML editor from the cached `content`. (LLM Defaults is intentionally not migrated: it also waits on an uncached `/api/config/env` fetch, so cache-first would render its env-derived controls before those values arrive.)

### Fixed

- **Dashboard Asterisk pill no longer flaps on a transient ARI probe (I2/I3)** (`admin_ui/backend/api/system.py` — `asterisk_status()` + new `_engine_health_ari_connected()`/`_probe_asterisk_ari()` helpers): the `/api/system/asterisk-status` response field `live.ari_reachable` was a fresh per-poll HTTP probe to Asterisk's ARI port with no retry and exceptions swallowed, so any single transient (FreePBX "Apply Config" dropping the ARI listener for ~hundreds of ms, httpx connect jitter, or event-loop starvation from a sibling blocking endpoint) yielded a spurious `False` and flipped the top-bar pill red until the next poll. `ari_reachable` now **prefers the AI engine's authoritative, reconnect-supervised ARI state** (the engine already exposes it on its `/health` as top-level `ari_connected`, derived from the `src/ari_client.py` reconnect supervisor), so the top-bar pill and the topology row read one sticky truth instead of two independently-derived sources. The direct ARI probe is now a **hardened fallback** used only when the engine health is unavailable: it uses an `httpx.AsyncHTTPTransport(retries=2)` plus a split connect/read timeout so a single RST/jitter no longer yields `False`. When the engine reports connected, the probe still runs best-effort to enrich the card (version/modules/app registration) but a probe failure cannot flip the engine-confirmed reachability. The synchronous `.env` reads (`_dotenv_value` ×6 via `_ari_env_settings()`) on the probe hot path are moved off the event loop with `asyncio.to_thread`, per the "never block the event loop" rule. No `src/` changes — the engine already exposed the needed state. Regression-guarded in `admin_ui/backend/tests/test_asterisk_status_ari_source.py`.
- **Dashboard: surface previously-swallowed poll failures in the error banner (I5)** (`admin_ui/frontend/src/pages/Dashboard.tsx`): the shared "Some system data could not be loaded" banner only reflected containers/metrics failures; platform, asterisk-status, and directories failures were silent (`console.error` only). The banner now lists every failed poll (Metrics, Platform, Audio Directories, Asterisk Status), so a backend that is up for some endpoints but not others is visible to the operator instead of just silently leaving cards stale.
- **Accessibility: status dots and topology flow arrows no longer encode state by colour alone (WCAG 1.4.1 / 4.1.2) (I8)** (`admin_ui/frontend/src/components/SystemTopology.tsx`): provider status dots, the default-provider/default-pipeline markers, and the five SVG flow arrows conveyed Ready/Disabled/Not-Ready and active/idle purely via hue with a `title` tooltip (useless for screen-reader and colourblind users). Each status dot now carries `role="status"` + an `aria-label` and shows a short non-colour text cue (e.g. "DISABLED", "NOT READY") next to the name for non-ready states; the default markers and each flow arrow carry `role="img"` + a state-describing `aria-label` ("…flow: active/idle").
- **Provider editor: a canonical Google Live provider in legacy `type: full` form can be edited and saved again (#436)** (`admin_ui/frontend/src/utils/providerNaming.ts`, `admin_ui/frontend/src/pages/ProvidersPage.tsx`): a provider stored in the supported single-instance form `google_live: { type: full }` could not be edited — the editor only inferred a concrete full-agent kind when `type` was absent, so the disabled Provider Type selector showed *OpenAI Realtime* and **Save Changes** rejected the entry with `Select a full-agent provider type.` A new `getEffectiveFullAgentKind(provider, key)` resolves the concrete kind the way the engine does (explicit unambiguous kind → that; `type: full` or no `type` on a canonical key like `google_live`/`local` → the key; neutral custom keys are not name-guessed → `null`). The disabled selector now displays the resolved kind and save validation accepts it, while the persisted `type: full` is left unchanged so the YAML stays engine-valid. Regression-guarded in `admin_ui/frontend/src/utils/providerNaming.test.ts`.
- **Accessibility: shared form controls now associate their visible label with the input (WCAG 1.3.1 / 3.3.2 / 4.1.2)** (`admin_ui/frontend/src/components/ui/FormComponents.tsx`): `FormInput`, `FormSelect`, and `FormSwitch` rendered their `<label>` with `htmlFor={props.id}`, so when a caller passed no `id` (the common case across the settings pages) the label and control were not programmatically linked and screen readers announced an unnamed control. Each control now derives a stable `id` via `React.useId()` (a caller-provided `id` still wins) and wires `htmlFor`/`id`, with an `aria-label` fallback for controls that have no visible label. Error state additionally sets `aria-invalid` and links the message via `aria-describedby`, and the keyboard focus ring is strengthened (`focus-visible:ring-2` + offset; the switch uses `peer-focus-visible`). Regression-guarded in `admin_ui/frontend/src/components/ui/FormComponents.test.tsx`.
- **Accessibility: the shared modal traps focus, exposes an accessible name, and restores focus on close (WCAG 2.4.3 / 4.1.2)** (`admin_ui/frontend/src/components/ui/Modal.tsx`): the dialog had `role=dialog` + `aria-modal` but **no accessible name**, did **not** move focus into the dialog on open, did **not** trap `Tab` (focus could reach controls behind the modal), and did **not** restore focus on close; the close button was also unlabeled. The title is now linked via `aria-labelledby`; focus moves into the dialog on open and is restored to the previously-focused element on close; `Tab`/`Shift+Tab` are trapped within the dialog; and the close button has an `aria-label`. Regression-guarded in `admin_ui/frontend/src/components/ui/Modal.test.tsx` (jsdom + Testing Library; Vitest `globals` enabled so portal-rendered dialogs are cleaned up between tests).
- **Accessibility: navigation landmark, skip link, and a branded loading state (WCAG 1.3.1 / 2.4.1)** (`admin_ui/frontend/src/components/layout/Sidebar.tsx`, `admin_ui/frontend/src/components/layout/AppShell.tsx`, `admin_ui/frontend/src/auth/RequireAuth.tsx`): the sidebar's nav links are now a named `<nav aria-label="Main navigation">` landmark (was a plain `<div>`); a visually-hidden **"Skip to main content"** link (the first focusable element) lets keyboard users jump past the sidebar to the `#main-content` region; and the auth gate's bare unstyled `Loading...` is now a branded centered spinner with `role="status"`. Also removed the leftover `RequireAuth` debug `console.log` statements that printed to the production console on every route change. Nav landmark regression-guarded in `admin_ui/frontend/src/components/layout/Sidebar.test.tsx`.
- **Removed debug `console.log` statements from the production build (UX-07)** (`admin_ui/frontend/src/auth/AuthContext.tsx`, `admin_ui/frontend/src/App.tsx`, `admin_ui/frontend/src/pages/Wizard.tsx`): eight `console.log` calls that printed to the browser console on every load/navigation are gone — including one in `AuthContext` that logged the **full auth token (JWT)** to the console. Legitimate `console.warn`/`console.error` diagnostics are unchanged.
- **Accessibility: accessible names on icon-only buttons (WCAG 4.1.2)** (`admin_ui/frontend/src/pages/Dashboard.tsx`, `admin_ui/frontend/src/pages/System/EnvPage.tsx`, `admin_ui/frontend/src/components/auth/ChangePasswordModal.tsx`, `admin_ui/frontend/src/pages/HelpPage.tsx`): four icon-only buttons that screen readers announced as just "button" now carry an `aria-label` — the Dashboard refresh button ("Refresh dashboard"), the Environment-page secret show/hide toggle ("Show value"/"Hide value"), and the Change-Password and Help modal close buttons ("Close").
- **Accessibility: light-mode contrast for destructive links and the restart banner (WCAG 1.4.3)** (`admin_ui/frontend/src/index.css` + config-page banners): the light-theme `--destructive` token was red-500, only **3.76:1** on white (fails AA for the Logout/Password links and other destructive text) — darkened to red-700 (≥4.5:1). The amber "AI Engine restart" banner text was `text-yellow-600` on a pale-yellow background (~2.4:1 in light mode) — darkened to `text-yellow-800` across the config pages (the in-banner apply button inherits the color). Dark-mode values are unchanged.
- **Accessibility: dark-mode toggle on-state is now visible (WCAG 1.4.1 / 1.4.11)** (`admin_ui/frontend/src/pages/ProvidersPage.tsx`, `admin_ui/frontend/src/pages/MCPPage.tsx`, `admin_ui/frontend/src/components/config/ContextForm.tsx`): the enable toggles used a white knob (`after:bg-white`); in dark mode the checked track is near-white (`peer-checked:bg-primary`), so an enabled toggle rendered as a featureless white pill (white knob on a white track) — indistinguishable from off. The knob now uses `bg-background` (a dark knob in dark mode), matching the shared `FormSwitch`, so the on-state shows a clear dark knob on the light track.

## [7.0.1] - 2026-06-19

> Maintenance release: hardening and bug fixes from a full post-7.0.0 audit. No breaking changes — upgrade in place. Validated against six live provider calls on the integration box (see `docs/baselines/golden/v7.0.1-validation-matrix.md`).

### Added

- **Per-agent email schema columns** (`admin_ui/backend/agents_store.py`): `agents.db` now carries `email_recipient`, `email_from`, and `email_enabled` (tri-state: NULL inherits) on the `agents` table, with an additive `PRAGMA table_info`-guarded migration so existing databases gain the columns on open. Schema only — UI/dispatch land in follow-up commits. The Agents API (`admin_ui/backend/api/agents.py`) and the disaster-recovery YAML export (`admin_ui/backend/export_agents_yaml.py`) now carry these fields end-to-end: create/patch accept them, `GET /api/agents/{slug}` returns them (`email_enabled` as a tri-state bool/None), and the export emits them only when set (explicit `email_enabled: 0` round-trips; NULL stays absent).
- **Legacy per-context email migrated onto agent rows** (`admin_ui/backend/agents_migration.py`): the YAML→`agents.db` migration now reads the global `tools.send_email_summary` block and, for each context with a per-context override keyed by its original name, carries `admin_email_by_context[name]` → the agent's `email_recipient` column and `from_email_by_context[name]` → `email_from`. The surviving `*_by_context` maps are re-keyed from the original context name to the agent's `slug` (so `resolve_context_value` still resolves once `context_name` is the slug at runtime) and exposed on the migration result as `email_by_context_rekey`; the global `admin_email`/`from_email` defaults are preserved. Contexts without an override leave the email columns NULL (`email_enabled` is untouched — no legacy equivalent).
- **Per-agent email honored at post-call dispatch** (`src/core/agent_store.py`, `src/core/transport_orchestrator.py`, `src/core/models.py`, `src/engine.py`, `src/tools/business/email_summary.py`): the engine now consumes the per-agent `email_recipient`/`email_from`/`email_enabled` columns at the post-call summary-email step. `EngineAgentStore.resolve()` reads the columns onto `ContextConfig` (column-presence guarded so a pre-migration DB still resolves), which is threaded onto the `CallSession` during transport setup. At dispatch, the recipient/from resolve with precedence **agent → per-context map → global default**, and the `email_enabled` toggle is tri-state: an explicit `False` skips the send, `None` inherits the existing global `tools.send_email_summary.enabled` gate (unchanged default behavior).
- **Per-agent email fields in the Agents form** (`admin_ui/frontend/src/components/agents/AgentForm.tsx`): the agent create/edit form now exposes `email_recipient`, `email_from`, and an `email_enabled` control (each with a `HelpTooltip`), wired to the Agents API so they save and load. `email_enabled` is a tri-state select (Inherit / Enabled / Disabled) that maps to `null` / `true` / `false` — "Inherit" sends an explicit null so a PATCH clears any prior override (UI-sync for the per-agent email feature).
- **Email validation no longer crashes the admin_ui container** (`src/utils/email_validator.py`): `EmailValidator` previously did a module-level `import dns.resolver`, so importing it into the admin backend (for MED-E1 address validation) crash-looped the dnspython-less admin_ui image with `ModuleNotFoundError` — which in turn blocked the agents.db startup migration. The dnspython import is now lazy (only inside `validate_domain`'s MX lookup, which runs in the engine), so admin_ui can do format validation without the dependency. Regression-guarded in `tests/test_email_validator_lazy_dns_v710.py`.
- **v7 Agents API/OpenAPI follow-up (#433)**: Exposed the Agents API as a documented OpenAPI contract with typed response models, `GET /api/agents/{slug}`, v7 API metadata, and additive call-history agent aliases (`agent_slug`, `agent_name`) for integrations. Thanks [@YosefAdPro](https://github.com/YosefAdPro) for the contribution.

### Security

- **Inline provider `api_key` is stripped when its env var is unset** (`src/config/security.py`): `inject_provider_api_keys` previously LEFT any inline `deepgram.api_key` / `google_live.api_key` in place when `DEEPGRAM_API_KEY` / `GOOGLE_API_KEY` was unset (LOW-P7), so a YAML-embedded key could become an active credential. Provider keys come only from the environment (or the separate per-instance `api_key_file`), so the inject path now `pop`s the inline `api_key` when the env var is absent. `${ENV}`-ref golden baselines and the `api_key_file` path are unaffected. Regression-guarded in `tests/config/test_security.py` (from PR review, CodeRabbit).
- **First-run password file is fchmod'd to 0o600 before it is written** (`admin_ui/backend/auth.py`): `_write_first_run_password_file` opened the file `O_WRONLY|O_CREAT|O_TRUNC` with mode `0o600`, but that mode is ignored for an *existing* file, so the truncate+write happened before the later `chmod` — leaving a window where a pre-existing, possibly wider-perm file was written while still world-readable. The open now adds `O_NOFOLLOW` (refuse a planted symlink) and `os.fchmod(fd, 0o600)` runs immediately after open, before any bytes are written. Regression-guarded in `admin_ui/backend/tests/test_first_run_password.py` (from PR review, CodeRabbit).
- **Committed-secrets guard honors placeholder filtering for provider-format matches** (`scripts/check_no_committed_secrets.py`): the `sk-...`/`AKIA...` provider-format detection ran before the placeholder allowlist, so a documented example like AWS's `AKIAIOSFODNN7EXAMPLE` was flagged and could false-positive CI. Provider-format matches now pass through the same `is_placeholder_value` filter (skipping values with markers like `EXAMPLE`/`placeholder`/`changeme`/`your-`/`<...>`) while still catching real-looking keys. Regression-guarded in `tests/test_check_no_committed_secrets.py` (from PR review, CodeRabbit).
- **Env-only inline `api_key` stripping now covers every provider this function handles** (`src/config/security.py`): the prior LOW-P7 fix only stripped an inline `api_key` for `deepgram` and `google_live`. `inject_provider_api_keys` now applies the same inject-when-env-set / strip-when-env-unset contract to all providers it handles — `openai`/`openai_realtime` (`OPENAI_API_KEY`), `groq` (`GROQ_API_KEY`), `minimax` (`MINIMAX_API_KEY`), `telnyx` (`TELNYX_API_KEY`), `azure` (`AZURE_SPEECH_KEY`), `grok`/`xai` (`XAI_API_KEY`), and `elevenlabs` (`ELEVENLABS_API_KEY`, plus inline `agent_id` via `ELEVENLABS_AGENT_ID`) — including multi-instance / `custom_<provider>` blocks, which are matched by name/type/host rather than only the canonical key. Only the inline literal is ever popped: the file-backed `api_key_file` / `api_key_env` / `agent_id_file` / `agent_id_env` fields are left intact so the per-instance `resolve_secret_value` chain (CRIT-1/HIGH-9) still works. `${ENV}`-ref golden baselines are unaffected (all eight golden configs validated to load with the env both set and unset). Regression-guarded in `tests/config/test_security.py` (from bot re-review, Codex P2).
- **`google_live` env-only stripping now covers multi-instance blocks** (`src/config/security.py`): the previous pass still handled `google_live` via a single literal `providers.google_live` lookup, so a supported multi-instance/custom block (e.g. `acme_google_live`, or any block with `type: google_live`) kept its inline `api_key` when `GOOGLE_API_KEY` was unset — contradicting the env-only contract every other provider follows. The `google_live` handling is now a generic loop matching by name (`google_live*` / `*_google_live`) or `type == "google_live"`, applying the same inject-when-set / strip-when-unset rule to every instance while leaving `api_key_file` and the canonical Vertex `vertex_project`/`vertex_location` injection untouched. All eight golden baselines validated to load with `GOOGLE_API_KEY` both set and unset. Regression-guarded in `tests/config/test_security.py` (from bot re-review, Codex P2).
- **Env-only inline key stripping is now exhaustive and data-driven across all provider types** (`src/config/security.py`): the per-provider matching had been ad-hoc, so each bot round surfaced another custom-typed block it missed (e.g. `google_live` multi-instance, then `globex_openai_realtime: {type: openai_realtime}` which the openai branch — keyed on name `openai*` or `type: openai` — skipped). `inject_provider_api_keys` is refactored to a single data-driven pass: a `PROVIDER_KEY_FAMILIES` registry maps each family to its env var(s) → inline field(s) (api_key, plus ElevenLabs `agent_id`) and its matchers (`type`, name prefix/exact/suffix, host), and one loop applies the inject-when-set / strip-when-unset contract to EVERY block — canonical, multi-instance, or custom `type:` — covering `openai`/`openai_realtime`, `groq`, `minimax`, `telnyx`, `azure`, `grok`/`xai`, `elevenlabs`/`elevenlabs_agent`, `deepgram`, and `google_live` uniformly. Safety is unchanged: only the bare inline `api_key`/`agent_id` literal is ever popped (never `*_file`/`*_env`/`credentials_path`), the host-gate on shared `type: openai` still avoids stomping OpenAI-compatible gateways, and the Vertex `vertex_project`/`vertex_location` injection is preserved. All eight golden baselines validated to load with the provider env both set and unset. Regression-guarded in `tests/config/test_security.py` (from bot re-review, Codex).

### Fixed

- **Local-default `/ready` no longer deadlocks; it reflects local AI server availability via a startup probe** (`src/engine.py`): the HIGH-2 fix made `/ready` (and the `/health` readiness field) gate a local default provider on `is_connected()` (active WS) instead of `is_ready()` (URL present). But `LocalProvider` opens its WS lazily in `start_session()` on the first admitted call, so on a local-default install `/ready` returned 503 forever — a load balancer / orchestrator gating traffic on `/ready` never routed the first call, and the first call (which would have opened the WS) never arrived → readiness could never become true. A non-blocking startup task (`_local_warm_loop` → `_local_warm_probe_once`) now connects the local default provider proactively (idempotent `initialize()` with its own TCP port-check + bounded backoff), so `is_connected()` flips True — and `/ready` returns 200 — without needing a prior call, while still reporting not-ready when the local server is genuinely down/loading (HIGH-2 intent preserved). The task re-arms if the WS later drops while idle, also warms the first call, runs only for local defaults (no-op otherwise; non-local readiness unchanged), and is cancelled cleanly on shutdown. Regression-guarded in `tests/test_engine_readiness_v701.py` (from bot re-review, Codex P2).
- **Relative `AGENTS_DB_PATH` no longer crashes startup path derivation** (`admin_ui/backend/main.py`): the MED-C2 migration derived `_op_dir = os.path.dirname(AGENTS_DB_PATH)`, so a bare filename (e.g. `AGENTS_DB_PATH=agents.db`) yielded an empty dirname and `os.makedirs("")` raised at startup. The path is now resolved with `os.path.abspath` before taking dirname; the unset-default behavior is unchanged. Regression-guarded in `admin_ui/backend/tests/test_agents_migration_v701.py` (from PR review, CodeRabbit).

- **Canonical agent slug now wins over a free-form display_name in resolution** (`src/core/agent_store.py`): `EngineAgentStore.resolve()` matched `display_name` BEFORE the exact slug, so an agent whose display_name was e.g. "sales" could shadow a different agent whose *slug* was "sales" — `Set(AI_AGENT=sales)` then routed to the wrong agent. The lookup order is now exact-slug → `slugify(name)` → display_name (display_name last), so the canonical slug can never be hijacked. Legacy raw context names still resolve via `slugify(name)` (CRIT-1). Anti-shadow regression test in `tests/test_agent_store_resolution_v701.py` (from PR review, Codex P2).
- **Single-agent stats endpoint now slug-buckets legacy context names** (`admin_ui/backend/api/agents.py`): `GET /agents/{slug}/stats` only matched the exact slug/display_name, while `/agents/stats-batch` folds `context_name` through `slugify`, so legacy/non-slug-safe names that slugify to the agent slug were under-counted in the single-agent view. The endpoint now registers a SQLite `agent_slug()` custom function and also counts records whose `slugify(context_name)` equals the slug (parameterized SQL only). Regression-guarded in `admin_ui/backend/tests/test_agents_stats_join_v701.py` (from PR review, CodeRabbit).
- **Reconcile/import now validates email fields before persisting** (`admin_ui/backend/api/agents.py`): the `/agents-migration/reconcile` path wrote `email_recipient`/`email_from` straight to the store, bypassing the `AgentIn`/`AgentPatch` pydantic email validation (H3/MED-E1). It now validates both with the same `EmailValidator`; a context with an invalid address is skipped (added to `skipped` with reason "invalid email") rather than persisting a bad address the call path would later reject. Regression-guarded in `admin_ui/backend/tests/test_agents_reconcile_v710.py` (from PR review, CodeRabbit).
- **Stats join test uses now-relative timestamps** (`admin_ui/backend/tests/test_agents_stats_join_v701.py`): the test inserted call_records with hard-coded timestamps that would eventually fall outside the rolling 30-day window, making it flaky over time. Timestamps are now computed relative to `now` so the test stays stable (from PR review, CodeRabbit).
- **Mid-call reconnect timeout is now a hard ceiling on the whole effort** (`src/providers/local.py`): the MED-R3 bound (`mid_call_reconnect_timeout_sec`, default 20) capped the background reconnect *loop* but not the inner `_reconnect()` call, whose own backoff schedule can run ~157s before returning. So during a mid-call Local AI Server outage the caller could sit in silence well past the configured bound and the `ProviderDisconnected` give-up was delayed until the slow inner attempt finished. Each attempt is now wrapped in `asyncio.wait_for(..., timeout=remaining)` against the remaining budget, so the bound is a true hard ceiling and the give-up fires within it (from PR review, Codex P2). Regression-guarded in `tests/test_local_provider_reconnect_v701.py`.
- **Per-agent email "Enabled" is now a true override of the global toggle** (`src/tools/business/email_summary.py`, `src/engine.py`): the per-agent `email_enabled` tri-state was non-functional in the **Enabled** direction. Two gates decide whether a post-call summary is sent — the engine's invocation gate (which only called the tool when the *global* `tools.send_email_summary.enabled` was true) and the tool's own `_should_send` (which fell through to the global gate for `email_enabled is True`). So an agent set to **Enabled** while the global tool was off never sent, despite the Agents UI tooltip promising Enabled/Disabled override the inherited setting. Both gates now consult one shared decision helper `should_send_email_summary(session, config)`: `email_enabled is True` → SEND (even if global is false), `is False` → SKIP (even if global is true), `is None` → inherit the global `enabled` gate (byte-identical to prior behavior). Regression-guarded in `tests/test_email_per_agent_dispatch_v710.py` (from bot re-review, Codex P2).
- **Per-agent email now reaches the session on the pipeline path** (`src/engine.py`): `_resolve_audio_profile` only copied the per-agent `email_recipient`/`email_from`/`email_enabled` onto the `CallSession` inside the monolithic-provider block, which runs *after* the provider lookup early-return. A pipeline provider (e.g. `local_hybrid`, written as both `active_pipeline` and `default_provider`) is not in `self.providers`, so resolution returned before that block and pipeline calls silently fell back to the global/per-context YAML email config. The three fields are now resolved from the already-resolved context up-front, before any provider early-return, so both the pipeline and monolithic paths honor the per-agent override (None still preserves the fallback; the monolithic H5 behavior is unchanged). Regression-guarded in `tests/test_email_per_agent_dispatch_v710.py` (from bot re-review, Codex P2).
- **Agent resolution now honors which channel variable selected the agent** (`src/core/agent_store.py`, `src/core/transport_orchestrator.py`, `src/engine.py`): the prior slug-first fix stopped a free-form `display_name` from shadowing a real slug (the `AI_AGENT` case), but it broke the legacy `AI_CONTEXT` case — a migrated context whose collision was disambiguated (e.g. `Sales-East`→slug `sales_east`, legacy `sales_east`→slug `sales_east_2`/display_name `sales_east`) had `Set(AI_CONTEXT=sales_east)` hit the bare slug `sales_east` (the wrong agent) instead of the agent that carried the original name. `EngineAgentStore.resolve()` now takes a `prefer` hint threaded from the dialplan intent via `get_context_config(..., routing_method)`: `AI_AGENT` (canonical slug selector) resolves slug-first (anti-shadow), `AI_CONTEXT` (legacy original-name selector) resolves display_name-first (collision-safe legacy routing), and default/unknown stays slug-first. `slugify(name)` still resolves legacy raw names (CRIT-1) and the corrupt-DB `AgentStoreReadError` fallback (HIGH-9) is unchanged. Both horns regression-guarded in `tests/test_agent_store_resolution_v701.py` and `tests/operator/test_context_resolution.py` (from bot re-review, Codex P2).
- **Resolver-intent threading completed for audio-profile and remaining call-path lookups** (`src/engine.py`, `src/core/transport_orchestrator.py`): the routing-intent (`routing_method`) fix threaded the dialplan selector into the session-aware `get_context_config` calls but left the audio-profile path (`resolve_transport` → `_resolve_profile_name`) and several real-call lookups (provider selection, transport-context, greeting/tool/provider-build) defaulting to slug-first. So for a disambiguated `AI_CONTEXT` collision the provider/profile could resolve the *wrong* agent while prompt/tools resolved the right one. `resolve_transport`/`_resolve_profile_name` now accept and thread `routing_method`, and every remaining call-path lookup that resolves a real call's agent passes `session.routing_method`. Regression-guarded in `tests/operator/test_context_resolution.py` (from bot re-review, Codex P2).
- **YAML reconcile is now collision-safe like the one-time migration** (`admin_ui/backend/api/agents.py`, `admin_ui/backend/agents_migration.py`): `/agents-migration/reconcile` recomputed only `slugify(key)` per context, so two contexts that slugify to the same value (e.g. `Sales-East` and `sales_east` → `sales_east`) targeted the same row — importing YAML overwrote the first agent with the second context's fields and orphaned the migration-created `sales_east_2` row. Reconcile now matches each context to its own agent by original display_name (what the migration stored) and mints new slugs with a shared `disambiguate_slug` helper extracted from the migration (DRY, CRIT-3), so a colliding pair updates **both** distinct agents instead of clobbering one. Regression-guarded in `admin_ui/backend/tests/test_agents_reconcile_v710.py` (from bot re-review, Codex P2).
- **Streaming config save now uses the restart path so it actually applies** (`admin_ui/backend/api/config.py`): MED-R1 added `streaming` to the hot-reload key set, but `StreamingPlaybackManager` reads its params (`jitter_buffer_ms`/`keepalive_interval_ms`/`fallback_timeout_ms`/`continuous_stream`/...) once at CONSTRUCTION in `Engine.__init__`, and `_reload_handler` only reassigns `self.config` and rebuilds the `TransportOrchestrator` — it never rebuilds the playback manager. So a streaming-only save reported `hot_reload` success while new calls kept the old params. `streaming` is removed from the hot-reload set so streaming saves recommend `restart` (the safe correct apply); `vad`/`barge_in` stay on hot-reload because they ARE read live per-call via `getattr(self.config, ...)`. The StreamingPage UI is data-driven on `recommended_apply_method` and already renders the restart banner/button for this case. Regression-guarded in `admin_ui/backend/tests/test_config_apply_method_v701.py` (from bot re-review, Codex P2).
- **Documented one-time-password retrieval command actually surfaces the password** (`install.sh`, `README.md`, `docs/ADMIN_UI_GUIDE.md`, `docs/MIGRATION.md`, `docs/INSTALLATION.md`, `docs/contributing/api-reference.md`, `admin_ui/UI_Setup_Guide.md`): the documented `... logs admin_ui | grep PASSWORD` was case-sensitive and matched only the uppercase header line, not the `Password: <value>` line, so operators never saw the actual password. Changed to case-insensitive `grep -i password` everywhere (matches both the header and the value line). `install.sh` also now uses the `$COMPOSE` variable it selects earlier instead of a hardcoded `docker compose`, and points to the root-only `config/.first-run-password` fallback (from bot re-review).
- **Reconcile now persists normalized email values** (`admin_ui/backend/api/agents.py`): `_validate_optional_email` is now the canonical normalizer — it returns `None` for empty/whitespace and the trimmed string for a valid address — and `migration_reconcile` assigns its return back into `fields["email_recipient"]`/`fields["email_from"]` instead of discarding it, so blank/untrimmed YAML values are stored canonically rather than verbatim (from bot re-review, CodeRabbit).
- **Diagnostic audio-tap enable flag now parses booleans strictly** (`src/core/streaming_playback_manager.py`): the `diag_enable_taps` config value and `AAVA_AUDIO_DIAGNOSTICS` env were parsed via `bool(...)`, so a string `"false"`/`"0"`/`"no"` was truthy and accidentally ENABLED the per-call wave taps (which write ~24 .wav files per call to disk in the playback path). Parsing is now strict — only `1`/`true`/`yes`/`on` (case-insensitive) enable, everything else disables (from PR review, CodeRabbit). Regression-guarded in `tests/test_streaming_segment_gating.py`.
- **Tap-state tests isolate ambient env** (`tests/test_streaming_segment_gating.py`): the "taps off"/"opt-in" tests now `monkeypatch.delenv("AAVA_AUDIO_DIAGNOSTICS")` so they no longer depend on or leak ambient process env (from PR review, CodeRabbit).
- **Agent `notes` field now has a form input** (`admin_ui/frontend/src/components/agents/AgentForm.tsx`): the `agents.notes` column and API field (`AgentIn`/`AgentPatch`/`AgentOut`) round-trip and export, but the Agents form had no control for it, so `notes` was always NULL on create. Added a free-form Notes textarea (with a `HelpTooltip` noting it is internal and not used at runtime) wired to the Agents API — populated on edit and sent on create/patch (LOW-A5).
- **Mandatory password-change modal now has a Logout escape** (`admin_ui/frontend/src/components/auth/ChangePasswordModal.tsx`): the one-time-password change modal shown by `RequireAuth` had no cancel/logout when `mandatory`, so an operator who mistyped the one-time password was soft-locked (the modal could not be dismissed and "Current Password" would never validate). The modal now renders a "Logout" button in mandatory mode (calling the existing `useAuth().logout`), which clears the session and returns to the login screen; the hint text points operators to it (LOW-AUTH1).
- **Proactive token-expiry warning** (`admin_ui/frontend/src/auth/AuthContext.tsx`): the 24h token previously only surfaced expiry on the next API call, logging the operator out abruptly and losing in-progress form state. `AuthContext` now decodes the JWT `exp` claim client-side and schedules a non-blocking sonner toast ~5 minutes before expiry (or immediately if already inside that window) prompting the operator to save and re-login. Light-touch only — no refresh-token flow; the existing 401 interceptor still handles actual expiry (LOW-AUTH2).
- **SetupGuard shows a clear error when the backend is unreachable** (`admin_ui/frontend/src/App.tsx`): when `/api/wizard/status` failed (backend down), `SetupGuard` rendered the app anyway, producing a broken-looking UI over a dead backend. It now renders an explicit "Backend unavailable" state with a Retry button (re-runs the status check) instead of mounting the app, distinguishing backend-unreachable from setup-needed/setup-done (LOW-AUTH3).
- **Pre-update backup now snapshots the data DBs, not just config** (`cli/cmd/agent/update.go`): `agent update` backed up `.env`/`config/` before pulling new code but never captured `./data/operator/agents.db` or `./data/call_history.db`, so a migration that corrupted a DB had no pre-update snapshot to roll back to. The pre-update backup now also takes consistent SQLite snapshots of both DBs via the engine's online-backup API (which folds in committed WAL pages, so no separate `-wal`/`-shm` copy is needed), writing them alongside the config backup under `.agent/update-backups/<id>/`. Absent DBs (fresh/headless installs that never created them) are skipped gracefully and never fail the update (MED-U3).
- **Pre-update DB backup falls back to a host copy when ai_engine is stopped** (`cli/cmd/agent/update.go`): the SQLite online-backup snapshot runs `docker exec ai_engine python3 ...`, so when the engine was stopped or unhealthy — a common context for running an update to recover — the exec failed, the backup function returned an error, and `createUpdateBackups` aborted the ENTIRE update before pulling code. The backup now checks whether `ai_engine` is running and, when it is not (or when an online backup fails mid-update), falls back to a plain host-side file copy of the `.db` plus any present `-wal`/`-shm` sidecars — safe because a stopped engine means no concurrent writers. The online backup stays preferred when the container is up; a down engine no longer blocks the update. Regression-guarded in `cli/cmd/agent/update_backup_test.go` (from PR review, Codex P2 + CodeRabbit).
- **export_agents_yaml: split inline `if`s for Ruff E701** (`admin_ui/backend/export_agents_yaml.py`): the disaster-recovery YAML export used one-line `if ...: stmt` bodies, which Ruff flags as E701 (multiple statements on one line). Split each into a two-line `if:` block; behavior unchanged (from PR review, CodeRabbit minor).
- **UI_Setup_Guide credential guidance made consistent** (`admin_ui/UI_Setup_Guide.md`): the guide documented the one-time-password retrieval in one place but still listed `admin`/`admin` as default credentials in the Quick Start and "Default Credentials" sections. Both now point to the one-time password printed to the admin_ui logs (`docker compose ... logs admin_ui | grep PASSWORD`) and note that `admin`/`admin` no longer works (from PR review, CodeRabbit minor).
- **`AGENTS_DB_PATH` is now honored by both agent stores** (`src/core/agent_store.py`, `admin_ui/backend/agents_store.py`): the env var was read only when building the support-bundle snapshot — neither the engine reader (`EngineAgentStore`, constructed with no arg by the orchestrator) nor the admin write store (`AgentsStore`) honored it, so setting it relocated nothing. Both constructors now default to `os.getenv("AGENTS_DB_PATH", DB_DEFAULT)`. The startup YAML→agents.db migration in `admin_ui/backend/main.py` now also derives its operator dir and DB filename from `AGENTS_DB_PATH` (passed through `migrate_if_needed(..., db_filename=...)`), so the migration seeds the SAME path the stores read — previously it hardcoded `/app/data/operator/agents.db`, so a relocated DB was seeded at the default while the engine read the env path and fell back to YAML. The knob is now fully wired end-to-end. When the env is unset the historical default (`/app/data/operator/agents.db`) is preserved exactly — no behavior change for existing installs (MED-C2).
- **Dropped dead `AZURE_SPEECH_REGION` env var** (`.env.example`, `docs/Provider-Azure-Setup.md`): the code never read `AZURE_SPEECH_REGION` (the Azure region is a YAML pydantic field on each provider; only `AZURE_SPEECH_KEY` is read from the environment). Removed it from `.env.example` and the setup doc, noting that region is set via the provider `region` field in `config/ai-agent.yaml` (MED-C3).
- **Local AI Server prompt sync waits for confirmation before recording its digest** (`src/providers/local.py`): `_apply_system_prompt` previously set the per-call prompt sha256 digest the instant the `switch_model` send returned, without awaiting the server's `switch_response`. Because the WebSocket is reused across calls, a failed server-side apply would still update the digest, so the matching-digest short-circuit skipped the re-send on the next call and left the PREVIOUS call's system prompt live (cross-call prompt leak — the exact failure the surrounding "fail-closed" comment claims to prevent). The provider now registers a pending future, awaits the `switch_response` with a bounded timeout (resolved in `_receive_loop`, mirroring the existing `status_response` flow), and records the digest ONLY on a confirmed `success`/`no_change` status. On `error`, an unexpected status, or timeout it leaves the digest untouched and returns failure, so the next send re-applies the prompt (or the caller aborts call setup) (MED-R4).
- **WS protocol version is now a validated constant; dead duplicate dispatcher removed** (`local_ai_server/constants.py`, `local_ai_server/ws_protocol.py`, `local_ai_server/server.py`, `local_ai_server/session.py`, `src/providers/local.py`): the magic `protocol_version: 2` literal scattered across the server and engine client is replaced by a single `PROTOCOL_VERSION` constant (canonical in `local_ai_server/constants.py`; mirrored in the engine client with a sync comment). The live WS dispatcher now validates `protocol_version` on any message that declares one and logs a loud one-per-session warning on mismatch, while still processing the message so a version skew during a rolling upgrade degrades rather than drops calls (matching versions are unaffected — the engine↔server handshake is unchanged). Deleted the dead, never-called `_handle_json_message`/`_handle_binary_message` duplicate dispatchers in `server.py` (the live dispatcher lives in `ws_protocol.py`) (MED-R5).
- **LLM tuning-only change no longer falsely succeeds in minimal (no-GPU) mode** (`admin_ui/backend/api/local_ai.py`, `admin_ui/frontend/src/pages/System/ModelsPage.tsx`): in minimal runtime mode the server runs with no LLM loaded, but the switch verifier only checked `llm.loaded` when a model path was set — so a tuning-only change (context/max-tokens/filler) passed verification and reported success even though it had no effect. The switch path now detects `runtime_mode=minimal` for a tuning-only change and returns an explicit error instead of claiming success; the Models LLM card surfaces a "Minimal mode" badge and a note that tuning changes have no effect. The real model-path switch (which already fails and rolls back) is unchanged (MED-R6).
- **VAD / Streaming / Barge-in tuning hot-reloads instead of restarting** (`admin_ui/backend/api/config.py`, `admin_ui/frontend/src/pages/Advanced/VADPage.tsx`, `StreamingPage.tsx`, `BargeInPage.tsx`): the Advanced tuning pages always restarted `ai_engine` on apply, dropping active calls. These sections are read live from `self.config` (and the `TransportOrchestrator` is rebuilt) on `/reload`, so the save endpoint now recommends `hot_reload` for `vad`/`streaming`/`barge_in` and the pages apply via the same `/reload` mechanism Transport already uses — falling back to restart only when the backend says it's required. Active calls are no longer dropped for these tuning changes (MED-R1).
- **AI Engine `/reload` proxy now authenticates so hot-reload Apply works in compose** (`admin_ui/backend/api/system.py`): MED-R1 routed the VAD/Streaming/Barge-in Advanced pages (and the existing Transport page) through `POST /containers/ai_engine/reload`, but `reload_ai_engine` posted to the engine's `/reload` handler with no `Authorization` header. That handler requires localhost OR a valid `HEALTH_API_TOKEN`; in the shipped docker-compose setup admin_ui reaches ai_engine over service DNS (not localhost), so reload was rejected with 403 and "Apply Changes" failed (it only worked on host-network dev boxes where admin_ui→ai_engine is 127.0.0.1). The proxy now attaches `Authorization: Bearer <HEALTH_API_TOKEN>` (mirroring the `/sessions/stats` proxy exactly), fixing reload for all consumers over service DNS; no token still sends no header for localhost-only deploys, and the engine-side auth is unchanged. Regression-guarded in `admin_ui/backend/tests/test_reload_proxy_auth.py` (from bot re-review, Codex P2).
- **No duplicate "abandoned" history row for outbound dials destroyed before a session** (`src/engine.py`): the HIGH-1a no-session abandoned-persist path (gated by `_seen_aux_channels`) also fired for OUTBOUND dial attempts destroyed before a `CallSession` exists (busy/no-answer/originate timeout). Such a channel is first finalized by `_handle_outbound_channel_destroyed` (which writes the real `busy`/`no_answer`/etc. attempt outcome and pops its metadata), then `_handle_channel_destroyed` still falls through to `_cleanup_call`, which found no session, found the channel was not an aux leg, and wrote a second `call_records` row with `outcome='abandoned'` for the already-accounted-for attempt. The outbound destroy handler now records the channel in a new `_seen_outbound_channels` set, and the abandoned-persist path skips it (same mechanism as aux legs). The genuine pre-Stasis INBOUND abandoned case (HIGH-1a) is preserved. Regression-guarded in `tests/test_engine_call_persistence_v701.py` (from bot re-review, Codex P2).
- **Local AI Server "Restart" recreates the container so `.env` changes apply** (`admin_ui/frontend/src/pages/System/ModelsPage.tsx`): the restart control posted a plain restart, which does not re-read `env_file`, so edits to model/GPU `.env` values had no effect with no warning. It now passes `recreate=true` (already supported by `POST /api/system/containers/{id}/restart`, which force-recreates via compose) and the confirmation copy says so (MED-R2).
- **Server-side email-address validation** (`admin_ui/backend/api/agents.py`, `admin_ui/backend/api/config.py`): the admin API now rejects malformed email addresses with HTTP 422 instead of silently saving them. Per-agent `email_recipient`/`email_from` are validated on create/patch (pydantic field validator), and the tools-config save path (`POST /api/config/yaml`) validates `admin_email`/`from_email` plus every value in their `*_by_context` override maps. Empty/None means "unset/inherit" and is allowed; `${ENV:-...}` placeholders are skipped. Reuses the engine's canonical `EmailValidator` (`src/utils/email_validator.py`) so the UI rejects the same addresses the call path would (MED-E1). Adds regression coverage for the load-bearing `resolve_context_value` per-context email routing in `src/tools/business/email_dispatcher.py` (MED-E2).
- **Reconcile ("Import YAML changes") runs full validation and imports the full field set** (`admin_ui/backend/api/agents.py`): the `POST /api/agents-migration/reconcile` path used to create agents with `provider=""` and no `_engine_ok` check (so it could create unroutable agents) and imported only `prompt`, dropping voice, greeting, tools, audio_profile, extension/role_label/notes, extra config, and the per-agent email overrides. It now runs the same `_engine_ok` provider/pipeline validation create/patch use (an unroutable context is skipped, not silently created) and imports the full field set as the inverse of the YAML export. Upsert remains keyed by slug, so an update is never a destructive recreate (MED-A2). Follow-up: prompt-less skips are now recorded in the same `skipped` list (with reason) as unroutable contexts, and the Migration Status page surfaces the reconcile `skipped` list to the operator instead of only reporting applied changes (`admin_ui/frontend/src/pages/MigrationStatusPage.tsx`).
- **Collision-safe, atomic agents migration** (`admin_ui/backend/agents_migration.py`, `admin_ui/backend/main.py`): the YAML→`agents.db` import now writes to a temporary database and `os.replace`s it into place only when at least one agent was imported, so a failed or empty migration never leaves an authoritative empty database — the engine keeps serving from YAML instead. Duplicate slugs are de-collided deterministically (`sales_east`, `sales_east_2`).
- **Agent resolution falls back to the original context name** (`src/core/agent_store.py`, `src/core/transport_orchestrator.py`): contexts whose names slugify differently (e.g. a legacy `Sales East`) now resolve via display-name → slug → slugified-name, so existing dialplans keep routing after migration.
- **Corrupt `agents.db` degrades to YAML instead of dropping calls** (`src/core/agent_store.py`, `src/core/transport_orchestrator.py`): a read/parse error on the agents database now raises `AgentStoreReadError`, which the orchestrator distinguishes from "agent not found" and uses to fall back to YAML routing — a corrupt DB no longer silently fails resolution.
- **Dashboard per-agent stats join on slug** (`admin_ui/backend/api/agents.py`): aggregate stats fold `context_name` → slug (call-weighted) and match both slug and display name, so per-agent call counts render real numbers instead of zeros; guarded against `sqlite3.OperationalError`.
- **Call-history retention actually runs** (`src/engine.py`, `src/core/call_history.py`): the retention-cleanup task is now scheduled (idles when `CALL_HISTORY_RETENTION_DAYS` is unset, daily otherwise) with a UTC-aware cutoff, and provider-start failures are now recorded on the call record.
- **Call-history store initialized off the event loop** (`src/engine.py`): the call-history store's first access ran `_init_db()` (mkdir + connect + CREATE TABLE) synchronously on the asyncio loop during the first call's teardown. Engine startup now warms the store via `run_in_executor`, so the call-path persist always sees an already-initialized singleton and never blocks the loop on init (LOW-CH1).
- **Provider name normalized to lowercase at write** (`src/core/call_history.py`): stored `provider_name` is now lowercased on write so it matches the case-insensitive provider filter and the `/providers/health` buckets (which already lowercase), preventing split buckets when casing drifts. The list/count provider filters are also case-insensitive (`LOWER(provider_name) = ?`) so existing mixed-case rows bucket with normalized writes; no data migration needed (LOW-CH3).
- **Pre-session-registration failures now leave a history row** (`src/engine.py`): calls that end before a session is registered (StasisStart exception, codec abort, immediate hangup before setup) used to produce no `call_records` row and were invisible in Call History; the no-session cleanup path now persists a minimal `abandoned` record keyed by the channel id (dedupe-by-call_id prevents double-writes on the normal path). The abandoned path is scoped to genuine caller channels: auxiliary/media legs of a call (Local/AudioSocket/ExternalMedia), which are destroyed after the main session is already cleaned up and so also reach cleanup with no session, are recorded at StasisStart and skipped here, so a single successful call no longer spawns extra `abandoned` rows and inflates abandoned stats (Codex P1 regression fix).
- **Provider-start failure no longer leaves the caller in silent dead air** (`src/engine.py`, `src/config.py`, `admin_ui/frontend/src/components/config/ToolForm.tsx`, `admin_ui/frontend/src/pages/ToolsPage.tsx`): when a provider's `start_session()` raised, the already-answered/bridged channel stayed open and silent until the caller hung up. The failure path now plays a best-effort error prompt and hangs up the channel. New global settings `on_provider_failure` (`announce_hangup` default / `leave_open`) and `provider_failure_prompt` (Asterisk sound file) control this, surfaced under Tools → Hangup Call.
- **Mid-call local WebSocket drops no longer mute the caller for minutes** (`src/providers/local.py`, `src/config.py`): when the Local AI Server WebSocket dropped mid-call, the background reconnect loop retried for up to ~12 minutes while inbound caller audio was dropped — the caller heard silence with no notice. The reconnect window is now bounded by a new `mid_call_reconnect_timeout_sec` (default 20); on exceed, the provider emits `ProviderDisconnected`, which the engine already handles by playing a fallback prompt and hanging up instead of leaving dead air.
- **MCP stdio framing is newline-delimited** (`src/mcp/stdio_framing.py`, `src/mcp_servers/weather_mcp_server.py`): the stdio transport uses newline-delimited JSON (the MCP standard) with Content-Length auto-detection on decode, so off-the-shelf MCP servers interoperate.
- **Azure STT start no longer blocks the event loop** (`src/pipelines/azure.py`): `start_continuous_recognition` runs via `asyncio.to_thread` instead of a blocking `.get()`.
- **Admin UI "Update" rebuilds the frontend by default** (`admin_ui/frontend/src/pages/System/UpdatesPage.tsx`): the "Update UI too" option now defaults on, so an update no longer silently skips the frontend rebuild.
- **ElevenLabs sample-rate keys corrected** (`admin_ui/frontend/src/components/config/providers/ElevenLabsProviderForm.tsx`): the form now writes `input_sample_rate_hz` / `output_sample_rate_hz` — the keys the engine actually reads.
- **Hardened secret injection and config defaults** (`src/config/security.py`, `src/config.py`): Deepgram/Google key injection is guarded against empty values; added tunable Google VAD sensitivity/padding fields and a sane `app_name` default; the call-history DB path is resolved absolutely.
- **Corrected misleading doc nits** (`README.md`, `docs/FreePBX-Integration-Guide.md`): the `/health` example now notes a `degraded` status is also possible (not only `healthy`); the `/metrics` note now states the endpoint binds to `127.0.0.1` by default (not reachable externally without rebinding `host`); and `AI_GREETING`/`AI_PERSONA` are now described as not read by the engine (no runtime effect — set the greeting/prompt on the agent) rather than mislabeled "deprecated", since `grep -rn` confirms neither var is read anywhere in `src/` (LOW-DOC1).
- **`/ready` reflects local default-provider connectivity** (`src/engine.py`): when the default provider is the local AI server, `/ready` (and the `/health` readiness field) now require an active WebSocket connection (`is_connected()`) rather than just a configured URL. Previously readiness flipped healthy while `local_ai_server` was still loading models (a 5–10 min window), so load balancers routed calls into an engine whose default provider could not yet serve, answering callers into dead air. The stricter check is scoped strictly to local default providers — non-local providers keep the URL-present behavior (admin_ui also consumes `/ready`). The check is a cheap, non-blocking WS-state read.
- **Secret inputs in provider forms are now masked** (`admin_ui/frontend/src/components/config/providers/OpenAIProviderForm.tsx`, `TelnyxProviderForm.tsx`, `admin_ui/frontend/src/config/modularProviderSubtypes.ts`): the OpenAI and Telnyx `api_key` inputs and every `api_key` field in the modular-subtype provider forms now render as masked `password` inputs instead of cleartext `text` inputs, so API keys are no longer shown on screen. `${ENV_VAR}` references are still accepted (MED-P1). The local-AI-server `auth_token` fields (LLM, STT, TTS subtypes) — WebSocket auth secrets that the original pass missed — are now masked the same way (MED-P1 follow-up).
- **Removed duplicate cleartext credential editors** (`admin_ui/frontend/src/components/config/providers/DeepgramProviderForm.tsx`, `GoogleLiveProviderForm.tsx`, `ElevenLabsProviderForm.tsx`): the Deepgram and Google Live forms had a legacy plaintext `api_key` input bound to the same config key as the masked `ProviderCredentialsCard`, and the ElevenLabs form had a legacy plaintext `agent_id` input duplicating its masked `ProviderCredentialsCard` — a second cleartext surface and a last-writer-wins clobbering hazard. The legacy plaintext editors were removed; the masked credential card is now the single editor for each credential (MED-P2).
- **Deepgram Flux `eot_timeout_ms` is now a first-class config field** (`src/config.py`, `src/pipelines/deepgram_flux.py`): the Flux adapter read `eot_timeout_ms` but it was not a field on `DeepgramProviderConfig`, so it could only be set inline in pipeline options and otherwise fell back to a hardcoded 5000ms. Added the field (default 5000ms) and wired the adapter to honor the provider-config value (LOW-P6).
- **ElevenLabs config loaders warn on unknown keys** (`src/providers/elevenlabs_config.py`): the hand-rolled `ElevenLabsAgentConfig.from_dict`/`ElevenLabsTTSConfig.from_dict` enumerated known keys and silently dropped anything else, hiding typos. They now log a warning naming the ignored key(s) (LOW-P10).
- **Ollama adapter warns on unknown config keys** (`src/pipelines/ollama.py`): the Ollama LLM adapter (no pydantic schema) read config via ad-hoc `dict.get()` and silently ignored unrecognized keys. `start()` now logs a warning for any pipeline-defaults key outside the known set (LOW-P10).
- **One-time admin password is also written to a root-only file** (`admin_ui/backend/auth.py`, `admin_ui/backend/main.py`, `.gitignore`): the random first-run/rotation admin password was emitted only to `admin_ui` stdout, so an operator whose logs are rotated or forwarded away before first login was locked out. `ensure_default_user()` now also writes the password to `config/.first-run-password` (mode `0o600`, owner-only, gitignored) with a "change at first login, then delete this file" note, on both the fresh-install and legacy `admin/admin` rotation paths only (no file on already-secured installs). The startup log message now states the password, names the file, and tells the operator to read it if the logs are gone (LOW-U2).
- **MCP proxy no longer crashes on a non-JSON engine response** (`admin_ui/backend/api/mcp.py`): the MCP status and server-test proxies called `resp.json()` on the ai-engine response without guarding it, so a non-JSON body (HTML error page, raw traceback) raised an opaque 500 that hid the real error. Both endpoints now guard `resp.json()` and surface the actual response text in a clear message (`502` for the status proxy; the engine status code is preserved for the test proxy). The broad `except Exception` in each handler now re-raises `HTTPException` first, so these intentional status codes are no longer flattened back to a generic 500 (LOW-T5).
- **Tool `source` labeling prefers an authoritative engine value and robustifies the fallback heuristic** (`admin_ui/backend/api/tools.py`): the tool catalog labeled each tool's `source` (builtin/http/mcp) with an inline heuristic duplicated across the engine-live and local-fallback paths, which could mislabel during an MCP/config reload race. The two sites now share a `_classify_tool_source` helper, and the engine path prefers an engine-provided `source` field when present (forward-compatible — the engine does not emit one today) before falling back to the heuristic. The helper documents why the `mcp_` prefix and config-derived HTTP set are the most reload-stable discriminators (LOW-T6).
- **Playback-path file writes no longer block the event loop** (`src/core/playback_manager.py`, `src/engine.py`): the synchronous `open(...).write(...)` calls that materialize per-utterance audio files in the call path (`PlaybackManager._create_audio_file` and `Engine._play_ulaw_bytes_on_channel_and_wait`) ran on the asyncio loop, stalling all calls for the duration of the disk write. Both are now offloaded via `asyncio.to_thread`. Behavior is otherwise identical (LOW-R1).
- **Diagnostic wave taps decoupled from debug logging** (`src/core/streaming_playback_manager.py`): the ~24 per-call diagnostic `wave.open` snapshot writes were auto-enabled whenever `logging_level` was `debug`, so turning on debug logs silently started writing PCM/WAV files to disk in the playback path. The taps are now gated behind an explicit opt-in only — the existing `diag_enable_taps` config flag or a new `AAVA_AUDIO_DIAGNOSTICS` env var — and default OFF regardless of log level (LOW-R1).
- **`resample_audio` rejects non-mono / non-PCM16 input instead of silently corrupting it** (`src/audio/resampler.py`): the NumPy interpolation path ignored the `sample_width`/`channels` parameters, so calling it with `channels=2` (interleaved stereo) or a non-16-bit width would have produced wrong audio with no error. It now raises `ValueError` with a clear message when `channels != 1` or `sample_width != 2`, documenting the mono-only / PCM16-only assumption (mono behavior is unchanged) (LOW-R3).
- **Disaster-recovery export → re-migrate no longer drops per-agent email** (`admin_ui/backend/agents_migration.py`): `export_agents_yaml.py` emits each agent's `email_recipient`/`email_from`/`email_enabled` as TOP-LEVEL context keys, but `run_migration` only populated the email columns from the legacy global `tools.send_email_summary.*_by_context` maps — so an export → delete → re-migrate cycle landed those values in `extra_json` (which `EngineAgentStore` does not read for dispatch), silently losing the recipient/from/toggle. The migration now reads the top-level per-context email keys into the first-class columns (added to `_FIRST_CLASS` so they no longer leak into `extra_json`), with precedence top-level key → legacy `*_by_context` map; `email_enabled` is preserved tri-state. Regression-guarded in `admin_ui/backend/tests/test_email_migration_v710.py` (from bot re-review, Codex P2).
- **vad-only config save now recommends RESTART, not hot_reload** (`admin_ui/backend/api/config.py`): the apply-method heuristic listed `vad` as hot-reloadable, but `EnhancedVADManager`, `webrtcvad.Vad`, `self._vad_mode`, and `AudioGatingManager` are constructed once from `config.vad` in `Engine.__init__` and `_reload_handler` does not rebuild them — so a vad-only save reported success while new calls kept the old VAD behavior until a restart. `vad` is removed from the hot-reload set (joining `streaming`); `barge_in` stays hot-reloadable because every barge-in path reads `getattr(self.config, "barge_in", None)` live per-call with no constructed-once state. Regression-guarded in `admin_ui/backend/tests/test_config_apply_method_v701.py` (from bot re-review, Codex P2).

### Changed

- **Sidebar "Contexts" nav marked legacy** (`admin_ui/frontend/src/components/layout/Sidebar.tsx`): the Contexts page is read-only/deprecated in v7 (Agents replaced it), but the sidebar still labeled it plainly "Contexts" alongside "Agents". Relabeled the nav item to "Contexts (legacy)" so operators know to manage agents via the Agents tab; the route/page is unchanged and still functional (LOW-NAV1).
- **Displayed current version defers to the git release tag** (`admin_ui/backend/api/system.py`): `_detect_project_version` (consumed by `GET /api/system/platform` and the support bundle) previously preferred the CHANGELOG heading, diverging from the Updates page which derives the version from git. It now uses the clean git release tag (`git describe --tags --abbrev=0 --match 'v*'`) as the authoritative source, consistent with the Updates page, and falls back to the CHANGELOG release heading only when git is unavailable (tarball install / no checkout). Removed the now-unused CHANGELOG-vs-git semver comparison helper (LOW-U1).

- **First-login docs reflect the one-time-password flow** (`install.sh`, `docs/MIGRATION.md`, `docs/ADMIN_UI_GUIDE.md`, `admin_ui/UI_Setup_Guide.md`): replaced stale `admin`/`admin` instructions with retrieving the generated password from the `admin_ui` logs.
- **Agent `voice` field marked display-only** (`admin_ui/frontend/src/components/agents/AgentForm.tsx`, `docs/AGENTS.md`, `README.md`): voice is configured on the provider, not per agent, and the agent `voice` value has no runtime effect on the call. Relabeled the form field and tooltip and corrected docs that implied per-agent voice switching (MED-A1).
- **Refreshed stale provider model dropdowns** (`admin_ui/frontend/src/components/config/providers/GenericProviderForm.tsx`, `ElevenLabsProviderForm.tsx`): Deepgram STT options now include `nova-3` (the current default) and the Flux models (`flux-general-en`, `flux-general-multi`); the OpenAI chat-model options drop the retired `gpt-4-turbo`/`gpt-3.5-turbo`; and the ElevenLabs model dropdown now offers `eleven_flash_v2_5` (the config default, previously unselectable) and defaults to it (LOW-P8).
- **Annotated orphan config fields** (`src/config.py`): `GoogleProviderConfig.project_id` and `AzureTTSProviderConfig.downstream_mode_override` are not read by any adapter (the Azure adapter computes its own `downstream_mode_override`); both are now annotated with a `# NOTE: not read by any adapter (audit LOW-P9)` comment rather than removed, to avoid breaking configs that set them (LOW-P9).
- **Annotated the write-only agent `mcp_json` column** (`admin_ui/backend/agents_store.py`, `admin_ui/backend/api/agents.py`, `admin_ui/frontend/src/components/agents/agentToolConfig.ts`): the per-agent `mcp_json` field is accepted by the API, stored in `agents.db`, and round-tripped in the UI but is never read at runtime (`src/core/agent_store.py` `resolve()` consumes only `tools_json`/`extra_json`/scalars) or in export (`export_agents_yaml.py`) — MCP servers are configured globally (top-level `mcp:` block, initialized once at engine startup), not per agent. Annotated the DB column, the three API model fields, and the frontend pass-through comment with a "not read at runtime — MCP is configured globally, not per-agent" note rather than dropping the column or breaking the UI round-trip. There is no per-agent MCP picker control in the UI; `mcp_json` is an opaque verbatim pass-through with no control producing it (LOW-T2).
- **Cross-referenced the two rollback procedures** (`docs/OPERATOR_MIGRATION.md`, `admin_ui/frontend/src/pages/System/UpdatesPage.tsx`): the YAML-fallback rollback (delete `agents.db`, revert to reading YAML) and the update rollback (`updater/run.sh`: restore pre-update code + `.env`/config from a backup) are different operations — neither touches the other's artifacts (the update rollback does **not** restore `agents.db`). The migration doc now explains when to use which and the order to run both, and the Updates page rollback copy/recovery-command output now notes it does not touch `agents.db` and points to the migration doc (MED-U2).
- **Configuration-Reference documents v7 agents.db-first resolution** (`docs/Configuration-Reference.md`): the context-selection section now documents `AI_AGENT` (preferred channel var; `AI_CONTEXT` is the legacy equivalent), the agents.db-first resolution order (`AI_AGENT` → `AI_CONTEXT` → DB default), and that direct `ai-agent.yaml`/`config/contexts/*.yaml` context edits have no runtime effect after migration (edit via Agents tab / Migration Status). Removed the contradictory `(v5.0)` header on a section that says "Starting in v4.0" (MED-C4, LOW-DOC1).

### Documentation

- **Documented that MCP tools run in-call only** (`docs/MCP_INTEGRATION.md`): added a non-goal noting MCP tools are hard-coded to the `IN_CALL` phase (`ToolPhase.IN_CALL` default in `src/tools/base.py`; `MCPTool.definition` does not override it) — pre-call and post-call MCP execution are not supported; use a native HTTP tool for those lifecycle stages (LOW-T1).
- **Documented the test-http SSRF DNS-rebinding TOCTOU caveat** (`admin_ui/backend/api/tools.py`, `docs/Configuration-Reference.md`): the private-target guard resolves DNS separately from the outbound httpx connection, leaving a residual DNS-rebinding TOCTOU window. Added code comments at the resolve and reconnect sites and a security note in the configuration reference flagging this as an accepted limitation for the admin-only, authenticated tool-test endpoint — not a hard SSRF boundary on an untrusted network (LOW-T4).

### Removed

- **Dead YAML config-editor page** (`admin_ui/frontend/src/pages/ConfigEditor.tsx`): removed an orphaned, unrouted editor superseded by the Monaco YAML editor.
- **Unused `GET /api/tools/test-values` endpoint** (`admin_ui/backend/api/tools.py`): removed the endpoint that returned the default template-variable test values. No frontend caller existed — `HTTPToolForm` hardcodes its own `DEFAULT_TEST_VALUES` — and the backend `DEFAULT_TEST_VALUES` constant is still used internally by the HTTP tool-test path (LOW-DEAD1).

## [7.0.0] - 2026-06-14

> ### ⚠️ Upgrade Notes (read before upgrading from 6.x)
> 7.0.0 introduces the **Agents** system and hardens security. A few changes need your attention:
>
> - **Default login removed.** On first start after upgrade, a one-time admin password is printed to the `admin_ui` container logs (`docker compose -p asterisk-ai-voice-agent logs admin_ui | grep PASSWORD`) and you'll be required to change it at first login. `admin`/`admin` no longer works — and on upgraded installs that still had the old default, it is automatically rotated to a one-time password on first start.
> - **Config export no longer includes `.env` by default.** Use `GET /api/config/export?include_secrets=true` if you need the old behavior.
> - **Contexts are now "Agents."** Your existing contexts are imported automatically into a new local database (`./data/operator/agents.db`) on first start — nothing to do, and your existing dialplans keep working (`AI_CONTEXT` is still supported; `AI_AGENT` is the new preferred variable). The **Contexts** page is now read-only; manage agents in the new **Agents** tab. Editing context entries directly in `ai-agent.yaml` no longer takes effect at runtime (you'll be warned in the logs and UI); use the Agents tab or the Migration Status page to re-import.
> - **Rollback:** if anything goes wrong, stop the stack, delete `./data/operator/agents.db*`, and restart — the engine falls back to reading your YAML contexts as before. See [`docs/OPERATOR_MIGRATION.md`](docs/OPERATOR_MIGRATION.md).

### Fixed

- **Dashboard reads canonical `CALL_HISTORY_DB_PATH` env var** (`admin_ui/backend/api/agents.py`): the module constant was reading the wrong env var name (`CALL_HISTORY_DB` instead of `CALL_HISTORY_DB_PATH`), causing all aggregate endpoints to silently read the wrong DB path on deployments that set a custom location. Aligned to the canonical name used by the engine's `CallHistoryStore`.
- **Aggregate dashboard endpoints resilient to missing `call_records` table** (`admin_ui/backend/api/agents.py`): `GET /api/agents/summary`, `stats-batch`, and `distribution` now catch `sqlite3.OperationalError` (e.g. DB file exists but table is absent on schema-incompatible or empty DBs) and fall back to the same zero/empty response they return when the file is missing, instead of raising a 500. Matches the existing defensive pattern on `routing-methods`.
- **Frontend clears stale analytics state on failed fetches** (`admin_ui/frontend/src/pages/AgentsPage.tsx`): after a prior successful load, a subsequent partial failure left stale KPI/stats/distribution/routing values on screen. Failed optional fetches now reset their respective state slices to empty/null so the UI shows neutral `—`/empty values rather than misleading stale data.
- **Keyboard-focusable card action buttons** (`admin_ui/frontend/src/pages/AgentsPage.tsx`): agent card actions were hidden behind `opacity-0 group-hover:opacity-100`, making them unreachable for keyboard users. Added `group-focus-within:opacity-100` so the controls appear when any button inside the card receives keyboard focus.

### Documentation

- **`docs/AGENTS.md` (new)**: Operator-facing guide covering what an agent is, `agents.db` as source of truth, `AI_AGENT` vs `AI_CONTEXT` channel variables (with dialplan example), the five starter templates, headless/YAML-only mode, per-agent stats semantics, and the read-only Contexts tab note. Cross-links `OPERATOR_MIGRATION.md`.
- **`docs/OPERATOR_MIGRATION.md` (new)**: Covers the one-time YAML→agents.db migration flow, drift detection channels (startup log, Agents-page banner, `agent check`, Migration Status page), reconcile vs. acknowledge actions, `export-agents-yaml` disaster-recovery usage, and rollback playbook (host path `./data/operator/agents.db`).
- **Dialplan examples updated to `AI_AGENT`**: `cli/cmd/agent/dialplan.go`, `README.md`, and `docs/FreePBX-Integration-Guide.md` now show `Set(AI_AGENT=…)` as the preferred variable with inline notes that `AI_CONTEXT` remains accepted (legacy). Runtime `src/` support for `AI_CONTEXT` is unchanged.

### Added

- **Pipeline-only agents (`admin_ui/backend/api/agents.py`, `agents_store.py`)**: an agent may now be backed by a modular pipeline with no monolithic provider. The create/update API accepts an empty `provider` when `extra_json.pipeline` is set, and rejects requests with neither (provider-or-pipeline validation). 6 new pytest tests in `admin_ui/backend/tests/test_agents_api.py` / `test_agents_store.py`.

- **Agents dashboard aggregate endpoints (`admin_ui/backend/api/agents.py`)**: Four new read-only endpoints feed the operators dashboard — `GET /api/agents/summary` (active agents, active calls from engine health, total routed, total transfers); `GET /api/agents/stats-batch` (per-agent calls, transfers, avg duration, last call for all agents in one response); `GET /api/agents/distribution` (call counts by context_name, ordered desc); `GET /api/agents/routing-methods` (breakdown of `ai_agent`/`ai_context`/`default`/`unknown` routing, with graceful fallback when the `routing_method` column is absent on older DBs). All endpoints are defensive on a missing call-history DB; active-calls fetch uses the same aiohttp/timeout/fallback pattern as `calls.py`. 5 new pytest tests in `admin_ui/backend/tests/test_agents_api.py`.

- **`call_records.routing_method` column**: The engine now records how each call's agent was selected — `ai_agent` (dialplan set `AI_AGENT`), `ai_context` (dialplan set legacy `AI_CONTEXT`), `default` (fell back to agents.db default slug), or `NULL` (headless/YAML edge — no DB default and no vars). Stored on `CallSession.routing_method`, persisted into `CallRecord.routing_method`, and written to `call_records` via an additive `ALTER TABLE` migration (`_ensure_schema_sync`) so existing installs upgrade safely. 2 new tests in `tests/test_call_history_store.py`.

- **`export_agents_yaml` disaster-recovery dump (`admin_ui/backend/export_agents_yaml.py`)**: Runnable as `docker exec admin_ui python -m export_agents_yaml > contexts-recovered.yaml`. Reads all agents from `agents.db` via `AgentsStore.list_all()` and emits a `contexts:` YAML block compatible with `ai-agent.yaml`, preserving `provider`, `prompt`, `voice`, `greeting`, `audio_profile` (→ `profile`), `tools_json` (→ `tools`), and all `extra_json` fields (e.g. `pipeline`, `background_music`). 1 pytest roundtrip test in `admin_ui/backend/tests/test_export_agents_yaml.py`.

- **`agent check` reports agents.db status (`cli/internal/check/runner.go`)**: New `checkAgentsDB()` probe reports operator agents store presence, active agent count, and default agent slug. Absence is a PASS (headless/YAML installs never have the file); present-but-no-default is a WARN with a remediation hint; present-with-default is a PASS showing the count and slug.

- **Migration Status page (`admin_ui/frontend/src/pages/MigrationStatusPage.tsx`)**: Operator utility page at `/agents/migration` showing initial migration result (imported count, skipped list), YAML drift state (stored vs current hash, first 12 chars each), and two actions when drift is detected: "Import YAML changes" (calls `POST /api/agents-migration/reconcile`, confirms via `useConfirmDialog`, toasts applied count) and "Acknowledge — keep DB as-is" (calls `POST /api/agents-migration/acknowledge`). Route registered in `App.tsx` in the Core Configuration group after `/agents`.

### Changed

- **Agents form: friendly tool picker + unified AI Engine selector (`admin_ui/frontend/src/components/agents/`)**: the Agents edit form no longer exposes raw `tools_json`/`mcp_json`/`extra_json` text areas. Tools are now chosen with per-phase checkboxes (pre-call / in-call / post-call), with source badges (builtin/http/mcp), per-tool help, and "disable global tool" opt-outs — driven by `GET /api/tools/catalog`. The provider dropdown is replaced by a single **AI Engine** selector listing both monolithic providers and modular pipelines (mutually exclusive). Background music is now a labeled field. Settings the picker doesn't manage (`pipeline`, `background_music`, inline `in_call_http_tools` configs, `mcp_json`, unknown keys) are preserved losslessly on save. Note: raw editing of `mcp_json` (a reserved/unused field) is no longer surfaced in this form; existing values are preserved untouched. New `agentToolConfig.ts` (pure round-trip helper) and `AgentToolPicker.tsx`.

- **Call History surfaces the routing agent (`admin_ui/frontend/src/pages/CallHistoryPage.tsx`, `admin_ui/backend/api/calls.py`)**: The "Context" column is renamed "Agent" and now shows each call's friendly agent `display_name` (joined from `GET /api/agents` by slug, falling back to the raw `context_name` slug when no agent matches) with the slug as subtext, plus an inline routing badge (Agent / Context / Default) derived from `call_records.routing_method`. The history filter is relabeled "Agent" and lists friendly names (value remains the slug). The call-detail modal mirrors the same Agent name + slug + routing badge. Backend: `routing_method` is now included in both `CallRecordSummaryResponse` and `CallRecordResponse` (read via `getattr` so older records and DBs without the column return `null`). Older calls predating the `routing_method` column render no badge. No engine changes — capture already happens.
- **Agents nav item moved to top of Core Configuration (`admin_ui/frontend/src/components/layout/Sidebar.tsx`)**: "Agents" now sits above "Providers" as the first Core Configuration entry, reflecting its role as the primary operator surface.

- **Agents page redesigned into multi-agent dashboard (`admin_ui/frontend/src/pages/AgentsPage.tsx`)**: Replaces the simple card-list layout with a full dashboard — page header with read-only "System operational" status indicator, KPI row (Active Agents, Active Calls, Total Routed, Transfers via four new aggregate endpoints), responsive 3-column agent card grid with richer per-card stats (Calls, Transfers, Avg Duration from `GET /api/agents/stats-batch` in a single fetch), and two analytics panels (Routing Source and Distribution by Agent as pure CSS horizontal bars — no chart library). All existing behaviour preserved: CRUD modal, template picker, make-default star, copy-dialplan, drift banner, and `last_default_promotion` toast.

- **Contexts page deprecated to read-only (`admin_ui/frontend/src/pages/ContextsPage.tsx`)**: A permanent deprecation banner is shown at the top of the page directing operators to the Agents tab. The "Add Context" button and per-context edit/delete/clone card controls are hidden (`READ_ONLY = true` gate). Mutating handlers (`handleAddContext`, `handleSaveContext`, `handleDeleteContext`, `handleApplyChanges`) early-return when `READ_ONLY` as defense-in-depth. Data loading and context viewing remain fully functional. Page will be removed in a future release.

- **Agents admin page (`admin_ui/frontend/src/pages/AgentsPage.tsx`, `admin_ui/frontend/src/components/agents/AgentForm.tsx`)**: Agent cards with per-agent stats (calls 30d, last call), CRUD via a modal form, template picker (pre-fills prompt + greeting from `GET /api/agents/templates`), "Make default" star action, "Copy dialplan" button (`GET /api/agents/{slug}/dialplan` → clipboard), drift banner linking to `/agents/migration`, and empty state. Registered as `/agents` route in `App.tsx`; "Agents" nav item added to the Core Configuration sidebar group above Contexts. Reuses `Modal`, `ConfigCard`, `ConfigSection`, `HelpTooltip`, `FormInput`, `FormSelect`, `useConfirmDialog`, and `sonner` toast patterns from neighboring pages.

- **Sanitized support bundle (`admin_ui/backend/api/support.py`)**: `GET /api/support-bundle` emits a ZIP with per-column-redacted agent metadata — operational fields (`id`, `slug`, `provider`, `voice`, etc.) pass through; `display_name`, `extension`, `role_label`, `greeting`, `prompt`, and `notes` become `[label len=N sha=XXXX]` tokens; `tools_json`/`mcp_json` reduce to a list of tool names only (URLs dropped); `extra_json` reduces to sorted key names. `.env`, raw prompts, recordings, transcripts, and tool URLs never appear in the output. Includes a `system_info.json` (OS, Python version, project version) and a `BUNDLE_README.txt`. Router registered as a protected route in `main.py`. 3 pytest tests in `admin_ui/backend/tests/test_support_bundle.py`. A `get_basic_system_info()` helper (defensive, never raises, no Docker dependency) was added to `admin_ui/backend/api/system.py`.
- **agents.db snapshot in config export (`admin_ui/backend/api/config.py`)**: `GET /api/config/export` now includes an `operator/agents.db` snapshot via the sqlite online backup API when the file exists (path overridable via `AGENTS_DB_PATH` env var, default `/app/data/operator/agents.db`). `backup_info.txt` notes that this file contains agent configurations including prompts.

- **Agents REST API (`admin_ui/backend/api/agents.py`)**: Full CRUD (`GET /api/agents`, `POST /api/agents`, `PATCH /api/agents/{slug}`, `POST /api/agents/{slug}/default`, `DELETE /api/agents/{slug}`), per-agent stats (`GET /api/agents/{slug}/stats` — calls_30d + last_call from call_history.db), Asterisk dialplan snippet generator (`GET /api/agents/{slug}/dialplan` — emits `Set(AI_AGENT=…) + Stasis(asterisk-ai-voice-agent)` block ready to paste into extensions_custom.conf), five starter templates (`GET /api/agents/templates` — receptionist, after_hours, appointment_booker, order_status, support_triage in `admin_ui/backend/api/data/agent_templates.json`), and migration status/acknowledge/reconcile endpoints (`/api/agents-migration/{status,acknowledge,reconcile}`). Router registered as a protected route in `main.py`. 5 pytest tests in `admin_ui/backend/tests/test_agents_api.py`.

- **Read-only per-call engine agent resolver (`src/core/agent_store.py`)**: `EngineAgentStore` resolves a call's `ContextConfig` from `agents.db` by slug, honoring `is_active` and surfacing `extra_json` fields (`pipeline`, `background_music`, phase tool lists, global-tool opt-outs). If `agents.db` is absent, `available()` returns `False` and all methods return `None` so the engine falls back to the existing YAML contexts path unchanged — headless installs keep the YAML workflow forever. The engine is strictly read-only; admin_ui owns the write path and migration (decision D1/D4). 5 pytest tests in `tests/operator/test_engine_agent_store.py`.

- **One-time transactional YAML→agents.db migration (`agents_migration.run_migration`)**: idempotent import of all merged effective contexts (inline + external files) into `agents.db` with full provenance (`source_file`), extra-field fidelity (`extra_json` preserves `pipeline`, `background_music`, `pre_call_tools`, etc.), and SHA-256 drift hash recorded in `schema_migrations`. Per-context validation errors are skipped-with-reason rather than aborting the whole batch; unexpected errors roll back cleanly via `with store.conn:`. `current_drift` and `acknowledge_drift` helpers support future drift-detection UI. Migration block wired defensively into `admin_ui/backend/main.py` startup (flock-guarded, `try/except`-wrapped — headless/permission-constrained installs that cannot write `/app/data/operator/` log a warning and continue on YAML). 6 pytest tests in `admin_ui/backend/tests/test_migration.py`.
- **Merged-contexts loader + normalized drift hash (`admin_ui/backend/agents_migration.py`)**: `merged_effective_contexts(yaml_path, contexts_dir)` merges inline `ai-agent.yaml` contexts with external `config/contexts/*.yaml` and `*.yml` files, mirroring `src/config.py:_merge_external_contexts` (inline wins; `system_prompt`→`prompt` mapping; non-dict/unreadable files skipped). `contexts_hash(merged)` produces a normalized SHA-256 of the effective context dict for drift detection. 5 pytest tests in `admin_ui/backend/tests/test_contexts_hash.py`.
- **Agents store (`admin_ui/backend/agents_store.py`)**: WAL-mode SQLite schema and full CRUD for agent (context) configuration — the admin_ui write path for agents. Enforces an exactly-one-default-among-active-agents invariant: the first created agent auto-promotes to default; deleting or deactivating the current default promotes the oldest remaining active agent; deactivating the last active agent leaves no default (engine falls back to its hardcoded prompt). 8 pytest tests in `admin_ui/backend/tests/test_agents_store.py` cover schema/WAL, `slugify`, create/get, default promotion, atomic default swap, delete-promotes-oldest, deactivate-last-leaves-no-default, and duplicate-slug rejection.
- **`AI_AGENT` channel variable + agents.db-first context resolution (engine integration)**: `TransportOrchestrator.get_context_config()` now resolves a context from `agents.db` (via `EngineAgentStore`) first, falling back to the existing YAML contexts path when the DB is absent or the slug isn't found — headless installs are unchanged. Inbound call setup (`_resolve_audio_profile`) reads a new `AI_AGENT` channel variable that takes precedence over the legacy `AI_CONTEXT`; when neither is set the agents.db default agent slug is used (or `None` when no agents.db, preserving headless behavior). `session.context_name` records the resolved slug so `call_records.context_name` captures it for either variable. 3 pytest tests in `tests/operator/test_context_resolution.py`.
- **Admin UI privileged control plane docs**: Added a cross-link comment in `docker-compose.yml` above the Docker socket mount making the root-equivalent risk explicit and pointing to `SECURITY.md §2.1`. Added a "Securing the Admin UI" subsection in `docs/INSTALLATION.md` with a Caddy TLS + basic-auth reverse-proxy example and a WireGuard VPN pointer. Added password-rotation requirement (item 5) to the Security Requirements list in `SECURITY.md §2.1`.
- **Contributing section tone**: replaced the overpromising "AVA writes the code for you" opener in `README.md` with an honest description of non-code contribution paths. Softened matching "AVA writes the …" phrasings in `docs/ROADMAP.md` to "AVA helps you write the …" register.

### Security

- **`agents.db` file permissions tightened to `0o600` (`admin_ui/backend/agents_store.py`)**: Previously created at `0o640` (group-readable). Both admin_ui and ai_engine run as the same `appuser`, so owner-only permissions are sufficient and close a CodeQL `py/overly-permissive-file` finding.
- **Support bundle no longer leaks raw strings from `tools_json` (`admin_ui/backend/api/support.py`)**: `_structure_only()` previously returned string-form tool entries verbatim, which could expose webhook URLs or other sensitive values. String entries are now replaced with a `<tool len=N>` placeholder; non-string/non-dict entries are replaced with `<tool>`. No raw content can pass through.
- **CI guard against accidentally committed secrets (`scripts/check_no_committed_secrets.py`, `.github/workflows/ci.yml`)**: a new defense-in-depth CI step scans every git-tracked file for assignments of known secret keys (`SMTP_PASSWORD`, `JWT_SECRET`, `*_API_KEY`/`*_TOKEN`/`*_SECRET`/`*_PASSWORD`) and provider key formats (`sk-…`, `AKIA…`) with a non-placeholder value, failing the build on a hit. The matcher is conservative — empty values, `${ENV}` references, documented placeholders, and test fixtures are allowed, and in code only quoted string literals are considered (a bare RHS like `api_key = os.getenv(...)` is not). Gitignored files (e.g. a real `.env`) are out of scope. Covered by `tests/test_check_no_committed_secrets.py` (CRIT-2 / S2).

### Fixed

- **`AgentsStore.__init__` no longer crashes when `db_path` has no parent directory (`admin_ui/backend/agents_store.py`)**: `os.makedirs` on an empty `dirname("")` raised `FileNotFoundError` for bare basenames (e.g. `"agents.db"` in tests/tools). Now guarded with `if parent:`.
- **`set_default` preserves current default when target slug is inactive or nonexistent (`admin_ui/backend/agents_store.py`)**: Previously the current default was cleared before validating the new target, so an invalid request left zero defaults and `_ensure_default_invariant` silently promoted a different agent. Target is now validated first; the clear-and-set only proceeds for a confirmed active agent.
- **Config export no longer 500s when `agents.db` snapshot fails (`admin_ui/backend/api/config.py`)**: The sqlite open/backup block is now wrapped in `try/except Exception`; any failure logs a warning and the export continues returning a ZIP with the YAML files. `agents_db_included` remains `False` when the snapshot was not taken.
- **`export_agents_yaml` no longer aborts on malformed JSON fields (`admin_ui/backend/export_agents_yaml.py`)**: `tools_json` and `extra_json` are now parsed via a `_safe_json()` helper that returns `None` on `JSONDecodeError`; a malformed field is skipped for that agent rather than crashing the entire disaster-recovery dump.

- **Engine agent resolver no longer crashes on corrupt `agents.db` JSON (`src/core/agent_store.py`)**: `EngineAgentStore.resolve()` now parses `extra_json`/`tools_json` inside a guarded block — invalid/corrupt JSON (manual edit, bad backup) logs a warning and returns `None` so the caller falls back to YAML, instead of raising `JSONDecodeError` and dropping the call. 2 pytest tests in `tests/operator/test_engine_agent_store.py`.
- **Deactivated/deleted agents stop routing (`src/core/transport_orchestrator.py`)**: `get_context_config()` now treats `agents.db` as authoritative when present — an inactive or unknown slug returns `None` rather than silently falling through to a same-named legacy YAML context, so the Agents-page deactivate/delete controls actually take effect. YAML fallback applies only when the DB is absent (headless / pre-migration). 1 pytest test in `tests/operator/test_context_resolution.py`.
- **`AI_AGENT` calls apply the agent's audio profile (`src/engine.py`, `src/core/transport_orchestrator.py`)**: transport/profile resolution previously read only the `AI_CONTEXT` channel variable, so `AI_AGENT=…` calls (and the agents.db default agent when no var is set) resolved with no context — the agent's `audio_profile`, greeting, and prompt were ignored. The already-resolved context is now threaded into `resolve_transport()`/`_resolve_profile_name()` (DB-aware), so the agent's profile applies and `transport.context` is populated. 1 pytest test in `tests/operator/test_context_resolution.py`.

### Security

- **Config export no longer bundles `.env` by default**: The `/api/config/export` endpoint now excludes `.env` (which contains API keys and credentials) from the downloaded ZIP unless the caller passes `include_secrets=true`. An `EXPORT_README.txt` is always included in the archive listing what is and is not present. The Admin UI (ConfigEditor and RawYamlPage) exposes a checkbox "Include secrets (.env)" defaulting to unchecked, with an inline warning when checked.
- **Replace hardcoded `admin`/`admin` default with a generated one-time password**: On first start, `auth.ensure_default_user()` creates `config/users.json` atomically at mode `0o600` with a `secrets.token_urlsafe(16)` random password and `must_change_password=True`, then logs it via the Admin UI container logger (`docker compose -p asterisk-ai-voice-agent logs admin_ui | grep PASSWORD`). A 403 gate in `get_current_user` blocks all protected endpoints until the password is rotated — `/api/auth/change-password` and `/api/auth/me` are explicitly exempt so the user can complete the rotation. **Upgraded installs:** if `config/users.json` already exists and the `admin` account still verifies against the literal password `"admin"`, `ensure_default_user()` rotates it to a new random password on next startup — closing the takeover window on upgraded installs. The `AuthContext` token-restore path now propagates `must_change_password` from `/api/auth/me` so the forced-rotation modal re-appears correctly after a page refresh. **Note for operators using external log forwarding (e.g. Datadog, CloudWatch):** the one-time password appears in container stdout at startup; change it promptly at first login to avoid it persisting in log archives.

### Documentation

- **SECURITY.md / docker-compose health-bind reconciliation**: The SECURITY.md network table incorrectly implied the shipped deployment binds the ai-engine health server (port 15000) to localhost. In practice, `docker-compose.yml` sets `HEALTH_BIND_HOST=0.0.0.0` so the Admin UI container can reach `/sessions/stats` and `/reload`. Updated the table's Default Bind cell to reflect the code default vs. the shipped compose value, and added a blockquote note explaining the security implication and how to lock it down. Updated the docker-compose comment to cross-reference SECURITY.md.

## [6.5.4] - 2026-05-25

### Fixed

- **OpenAI Realtime GA cleanup across every code path (follow-up to v6.5.3 hotfix)**: v6.5.3 flipped only `config/ai-agent.yaml` from `api_version: beta` + `gpt-4o-realtime-preview-2024-12-17` to GA defaults. This release brings the rest of the codebase in line. **Pydantic defaults** in `src/config.py` (`OpenAIProviderConfig` + `OpenAIRealtimeProviderConfig`) now default to `api_version: ga` + `gpt-realtime`. **Admin UI**: the "Add Provider" template for `openai_realtime` (`admin_ui/frontend/src/pages/ProvidersPage.tsx`) seeds GA defaults so fresh installs aren't broken on the first call. The OpenAI Realtime provider form (`OpenAIRealtimeProviderForm.tsx`) lifts its model + voice catalogs to module-scope constants, removes the five sunset preview model dropdown options, adds three new GA models (`gpt-realtime-1.5` best audio quality, `gpt-realtime-2` reasoning voice model with GPT-5-class reasoning, `gpt-realtime-mini` cost-optimized) alongside the existing `gpt-realtime`, and renders operator-pinned legacy preview values in a "Custom (legacy preview model — will not connect)" optgroup with a yellow warning banner above the form so the broken state is visible without silently swapping the operator's YAML. The modular `OpenAIProviderForm.tsx` api_version selector and "default modalities" tooltip, the `PipelineForm.tsx` realtime_model placeholder, the `GenericProviderForm.tsx` suggestion catalog, the "Add Provider Templates" tooltip in `ProvidersPage.tsx`, the wizard backend default in `admin_ui/backend/api/wizard.py`, the golden config (`config/ai-agent.golden-openai.yaml`), and the example YAML (`config/ai-agent.example.yaml` — which v6.5.3 left internally inconsistent with a GA api_version but a preview model) all get the same flip. **Engine**: `src/providers/openai_realtime.py` gains a `_warn_if_beta_deprecated()` helper called from both `start_session` and the reconnect path, gated by a single `_beta_warned` instance flag — emits exactly one warning per provider lifetime when a config still pins `api_version: beta`, regardless of how many reconnect attempts occur. The wire-protocol beta branch itself is preserved (zero regression for operators who haven't migrated). **Docs**: full rewrite of the model section in `docs/Provider-OpenAI-Setup.md` documenting all four GA models with use cases + the org-access caveat; `docs/TROUBLESHOOTING_GUIDE.md` line 991 (which still told operators to set the removed preview model) rewritten. **Tests**: new `tests/test_openai_realtime_ga_defaults.py` (138 lines) pins the Pydantic defaults, the one-shot beta-warning behavior, the Admin UI `ProvidersPage.tsx` template defaults via TSX grep, and asserts the provider form catalog contains only current GA aliases. Existing fixtures (`tests/test_openai_realtime_provider.py`, `tests/test_pipeline_openai_adapters.py`) updated to use GA model strings. **Acceptance gate**: two targeted `rg` queries in the PR description so reviewers can re-run them — Query A bans removed preview model literals in live code/UI/operator docs (whitelist: CHANGELOG, MIGRATION, MILESTONE_HISTORY, ROADMAP, golden-baseline case study, milestone-6, Provider-OpenAI-Implementation reference, and the v6.5.3 sub-block in README); Query B requires zero matches for the "Beta (default)" / "broad compatibility" UX copy that v6.5.3 left lingering in the form. Refs: [OpenAI deprecations](https://developers.openai.com/api/docs/deprecations), [gpt-realtime](https://developers.openai.com/api/docs/models/gpt-realtime), [gpt-realtime-1.5](https://developers.openai.com/api/docs/models/gpt-realtime-1.5), [gpt-realtime-2](https://developers.openai.com/api/docs/models/gpt-realtime-2), [gpt-realtime-mini](https://developers.openai.com/api/docs/models/gpt-realtime-mini).

## [6.5.3] - 2026-05-25

### Fixed

- **OpenAI Realtime: switch shipped default to GA API + `gpt-realtime` model (hotfix)**: OpenAI sunset the Realtime Beta API on 2026-05-12 and removed the `gpt-4o-realtime-preview-2024-12-17` model snapshot on 2026-05-07. The shipped `config/ai-agent.yaml` and `config/ai-agent.example.yaml` were still pinned to `api_version: beta` + the removed preview model, so every v6.5.2 (and earlier) operator using OpenAI Realtime hit `error.code: beta_api_shape_disabled` ("The Realtime Beta API is no longer supported. Please use /v1/realtime for the GA API.") on the first session.update and the WebSocket closed immediately. **No code change required** — `src/providers/openai_realtime.py` has supported GA since v6.0.0 (default in code is `ga`; `_ga_session_type()` helper injects the GA session schema at all 7 session.update call sites; the `OpenAI-Beta: realtime=v1` header is conditionally omitted when `api_version != "beta"`). Fix is a two-line config flip plus the matching update to the operator-facing example doc comment (which previously misled operators into thinking `beta` was the broader-compatibility default). Operators with `api_version: beta` explicitly pinned in their own `ai-agent.local.yaml` must remove that override or change it to `ga`. Refs: [OpenAI deprecations](https://developers.openai.com/api/docs/deprecations), [gpt-realtime model](https://platform.openai.com/docs/models/gpt-realtime).

### Inherited from Unreleased before 6.5.3 tag

- **Outbound recording library `.ULAW` compatibility (#397)**: Recording-library lookup, preview, and listing now resolve uppercase `.ULAW` suffixes while keeping the media basename case-sensitive so distinct Linux filenames such as `Promo.ulaw` and `promo.ulaw` do not collide. Contributed by [@exaland](https://github.com/exaland).

## [6.5.2] - 2026-05-24

### Breaking Changes

- **Full-agent provider aliases removed (branch `codex/multi-instance-full-agent-providers`, PR #394 + multi-instance work)**: `AI_PROVIDER` and `contexts.*.provider` no longer accept short aliases. Replace `openai` with `openai_realtime`, `google` with `google_live`, and `deepgram_agent` with `deepgram`. Configs that still use aliases now fail validation instead of silently selecting an ambiguous provider when multiple provider instances exist. Single-instance setups using the legacy `openai_realtime:` / `google_live:` / `deepgram:` / `elevenlabs:` / `grok:` block names (where the YAML key equals the kind) continue to work unchanged.

### Added

- **xAI Grok Voice Agent realtime provider, multi-instance from day one (branch `codex/multi-instance-full-agent-providers`, PR #394)**: New full-agent realtime provider for xAI's [Voice Agent API](https://docs.x.ai/developers/model-capabilities/audio/voice-agent) at `wss://api.x.ai/v1/realtime?model=grok-voice-latest`. Structurally parallel to `OpenAIRealtimeProvider` and `GoogleLiveProvider` (Option C — standalone provider, not an OpenAI dialect — so xAI session-shape drift, xAI-native tools like `web_search` / `x_search` / `file_search` / `mcp`, and future xAI API changes can land in one isolated file without risk to OpenAI Realtime). Registered as a fifth entry in `FULL_AGENT_KINDS` so operators can configure multiple Grok instances (`acme_grok`, `globex_grok`) with per-instance credentials at `/app/project/secrets/providers/<key>/api-key`, routed via `AI_PROVIDER` channel var or `contexts.<name>.provider`. **Audio path:** μ-law @ 8 kHz both directions by default (xAI accepts `audio/pcmu` natively; matches Asterisk telephony format), with a `linear16` fallback for `slin16` AudioSocket setups. **Voice:** five named voices (`eve`, `ara`, `rex`, `sal`, `leo`) plus custom voice ID free-text for cloned voices. **Tools:** custom function-tool schema identical to OpenAI Realtime; xAI-native tools accepted via YAML `extra_tools` escape hatch (not in admin UI v1). **30-minute session cap:** logs a structured warning at the threshold set by `session_warn_after_seconds` (default 1680s / 28 min) so operators can correlate any user-visible call drops with this documented xAI limit. **Barge-in:** mirrors OpenAI Realtime exactly — drops unsent provider burst on `input_audio_buffer.speech_started`, drains the buffered tail. **Session.updated ACK:** xAI does not consistently send one; the provider waits ~2s and proceeds either way. **Setup guide:** [docs/Provider-Grok-Setup.md](docs/Provider-Grok-Setup.md). Single-tenant deployments work via legacy form (`grok:` block where the key equals the kind, env var `XAI_API_KEY`).
- **Multi-instance full-agent providers (branch `codex/multi-instance-full-agent-providers`)**: Admin UI and runtime now support multiple instances of the same full-agent provider type so operators can route separate customers to separate credentials, for example `acme_google_live` and `globex_google_live` both using `type: google_live`. Provider instance keys are immutable call-routing identities; YAML `type` selects the implementation kind. Provider-scoped credentials live under `/app/project/secrets/providers/<provider_key>/` and support `api-key`, ElevenLabs `agent-id`, and Google Vertex `vertex-json`; the new per-provider Vertex upload path does not mutate `.env`. The legacy global `/api/config/vertex-ai/credentials` endpoint is retained for compatibility and still updates `GOOGLE_APPLICATION_CREDENTIALS` in `.env`. The engine provider-load loop iterates instance keys and dispatches by `kind`; lifecycle paths (`start_session`, `send_audio`, `stop_session`) are provider-agnostic and required no changes. See [docs/Multi-Instance-Full-Agent-Providers.md](docs/Multi-Instance-Full-Agent-Providers.md) for routing examples (direct provider pinning, context-based, DID-based dispatch).
- **Uniform per-instance credentials UX across full-agent provider forms (branch `codex/multi-instance-full-agent-providers`, PR #395)**: New shared `ProviderCredentialsCard` React component wired into every full-agent provider form (Grok, OpenAI Realtime, Deepgram, Google Live, ElevenLabs Agent) so the Add/Edit Provider modal exposes the same paste-style credentials uploader regardless of provider type. Writes per-instance secret files under `/app/project/secrets/providers/<provider_key>/{api-key,agent-id,vertex-json}` and updates the form's `api_key_file` / `agent_id_file` / `credentials_path` field to the resulting path, so saving the YAML and re-loading the form preserves the credential reference. **Delete is now sticky:** the previous form-save round-trip would resurrect a freshly-deleted `api_key_file` because the form's local state still held the old value; fixed by an `applyCredentialPatch` pass-through that lets `null` deletions clear the field through `updateForm` (Codex P1 on PR #395). EnvPage adds a new "Per-Instance Provider Credentials" section that surfaces each configured provider's credential file existence so operators can audit credentials without SSHing into the box. Inline `api_key` and `agent_id` values are still read for legacy configs, but the Admin UI migrates raw inline secrets to provider-scoped files on save.
- **Dashboard System Topology overhaul (branch `codex/multi-instance-full-agent-providers`)**: The Admin UI dashboard System Topology card is rebuilt around per-component health with debounced indicators so transient probe blips don't flip dots red. ARI / ai_engine / local_ai_server now use a tri-state (`null` = "Checking…", `true` = green, `false` = red) gated through a 2-strike debounce (`debouncedTri` / `debouncedBool`) so a single bad poll doesn't show red on a healthy system — every component holds at "Checking…" through engine warmup, then transitions to its true state once stable. Per-provider readiness uses the same 2-strike pattern via a `useRef<Map>` streak tracker, so providers also start at "Checking…" instead of flashing red on first paint. Backend probe timeouts bumped (`ai_engine` `/health` connect 1.5s → 5s; `local_ai_server` WebSocket `open_timeout` 2.5s → 5s) to stop legitimate localhost probes timing out under load. Layout rebuilt as an explicit CSS grid (`grid-cols-[160px_48px_160px_48px_minmax(420px,1fr)]`) with summary strip at top, responsive provider grid (`grid-cols-1 md:grid-cols-2 xl:grid-cols-3`), Models 3-col grid, and Asterisk + AI Engine cards stretched to match Providers height via `self-stretch` + inner `justify-center h-full`. SVG T-junction arrow from AI Engine to Local AI Server uses col-span-4 with an explicit `<div aria-hidden="true" />` placeholder at row 2 col 5 to defeat CSS Grid auto-placement. Provider cards are grouped by type with multi-instance sub-rows so two `*_grok` or `*_google_live` instances are visually identifiable as the same provider kind. Provider identity (instance key + kind) is now surfaced on each card. Last-known `localAIModels` is preserved across transient probe failures via `?? prev.localAIModels` so the model name doesn't disappear when a single probe fails.
- **HelpTooltip backfill across the Admin UI (branch `codex/multi-instance-full-agent-providers`)**: ~260 inline tooltips added across the provider forms, Setup Wizard, and System pages. New `HelpTooltip` component supports both hover and click and is **viewport-aware**: it measures the trigger via `getBoundingClientRect` inside `useLayoutEffect`, flips the popover from above to below when the icon is near the top of a scrolled modal, and clamps horizontally to keep the popover on-screen. Coverage: Grok (17), OpenAI Realtime (24), Deepgram (22), ElevenLabs (10), Local (30), Google Live (29), Azure (21), OpenAI (17), Telnyx (7), Ollama (6); Setup Wizard (26); LLMPage (5), MCPPage (9), ProfilesPage (6), ModelsPage (12). The Add/Edit Provider modal also gets `autoComplete="off"` + `spellCheck={false}` on Provider Key / Display Name / Customer inputs and a dynamic Display Name placeholder per provider type (e.g. "Acme Deepgram" when editing Deepgram) so browser autocomplete doesn't leak stale values across providers.
- **Browser playback for compact call recordings (commit `f47728fd`)**: The admin UI Call Details modal now plays back `.ulaw` and uppercase `.WAV` recording files, in addition to the existing PCM `.wav` path. `.ulaw` files (Asterisk's compact 8 kHz μ-law output, ~10× smaller than PCM WAV) are wrapped in a browser-playable WAV container server-side via `audioop.ulaw2lin` (no transcode dependency). Uppercase `.WAV`, compressed WAVs, and `.gsm` files are routed through `sox` for transcode with `AAVA_RECORDING_TRANSCODE_TIMEOUT_SEC` (default 120s) governing timeout. New `GET /api/calls/{record_id}/recording/audio` route alongside the legacy `/recording.wav` route — both go through the same `_recording_response` codec switch. Recording lookup now globs `*.{ulaw,wav,WAV,gsm}` instead of only `*.wav`. Pinned by `tests/test_admin_call_recordings.py`.
- **Custom (community) model entries via Admin UI (branch `model-catalog-improvements`, PR #359)**: Operators can now add LLM, TTS, or STT models that aren't in the curated catalog by pasting a HuggingFace download URL into a new "Community Models" panel on the Models page. Off by default (toggle persisted to `.env` as `ENABLE_CUSTOM_MODELS`); when enabled, custom entries are merged into `/api/wizard/local/available-models` with `source: "user"` so they appear in the existing STT/TTS/LLM tabs alongside curated entries with a yellow "Community" badge. Entries persist in `data/custom_models.json` (gitignored, survives container rebuilds and upgrades) with cross-process file locking via portalocker. Each custom model's on-disk filename is namespaced with the unique entry id (`custom_<type>_<slug>__<basename>`) so two community entries with the same upstream filename can't collide. For LLM GGUFs, an "Inspect GGUF header" expand panel reads the file's metadata after download and surfaces architecture, parameter count, quantization (Q4_K_M etc.), context length, layer count, file size, and an estimated RAM requirement (file size + KV cache + 1 GB headroom); architectures not in the verified-supported list (`llama`, `qwen2`, `qwen3`, `phi3`, `phi4`, `gemma`, `gemma2`, `mistral`, `mixtral`, `command-r`, `tinyllama`, etc.) get a yellow warning rather than blocking the download. Stdlib-only GGUF parser (no `gguf` PyPI dep — would have added 500 KB of model-conversion tooling we don't use). Three layers of path-traversal defence on the `/introspect` and `/delete-file` endpoints: hardcoded `_BASE_DIRS` lookup keyed on validated model type, conservative filename validation (rejects separators, `..`, control chars; allows Unicode for legitimate non-ASCII voices like piper pt_PT `tugão`), and a final resolved-path bounds check via `relative_to()`. `/delete-file` additionally verifies the `(type, model_path)` is in the curated catalog (and `source != "user"`) before unlinking — community models must go through `DELETE /custom-models/{id}` so the JSON entry stays in sync with disk state. Delete cleans up the main file plus all known sidecars (`.json` config for Piper TTS, `.sha256` integrity sidecar, `.download.json` archive metadata). HTTPS-only download URLs (rejects `http://` to prevent SSRF via redirect to internal addresses).
- **Piper TTS catalog: 110 new voices via regeneration script (branch `model-catalog-improvements`, PR #359)**: New `scripts/regenerate_piper_catalog.py` walks the `rhasspy/piper-voices` v1.0.0 repo on HuggingFace, pulls per-voice metadata (file size, `num_speakers`, sample rate from each `.onnx.json`), and emits Python dict literals in the same format as the existing `PIPER_TTS_MODELS` list. Stdlib-only with HF rate-limit handling (exponential backoff with `Retry-After` honoring including HTTP-date format), heuristic name-to-gender map for common Western/Indian/Persian names (~80 entries; everything else gets `gender: "unknown"`), title-case preservation for known abbreviations (MLS, VCTK, UPC, LibriTTS, Northern English Male, etc.), URL percent-encoding for non-ASCII voice names, and `--out FILE` output for human review before paste. Adds 110 new voice/quality combinations across ~25 languages including missing en-US (16 voices: libritts, ljspeech, hfc_*, john, kathleen, etc.), de-DE (7 incl. `thorsten_emotional` and `karlsson`), pl-PL (`darkman`, `mc_speech`, real `gosia`), ru-RU (3), fr-FR (5), and entirely new languages (cy-GB, es-AR, fa-IR, hi-IN, hu-HU, is-IS, ka-GE, lb-LU, lv-LV, ml-IN, ro-RO, sk-SK, sl-SI). `PIPER_TTS_MODELS` grew from 34 → 142 entries; full TTS catalog 54 → 162.
- **Catalog URL CI guardrail (branch `model-catalog-improvements`, PR #359)**: New `scripts/check_catalog_urls.py` walks the full catalog (STT + TTS + LLM, including Kokoro's nested `voice_files` dict) and HEADs every download URL in parallel with HF rate-limit backoff. New `.github/workflows/catalog-url-check.yml` runs it on PRs that touch `models_catalog.py` or the checker (blocks merge on any failure), weekly cron on `main` (Sundays 06:00 UTC; opens or comments on a single `catalog-broken` issue to avoid spam), and on manual dispatch. HTTPS-only scheme guard before every `urlopen` (rejects `file://`, `ftp://`, custom schemes that `urllib.request.urlopen` otherwise accepts). Catches the class of breakage that produced #358 (typo'd HF path) and the broader audit findings (Triangle104 deleted repo, Qwen official-vs-mirror split-file mismatches).
- **Pre-call & post-call tool execution tracking in Admin UI (branch `call-history-improvements`)**: Until now the call-detail modal in the Admin UI only surfaced *in-call* tool invocations (the ones the LLM issued via function calls). Pre-call enrichment lookups (CRM, customer-info HTTP fetches) and post-call webhooks (Discord notifications, generic webhooks, the dev SMS summary path) fired but their execution metadata never landed in the UI, so operators had no signal when a webhook silently 4xx'd or a CRM lookup timed out — they had to grep `docker logs ai_engine` to know whether downstream notifications actually delivered. Adds two new JSON columns to `call_records` (`pre_call_tool_calls`, `post_call_tool_calls`) populated via the existing call-history store with a new `append_phase_tool` / `update_phase_tool` round-trip that does read-modify-write under the existing lock — used by the post-call tool runner to amend the row after `_persist_call_history` completes. Engine cleanup is reordered so the call record persists *before* post-call tools fire, each post-call tool gets a `pending` placeholder up front, and the row is updated to `ok` / `error` / `timeout` / `skipped` on completion; per-tool budget enforced via `asyncio.wait_for` so hung tools can't leave permanent `pending` rows. Pre-call's `run_tool_with_timeout` now records execution metadata (status, duration_ms, error message) into a list saved on the session, copied onto `CallRecord.pre_call_tool_calls` at persist time — the existing `pre_call_results` lookup→prompt-var map is unchanged. New optional `PostCallTool.get_last_result()` / `PreCallTool.get_last_result()` hook (default returns None) lets a tool surface phase-specific diagnostics; `GenericWebhookTool` overrides it to expose HTTP status, body preview, and error string so the modal shows whether the webhook actually got a 200 back. Per-tool YAML `response_body_max_chars` overrides the global `CALL_HISTORY_RESPONSE_BODY_MAX_CHARS` env (default 512); `0` disables body capture entirely for sensitive endpoints. Backend `CallRecordResponse` exposes the two new lists with a defensive `_normalize_phase_tool_calls` helper that backfills `phase` on legacy rows. Frontend removed the old "Tool Calls Summary" chips + "Tool Call Details" sections and replaced with a single "Tool Executions (N)" section grouped by phase (Pre-call / In-call / Post-call) with status pills (ok/error/timeout/pending/skipped), duration, HTTP status, expandable diagnostics, and a manual Refresh button for sessions that still have `pending` entries. New `tests/test_call_history_phase_tools.py` (501 lines) covers schema migration on first start, append/update round-trip, concurrent updates, and webhook last_result capture across all exit paths. Backward-compat: existing call records render identically (empty post/pre-call lists hide the relevant subgroup), the new columns are nullable, the additive migration runs on first start, and tools without `get_last_result` simply produce records with `name`/`status`/`duration_ms` only. Admin UI requires a frontend rebuild on dev (`docker compose build admin_ui`); engine container needs only a normal recreate to pick up `src/` changes.
- **Generic webhook custom `summary_prompt` override (branch `call-history-improvements`)**: New optional `summary_prompt` field on `WebhookConfig` lets each post-call webhook override the default GPT system prompt that `generate_summary` uses; `{max_words}` is interpolated if present. Use cases include brand-perspective rewrites ("We discussed X" rather than the default "The caller asked about X"), addressing the AI agent by its product name (e.g. "Ava" rather than the generic "the AI agent"), and prepending vertical-specific framing for domain summaries. Behavior unchanged when the field is unset — falls back to the existing default prompt. Surfaces in YAML and the Admin UI Tools page; the dev demo SMS summary (`aava_sms_summary`) uses this to address callers as "we" / "us" and refer to the agent as "Ava" rather than "the caller / the AI agent".
- **`scripts/setup-vertex.sh` automated Google Vertex AI onboarding (branch `call-history-improvements`)**: New script replaces the 6-step GCP Console walkthrough that operators previously had to follow before `use_vertex_ai: true` would work. Single `bash scripts/setup-vertex.sh` invocation handles `gcloud` auth (with code-paste flow auto-detected on headless hosts so it works over SSH on FreePBX boxes), API enablement (`aiplatform.googleapis.com`, `iam.googleapis.com`), service account creation, role binding (`roles/aiplatform.user`), key download, and `.env` patching. Lists existing GCP projects and lets the operator pick, or walks them through creating a new project + linking billing account. `docs/Provider-Vertex-Setup.md` rewritten to lead with the script (~3 minutes for new operators) and keeps the manual Console flow as a fallback for environments where `gcloud` isn't available. `scripts/README.md` updated with the new entry.

### Fixed

- **Grok provider audio format + barge-in correctness (branch `codex/multi-instance-full-agent-providers`, PR #394)**: A series of live-call findings on voiprnd: (1) xAI's `response.output_audio.delta` is PCM16 @ 24 kHz, not μ-law as the audio path initially assumed — the first iteration used an RMS heuristic to guess the format which produced robotic audio on quiet samples; fixed by trusting the `session.update` output format declaration verbatim instead of probing. (2) xAI accepts μ-law/A-law input from AAVA without complaint but our path was double-base64-encoding before send; fixed by sending raw μ-law in a single base64 wrap. (3) Barge-in initially dropped the entire provider audio buffer on `input_audio_buffer.speech_started`, which cut off mid-sentence too aggressively; fixed by draining the buffered tail instead of flushing, then mirrored OpenAI Realtime's exact barge-in shape so behavior is consistent across providers. (4) Auto-hangup on farewell now also drops unsent provider burst so the call doesn't linger waiting for queued audio. Companion test: `tests/test_grok_realtime_provider.py`.
- **Grok provider tool-call event extraction (Codex P1 on PR #394)**: The provider dispatched tool-call events from `response.output_item.done` (which nests the function-call payload under `event["item"]`), but the tool adapter read the function-call fields from the top level — so the tool name and arguments would arrive as `None` and the tool would never run. Fixed by extracting from `event["item"]` first with a top-level fallback for defensive parity with OpenAI Realtime. Companion fix: VAD effective-state check now uses an `vad_explicitly_disabled` flag instead of `config.turn_detection is not None` because the session always sends a default `turn_detection` payload, so the prior check was unreachable.
- **Tooltip viewport-aware positioning (branch `codex/multi-instance-full-agent-providers`)**: Help tooltips opened from icons near the top of a scrolled modal (most visibly the Provider edit modal) were silently clipped above the viewport because the popover was always positioned with `bottom-full -left-28`. The new `HelpTooltip` measures the trigger via `getBoundingClientRect` inside `useLayoutEffect`, flips the popover from above to below when there's not enough room above, and clamps horizontally to keep the popover within the visible width with an 8 px margin. Recomputes on resize and any ancestor scroll (capture phase) so a scrolled modal opening a tooltip re-measures correctly.
- **Legacy single-instance full-agent YAML form categorization (branch `codex/multi-instance-full-agent-providers`)**: The Admin UI was incorrectly categorizing legacy single-instance full-agent provider entries (where the YAML key equals the kind, e.g. `openai_realtime:` or `grok:`) as modular pipeline slots, so they didn't get the full-agent form when edited. Fixed by accepting the legacy full-provider type name on canonical keys in the categorization helper. Single-instance setups now route to the correct form regardless of whether they use the legacy `openai_realtime:` block or the new explicit `type: openai_realtime` form.
- **Post-call tool error status now reflects tool diagnostics (branch `call-history-improvements`)**: Companion fix to the phase-tool tracking work above. `GenericWebhookTool` catches non-2xx HTTP responses internally and returns normally — by design (fire-and-forget so a downstream Discord 404 or CRM 5xx doesn't block the call from cleaning up). The engine's post-call status tracker relied solely on raised exceptions to flip status from default `ok`, so webhook failures (Discord 404, CRM 5xx, generic webhook timeouts on the receiving side, the dev SMS summary path getting a 502) all recorded as `ok` in the modal — operators saw green `ok` pills next to webhook calls that had silently failed and only learned otherwise by expanding each card and reading the JSON body. `GenericWebhookTool` already populated `_last_result['status']` with `error` on non-2xx responses, but the engine was reading that field and only honoring `skipped`. Engine now also honors `error` and `timeout` from the tool's own diagnostic surface. Affects every `PostCallTool` in the codebase (all currently route through `GenericWebhookTool`).
- **`local_ai_server` Dockerfile pin sync with `requirements.txt` (branch `call-history-improvements`)**: `local_ai_server/Dockerfile` and `Dockerfile.gpu` had explicit `RUN pip install` lines for `sherpa-onnx` and `llama-cpp-python` that override `requirements.txt` at build time. Dependabot only updates the `requirements.txt` files, so without this sync a fresh image rebuild would silently regress to the older versions installed before #346/#362 (sherpa-onnx 1.12.39, llama-cpp-python 0.3.20) even though the requirements file said otherwise. Synced both Dockerfiles to sherpa-onnx 1.12.40 and llama-cpp-python 0.3.21. Same recurring footgun as #336 (a2fed450); long-term fix is to remove the explicit pip-install lines from the Dockerfiles entirely and rely solely on `requirements.txt` so Dependabot can keep them in sync — tracked separately.
- **Google Live setup wizard free-tier validation (#380)**: The Admin UI setup wizard no longer blocks Google Gemini Live setup when Google's `models.list` endpoint validates the API key but does not advertise any `bidiGenerateContent` models. Live model discovery is now advisory: the wizard warns, continues with `gemini-2.5-flash-native-audio-latest`, and documents that operators should verify Live API access, billing/quota, and model availability in AI Studio if runtime calls fail. Also adds `gemini-3.1-flash-live-preview` to the Admin UI model picker.
- **5 broken model download URLs (branch `model-catalog-improvements`, PR #359, closes #358)**: Reported in #358 (Gosia 404) and surfaced by full catalog audit. `piper_pl_gosia_medium` was pointing at `gosia_prosodic` on HuggingFace but the actual directory is `gosia` (also corrects `size_mb` from 100 → 60 to match the actual 63 MB file). `qwen25_7b` and `qwen25_14b` were pointing at the official `Qwen/...-GGUF` repos which only ship split files (e.g. `q4_k_m-00001-of-00002.gguf`); switched to single-file `bartowski/Qwen2.5-{7B,14B}-Instruct-GGUF` mirrors. `mistral_nemo_12b` was pointing at `Triangle104/Mistral_Nemo_Instruct_2407-GGUF` which returns 401 (repo deleted/private; Triangle104 has a history of purging models); switched to `bartowski/Mistral-Nemo-Instruct-2407-GGUF` and fixed the malformed `model_path` (`...gguf-Q4_K_M.gguf` double-extension was a copy-paste artifact).
- **Catalog Piper voice deduplication (branch `model-catalog-improvements`, PR #359)**: Two existing entries (`piper_ca_upc_medium` and `piper_sr_serbski_medium`) were silently pointing at the same `.onnx` file as new generated entries with different ids (different `model_path` shape but identical underlying file). Removed the new duplicates and corrected the legacy entries' metadata in place — the Catalan one was tagged "UPC (ca-ES, Multi)" / 100 MB but the file is the single-speaker upc_ona voice (~60 MB); the Serbian one was tagged "Serbski (sr-RS, Male)" / 100 MB but is the multi-speaker `serbski_institut` corpus (~73 MB). Legacy ids kept for backwards compatibility with operators who already selected these entries. The regeneration script now also dedupes by `model_path` so this class of collision can't recur on future refreshes.

## [6.5.1] - 2026-05-09

### Added

- **CPU-demo profile: Faster-Whisper `tiny.en` + runtime toggles end-to-end (branch `full-local-cpu-improvements`, PR #386)**: Wires a low-resource Faster-Whisper `tiny.en` + Piper + Qwen 0.5B CPU profile through the Admin UI. Models page adds `tiny.en` to the STT dropdown and exposes new Device (`cpu`/`cuda`/`auto`) + Compute (`int8`/`float16`/`float32`) selectors for Faster-Whisper, with client-side gating that disables `float16` when device is `cpu` and snaps invalid pairs to `int8` so apply doesn't fail server-side after the long flow. Two new runtime toggles — Filler Audio and LLM/TTS Overlap — flip without reloading STT/LLM/TTS: enabling filler audio pre-synthesizes phrases via the active TTS backend, disabling clears the filler cache. Backend persists `FASTER_WHISPER_DEVICE`, `FASTER_WHISPER_COMPUTE_TYPE`, `LOCAL_ENABLE_FILLER_AUDIO`, `LOCAL_LLM_STREAMING_TTS_OVERLAP` to `.env` and forwards a new `runtime_config` block in the `switch_model` WS payload. Control plane skips no-op values and the admin layer accepts `no_change` as success so a runtime-only flip with the toggle in its current position no longer triggers a container recreate. Status response now exposes `models.stt.{device, compute_type}` (Faster-Whisper only) and `config.{enable_filler_audio, llm_streaming_tts_overlap}` so the Admin UI can verify runtime state matches request intent without rolling back working configurations on CUDA→CPU runtime fallback. CLI diagnostics (`agent check --local`, `local_test_report.py`) report the runtime device/compute/flags and dispatch the env-fallback STT model lookup on `LOCAL_STT_BACKEND` so reports stay correct under sherpa/vosk/whisper_cpp/tone/kroko in fallback mode.

### Fixed

- **Local provider audio hot path + reconnect hardening (branch `full-local-cpu-improvements`, PR #386)**: `send_audio()` previously awaited `_reconnect()` per audio frame on disconnect, blocking the producer for up to ~157s of backoff while audio kept arriving. Now drops the chunk, warns once per disconnect cycle, and kicks `_start_background_reconnect()` instead — gated on `self._was_connected` so we don't spin port-checks at frame rate for a server that was never reachable in this session. Switched send queue enqueue from `await put()` to `put_nowait()` with explicit `QueueFull` handling so a stalled queue can't backpressure-bomb the engine. Added an `asyncio.Lock` around `_reconnect()` so concurrent attempts from `send_audio` and the `_send_loop`'s direct on-`ConnectionClosed` path serialize and don't race on `self.websocket` / listener / sender task lifecycle. Hard-fails `start_session` and `send_initial_greeting` if the WebSocket isn't open after `initialize()` — re-raised after logging so callers can decide to drop the call instead of silently degrading. Narrowed STT fragment suppression in `full`/`llm` modes to clear filler only (`{a, an, the, then, uh, um, hmm}` as single words, or short phrases ending in `{uh, um, hmm}`) so common confirmations like `"ok"`, names, numbers, and short commands like `"do it"` pass through to the LLM.

- **Faster-Whisper verify path tolerates runtime CUDA→CPU fallback (branch `full-local-cpu-improvements`, PR #386)**: `local_ai_server` resets `faster_whisper_device`/`compute` to `cpu`/`int8` when CUDA model init fails. The admin verify path used to strict-match the request's requested device/compute against the runtime-reported values, treating a working CPU/int8 fallback as a verification failure and triggering a full env+yaml rollback + container recreate of an otherwise-loaded server. Verify now gates only on the model path (the hard "did this load" signal) and trusts the env file write to persist the operator's intent for the next restart; the Admin UI status panel still surfaces the actual runtime device/compute_type so the operator sees the discrepancy. The frontend CUDA compatibility gate also now reads `pendingSttExtra.device` (the user's pending dropdown selection) instead of only the persisted env value, so picking CUDA on a CPU-only host is caught client-side.

## [6.5.0] - 2026-05-09

### Added

- **`tool_context` / `tool_result` WebSocket protocol v2 (#368, branch `release/v6.5.0-callpath`)**: Local LLM tool execution is now gated end-to-end. The engine sends `tool_context` (allowed tools, schemas, policy) at call start and `tool_result` after each tool runs; the local AI server suspends the post-tool LLM turn until the result arrives, then resumes with the tool's output injected into context. New message types documented in `docs/local-ai-server/PROTOCOL.md` and pinned by 11 jsonschema validation tests (`tests/test_local_ai_server_protocol_schema.py`). Cross-call ACL leakage guarded — `tool_context` is per-WebSocket and reused connections cannot inherit a prior call's allowlist; `_send_tool_context` and `_apply_system_prompt` both fail-closed (raise `RuntimeError` on send failure rather than running with stale state). Tool-result payloads are truncated to 4000 chars before LLM injection. Falsy tool results (`0`, `False`, `[]`, `None`) are preserved instead of being coerced to `{}`.
- **Deepgram Flux v2 turn-detection support (closes #370 enhancement scope)**: `flux-general-en` and `flux-general-multi` now correctly emit `version: "v2"` plus optional `eot_threshold` (range 0.5–0.9, default 0.7), `eager_eot_threshold` (range 0.3–0.9, must be `< eot_threshold`), and `keyterms` in the Voice Agent Settings JSON, per Deepgram's Configure Voice Agent docs. Pydantic enforces ranges + cross-field constraint at config load. Admin UI Providers page surfaces a "Flux Turn-Detection Tuning" panel automatically when a `flux-*` model is selected. 17 tests pinning Settings-builder behavior across Nova and Flux paths (`tests/test_deepgram_settings_listen_provider.py`).
- **Gemini 3.1 Flash Live verified compatible (#350, #356)**: `gemini-3.1-flash-live-preview` works without engine changes. The 3.1 server-content shape sometimes delivers multiple top-level keys in a single envelope (`modelTurn` audio + `outputTranscription` + `turnComplete` together), versus 2.5's single-keyed pattern; AAVA's existing `_handle_server_content` parser handles this correctly because each top-level key is iterated independently with no early returns. 9 pytest-asyncio tests + 2.5 single-keyed regressions pin this property (`tests/test_google_live_multi_part_serverContent.py`).

### Changed

- **Deepgram listen model default is now `nova-3`**: aligned across `config/ai-agent.yaml`, `DeepgramProviderConfig` Pydantic, `ProvidersPage.tsx` creation default, `DeepgramProviderForm.tsx` UI, the setup wizard, the example/golden YAMLs, and the `/options/deepgram` admin API catalog. Pre-v6.5.0 the Deepgram Voice Agent provider hardcoded `nova-3` in the Settings JSON regardless of the YAML `model:` field; v6.5.0 makes the YAML field actually apply. **Upgrade note:** operators who explicitly set `model: nova-2` in their YAML will see Deepgram move to Nova-2 *for real* on this upgrade — see `docs/Provider-Deepgram-Setup.md` for the full upgrade-behavior callout.
- **Admin UI HTTP-tool-test guard now reads `.env` first (#370)**: `AAVA_HTTP_TOOL_TEST_ALLOW_PRIVATE`, `AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS`, `AAVA_HTTP_TOOL_TEST_FOLLOW_REDIRECTS` edits made via the Admin UI Environment page take effect on the next test request without requiring an `ai_engine` container restart. Helper functions (`_dotenv_value`, `_env_bool`, `_env_csv_set`) fail closed on `.env` read failure (return the default rather than silently consulting `os.environ`). 4 regression tests in `admin_ui/backend/tests/test_http_tool_test_security.py`.
- **`send_tool_result` and `_send_tool_context` return `bool`**: transport failures on the local-AI-server WebSocket now surface to the engine instead of silently stalling the post-tool turn. Engine logs a warning when the result-send returns `False`; tool-context send raises `RuntimeError` so call setup aborts with stale state visible.

### Fixed

- **#351 Google Live barge-in (documentation-only resolution)**: production answer is `use_vertex_ai: true` plus the GA `gemini-live-2.5-flash-native-audio` model. Vertex AI's GA Live model fires `serverContent.interrupted` reliably during caller overlap; the Developer API's `*-native-audio-latest` preview alias does not. The differentiator is the model variant published per platform, not AAVA's code path. AAVA's TTS-input gating still applies unconditionally — a `vad_mode`-aware silence-gating refactor is tracked for v6.6 (the experiment in `1763a441` was reverted in `cead273a` because the AudioSocket forwarding path has downstream coupling to silence injection / `vad_manager` that needs a broader audio-path overhaul).
- **Vad-state access guard narrowed**: replaced a broad `try/except Exception` around `session.vad_state.get("output_suppression")` in the engine's `AgentAudioDone` handler with an `isinstance(vad_state, dict)` check. `dict.get()` doesn't raise; the broad guard was masking real errors.
- **Slow-tool cross-call correlation (local AI server)**: tool dispatch now plumbs the originating `call_id` through `send_tool_result(...)`, so a slow tool returning after the provider-global "active call" has rolled over still routes its result to the correct session instead of the newer call's. Engine handles old-signature providers via a narrowed `TypeError` guard that only catches the specific `unexpected keyword argument 'call_id'` message.



### Added

- **Microsoft Calendar tool V1 (branch `microsoft-calendar`)**: Added a Microsoft 365 Outlook calendar tool using device-code OAuth, with Admin UI Connect/Verify/Disconnect flow, per-context account binding, native Microsoft Graph free/busy availability by default, working-hours masks, slot caps, event-duration guardrails, quiet `create_event` spoken messages plus `agent_hint`, server-side delete fallback for hallucinated event ids, locked MSAL token-cache handling across `admin_ui` and `ai_engine`, provider-agnostic demo-context scheduling prompts, and docs covering Azure public-client setup. V1 supports one work/school Microsoft 365 account (`accounts.default`) with explicit tenant ID; personal Outlook.com and tenant-wide application permissions are intentionally out of scope.
- **Google Calendar — event-id surfaced in create_event message + server-side delete fallback (branch `calendar-improvements`, round-5 fix)**: Two-layer defense against a real bug seen in voiprnd round-5 testing where Gemini followed the new "delete-then-recreate on caller correction" rule but **hallucinated** the event_id (passed `f0l1q7d4j1t5n0b4h3c2a1m0` instead of the real id from the prior `create_event` success), and Google returned 404. **(behavior change)** `create_event` success message now includes the event id verbatim: *"Event created with id 'XYZ'. To modify or delete this event later, call delete_event with this exact event_id — do not invent or guess one."* Models that read the message field (most do) can no longer miss it. Aliased as `event_id` on the response too. **(server-side safety net)** `GCalendarTool` now tracks the most-recent successful `create_event` per `call_id` (in-memory, threadsafe). If `delete_event` returns 404 and we have a tracked id from the same call, the tool falls back to deleting that one instead and returns success with a message that explains the recovery so the model self-corrects on subsequent attempts. Tracking entry is cleared on first successful delete or fallback to avoid double-fallback edge cases.
- **Engine — date/time prompt placeholders for scheduling reasoning (branch `calendar-improvements`, round-4 fix)**: New template variables resolved per-call inside `_apply_prompt_template_substitution`: `{current_date}` ('2026-04-24'), `{current_weekday}` ('Friday'), `{current_time}` ('22:35'), `{current_datetime_iso}` (UTC), and `{today}` ('Friday, April 24, 2026'). Same substitution path every prompt already goes through, so all 5 demo contexts and any user-defined contexts get them automatically. Resolves real bugs surfaced by live testing: local_hybrid model passing `time_min: '2023-04-28...'` (model thought current year was 2023), and ElevenLabs/Claude saying *"Tuesday April 27"* when April 27, 2026 is actually a Monday. Companion update injects `Today is {today}` into the SCHEDULING block of all 5 demo contexts, plus a delete-then-recreate rule for caller corrections (*"FIRST call delete_event with the prior event_id, THEN call create_event with the corrected time"*) and an explicit retry directive for `duration_too_long` / `invalid_duration` / `missing_parameters` errors so models don't bail to "calendar not configured" on recoverable parameter errors.
- **Google Calendar — event duration cap + calendar-timezone surfaced explicitly (branch `calendar-improvements`, round-3 fix)**: Two related correctness bugs surfaced by live ElevenLabs testing: (1) agent picked the right slot start (11 AM) but passed `end_datetime: '2026-04-27T18:00:00Z'` — booked a **7-hour meeting** because the schema described `end_datetime` as just "ISO 8601 end time" with no constraint that it equal start + slot duration; (2) the legacy `Free slot starts: …` message had no timezone info so models defaulted to UTC, and our lenient datetime parser silently strips any TZ tail and treats wall-clock as calendar-local — by coincidence the correct slot, but the model's reasoning was wrong. Four-layer fix: slot-list message uses START–END pairs and includes the calendar timezone name (`Free 30-minute slots (America/Los_Angeles): 2026-04-27 09:00–09:30, 10:00–10:30, 11:00–11:30. All times are in America/Los_Angeles. When booking via create_event, pass start_datetime and end_datetime as the SAME local-time strings (no Z, no offset) and set end_datetime = start_datetime + 30 minutes.`); new `slots_with_end`, `slot_duration_minutes`, and `calendar_timezone` fields on the structured response for models that read JSON; schema descriptions for `start_datetime` / `end_datetime` / `time_min` / `time_max` now spell out the duration constraint and TZ-strip behavior with worked examples; server-side guard refuses events with non-positive duration (`error_code: invalid_duration`) or duration > 240 minutes (`error_code: duration_too_long`, configurable via `tools.google_calendar.max_event_duration_minutes`).
- **Google Calendar — operator's blank or absent free_prefix forces free/busy mode regardless of LLM (branch `calendar-improvements`, round-2.5 fix)**: Live test on voiprnd: operator cleared Free prefix in Tools UI (saved as `free_prefix: ''`) but `availability_mode` kept showing `title_prefix` because Gemini auto-filled `free_prefix='Open'` from the schema example on every call — LLM-supplied per-call value won over the (correctly) blank config. Two-layer fix. Schema description rewritten to be assertive (*"DO NOT PASS unless the operator explicitly told you to use a title-based scheme; default behavior uses Google native free/busy and you should OMIT this parameter entirely"*) — fixes 90% of cases where well-behaved LLMs respect schema-level guidance. Defense-in-depth: a SINGLE canonical rule replaces the prior precedence dance. **`tools.google_calendar.free_prefix` empty (`''`) or absent means free/busy mode; any non-empty value means title-prefix mode using that value.** The operator's choice always wins over LLM-supplied values — the LLM may *narrow* the prefix string within an already-active title-prefix mode, but it cannot escape free/busy by passing `'Open'` when the operator has cleared the field. (CodeRabbit aligned with this rule on the second review pass — the previous behavior distinguished blank-vs-absent in subtle ways and was a source of operator confusion.)
- **Google Calendar — slot-count cap, native free/busy fallback, sharper error guidance (branch `calendar-improvements`)**: Three changes from live test calls on voiprnd. **(behavior change)** `get_free_slots` now caps how many slot start-times it returns to the LLM (default `max_slots_returned: 3`, configurable in Tools UI; set to `0` to disable). Without a cap, `get_free_slots` over a multi-day window can return 20+ ISO timestamps which the model dutifully reads aloud — matched a live-call user complaint about *"the agent kept speaking free slots over and over"* that traced to a single 8-slot tool response (≈2 minutes of robotic recitation). When the list is truncated, the response message now nudges the model: *"showing N of M available; propose 2-3 of these to the caller — do not read the full list."* **(behavior change)** Leaving `free_prefix` blank now switches `get_free_slots` from title-prefix scanning to Google's native free/busy API (`freebusy.query()`) intersected with a working-hours mask (default Mon–Fri 09:00–17:00 in calendar timezone, configurable via YAML keys `working_hours_start` / `working_hours_end` / `working_days`). Operators no longer need to seed "Open" availability events — the tool just queries Google for busy periods inside business hours. Existing configs with `free_prefix: 'Open'` keep their behavior; the mode switch is implicit. New `availability_mode` field on the response identifies which mode ran. **(behavior change)** `get_free_slots` parameter-error message now includes an explicit retry instruction (`"Retry with ISO 8601 time_min and time_max — do NOT tell the caller the calendar is not configured"`) and an `error_code: missing_parameters` field. Live tests showed gpt-4o-mini (Deepgram think stage) and other providers calling `get_free_slots` with `time_min=null, time_max=null` and then misinterpreting the generic error as "calendar not configured", incorrectly bailing to the email-the-maintainer fallback. Companion change tightens the SCHEDULING-block fallback prompt across all five demo contexts: only fire the "calendar not configured" path on responses containing `not configured` / `no credentials` / `403` / `forbidden` / `unavailable`; for any other tool error, retry or apologize and offer a different time.
- **Google Calendar — Codex review fixes (branch `calendar-improvements`)**: Seven fixes from Codex's pre-PR review of the calendar-improvements branch. **(P1, correctness, behavior change)** `GCalendar.list_events()` now raises a typed `GoogleCalendarApiError` on uninitialized service or API failure instead of silently returning `[]`. With the new structured `get_free_slots` response, swallowing API errors as empty would have made revoked shares, expired DWD tokens, or transient API failures look like `no_open_windows` / `fully_booked` business outcomes. Callers in `gcal_tool` catch the exception and return structured error responses; per-calendar in aggregations they're added to `failed_keys` (which fails closed in `aggregate_mode='all'`). **(P2, behavior change)** Backend default for `min_slot_duration_minutes` is now `30` (was `15`) to match the UI default and what docs always advertised. YAML configs with explicit values keep them. **(P2)** `get_free_slots` empty response in multi-calendar `aggregate_mode='all'` now distinguishes "calendar X has no Open blocks" from "all calendars are fully booked" by tracking per-calendar block counts. New `calendars_without_open_windows` array in the response. **(P2)** Verify endpoint initializes `subject` from persisted config before applying POST-body overrides — previously API callers omitting `subject` would verify without impersonation. **(P2)** `/info` endpoint accepts `credentials_path` query parameter for unsaved manual path edits, symmetric with `/verify`'s POST-body override. **(P2)** Verify result UI tracks a fingerprint of the verified `(path, calendar_id, timezone, subject)` tuple and clears the green check when any verified field changes — previously a stale ✓ could persist after edits. **(P3)** Legacy single-calendar `_get_cal()` path now includes `subject` in cache key, consistent with the multi-calendar `_get_or_create_cal()`.
- **Google Calendar — Domain-Wide Delegation support (Phase 1, branch `calendar-improvements`)**: Optional `subject` field per calendar entry enables Workspace impersonation via `creds.with_subject()`. Required setup at admin.google.com (Security → API controls → Domain-wide delegation) is documented in the Tools UI directly: an expandable "🪪 Domain-Wide Delegation (advanced)" disclosure per row exposes the impersonation field, links to the admin console setup page, and surfaces the SA's `client_id` (not email — the #1 setup pitfall) for paste-into-admin-console. New `dwd_not_configured` error code distinguishes DWD-misconfigured from generic auth failures. Critical correctness fix: `subject` is now part of the GCalendar instance cache key, so switching impersonation targets no longer reuses the wrong cached client (Codex feedback). Three regression tests pin the cache-key shape. Verify endpoint forces a token refresh before calling Calendar API so DWD-not-configured failures surface at config time, not at first call. Auto-verify on subject blur lets operators see DWD setup mistakes immediately. Use DWD when a Workspace policy blocks "share calendar with service account email" external sharing — otherwise the simpler share flow remains the recommended path.
- **Google Calendar — JSON upload + auto-discover (Phase 0b, branch `calendar-improvements`)**: The Tools page Google Calendar section now has per-row **📁 Upload JSON** buttons (becoming **Replace JSON** when a path is already set). Uploading triggers a single backend round-trip that (1) writes the SA file to `secrets/` with a stable-hash filename keyed off `client_email` so re-uploading the same SA reuses the same path (private-key rotation just works), (2) authenticates as the SA and calls `calendarList.list()` to discover which calendars the SA has been shared with, and (3) returns identity + container path + accessible calendars. The UI then auto-fills `Credentials Path`, `Calendar ID`, and `Timezone` when exactly one calendar is accessible (the 90% case — operator types nothing); shows a dropdown picker when multiple are accessible; or surfaces a yellow callout with the SA email and the share-with instruction when zero are accessible. New `DELETE /api/config/google-calendar/credentials/{filename}` endpoint with strict path-traversal protection (filename must match the stable-hash pattern). The legacy manual SCP-and-paste path is preserved as a fallback for operators with custom secret mounts.
- **Google Calendar — Tools UI polish + Verify (Phase 0a, branch `calendar-improvements`)**: Three quality-of-life additions on the Tools page Google Calendar section. (1) `free_prefix`, `busy_prefix`, and `min_slot_duration_minutes` are now exposed as input fields with sensible defaults (`Open` / `Busy` / `30`); they were previously YAML-only since PR #250, and operators using only the UI couldn't configure them — `get_free_slots` errored with "prefix required" in that case. Backend now also defaults to `Open`/`Busy` when neither LLM nor config sets them, so the tool works out of the box. Empty-string config is treated as "use default" so clearing a field doesn't break behavior. (2) Each calendar row now auto-displays the service account identity (`client_email` for sharing the calendar, `client_id` for Domain-Wide Delegation setup at admin.google.com) with copy buttons, eliminating the need to grep the JSON file manually. (3) Per-row 🩺 **Verify access** button POSTs the current form state to a new `/api/config/google-calendar/{key}/verify` endpoint that uses raw `googleapiclient` (not the swallow-everything `GCalendar` wrapper) and returns distinct error codes (`forbidden_calendar`, `calendar_not_found`, `auth_failed`, `credentials_file_not_found`, etc.) with actionable messages. Drift warning fires if the configured timezone doesn't match the calendar's actual timezone (a silent footgun previously). Verify accepts unsaved form state via the POST body so operators can test edits without saving first.
- **Google Calendar — structured `get_free_slots` empty response**: The `get_free_slots` action now returns a structured shape with `slots`, `open_windows_found`, `busy_blocks_found`, and `reason` fields in addition to the legacy `message`. The `reason` distinguishes the two distinct empty-result causes — `no_open_windows` (operator hasn't scheduled availability blocks on the calendar) vs `fully_booked` (open windows exist but are entirely covered by busy events) — letting the LLM react appropriately. The legacy `"Free slot starts: …"` `message` text is preserved verbatim for the available case so existing prompt templates that pattern-match on it keep working.
- **Google Live voice picker — full 30-voice catalog (#349)**: Expanded the `google_live` TTS voice picker in the admin UI from 8 hardcoded voices (split arbitrarily into Female/Male) to the full 30-voice catalog that Gemini native-audio Live models support. Voices are labeled with Google's official tone descriptors (Bright, Firm, Smooth, Warm, etc.) from the [speech-generation docs](https://ai.google.dev/gemini-api/docs/speech-generation), listed alphabetically. Female/Male grouping dropped since Google does not publish gender metadata for these voices. Help text updated ("24 languages" → "70+ languages") to match Google's current multilingual capability. Default voice `Aoede` preserved; no backend changes — the `google_live` provider already accepts any string, so all 22 new voices work with existing operator YAML configs unchanged.
- **Google Calendar — Multi-Account / Per-Context Calendar Selection (#338)**: Single deployments can now serve multiple separate Google Calendars (e.g. one per business line, one per agent persona) and bind each Admin UI Context to exactly one calendar. New nested config shape `tools.google_calendar.calendars: {<key>: {credentials_path, calendar_id, timezone}}` replaces the legacy single-calendar root fields (which still work as a fallback materialized as `calendars.default`). Per-context binding via `contexts.<name>.tool_overrides.google_calendar.selected_calendars: [<key>]` — UI enforces single-select (others greyed out) so the LLM never has to disambiguate. Tool actions (`list_events`, `get_event`, `create_event`, `delete_event`) accept an optional `calendar_key` to target a specific calendar in YAML-configured multi-calendar setups; `get_free_slots` accepts `aggregate_mode` (`all` = intersection / "free on every calendar", `any` = union) for cross-calendar availability use cases. Admin UI Tools page consolidates legacy single-calendar fields and the multi-account list into one unified **Calendars** section with `+ Add Calendar`, per-row inline editing with stable draft-key UX (rename only commits on blur/Enter), and automatic propagation of key renames/deletions into every `selected_calendars` reference in contexts. Empty-state hint communicates that `GOOGLE_CALENDAR_*` env vars still apply when no calendars are explicitly configured. Docs include two ready-to-adapt sample system prompt templates (single-calendar appointment agent, multi-calendar YAML escape hatch) covering timezone discipline, `get_free_slots` defaults, booking confirmation read-back, and explicit `calendar_key` guidance for the multi-calendar prompt path.

### Fixed

- **Google Live voice picker data-loss footgun (#349)**: Voice picker now renders a "Custom" optgroup for YAML-configured voices outside the 30-voice Gemini catalog (e.g. a new Google voice before we ship a UI update), mirroring the existing pattern on the model picker. Previously, a controlled `<select>` with a value not matching any `<option>` fell through to browser-default rendering (first option selected visually while React state held the configured value), so operators "fixing" the mismatched display silently overwrote their YAML-set custom voice on save.
- **Google Calendar — duplicate events (3x) for a single booking request (#338)**: The OpenAI Realtime API only commits `function_call` items to the conversation on `response.done`; our adapter was submitting `function_call_output` immediately when a fast tool finished (calendar create ~300–500 ms), racing ahead of that commit. The server then rejected the output with `invalid_tool_call_id` ("Tool call ID … not found in conversation"), the LLM treated the call as un-acknowledged, and re-emitted it under a fresh `call_id` — running the (non-idempotent) tool a second and third time before giving up. Fix gates `function_call_output` submission on a per-`response_id` `asyncio.Event` that is set when the parent response is finalized (`response.done`/`completed`/`cancelled`/`error`); the tool still executes in parallel with the response committal so latency in the common case is unchanged. Shared `_await_parent_response_done()` helper applied to both the success path and the exception path (a tool exception used to bypass the gate). Sentinel cleanup is now centralized in the `response.done` handler so multi-`function_call` responses don't have one waiter pop the sentinel out from under its siblings. Reconnect path (`_reconnect_with_backoff`) and `stop_session` both release pending sentinels so stale handlers don't post stale outputs onto a new socket.
- **Per-context `tool_overrides.*` were silently ignored on OpenAI Realtime, Deepgram, and Google Live (#338)**: `ToolExecutionContext.context_name` was never threaded from the session through the provider into the tool execution context for these three providers (only ElevenLabs handled it). `gcal_tool._get_config()` saw `ctx_name=None`, skipped the overlay fetch, and effectively used the global tool config for every context — most visibly, `selected_calendars: ['calendar_2']` in an Edit Context modal had no effect, and bookings always landed in the first calendar. Fix injects `provider._context_name = session.context_name` in `engine.py` alongside the existing tool-context attrs, propagates `context_name` through the provider's tool-call context dict, and forwards it into `ToolExecutionContext` from both OpenAI and Deepgram adapters (Google Live constructs the context directly). The fix is provider-agnostic in scope: any tool that reads a per-context override (transfer destinations, custom webhook URLs, etc.) on these providers now receives it correctly where it was previously silently discarded.
- **Google Calendar — `legacy_single` guard read root credentials when a nested `calendars.default` was configured (#338)**: The single-cal backward-compat path matched any one-entry resolved calendar map with key `default`, including the new nested `tools.google_calendar.calendars.default` shape. In that case the tool built its `GCalendar` from root-level legacy fields (env-var path) instead of the configured nested entry, so a valid single-calendar multi-account config silently used the wrong credentials. Fix narrows `legacy_single` to require an absent or empty `calendars` dict at the config root, matching `_resolve_calendars`' truthiness semantics so both branches agree on what "legacy" means.
- **Google Calendar — `get_free_slots` widened on `aggregate_mode="all"` when a calendar was unavailable (#338)**: Default intersection mode silently dropped unreachable calendars from the per-calendar interval list, transforming the result from "free on every selected calendar" into "free on every reachable calendar" and surfacing slots that were actually busy on the unavailable one. Now fails closed with an explicit error listing the unreachable calendars; `aggregate_mode="any"` (union) still proceeds since a partial union is still a valid subset of the full union.
- **Google Calendar — `list_events` returned `"status": "success"` with hidden missing data when selected calendars were unavailable (#338)**: The per-calendar list helper treated a missing service as an empty calendar and returned `[]`, so the merged response looked complete but silently omitted events from any calendar whose API client failed to initialize. Now fails closed for both the multi-calendar aggregate path and the targeted-`calendar_key` path with the list of unreachable calendars.
- **Admin UI — stale `selected_calendars` could lock the Edit Context UI (#338)**: A saved selection pointing at a removed calendar made `hasSelection=true` while no rendered checkbox was selected, disabling every option (single-select greys out non-selected rows) so the user couldn't recover from the form. Fix introduces `selectedCalKeysInOptions` (filtered against the live `googleCalKeys`) and routes the disable logic through it; stale keys are silently dropped on the next interaction. The backend `_selected_calendar_keys()` already filters to valid keys, so a stale entry was never authoritative server-side either.
- **OpenAI Realtime — `invalid_tool_call_id` rejections noisy at ERROR level (#338)**: The known-benign post-`response.done` race that occasionally still fires (server-side conversation commit lags `response.done` emission to clients) used to log at ERROR. The follow-up `response.create` we issue with explicit instructions still produces audio so user experience is unaffected, but the ERROR noise drowned out real issues. Now correlates the rejected `call_id` against a 30 s TTL window of recently-observed function_call IDs (`_recent_tool_call_ids`): a known id downgrades to WARNING with a self-explanatory "benign race — audio response still succeeds" message; an unknown id (e.g. dropped on reconnect, missed sentinel registration, timeout fallback) stays at ERROR so genuine failures remain visible.

### Migration notes (calendar-improvements branch)

The calendar-improvements PR is **deliberately back-compatible** for the common
configurations. This section calls out the few behavior changes that operators
upgrading from a pre-`calendar-improvements` build should know about, and the
quick fixes if any of them affect your deployment.

- **Default `min_slot_duration_minutes` changed from 15 → 30.** Codex review
  fix. Existing YAML configs with an explicit `tools.google_calendar.min_slot_duration_minutes`
  value keep that value. Operators relying on the backend-default 15-minute
  slots will see 30-minute slots after upgrade. Quick fix: set
  `min_slot_duration_minutes: 15` in YAML or in the Tools UI.
- **New `max_slots_returned` cap (default 3).** `get_free_slots` now returns
  at most 3 slot start-times to the LLM unless reconfigured. Pre-PR behavior
  returned all available slots. Most callers will not notice — the model
  doesn't need 20 slots — but if you have a custom prompt template that
  expects to enumerate more, set `tools.google_calendar.max_slots_returned`
  in YAML or in the Tools UI (set to `0` to disable the cap entirely).
- **New `max_event_duration_minutes` cap (default 240).** `create_event`
  refuses bookings with duration > 4 hours by default. If you legitimately
  book longer events through this tool, set
  `tools.google_calendar.max_event_duration_minutes` to a higher value (or
  `0` to disable). The cap exists because LLMs were observed booking 7-hour
  meetings when the schema didn't specify duration constraint.
- **`free_prefix` blank means free/busy mode (was: title-prefix with
  default `'Open'`).** Operators with `free_prefix: 'Open'` (or any non-
  empty value) in YAML keep title-prefix mode unchanged — the most common
  case. Operators with `free_prefix: ''` set explicitly, or no
  `free_prefix` configured at all, will switch to Google's native
  free/busy API intersected with a Mon–Fri 09:00–17:00 working-hours mask.
  This is generally what they want (no need to seed "Open" events) but the
  switch is a real behavior change. To stay on title-prefix mode, set
  `free_prefix: 'Open'` (or any non-empty string) explicitly in YAML or
  the Tools UI. Working hours are tunable via `working_hours_start` /
  `working_hours_end` / `working_days`.
- **Slot-list message format extended; legacy `"Free slot starts:"` prefix
  preserved.** Prompt templates that pattern-match on the literal string
  `"Free slot starts:"` keep working — that token is still the opening
  prefix of the message. The string is now followed by additional
  duration/timezone guidance the LLM can use. If your prompt logic parses
  the *entire* message rather than just matching the prefix, review the
  new format documented in `docs/Google-calendar-tool.md` under
  `get_free_slots response shape`.
- **`create_event` success message extended; `"Event created."` prefix
  preserved.** The new message starts with `"Event created with id 'XYZ'. ..."`.
  Templates matching on `"Event created"` substring keep working; templates
  matching the exact full string `"Event created."` should switch to a
  prefix or substring match.
- **New response fields are purely additive.** `slots_with_end`,
  `slot_duration_minutes`, `calendar_timezone`, `availability_mode`,
  `total_slots_available`, `slots_truncated`, `event_id` (alias of `id` on
  create_event), `error_code` on error responses — none of these break
  existing consumers.
- **Schema description rewrites are LLM-visible only.** The model re-reads
  the schema each session, so changes take effect on the next call without
  any operator action. The biggest behavioral change here is `free_prefix`'s
  description telling the model not to auto-pass it; well-behaved LLMs
  comply, and the operator-blank-override defends against ones that don't.
- **Typed `GoogleCalendarApiError` is internal.** API failures that used to
  silently return `[]` now propagate as a typed exception caught and
  surfaced as structured errors to the LLM. No change to the public
  response shape; just makes runtime failures (revoked SA share, expired
  DWD token) distinguishable from genuine business-empty results in logs.

If you're upgrading and want to keep maximum back-compat without thinking
about any of the above, set the following in `tools.google_calendar`:

```yaml
tools:
  google_calendar:
    free_prefix: Open                  # keep title-prefix mode
    busy_prefix: Busy                  # keep busy-block scanning
    min_slot_duration_minutes: 15      # restore pre-PR slot grid
    max_slots_returned: 0              # disable slot cap (return all)
    max_event_duration_minutes: 0      # disable duration cap
```

That config produces exact pre-PR behavior except for the `event_id`-in-message
nudge, which is non-breaking.

### Planned

- Additional provider integrations
- Enhanced monitoring features

## [6.4.1] - 2026-04-09

### Added

- **CPU-Only Latency Optimization — Streaming LLM→TTS Overlap (#301)**: Reduces perceived response latency from 3-10s to sub-2s on pipeline configurations by overlapping LLM token generation with per-sentence TTS synthesis. Instead of waiting for the full LLM response before starting TTS, tokens are streamed and split at sentence boundaries (`.!?`), with each sentence synthesized and played immediately. Includes multi-chunk TTS protocol extension (`utterance_id`, `chunk_index`, `is_final` metadata fields — backward compatible), `supports_streaming` capability flag on LLM adapters (currently OpenAI-compatible only), and per-call tool state isolation for concurrent streaming sessions. Tested and validated on voiprnd with Google Live, Deepgram, OpenAI Realtime, and Local Hybrid (Qwen3-30B + Piper) pipelines.
- **Pipeline Filler Audio**: Play a brief acknowledgment phrase (e.g. "One moment please.") via the pipeline's TTS adapter immediately when a user turn is detected, before LLM inference starts. Provides instant perceived responsiveness. Filler uses the same TTS voice as real responses (Piper/Kokoro/etc.), not eSpeak. Configurable via `streaming.pipeline_filler_enabled` and `streaming.pipeline_filler_phrases` in `ai-agent.yaml`. Admin UI toggle on Streaming page.
- **Direct PCM→µ-law Conversion**: `pcm16_to_ulaw_8k()` static method in `AudioProcessor` bypasses WAV file roundtrip in all 5 TTS backends (Piper, Kokoro, MeloTTS, Silero, Matcha). Saves 10-50ms per TTS call by eliminating disk I/O.
- **eSpeak NG Backend**: New `EspeakNGBackend` class in `tts_backends.py` for ultra-fast filler phrase synthesis. Uses `espeak-ng --stdout` with in-memory WAV parsing (no temp files, no sox subprocess). Falls back gracefully when eSpeak is unavailable.
- **TTS Phrase Cache**: Optional in-memory cache for repeated short phrases (greetings, confirmations). LRU eviction at 256 entries, cache key includes backend + model path + voice/speaker params. Cleared on `reload_models()`. Enable via `LOCAL_TTS_PHRASE_CACHE_ENABLED=true` env var.
- **Qwen 2.5-1.5B Instruct as Recommended CPU LLM**: New model catalog entry (`qwen25_1_5b`, 940MB Q4_K_M). Achieves ~15-30 tok/s on CPU vs Phi-3's ~0.8 tok/s. Reliable `hangup_call` tool execution via heuristic parsing. ChatML format. Setup Wizard auto-recommends for CPU-only deployments with "⚡ CPU Recommended" badge. Default LLM path updated in `config.py`. `model_setup.sh` updated for light/medium CPU tiers (Phi-3 and TinyLlama kept as fallbacks).
- **LLM Streaming in Local AI Server**: `process_llm_chat_streaming()` async generator yields tokens from `llama-cpp-python`'s `create_chat_completion(stream=True)` via asyncio.Queue + thread executor. Idle timeout prevents `_llm_lock` from being held indefinitely. Used by `_process_full_pipeline_streaming()` for sentence-by-sentence TTS in full mode.
- **OpenAI LLM Adapter Streaming**: `generate_stream()` on `OpenAILLMAdapter` streams tokens via SSE with tool call accumulation from `delta.tool_calls`. Falls back to non-streaming for realtime transport mode.
- **Admin UI Latency Settings**: New "Latency Optimization" section on Streaming page with toggles for pipeline streaming overlap, pipeline filler audio, and filler phrase configuration. Max latency display added to Call History detail view.

### Fixed

- **Barge-in config regression**: Barge-in thresholds were accidentally hardened globally (`energy_threshold` 1000→3000, `initial_protection_ms` 200→1500, etc.) affecting all providers. Reverted to responsive pre-branch values.
- **Config defaults for host networking**: Reverted `advertise_host: ai_engine` and `ws_url: ws://local_ai_server:8765` back to `127.0.0.1` / `${LOCAL_WS_URL:-ws://127.0.0.1:8765}`. Docker service names only resolve in bridge networking; host networking (the default) requires `127.0.0.1`. This caused "Allocation failed" on AudioSocket originate for all users on host networking.
- **Filler audio slot conflict**: Filler audio occupied the streaming playback slot, blocking the real LLM→TTS streaming session. Fixed by calling `stop_streaming_playback` after filler completes, with `tts_ended_ts` backdated to avoid the post-TTS echo protection dead zone.
- **Tool calls lost during streaming**: When the LLM returned both text and tool calls (e.g. farewell + `hangup_call`), `generate_stream()` consumed the text but tool call deltas were silently dropped. Agent would say goodbye but never hang up. Fixed by accumulating `delta.tool_calls` from SSE chunks per-call and executing after playback.
- **Streaming capability detection**: `hasattr(adapter, "generate_stream")` was always true because the base `LLMComponent` defines a default. Replaced with `supports_streaming` class attribute. Non-streaming adapters (local_llm, ollama) now correctly use the serial path.
- **TTS phrase cache non-functional UI toggle**: The StreamingPage toggle wrote to `config.local_ai_server.*` in YAML, but `local_ai_server` reads from `LOCAL_TTS_PHRASE_CACHE` env var. Removed broken toggle (setting managed via `.env`).
- **pcm16_to_ulaw_8k fallback data corruption**: If `audioop.ratecv` succeeded but `lin2ulaw` failed, the fallback WAV wrapper used the already-resampled data with the original sample rate. Now preserves original PCM data for fallback.

### Improved

- **Preflight hardening**: 8 gaps addressed:
  - CRITICAL: GPU nvidia-container-toolkit install now gated behind `--apply-fixes` (previously ran `apt-get install` + `systemctl restart docker` unconditionally, killing running containers on re-run)
  - Docker Buildx missing now detected as `log_fail` with auto-fix command (was silently skipped — root cause of "Docker Compose requires buildx plugin" errors)
  - Buildx version regex uses portable `grep -oE` instead of GNU-only `grep -oP`
  - Port checks expanded: 3003 (Admin UI), 8090 (AudioSocket), 15000 (Health), 18080 (ExternalMedia RTP)
  - System resource checks: RAM (4GB fail / 8GB warn), disk space (10GB warning on models mount)
  - Network connectivity check for huggingface.co before model downloads
  - `HOST_PROJECT_ROOT` validated and auto-seeded in `.env` for Admin UI container management
  - GPU passthrough test cached for 60 minutes via marker file (skips ~200MB CUDA image pull on re-run)
- **Reduced jitter buffer warmup**: `streaming.min_start_ms` from 120ms to 60ms for faster first audio across all providers.
- **Reduced Whisper STT buffer**: 1s to 500ms for faster transcript delivery with Whisper backends.
- **Whisper echo-guard multi-chunk support**: `_arm_whisper_stt_suppression()` stacks chunk durations for streaming responses instead of resetting per-chunk. Barge-in clears suppression immediately via `_clear_whisper_stt_suppression`.
- **Semantic front-loading prompt**: Streaming pipeline appends instruction to begin responses with a brief acknowledgment clause, ensuring the first TTS chunk is meaningful.
- **TTS cache key includes voice/speaker params**: Prevents serving stale audio after voice configuration changes. Cache cleared on `reload_models()`.
- **Whisper first-run model download exceeds startup polling timeout (#299)**: The wizard's server-readiness polling loop used a hardcoded 2-minute timeout for all non-build starts. First-run HuggingFace model downloads (e.g. `distil-large-v3`, `turbo`, `large-v3`) take 3+ minutes on typical connections, causing a false "Polling timed out" error even though the server came up successfully. Directly related to the #297 fix — correcting the turbo model path now causes the download to actually proceed, making this timeout reliably hit. Fix: backend `/api/wizard/local/server-logs` now detects HuggingFace download activity in container logs and returns a `downloading: true` flag; frontend polling loop bumps its ceiling from 2 minutes to 10 minutes on first detection and shows a "⬇️ Downloading model from HuggingFace, please wait…" status message.
- **Sherpa offline transducer crash on startup (#296)**: Wizard never wrote `SHERPA_MODEL_TYPE` to `.env`, so offline transducer models were loaded by the online (streaming) recognizer (`SherpaONNXSTTBackend`). The online recognizer calls `OnlineRecognizer.from_transducer()` against offline model files that lack the `encoder_dims` metadata field, causing an immediate crash and Docker restart loop. Fix: added `model_type` field (`"online"` / `"offline"`) to all `SHERPA_STT_MODELS` catalog entries and updated both wizard code paths (`download_selected_models` and `save_setup_config`) to emit `SHERPA_MODEL_TYPE` alongside `SHERPA_MODEL_PATH`.
- **Whisper Large v3 Turbo STT model init failure (#297)**: `FASTER_WHISPER_STT_MODELS` listed `model_path: "large-v3-turbo"` but `faster-whisper` 1.0.3 (our pinned version) does not recognize `"turbo"` or `"large-v3-turbo"` as valid model size shorthands — turbo support was only added in `faster-whisper` 1.1.0. Fix: changed `model_path` to the HuggingFace repo ID `"deepdml/faster-whisper-large-v3-turbo-ct2"`, which `faster-whisper` 1.0.3 accepts directly (any `owner/repo` string bypasses the model size enum and downloads via `snapshot_download`). Also added `download_root` to persist downloaded models under the bind-mounted volume (`/app/models/stt/faster_whisper_cache`) so they survive container rebuilds.
- **AI briefing always falls back to Basic TTS on non-English deployments (#292)**: Two root causes identified from debug logs. (1) The Local AI Server was running in `LOCAL_AI_MODE=minimal`, causing the LLM handler to return a hardcoded fallback string (`"I'm here to help you. How can I assist you today?"`) that the sanitizer correctly rejected as unusable. (2) Even with a working LLM, the briefing prompt contained no language instruction, so English-language summaries were synthesized by non-English TTS voices (e.g. German Piper), producing garbled audio for the receiving agent. Fix: added `ai_briefing_language` config field (`tools.attended_transfer.ai_briefing_language`); when set, the instruction `"Write the briefing in {language}."` is injected into the LLM prompt. Exposed as a new **Briefing Language** text field in the Admin UI AI Briefing section (shown only when `screening_mode == ai_briefing`). Blank = English (existing behaviour unchanged).
- **Upgrade fails with "No such image: local-ai-server:latest" (#293)**: When upgrading across a release that added or changed `local_ai_server/` source files, the CLI update pipeline marked `local_ai_server` for rebuild via auto file-change detection. Two code paths then tried to start it using `--no-build`, failing immediately on deployments that never built the Local AI image. The `run.sh` rollback path compounded the problem by hardcoding `local_ai_server` in compose-changed targets unconditionally. Fix: (1) compose-changed `--no-build` step now restricts targets to currently-running services only; (2) `rebuildServices` list filtered to running services, matching the existing guard on `restartServices`; (3) `run.sh` rollback path queries running services dynamically instead of hardcoding service names.

## [6.4.0] - 2026-03-28

### Added

- **Attended Transfer Streaming & Screening (#283)**: Advanced attended (warm) transfer system with three screening modes — `basic_tts` (caller ID + context announcement), `ai_briefing` (experimental AI-written conversation summary via Local AI Server LLM), and `caller_recording` (records caller stating name/reason, plays clip to agent). New streaming delivery mode uses ExternalMedia RTP helper to avoid shared storage dependency, with automatic fallback to file playback. Provider-agnostic runtime tool guidance dynamically exposes configured transfer targets and extension inventories to LLM providers. Live Agents UI redesigned with compact flex layout, auto-polling for agent availability, and conditional Admin UI fields for each screening mode. Includes telephony tools surface audit with deprecation plan for legacy paths.
- **Sherpa Offline STT with VAD (#286)**: VAD-gated offline transducer mode for Sherpa-ONNX. Uses Silero VAD model for per-session voice activity detection with configurable thresholds (`SHERPA_VAD_THRESHOLD`, `SHERPA_VAD_MIN_SILENCE_MS`, `SHERPA_VAD_MIN_SPEECH_MS`). Includes preroll padding to avoid clipped utterance prefixes (`SHERPA_OFFLINE_PREROLL_MS`), streaming-vs-offline model auto-detection with validation, and optional debug diagnostics (`SHERPA_OFFLINE_DEBUG_SEGMENTS`). Set `SHERPA_MODEL_TYPE=offline` to enable.
- **T-one STT Backend (#286)**: Native Russian telephony ASR using the T-one streaming CTC pipeline. Supports beam search and greedy decoding with optional kenlm language model. 300ms chunk framing with internal 16→8kHz handling. Requires conditional Docker build: `docker compose build --build-arg INCLUDE_TONE=true`. Contributed by [@octo-patch](https://github.com/octo-patch).
- **Silero TTS Backend (#286)**: Multi-language text-to-speech with native 8kHz telephony output (no resampling needed). Supports 6 languages (ru, en, de, es, fr, ua) with multiple speaker voices (xenia, aidar, baya, kseniya, eugene for Russian). Model variants v3_0_ru and v3_1_ru. Requires conditional Docker build: `docker compose build --build-arg INCLUDE_SILERO=true`. Contributed by [@octo-patch](https://github.com/octo-patch).
- **Fullscreen toggle for UI panels (#278, #280)**: New `FullscreenPanel` reusable component with `Maximize2`/`Minimize2` toggle, portal-based fullscreen overlay at `z-40`, ref-counted body scroll lock, and Escape key support. Applied to Live System Topology (Dashboard), Call Statistics grid, and Call History table with pagination.
- **Per-message conversation timestamps (#277, #280)**: All 12 `conversation_history.append()` sites in engine now include `time.time()` epoch seconds via `_ts_msg()` helper. Frontend Call Log UI displays human-readable timestamps with epoch-to-millisecond coercion. Added `_sanitize_for_llm()` to strip non-standard keys before sending to LLM adapters, preventing 400/422 rejections on strict OpenAI-compatible providers.

### Fixed

- **HTTP tool output variable array extraction (#281, #282)**: JSONPath wildcards like `records[*].fields.name` now correctly return arrays instead of empty strings. Extracted duplicated `_extract_path` logic into shared `path_utils.extract_path()` with support for `[*]` wildcards, bare `[0]`/`[*]` on root arrays, hyphenated field names (e.g. `line-items[*].sku`), and explicit null-vs-missing semantics. Array/dict results are now JSON-serialized via `json.dumps` instead of Python `str()`. Added `"data"` to sanitizer `keep_keys` so extracted variables reach OpenAI/Deepgram providers, with progressive byte-cap enforcement (drop `result` → `data` → binary-search trim `message`). Fixed `_build_result_message` dropping falsy scalars (`0`, `False`).
- **Silero TTS initialization (#286)**: Fixed torch.hub trust prompt blocking startup, synthetic dropdown value leaking into model path, status path mismatch with dropdown format, and hot-switch backend allowlist.
- **Sherpa offline VAD use-after-free (#286)**: Fixed crash where VAD segment samples were referenced after `vad.pop()` freed the buffer — now copies samples before pop.
- **T-one server numpy import (#286)**: Fixed numpy import compatibility in T-one backend initialization.
- **Trivy CI action**: Updated `aquasecurity/trivy-action` from non-existent `0.33.1` tag to `0.35.0`.

### Improved

- **Attended transfer tool descriptions**: Refreshed tool catalog transfer descriptions for clarity. Extension status checks restricted to configured targets for safety. Explicit target support added to live agent transfer.
- **Admin UI Live Agents**: Compact layout with actions moved to first row. Dynamic auto-polling for agent availability. Conditional display of hangup expert settings when disabled. Fixed in-call HTTP tool discovery.
- **Docker conditional builds**: New `INCLUDE_TONE` and `INCLUDE_SILERO` build args for optional backend inclusion without bloating default image size. Silero models pinned to v5.5 tag for reproducible builds.
- **Sherpa offline tuning knobs**: Documented optimal VAD parameters for telephony use cases in `docs/LOCAL_ONLY_SETUP.md`.

## [6.3.2] - 2026-03-12

### Added

- **Microsoft Azure Speech Service STT & TTS**: Full modular pipeline support with three adapters — `AzureSTTFastAdapter` (REST batch transcription), `AzureSTTRealtimeAdapter` (WebSocket streaming with VAD), and `AzureTTSAdapter` (SSML synthesis with streaming and non-streaming modes). Includes Admin UI forms, quick-add templates, security key injection, A-law/μ-law passthrough, and validated config in `ai-agent.yaml`. Contributed by [@egorky](https://github.com/egorky).
- **MiniMax LLM Pipeline Adapter**: New LLM provider supporting MiniMax M2.7 models (latest flagship with enhanced reasoning and coding) via OpenAI-compatible API. Includes tool-calling support, Admin UI integration, and full test suite. Contributed by [@octo-patch](https://github.com/octo-patch).
- **Call Recording Playback**: Play back Asterisk/FreePBX call recordings directly from the Call Details modal in the Admin UI. Recordings are auto-matched by channel unique ID from the monitor directory (`YYYY/MM/DD/` layout). Includes play/pause controls, seek bar, time display, filename, and file size. Empty WAV files (header-only) are shown as "no audio captured". Configurable via `ASTERISK_RECORDING_PATH` env var.
- **Google Calendar delete()**: Full delete event implementation with timezone handling fixes and code quality improvements. Contributed by [@gcsuri](https://github.com/gcsuri).

### Fixed

- **OpenAI Realtime farewell timeout**: Cancel farewell timeout before emitting HangupReady to prevent race condition on call termination.
- **Greeting protection duration**: Increased to 5000ms for more reliable greeting playback on slower connections.
- **Local AI setup wizard**: Show "Setting Up Local AI Server" until server is actually ready; improved build log filtering for progress tracking.
- **NVIDIA GPU setup**: Auto-install nvidia-container-toolkit and improved wizard progress tracking.

### Security

- **Azure SSRF prevention**: Shared `validate_azure_region()` regex validator applied across Pydantic config models, runtime URL builders, and admin API endpoint.
- **PII logging discipline**: Removed transcript/text preview strings from all log statements across engine, Azure, and OpenAI adapters — logs now contain metadata only (length, role, flags).
- **Azure key injection**: Type-based detection (`cfg_type == "azure"`) for custom-named Azure providers, not just name-prefix matching.
- **Input validation hardening**: LLM aggregation thresholds clamped with try/except and min=1 guards in both Python backend and React frontend.

### Improved

- **Azure STT bounded pre-speech buffer**: Audio buffer only accumulates when speech is detected or speaking is active, preventing unbounded memory growth during long silences.
- **Azure VAD timeout propagation**: `vad_silence_timeout_ms` and `vad_initial_silence_timeout_ms` now properly passed through `_compose_options`.
- **Azure variant validation**: Constrained to `Literal["realtime", "fast"]` across config model, orchestrator, and Admin UI (select dropdown instead of free text).
- **PEP 563 deferred annotations**: `from __future__ import annotations` in azure.py enables safe optional-dependency type hints when aiohttp is not installed.

## [6.3.1] - 2026-02-23

### Added

- **CLI verification tooling**: `agent check --local/--remote` for Local AI Server + Asterisk/Admin UI validation; `agent rca --local` for automated local test report generation and Community Test Matrix submissions.
- **Community Test Matrix**: Added `docs/COMMUNITY_TEST_MATRIX.md` and a GitHub issue template for standardized local AI test result reporting.
- **Admin UI backend enable/rebuild flow**: One-click backend enable with progress tracking for optional Local AI Server backends (e.g., Faster-Whisper, Whisper.cpp, MeloTTS).
- **Local AI Server WS protocol contract**: JSON-schema-based protocol contract + smoke test utilities to stabilize client/server evolution.

### Improved

- **CPU-first onboarding**: Local AI Server defaults to `runtime_mode=minimal` when preflight reports no GPU (`GPU_AVAILABLE=false`) so CPU-only systems start reliably without LLM model files.
- **GPU ergonomics**: GPU layer auto-detection for `LOCAL_LLM_GPU_LAYERS=-1`, preflight warnings for GPU-detected-but-CPU-configured LLM runs, and GPU compose overlay improvements for out-of-the-box backend switching.
- **Model lifecycle UX**: Expanded model catalog metadata, clearer rebuild requirements, and improved model switching + status reflection (including Kroko embedded inference and Kokoro settings alignment).

### Fixed

- **Local provider audio + barge-in stability**: Robust barge-in protocol handling, improved gating to avoid STT/TTS talk-loops, and stabilized timing/latency tracking for local calls.
- **Tool-call parsing robustness**: Hardened local tool-call extraction against malformed wrappers/markdown/control-token leaks; improved clean-text extraction to prevent tool syntax from reaching TTS.
- **Hangup correctness**: Added/strengthened hangup guardrails for local LLMs to prevent hallucinated end-call tool executions; improved farewell handling to avoid spoken tool chatter.
- **MeloTTS reliability**: Fixed build/runtime pinning, warmup behavior, and upstream install regressions to restore stable container rebuilds.
- **AAVA-200 — Cosmetic UI bug at end of local full setup**: Fixed "No such container" error displayed at completion of the local AI setup wizard flow.
- **AAVA-199 — Transfer tool enabling error on fresh install**: Fixed `TypeError: Cannot read properties of null` when enabling the transfer tool on a fresh installation.
- **AAVA-193 — Setup Wizard local_ai_server start/logs fails**: Fixed compose execution context issue where the wizard's start and log-streaming commands failed due to incorrect working directory.
- **AAVA-195 — Kroko embedded selection when binary unavailable**: Admin UI now gates Kroko embedded mode behind capability detection across Wizard, Env page, and model selectors; added rebuild hints for all optional backends (Faster-Whisper, Whisper.cpp, MeloTTS) and added missing Whisper.cpp backend to Env page STT dropdown.

### Refactored

- **Local AI Server internals**: Consolidated and hardened model loading, status reporting, and model switching paths with degraded-start behavior and operator-visible fallbacks.

### Guardrails

- **Structured local tool gateway**: Allowlist-driven tool execution path with repair/structured-decision fallbacks; explicit blocking of unsafe terminal tools without user intent (especially `hangup_call`).

### Performance

- **LLM startup tuning**: Improved default context sizing on GPU, optional auto-context selection/caching, and startup warmup/latency instrumentation for operator visibility.

### Security

- **Concurrent rebuild race condition**: Fixed TOCTOU race on `_active_rebuild` flag — atomic check-and-set under lock prevents duplicate Docker builds.
- **Safe archive extraction**: Zip and tar `extractall` calls now pass validated member lists to prevent path traversal via crafted archives (zip-slip).
- **GGUF magic-byte validation**: Downloaded `.gguf` model files are validated for the `GGUF` magic header before being accepted; corrupt or non-GGUF files are cleaned up automatically.
- **Active-call guard on model switch**: `/api/local-ai/switch` blocks model switches while AI Engine reports active calls (override via `force_incompatible_apply`); unreachable engine treated as blocked.
- **Path traversal hardening**: All model download paths, voice file names, and custom LLM model paths are sanitized via `_safe_filename` and `_safe_join_under_dir` helpers; strict filename validation rejects directory traversal patterns.

### Docs

- **Local AI onboarding docs refresh**: Updated installation + local-only setup guides, hardware requirements, local profiles, and CLI tools guide; added archived GPU learnings + audit report for GA readiness tracking.

## [6.2.2] - 2026-02-20

### Fixed

- **Vertex AI Credentials Not Found**: Auto-inject `GOOGLE_APPLICATION_CREDENTIALS` env var when the service account JSON file exists at the default mount path (`/app/project/secrets/gcp-service-account.json`). Handles 3 cases: env var unset, env var pointing to missing file (override), and stale pointer with no fallback (unset to prevent ADC crash).
- **Vertex AI ADC Graceful Fallback**: When `use_vertex_ai: true` but ADC fails (e.g. no service account uploaded), the Google Live provider now falls back to Developer API (api_key) mode instead of crashing the call with `DefaultCredentialsError`. Consistent `_vertex_active` instance flag ensures model path, tool responses, and connection URL all use the correct API format after fallback.
- **Secrets Directory Permissions**: `setup_secrets_directory()` in `install.sh` now always fixes ownership to UID 1000 (appuser) with mode 2770, not just on creation. Fixes "Permission denied" when uploading Vertex AI credentials via Admin UI (backend runs as appuser via gosu).
- **False "Apply Changes" for local_ai_server** (AAVA-192 related): Environment page no longer shows restart prompts for containers that aren't running — prevents confusing drift detection when `local_ai_server` is intentionally stopped.
- **AAVA-192 — install.sh Duplicate YAML Keys**: Fallback path in `update_yaml_llm()` no longer blindly appends a duplicate `llm:` block. Uses Python/PyYAML or sed-based in-place update when the block already exists.
- **AAVA-185 — Dashboard Pipeline Variant Display**: Wizard now sets `active_pipeline` and `default_provider` to the variant-specific name (e.g. `local_hybrid_groq`) when Groq LLM is selected. Dashboard topology adds defensive variant matching for backward compatibility.

### Added

- **Secrets Directory in install.sh**: `setup_secrets_directory()` creates `./secrets/` with correct permissions (2770) during installation, aligning with `preflight.sh`.
- **COMPOSE_PROJECT_NAME Auto-set**: `install.sh` now ensures `COMPOSE_PROJECT_NAME=asterisk-ai-voice-agent` is set in `.env` for consistency with `preflight.sh`.
- **Auto-upsert GOOGLE_APPLICATION_CREDENTIALS on Upload**: When Vertex AI credentials are uploaded via Admin UI, the env var is automatically added to `.env` for persistence across container recreates.

### Migration from v6.2.1

1. **No breaking changes.** All fixes are backward compatible.
2. **Vertex AI users**: Credentials will be auto-detected on next container restart — no manual `.env` editing needed.
3. **Docker rebuild required**: Run `docker compose up -d --build --force-recreate` to pick up all fixes.

## [6.2.1] - 2026-02-20

### Added

- **Google Vertex AI Live API Support**: Enterprise-grade authentication for Google Live API using GCP service accounts. Switch between Developer API (API key) and Vertex AI (OAuth2) modes via Admin UI toggle. Includes credential upload/verify/delete endpoints, environment injection, and preflight secrets directory validation ([PR #235](https://github.com/hkjarral/Asterisk-AI-Voice-Agent/pull/235)).
- **Admin UI Vertex AI Configuration**: New Vertex AI section in Google Live provider settings with project/location selectors, credential upload widget, and real-time verification status.
- **Preflight Secrets Directory Check**: `preflight.sh` now validates and auto-creates `./secrets/` with correct ownership and permissions (2770) for service account JSON files.
- **Golden Baseline Config**: `config/ai-agent.golden-google-live.yaml` updated with Vertex AI configuration examples.

### Changed

- **Google Live Provider**: Dual-mode endpoint construction — Vertex AI uses `{location}-aiplatform.googleapis.com` with OAuth2 bearer tokens; Developer API unchanged.
- **Tool Response Format**: Removed `id` field from `functionResponses` when using Vertex AI (not supported by Vertex API).

### Fixed

- **Async Blocking Call**: `credentials.refresh()` now runs in thread pool to avoid blocking asyncio event loop.
- **Exception Leaking**: Vertex AI endpoints no longer expose internal error details to clients.
- **Null Filename Check**: `upload_vertex_credentials` validates `file.filename` before use.

### Documentation

- Milestone 25: Google Vertex AI Live API Support (`docs/contributing/milestones/milestone-25-google-vertex.md`)

### Migration from v6.2.0

1. **No breaking changes.** Vertex AI is opt-in; existing API key mode works unchanged.
2. **Vertex AI users**: Upload service account JSON via Admin UI → Google Live → Vertex AI Configuration.
3. **Docker rebuild required**: Run `docker compose up -d --build --force-recreate` for secrets volume mount.

## [6.2.0] - 2026-02-15

### Added

- **NumPy Audio Resampler**: Replaced legacy `audioop.ratecv` with NumPy linear interpolation at all 19 call sites, eliminating audio crackling artifacts. Community contribution by [@turgutguvercin](https://github.com/turgutguvercin) ([PR #204](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/204)).
- **Google Native Audio Latest Model**: Support for `gemini-2.5-flash-native-audio-latest` — Google's audio-native model with true audio understanding, tuned defaults for telephony use cases.
- **Google Live VAD Tuning**: `realtimeInputConfig` support for short utterance detection; configurable via Admin UI advanced settings.
- **Google Live Keepalive Expert Knobs**: Smoother config updates and WebSocket keepalive tuning for long-running sessions.
- **Google Live Input Gain Normalization**: Provider-level input gain for consistent audio levels across telephony trunks.
- **Admin UI Tool Catalog**: Read-only page listing all available built-in and MCP tools with descriptions and parameter schemas (PR #211).
- **Admin UI Google Live Settings**: VAD tuning and hangup fallback tooltips exposed as advanced provider settings.
- **Agent CLI `check --fix`**: Auto-repair common configuration issues with minimal production baseline config for recovery; hardened restore logic (PR #210).
- **Telnyx AI Inference LLM**: New modular pipeline provider `telnyx_llm` using OpenAI-compatible Chat Completions via Telnyx AI Inference. Access 53+ models (GPT-4o, Claude, Llama, Mistral) with a single `TELNYX_API_KEY`. Includes golden baseline config, Admin UI provider form, and setup guide. Community contribution by Abhishek @ Telnyx ([PR #219](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/219)).
- **Preflight `--force`**: Bypass unsupported OS check for exotic distributions.

### Changed

- **Google Live Farewell Handling**: Settled on farewell-play-out design (removed experimental auto-reconnect on 1008 disconnect); neutralized tool response to prevent duplicate farewells.
- **Google Live TTS Gating**: Per-segment re-arm so silence replaces echo on every turn; enabled on AudioSocket transport.
- **Call Ending Prompts**: Tightened prompts to prevent verbal farewell before `hangup_call` tool invocation across all providers.
- **Transparent Model Name Flow**: Removed silent fallback/remapping for Google Live model names; aligned names across UI and wizard.
- **Demo Contexts Restored**: All 11 demo contexts from v6.0.0 baseline restored.

### Fixed

- **Audio Crackling**: NumPy resampler fixes crackling caused by `audioop.ratecv` discontinuities ([PR #204](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/204), [@turgutguvercin](https://github.com/turgutguvercin)).
- **Call Termination Hardening**: 13 fixes across providers, engine, and AudioSocket for reliable call endings and proper cleanup.
- **Google Live Duplicate Farewell**: 6+ iterations eliminating race conditions between tool-ack `turnComplete`, forced farewell, and model post-hangup speech.
- **Google Live Premature Hangup**: Fixed hangup firing on tool-acknowledgment `turnComplete` before farewell audio finishes playing.
- **Google Live Model Names**: Transparent model name flow — removed silent fallback/remapping; aligned names across UI and wizard.
- **Pipeline Call History**: Tool calls now recorded in session so they appear in Admin UI Call History.
- **Provider Topology Accuracy**: Clear stale `provider_name` on pipeline calls so UI topology is accurate.
- **Agent CLI Conflict Markers**: Reduced conflict-marker false positives in `agent check`.
- **Agent CLI Wizard Logger**: Removed invalid logger kwargs.
- **Agent CLI Restore Safety**: Hardened `check --fix` restore to avoid partial writes.
- **Admin UI Tool Catalog**: Removed unreachable except in tool catalog (PR #212).

### Security

- **CodeQL SSRF Fix**: Google API key now passed as params instead of URL path to prevent SSRF (CodeQL alert).

### Documentation

- Telnyx AI Inference Provider Setup Guide (`docs/Provider-Telnyx-Setup.md`)
- Milestones 23 (NAT) and 24 (Phase Tools) added to milestone history
- Complete documentation, roadmap, and community alignment overhaul
- Roadmap and Milestone History links added to main README hero nav bar

### Migration from v6.1.1

1. **No breaking changes.** All new features are additive or opt-in.
2. Existing `config/ai-agent.yaml` continues to work unchanged.
3. **Docker rebuild required**: Run `docker compose up -d --build --force-recreate` for all containers.
4. **Telnyx users**: Add `TELNYX_API_KEY` to `.env` and configure `telnyx_hybrid` pipeline. See `docs/Provider-Telnyx-Setup.md`.
5. **Google Live users**: Default model updated to `gemini-2.5-flash-native-audio-latest`. No action needed unless you pinned a specific model.

## [6.1.1] - 2026-02-09

### Added

- **Operator Config Override (`ai-agent.local.yaml`)**: Operator customizations are now stored in `config/ai-agent.local.yaml` (git-ignored), deep-merged on top of the base `config/ai-agent.yaml` at startup. All Admin UI saves, CLI wizard writes, and `agent setup` output target the local file, so upstream `git pull` never conflicts with operator config. Local overrides can delete base keys by setting them to `null`.
- **Graceful Stash Pop Recovery**: `agent update` now automatically recovers from `git stash pop` merge conflicts by resetting the working tree, dropping the failed stash, and restoring operator config (`.env`, `ai-agent.yaml`, `ai-agent.local.yaml`, `users.json`, `contexts/`) from the pre-update backup.
- **Live Agent Transfer Tool**: Explicit `live_agent_transfer` tool with ARI-based extension status checks, auto-derived internal extension keys, and fallback routing to configured live-agent destinations.
- **ARI Extension Status API**: Admin UI endpoint to query Asterisk device/endpoint state for live agent availability before transferring.
- **ViciDial Outbound Dialer Compatibility**: Configurable `AAVA_OUTBOUND_DIAL_CONTEXT`, `AAVA_OUTBOUND_DIAL_PREFIX`, `AAVA_OUTBOUND_CHANNEL_TECH`, and `AAVA_OUTBOUND_PBX_TYPE` (`freepbx`/`vicidial`/`generic`) for outbound campaign origination.
- **GPU Host/Runtime Indicators**: Runtime GPU probe details in local AI server status with CUDA guard for STT/TTS backend selection and CPU fallback when GPU is unavailable.
- **GPU-Aware Compatibility Checks**: Force rebuild flow for incompatible runtime/device combinations with `force_incompatible_apply` flag for intentional overrides.
- **Local-Hybrid Wizard Persistence**: Setup wizard correctly persists `local_hybrid` pipeline, local STT/TTS backend selections, and model mappings through env and YAML config.
- **Asterisk Config Discovery (Admin UI)**: New **System → Asterisk** page with live ARI connection status, required module checklist, configuration audit from preflight, and guided fix snippets. Dashboard pill shows Asterisk connection state (green/red) with click-through. Supports both local and remote Asterisk deployments.
- **Preflight Asterisk Config Audit**: `preflight.sh` now audits `ari.conf`, `http.conf`, `extensions_custom.conf`, and 4 key Asterisk modules (`app_audiosocket`, `res_ari`, `res_stasis`, `chan_pjsip`), writing results to `data/asterisk_status.json` for the Admin UI.

### Changed

- **Tool Name Canonicalization**: `transfer` is now an alias for `blind_transfer`. `live_agent` and `transfer_to_live_agent` are aliases for `live_agent_transfer`. Tool allowlisting uses `canonicalize_tool_name()` for alias-aware matching across contexts.
- **Admin UI Live Agent Section**: Status pills with real-time ARI checks, rebalanced row columns, destination override hidden behind Advanced toggle, internal extensions labeled as live agents.
- **Admin UI Docker Compose GPU Overlay**: `start`/`recreate`/`rebuild` actions for `local_ai_server` now include `docker-compose.gpu.yml` when `GPU_AVAILABLE=true`.

### Fixed

- **`blind_transfer` Destination Resolution**: Fixed numeric target resolution and cross-provider naming (`transfer` vs `blind_transfer`) in tool allowlists.
- **`live_agent_transfer` Fallback Routing**: Prevents mapping to non-live-agent destinations; falls back to explicit live-agent config or internal extensions.
- **Streaming `provider_grace_ms` Cap**: Reverted then re-fixed the 60ms hardcoded cap on `provider_grace_ms` that degraded streaming latency.
- **`check_extension_status` Opt-In**: Made the extension status tool opt-in; removed hardcoded transfer key examples from tool registry.
- **Admin UI Log Troubleshooting**: Exclude per-frame audio noise from log views; add milestone tracking markers.
- **Admin UI System API Indentation**: Fixed YAML indentation in system config API responses.
- **Environment Drift Detection**: Ignore compose-injected `HEALTH_BIND_HOST` (only track `HEALTH_CHECK_*` prefix) to prevent perpetual "pending restart" drift in Env UI.
- **Docker Image Metadata**: Handle missing Docker image metadata in containers API (`ImageNotFound` after prune/rebuild) without failing the endpoint.
- **GPU Compose Overlay Preservation**: Preserve GPU compose overlay for `local_ai_server` UI actions (start, recreate, rebuild) so GPU device requests are not silently dropped.
- **EnvPage GPU-Aware CUDA Options**: CUDA device option for Faster-Whisper and MeloTTS only shown when `GPU_AVAILABLE=true`.

### Documentation

- ViciDial Integration Guide (`docs/Vicidial-Setup.md`)
- Fixed `transfer_call` references to canonical `transfer` / `blind_transfer` in ElevenLabs milestone docs
- Updated 9 docs for `ai-agent.local.yaml` config override system and stash pop recovery procedures

### Migration from v6.0.0

1. **No breaking changes.** All new features are additive or opt-in.
2. Existing `config/ai-agent.yaml` continues to work unchanged. The new `ai-agent.local.yaml` is optional.
3. **Docker rebuild required**: Run `docker compose up -d --build --force-recreate` for all containers.
4. **ViciDial users**: Set `AAVA_OUTBOUND_PBX_TYPE=vicidial` in `.env` and configure dial context/prefix as needed.

## [6.0.0] - 2026-02-07

### ⚠️ Breaking Changes

- **OpenAI Realtime API version default changed to GA**: The default `api_version` is now `ga` (was `beta`). GA uses a nested audio schema (`audio.input.format` / `audio.output.format` with MIME types) instead of flat fields. Set `api_version: beta` explicitly to keep the old behavior.
- **Email template autoescaping enabled**: `template_renderer.py` now uses `autoescape=True` by default. Custom HTML templates that rely on unescaped variable output may need to use Jinja2's `| safe` filter for intentionally raw HTML variables.

### Added

- **OpenAI Realtime GA API Support**: Full Beta-to-GA migration with `api_version` toggle (`ga` / `beta`). GA mode uses nested `audio.input.format` / `audio.output.format` with MIME types (`audio/pcm`, `audio/pcmu`, `audio/pcma`), `turn_detection` under `audio.input`, and `output_modalities` instead of `modalities`. Production-validated with `gpt-4o-realtime-preview-2024-12-17`.
- **OpenAI Realtime `project_id`**: New config field and UI input for OpenAI project tracking via the `OpenAI-Project` header.
- **OpenAI Realtime Voice Expansion**: 10 voices with gender labels (alloy, ash, ballad, cedar, coral, echo, marin, sage, shimmer, verse). Removed unsupported voices (nova, fable, onyx).
- **Email System Overhaul**: New SMTP client (`smtp_client.py`) with rate limiting and deduplication, email dispatcher with provider abstraction (Resend / SMTP / auto-detect), HTML template engine with Jinja2 sandboxed rendering, per-context `from_email` / `admin_email` overrides, subject prefix, `call_outcome` and `hangup_initiator` template variables.
- **Email Template Editor**: Admin UI modal for editing HTML email templates with defaults, preview, and per-tool configuration.
- **SMTP Test Email**: Admin UI button to send a test email using current SMTP settings before saving.
- **Google Live Hangup Fallback Watchdog**: Tunable timeout-based fallback for calls where Google Live does not emit `turnComplete`. Four new config fields: `hangup_fallback_audio_idle_sec`, `hangup_fallback_min_armed_sec`, `hangup_fallback_no_audio_timeout_sec`, `hangup_fallback_turn_complete_timeout_sec`.
- **Google Live `toolConfig`**: Explicit tool configuration in setup message; fixed empty `required` arrays that caused 1008 disconnects.
- **NAT / Advertise Host (Milestone 23)**: `AUDIOSOCKET_ADVERTISE_HOST` and `EXTERNAL_MEDIA_ADVERTISE_HOST` environment variables for split-horizon / NAT deployments where the advertised address differs from the bind address.
- **GPU Acceleration Path**: `docker-compose.gpu.yml` overlay, `Dockerfile.gpu` with CUDA wheel build for llama-cpp-python, preflight GPU detection (`GPU_AVAILABLE` env var), and gated GPU layer configuration.
- **Dashboard Live System Topology**: Clickable topology nodes navigate to settings pages (Providers → `/providers`, Pipelines → `/pipelines`, Models → `/models`, Asterisk/AI Engine → `/env`). Active model cards, pipeline path highlighting, platform info bar, compact resource strip.
- **Admin UI Modernization**: Modern confirm dialogs (replaced all `alert()` / `confirm()`), toast notifications, `AlertDialog` component, SVG T-junction arrows, hover transitions, loading spinners.
- **EnvPage Refactor**: Tab-based UI (AI Engine / Local AI / System) with comprehensive variable coverage, Docker Build Settings section for `INCLUDE_*` build-time flags.
- **Help Section**: In-app documentation viewer with terminal-style rendering.
- **Models Page Redesign**: Stacked full-width layout with active model cards showing real-time usage during calls.
- **Env Drift Detection**: "Apply Changes" now detects `.env` drift vs running containers and recomputes the apply plan. SMTP/Resend env changes correctly trigger `ai_engine` restart.

### Changed

- **Hangup Tool Simplified (v5.0 design)**: Removed transcript-offer guardrails from `hangup_call` tool. The AI now manages transcript offers via system prompt instead of tool-level blocking. Simpler, fewer race conditions.
- **UI `downstream_mode` options**: Replaced invalid `burst` option with valid `file` option to match backend schema.
- **UI `response_modalities` serialization**: Now serializes as `List[str]` (e.g., `["audio"]`) instead of a comma-separated string.

### Fixed

- **Google Live Hangup Before `turnComplete`**: Fixed race where hangup could fire before the provider emitted `turnComplete`, causing stuck calls.
- **Google Live Model Normalization**: Hardened model name normalization and provider options to prevent 1008 errors from malformed setup messages.
- **OpenAI Realtime GA Schema Stabilization**: 15+ iterative fixes for GA session.update format — MIME types, nested format objects, rate fields, turn_detection placement, delta type handling, output format enforcement.
- **OpenAI Realtime GA `response.create`**: Removed `output_modalities` and `input` array from GA response.create (rejected by API).
- **OpenAI Realtime GA `delta` Handling**: Fixed crash where `response.output_audio.delta` sends `delta` as a base64 string, not a dict.
- **Email Template Save**: Fixed template persistence and `call_outcome` variable availability.
- **Request Transcript Email**: Fixed issue where `request_transcript` used the last email address instead of the one from the current request.
- **UI No-Op Knobs Removed**: Removed `create_response` checkbox from OpenAI Realtime form (GA hardcodes `true`), removed `continuous_input` checkbox from Google Live form (no backend field).
- **Test Alignment**: OpenAI Realtime provider test updated for GA payload shape; hangup tool tests aligned with v5.0 simplified design.

### Security

- **Email Template Autoescaping**: `SandboxedEnvironment(autoescape=True)` prevents HTML injection from user-controlled template variables (e.g., caller speech transcripts). Pre-escaped keys (`transcript_html`, `transcript`) use `Markup()` to avoid double-escaping.

### Migration from v5.3.1

1. **OpenAI Realtime users**: If you were using the default `api_version` (previously `beta`), the new default is `ga`. To keep beta behavior, explicitly set `providers.openai_realtime.api_version: beta` in your YAML config.
2. **Email users**: SMTP support is new. Existing Resend-only setups continue to work unchanged. To use SMTP, add `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD` to your `.env`.
3. **Docker rebuild required**: Run `docker compose up -d --build --force-recreate` for all containers.
4. **Run preflight**: Execute `./preflight.sh` to detect GPU availability and validate system state.

## [5.3.1] - 2026-02-01

### Added

- **Deepgram Language Configuration**: Voice Agent language is now configurable via Admin UI and YAML (`agent_language` field). Supports 30+ languages including English variants, Spanish, French, German, Japanese, Chinese, and more.
- **Phase Tools (Milestone 24)**: Pre-call HTTP lookups (enrichment), in-call HTTP tools (AI-invoked during conversation), and post-call webhooks (fire-and-forget automation).
- **HTTP Tool Debug Trace Logs**: When `LOG_LEVEL=debug`, pre/in/post-call HTTP tools emit `[HTTP_TOOL_TRACE]` logs showing the resolved request (URL/headers/body), referenced variables, and a bounded response preview to speed up troubleshooting.
- **Extension Availability Tool (AAVA-53)**: New `check_extension_status` tool to query Asterisk device state (e.g., `PJSIP/2765`) so the AI can decide whether to transfer or continue.
- **Hangup Policy Controls**: `hangup_call` now supports a configurable policy (markers and guardrails) via `tools.hangup_call.policy`.
- **Admin UI YAML Error Recovery**: YAML parse errors now show a banner with line/column and the Raw YAML page can still load content for quick fixes.
- **Agent CLI RCA Enhancements**: `agent rca [call_id]` support, optional `--llm` forcing, and tool call extraction to improve post-call debugging.

### Fixed

- **RTP Greeting Cutoff on External Trunk Calls**: Fixed issue where greeting audio was cut off on calls from external trunks. Root cause: Asterisk ExternalMedia requires audio to flow through the mixing bridge before it sends RTP. Added "RTP kick" that plays brief silence through the bridge immediately after ExternalMedia setup, triggering RTP flow in ~40-50ms instead of waiting 5-7 seconds for caller audio.
- **Admin UI Setup Wizard (AAVA-164)**: ElevenLabs Agent ID field now auto-populates from `.env` file when re-running the wizard.
- **Admin UI Log Export (AAVA-162)**: Exported debug logs now redact email addresses (`[EMAIL_REDACTED]`) to protect user privacy.
- **Admin UI Environment Changes (AAVA-161)**: "Apply Changes" after modifying `.env` variables now uses `docker compose --force-recreate` instead of container restart, ensuring environment variable changes are actually applied (e.g., `LOG_TO_FILE`, `LOG_FILE_PATH`).
- **In-Call HTTP Tools Config Wiring**: Align tool schema across engine/Admin UI/docs and support context allowlisting of in-call HTTP tools.
- **Admin UI Variable Usability Hint**: HTTP tool editors now highlight variable names that can be referenced elsewhere (e.g., `{patient_id}`), reducing confusion with JSON extraction paths (e.g., `patient.id`).
- **Google Live Transcription Stability**: Reduce duplicate transcript fragments and improve output PCM rate detection from provider mimeType.

### Security

- Admin UI HTTP tool **Test** now blocks localhost/private targets by default (SSRF mitigation); can be overridden for trusted networks via environment variables.

## [5.2.5] - 2026-01-28

### Added

- Updates: publish the `asterisk-ai-voice-agent-updater` image to GHCR on release tags (aligned with other containers).
- Admin UI: Stable/Main/Advanced update targets + render the latest release notes (from `CHANGELOG.md`) after **Check updates**.
- Agent CLI: `agent update` supports semver tag refs like `v5.2.5` (in addition to branches).

### Changed

- Config: fresh installs now default to **AudioSocket** (`audio_transport: audiosocket`).

### Fixed

- Admin UI Updates: prefer pulling the published updater image and fall back to a local build using host networking in restricted DNS/egress environments.

## [5.2.4] - 2026-01-26

### Fixed

- Admin UI: Dashboard no longer performs update checks that can trigger building the updater image; updates are checked only from **System → Updates** on explicit user action.
- Admin UI: Docker Services “Restart” uses Docker SDK restart (avoids compose recreate failures on hosts where repo paths like `/root/...` are not accessible inside the `admin_ui` container).
- Admin UI: compose-based start/recreate/build operations are executed via the detached updater runner to ensure host-path resolution is correct.

## [5.2.3] - 2026-01-26

### Fixed

- Agent CLI: `agent update` no longer runs an unscoped `docker compose up` when Compose files change; it targets only running/impacted services to avoid unintentionally creating optional services (e.g., `local_ai_server`) and failing on systems that never built those images.

## [5.2.2] - 2026-01-26

### Fixed

- Agent CLI: `agent update` now fetches branches using an explicit refspec so `origin/<ref>` is reliably updated (prevents false “Already up to date” results when the remote-tracking branch is stale).

## [5.2.1] - 2026-01-25

### Added

- Admin UI: **System → Updates** page with a GitHub-style flow: **Check updates → choose branch → preview file/container impact → proceed**.
- Admin UI: branch dropdown supports updating to **any remote branch** (useful for testing feature/fix branches via UI).
- Admin UI: **Recent Runs** table (last 10) with job summaries (success/failure, rebuild/restart actions, file count) and recovery helpers.
- Admin UI: one-click **Rollback** for failed update jobs (restores pre-update code + operator config from the backup; rebuilds/restarts only impacted services).
- Admin UI: keep full update logs for both success and failure runs.
- Agent CLI: `agent update` enhancements for UI-driven updates:
  - `--plan` / `--plan-json` to preview actions without applying
  - `--checkout` to allow switching branches when updating to a non-current ref
  - `--include-ui` to include/exclude `admin_ui` rebuild/restart
  - `--backup-id` for stable backups (used by UI jobs)
  - UI-driven updates also refresh the project-local CLI binary at `./.agent/bin/agent`

### Changed

- Updates: “latest version” checks consider **`v*` tags only** and compute status using commit ancestry (handles “local ahead” cleanly).
- Updates: UI-triggered jobs write state under `./.agent/updates/jobs/` and backups under `./.agent/update-backups/<job_id>/`.
- Updater: update/plan execution runs in a **detached updater container** so jobs survive `admin_ui` rebuild/restarts.

### Fixed

- Updates: docker compose operations from inside containers now resolve bind mounts correctly by mounting the repo at the **same absolute host path**.
- Updates: respect non-default Docker socket mounts (e.g., `DOCKER_SOCK`) when starting updater jobs.
- Updates: avoid transient “Update job not found” UI errors immediately after starting a job.

## [5.1.7] - 2026-01-24

### Added

- Engine: provider-agnostic **Upstream Squelch** for continuous-audio providers with native VAD (improves end-of-turn detection in noisy environments).
- Admin UI: new **Upstream Squelch** controls and tooltips under Advanced → VAD.
- Streaming (ExternalMedia RTP): add a short, configurable wait for the remote RTP endpoint during the initial greeting before falling back to file playback (reduces “dead air until caller speaks” on some Asterisk setups).

### Changed

- Config: default `farewell_hangup_delay_sec` is now `5` seconds (provider override still wins when set).
- Prompts: updated OpenAI Realtime demo greeting text.

### Fixed

- Admin UI: auto-detect the media directory group inside the container and add `appuser` to that GID at startup, preventing false “media directory not writable” warnings after host reboots on systems where Asterisk uses a non-default group ID.
- Hangup tool: provider-agnostic transcript gating and contact-confirmation guardrails to prevent premature hangups and repeated transcript prompts.
- OpenAI Realtime: avoid cutting off farewell speech by waiting for `output_audio.done` before emitting `HangupReady`.

## [5.1.6] - 2026-01-20

### Added

- Admin UI Dashboard: show current project version in the **System Ready** card (best-effort detection via `git describe` with fallback to README parsing; supports `AAVA_PROJECT_VERSION` override).

### Changed

- Docs/CLI: align operator-facing version references to `v5.1.6` (avoid hardcoded `v5.0` strings in CLI help/output where possible).
- Agent CLI: default `agent version` string now reports `5.1.6` (still overridable via `-ldflags`).

### Fixed

- Admin UI Setup Wizard: OpenAI Realtime now prompts for the OpenAI API key (no Groq key mix-up) and validates correctly.
- Agent CLI `agent rca`: detect AudioSocket vs ExternalMedia calls and tailor transport diagnostics (avoid AudioSocket-only false positives).
- Admin UI System Ready: report **host** Docker Compose version via container labels (`com.docker.compose.version`) with fallback to container CLI detection when labels aren’t available.
- Admin UI Web Terminal: input text is now legible on dark background (light text).
- Docker builds: pin base OS/runtime to avoid upstream tag drift (`admin_ui`/`ai_engine`: Debian 12 `bookworm` + Python 3.11; `local_ai_server`: Debian 13 `trixie` + Python 3.11 for Kroko compatibility).
- Ollama pipelines: prevent overly-eager `hangup_call` tool calls from ending calls when the caller did not indicate end-of-call intent; support `num_ctx` pass-through and honor `tools_enabled` for tool calling.
- Email transcripts: improve Outlook compatibility by rendering transcript newlines as `<br/>` (HTML-escaped) so caller/AI lines display correctly across clients.

## [5.0.1] - 2026-01-14

### Fixed

- **CLI Command Names**: v5.0.0 binaries were built with old command names; this release includes the updated CLI:
  - `agent check` - Standard diagnostics report (renamed from `agent doctor`)
  - `agent rca` - Post-call root cause analysis (renamed from `agent troubleshoot`)
  - `agent setup` - Interactive setup wizard (renamed from `agent init`)
  - Legacy aliases (`doctor`, `troubleshoot`, `init`, `demo`) remain available as hidden commands for backward compatibility

- **Preflight Script - Remote Asterisk Support** (AAVA-150):
  - New `check_data_permissions()` function runs regardless of Asterisk location
  - Fixes `call_history.db` read-only error for users with remote/containerized Asterisk
  - Detects and fixes root-owned database files that container user cannot write to

- **Preflight Script - Symlink Handling** (AAVA-150):
  - Non-empty directories at `/var/lib/asterisk/sounds/ai-generated` now auto-backed up with `--apply-fixes`
  - Fixes the "ai-generated/ai-generated/" double-path issue
  - Prevents silent symlink creation failures

## [5.0.0] - 2026-01-07

### Added

- Outbound Campaign Dialer (**Alpha**) (Admin UI → Call Scheduling):
  - Campaign scheduler (single-node) with pacing + concurrency controls
  - CSV lead import (skip-existing), lead actions (recycle/reset/ignore/delete)
  - Dialplan-assisted voicemail detection via Asterisk `AMD()` and voicemail drop
  - Optional consent gate (DTMF `1` accept / `2` deny / timeout tracking)
  - Recording library (upload once, reuse across campaigns) + shipped default consent/voicemail prompts
- Groq Speech (STT + TTS) adapters for modular pipeline deployments
- Attended (warm) transfer tool with DTMF acceptance flow
- Preflight hardening and operator guidance (cross-platform checks, docker socket guidance, local-ai “minimal vs full” mode)

### Changed

- Standardized Docker Compose service/container names: `admin_ui`, `ai_engine`, `local_ai_server`
- Container base OS alignment:
  - `admin_ui`: Python 3.11 on Debian 12 (`bookworm`)
  - `ai_engine`: Python 3.11 on Debian 12 (`bookworm`)
  - `local_ai_server`: Python 3.11 on Debian 13 (`trixie`) (intentional for embedded Kroko/glibc compatibility)

### Fixed

- Outbound dialer reliability fixes (caller-id inheritance, outcome tracking, SQLite write/lock edge cases, duplicate side-effects)
- Admin UI stability improvements (tooltips, recording preview UX, safer compose/health behaviors)
- Ollama pipeline robustness (provider config resolution + tool-result handling improvements)

### Docs

- Added `docs/OUTBOUND_CALLING.md` and updated FreePBX + installation docs for v5.0.0

## [4.6.0] - 2025-12-29

### Added

- ARI connectivity enhancements:
  - `ASTERISK_ARI_PORT` support
  - `ASTERISK_ARI_SCHEME` (`http|https`) with `ws://` vs `wss://` alignment
  - `ASTERISK_ARI_SSL_VERIFY` toggle for self-signed or hostname mismatch environments
- Pipeline robustness: invalid pipelines are detected and fall back deterministically instead of silently using placeholder adapters
- Admin UI logging improvements: structured event support and improved Logs viewing UX

### Changed

- Admin UI config management: safer `.env` parsing/writes and clearer apply guidance (“save vs apply” determinism)
- Admin UI health checks: Tier 3/best-effort probe fallbacks with explicit warnings when configured overrides are unreachable
- Admin UI container actions: safer `admin_ui` restart behavior from within the UI
- Compose env semantics: `.env` is authoritative; avoid `${VAR:-default}` fallbacks in compose that prevent UI env changes from taking effect

### Fixed

- Preflight: Debian-family best-effort detection improvements and Debian 12 Docker repo codename fallback (`bookworm`) when `VERSION_CODENAME` is missing
- Admin UI Docker management hardening: restrict compose operations to AAVA services and reduce information exposure in error messages

### Docs

- Upgrade guidance: `v4.6.0 → v5.0.0` checklist in `docs/INSTALLATION.md`
- IPv6 policy: warn/recommend disabling IPv6 for GA stability and document mitigation steps
- Supported platforms: explicit Tier 3 best-effort guidance for openSUSE and Podman

## [4.5.3] - 2025-12-22

### Added

- ExternalMedia RTP hardening: remote endpoint pinning (`external_media.lock_remote_endpoint`) and allowlist support (`external_media.allowed_remote_hosts`)
- Tests for RTP routing/security and Prometheus label cardinality
- Admin UI backend: model switching mappings for `faster_whisper` STT and `melotts` TTS

### Changed

- Default provider now `local_hybrid` (pipeline-first GA default)
- Readiness probe is pipeline-aware when `default_provider` references a pipeline (e.g., `local_hybrid`)
- Prometheus metrics are low-cardinality only (removed per-call labels like `call_id`; per-call detail lives in Call History)

### Fixed

- ExternalMedia RTP SSRC routing: prevent cross-call audio mixing by using authoritative `call_id` in engine callback
- Admin UI HealthWidget rebuild payload: stop mis-parsing model/voice identifiers
- Local provider readiness badge: report “configured” vs “connected” semantics correctly

### Removed

- Legacy bundled Prometheus/Grafana monitoring stack and `monitoring/` assets from the main repo path (Call History-first debugging; bring-your-own monitoring)

### Improved (Onboarding & DX)

- Preflight is now **required** (not recommended) in all documentation
- Admin UI Dockerfile default bind aligned to `0.0.0.0` (matches docker-compose.yml for out-of-box accessibility)
- Prominent ASCII security warning box in `preflight.sh` and `install.sh` post-install output
- Timezone (`TZ`) now configurable via `.env` with `America/Phoenix` default
- README Quick Start includes verification step with health check command
- INSTALLATION.md Path A corrected: preflight required, proper service ordering
- Remote server access (`http://<server-ip>:3003`) now primary instruction alongside localhost

## [4.5.2] - 2025-12-16

### Added

- **Kokoro API mode**: OpenAI-compatible TTS endpoint (`KOKORO_MODE=api`)
- **Kroko Embedded models**: Downloadable from Admin UI Models Page
- **Model hot-swap**: Switch STT/TTS/LLM via WebSocket without container restart
- **MCP tool integration**: External tool framework with Admin UI config
- **Aviation ATIS tool**: Live METAR data from aviationweather.gov

### Changed

- Websockets connection logs moved to DEBUG level
- Local provider auto-reconnects on disconnect (12 min retry)

### Fixed

- Wizard: Kroko embedded detection, Kokoro voice selector alignment
- Compatibility: websockets 15.x, resend 2.x, sherpa-onnx 1.12.19

## [4.5.0] - 2025-12-11

### Fixed - Admin UI Stability 🔧

#### ConfigEditor Critical Fixes (A1-A3, A9)

- **Missing State Hooks**: Added `loading`, `saving`, `error`, `success`, `restartRequired` useState declarations
- **Duplicate Import**: Removed duplicate `AudioSocketConfig` import
- **Provider Type Persistence**: New providers now correctly save their `type` field
- **Provider Name Validation**: Empty provider names are now rejected with error message
- **Unused Code Cleanup**: Removed 15+ unused icon imports, reducing bundle size

#### Save Flow Improvements (A6)

- **Restart Required Banner**: UI now displays amber banner when config changes require engine restart
- **Toast Notifications**: Replaced browser `alert()` with inline dismissible notifications
- **Loading Spinner**: Added visual feedback during config fetch

#### Docker Operations (A4-A5)

- **Dynamic Path Resolution**: Uses `shutil.which()` to find docker-compose instead of hardcoded paths
- **Cleaner Restarts**: Uses `container.restart()` via Docker SDK instead of destructive stop/rm/up flow
- **Fallback Support**: Gracefully falls back to docker-compose if Docker SDK fails

#### Config File Safety (A8, A11, A12)

- **Atomic Writes**: Config and .env files written via temp file + atomic rename (prevents corruption on crash)
- **Backup Rotation**: Only keeps last 5 backups per file (prevents disk exhaustion)
- **Env Validation**: Rejects empty keys, newlines in values, and `=` in keys before writing .env

### Added - Stability Improvements 🛡️

#### Enhanced Timer Logging (L2)

- **Structured Timer Logs**: All timer operations now log with `[TIMER]` prefix for easy filtering
- **Timer Lifecycle Tracking**: Logs show scheduled, executed, and cancelled timer events
- **Pending Timer Count**: `get_pending_timer_count()` method exposes timer queue depth

#### Health Check Improvements (L4)

- **Uptime Tracking**: `/health` endpoint now returns `uptime_seconds`
- **Pending Timers**: Health response includes `pending_timers` count
- **Active Sessions**: Added `active_sessions` field (alias for `active_calls`)
- **Real Conversation Metrics**: `conversation` object now pulls live data from ConversationCoordinator

#### Graceful Shutdown Handler (M4)

- **SIGTERM Handling**: `docker stop` now waits up to 30 seconds for active calls to complete
- **Shutdown Logging**: `[SHUTDOWN]` prefixed logs track graceful shutdown progress
- **Configurable Timeout**: `engine.stop(graceful_timeout=30)` parameter for custom drain time

### Changed

#### Code Cleanup (H1)

- **Removed Legacy Code**: Deleted commented `active_calls` legacy code block from engine.py
- **SessionStore is Single Source**: All session state now uses SessionStore exclusively

## [4.4.3] - 2025-12-10

### Fixed - Admin UI Bug Fixes 🔧

#### Models Page
- **Installed Models Display**: Fixed parsing of nested API response structure
- **Model Delete**: Added `DELETE /api/local-ai/models` endpoint with path mapping
- **Error Messages**: Properly extract and display API error details (not generic "Request failed")

#### Dashboard
- **STT/TTS Dropdowns**: Show individual model names in optgroups instead of counts (e.g., "vosk-model-en" instead of "Vosk (2)")
- **Metrics Display**: Added null guards to prevent "NaN%" when backend is unavailable

#### Providers Page
- **Local Provider Form**: Fixed form visibility for full agent mode local providers
- **Currently Loaded Section**: Added live display of STT/LLM/TTS model status
- **Test Connection - Local**: Now tests actual local_ai_server WebSocket connection and verifies all 3 models are loaded
- **Test Connection - ElevenLabs**: Fixed validation using `/v1/voices` endpoint (was using `/v1/user` which requires special permissions)

#### Health Widget
- **Kroko/Kokoro Mode Detection**: Correctly parses embedded/local mode from health response paths

#### Model Switching
- **Container Restart**: Uses `docker-compose down/up` instead of Docker SDK to properly reload environment variables

### Added - Cross-Platform Support (AAVA-126) 🌍

#### Pre-flight Script (`preflight.sh`)
- **Comprehensive System Checks**: OS detection, Docker version, Compose version, architecture verification
- **Auto-fix Mode**: Run with `--apply-fixes` to automatically resolve fixable issues
- **Multi-distro Support**: Ubuntu, Debian, CentOS, RHEL, Rocky, Alma, Fedora, Sangoma/FreePBX
- **Rootless Docker Detection**: Proper handling for rootless Docker installations
- **SELinux Handling**: Automatic context fix commands for RHEL-family systems
- **Asterisk Detection**: Finds Asterisk config directory and FreePBX installations
- **Port Availability Check**: Verifies Admin UI port (3003) is available
- **Environment Setup**: Creates `.env` from `.env.example` if missing

#### Admin UI Integration
- **System Status Widget**: Dashboard displays preflight check results
- **Platform API**: `GET /api/system/platform` returns system compatibility info
- **Preflight API**: `POST /api/system/preflight` triggers fresh system check

### Added - Developer Experience 🛠️

- **React.lazy Code Splitting**: Heavy pages (Wizard, RawYaml, Terminal, Logs, Models) now lazy-loaded for faster initial bundle
- **ESLint + Prettier**: Added configuration with lint/format/audit npm scripts
- **Frontend README**: Documentation for setup, build, and available scripts

## [4.4.2] - 2025-12-08

### Added - Local AI Server Enhancements 🎯

#### New STT Backends
- **Kroko ASR Integration (AAVA-92)**: High-quality streaming ASR with 12+ languages
  - Hosted API support (`wss://app.kroko.ai`)
  - On-premise server support
  - No hallucination - factual transcripts only
  - Configure via `LOCAL_STT_BACKEND=kroko`
- **Sherpa-ONNX STT (AAVA-95)**: Local streaming ASR using sherpa-onnx
  - Low-latency streaming recognition
  - Multiple model support (Zipformer, etc.)
  - Configure via `LOCAL_STT_BACKEND=sherpa`

#### New TTS Backends
- **Kokoro TTS (AAVA-95)**: High-quality neural TTS
  - Multiple voices: `af_heart`, `af_bella`, `am_michael`
  - Natural prosody and intonation
  - Configure via `LOCAL_TTS_BACKEND=kokoro`
- **ElevenLabs TTS Adapter (AAVA-114)**: Cloud TTS for modular pipelines
  - Factory pattern integration
  - Premium voice quality

#### Model Management System (AAVA-99, 101, 102, 103, 104)
- **Dashboard Quick-Switch**: Change STT/TTS/LLM models directly from dashboard
- **Model Enumeration API**: `GET /api/local-ai/models/available`
- **Model Switch API**: `POST /api/local-ai/models/switch` with hot-reload
- **2-Step UI Flow (AAVA-111)**: "Pending" badge + "Apply & Restart" button
- **Error Handling (AAVA-108)**: Rollback on switch failure

### Added - Admin UI Improvements

- **Pipeline UI Backend Display (AAVA-116)**: Shows active STT/TTS backend for local components
- **Directory Health Card (AAVA-93)**: Dashboard shows media directory permissions
- **Pipeline Orchestrator Logging (AAVA-106)**: Logs active backends on startup
- **YAML Config Sync (AAVA-107)**: Model selection synced to `ai-agent.yaml`

### Added - DevOps & CI

- **Optional Build Args (AAVA-112)**: Exclude unused backends from Docker build
  - `INCLUDE_VOSK`, `INCLUDE_SHERPA`, `INCLUDE_PIPER`, `INCLUDE_KOKORO`, `INCLUDE_LLAMA`
  - Default: all enabled (backward compatible)
  - Reduces image size for specialized deployments
- **CI Image Size Checks (AAVA-113)**: Size budgets in GitHub Actions
  - ai-engine: 1.5GB budget
  - local-ai-server: 4GB budget
- **Enhanced Trivy Scanning (AAVA-113)**: Both images scanned for vulnerabilities
- **Outdated Dependency Reporting**: Warning in CI for outdated packages

### Added - Documentation

- **LOCAL_ONLY_SETUP.md**: Comprehensive guide for fully local deployment
  - Vosk, Sherpa-ONNX, Kroko STT options
  - Piper, Kokoro TTS options
  - Phi-3 LLM configuration
  - Hardware recommendations
- **Docker Build Troubleshooting (AAVA-119)**: DNS resolution, BuildKit issues
  - Solutions for `docker-compose` vs `docker compose`
  - Network configuration guides

### Fixed

- **Local Pipeline Validation (AAVA-118)**: Local components validate against websocket URLs
  - Pipeline no longer disabled on validation failure
  - Fixes "call drops after greeting" for local setups
- **TTS Response Contract (AAVA-105)**: JSON with base64 audio instead of binary frames
- **Docker Image Debloat (AAVA-109, 110)**: Removed unused dependencies
- **Config Validation (AAVA-115)**: Capability/suffix mismatch detection
- **Sherpa-ONNX API Handling**: Handle string return type from `get_result()`
- **Container Restart Logic**: Fixed docker-compose commands in Admin UI

### Changed

- **Wizard Model Detection (AAVA-98)**: Detects Sherpa STT and Kokoro TTS models
- **Status API (AAVA-96)**: Correctly reports kroko/sherpa/kokoro backends
- **Friendly Model Names**: Status shows basename instead of full path

### Technical Details

- **Files Added**: 
  - `docs/LOCAL_ONLY_SETUP.md`
  - `local_ai_server/requirements-base.txt`
- **Files Modified**:
  - `local_ai_server/Dockerfile` (conditional backend installs)
  - `local_ai_server/main.py` (Kroko, Sherpa, Kokoro backends)
  - `.github/workflows/ci.yml` (image size checks)
  - `.github/workflows/trivy.yml` (dual image scanning)
  - `admin_ui/frontend/src/components/config/PipelineForm.tsx`
  - `src/pipelines/base.py`, `src/pipelines/orchestrator.py`

## [4.4.1] - 2025-11-30

### Added - Admin UI v1.0 🎉
- **Web-Based Administration Interface**: Modern React + TypeScript UI replacing CLI setup workflow
  - **Setup Wizard**: Visual provider configuration with API key validation (replaces `agent quickstart`)
  - **Configuration Management**: Full CRUD for providers, pipelines, contexts, and audio profiles
  - **System Dashboard**: Real-time monitoring (CPU, memory, disk usage, container status)
  - **Live Logs**: WebSocket-based log streaming from ai-engine
  - **Raw YAML Editor**: Monaco-based editor with syntax validation
  - **Environment Manager**: Visual editor for `.env` variables
  - **Container Control**: Start/stop/restart containers from UI
- **JWT Authentication System**: Production-ready security
  - Token-based authentication with 24-hour expiry
  - Password hashing (pbkdf2_sha256)
  - Default credentials: admin/admin (must be changed on first login)
  - Change password functionality
  - Auto-created default admin user
  - Optional JWT secret configuration (development default provided)
- **Docker Integration**: Multi-stage build and deployment
  - Single container with frontend + backend
  - Port 3003 (configurable)
  - Volume mounts for config/users.json access
  - Health check endpoint
  - Restart policies
- **Comprehensive Documentation**:
  - `admin_ui/UI_Setup_Guide.md`: Complete setup and troubleshooting guide
  - Docker deployment (recommended)
  - Standalone deployment with daemon mode (nohup, screen, systemd)
  - Production deployment with reverse proxy (Nginx, Traefik)
  - Security best practices and JWT configuration
  - Upgrade path from CLI setup

### Added - Provider System Enhancements
- **Provider Registration System**: Explicit validation of supported provider types
  - `REGISTERED_PROVIDER_TYPES` defines engine-supported providers
  - Unregistered providers show warning but can be saved
  - Pipeline dropdowns only show registered providers
- **Local Full Agent**: 100% on-premises deployment option
  - New `local` provider with `type: full` for monolithic Local AI Server mode
  - Wizard option "Local (Full)" - no API keys required
  - Health check verification before setup completion
- **Provider Classification**: Clear distinction between Full Agent and Modular providers
  - `isFullAgentProvider()` logic based on type and capabilities
  - Full agents blocked from modular pipeline slots
  - Modular providers require explicit `capabilities` arrays

### Added - ElevenLabs Conversational AI Provider (AAVA-90)
- **Full Agent Provider**: ElevenLabs Conversational AI integration
  - WebSocket-based real-time voice conversations (STT + LLM + TTS)
  - Premium voice quality with natural conversation flow
  - Tool calling support (tools defined in ElevenLabs dashboard, executed locally)
  - Audio format: PCM16 16kHz, automatic resampling from telephony (μ-law 8kHz)
- **Configuration**: 
  - `ELEVENLABS_API_KEY` and `ELEVENLABS_AGENT_ID` environment variables
  - Provider config in `ai-agent.yaml` under `providers.elevenlabs_agent`
  - Admin UI support: Wizard option, provider form, card badges
- **Documentation**: `docs/contributing/references/Provider-ElevenLabs-Implementation.md` (578 lines)
- **Files**: `src/providers/elevenlabs_agent.py`, `src/providers/elevenlabs_config.py`, `src/tools/adapters/elevenlabs.py`

### Added - Background Music Support (AAVA-89)
- **In-Call Background Music**: Play music during AI conversations
  - Uses Asterisk Music On Hold (MOH) via snoop channel
  - Configurable per-context via `background_music` field
  - Admin UI toggle in Context configuration
- **Implementation**: Snoop channel with MOH starts when call begins, stops on hangup
- **Configuration**: Set MOH class name (default: "default") in context settings
- **Note**: Music is heard by AI (affects VAD); use low-volume ambient music for best results

### Changed
- **Port Configuration**: Admin UI runs on port 3003 (updated from 3000)
- **Version Numbers**: Admin UI frontend package.json updated to 1.0.0
- **docker-compose.yml**: Added admin-ui service with proper volume mounts
- **LocalProviderConfig**: Added `base_url` field for consistency with other full agents

### Technical Details
- **Frontend**: React 18, TypeScript, Vite, TailwindCSS, Monaco Editor
- **Backend**: FastAPI, Python 3.10, JWT auth, YAML/JSON config management
- **Build**: Multi-stage Dockerfile (Node.js build → Python runtime)
- **Authentication**: JWT tokens, OAuth2 password flow, session management
- **API**: RESTful endpoints with OpenAPI/Swagger documentation
- **Real-time**: WebSocket support for log streaming

### Security
- JWT-based authentication (optional custom secret for production)
- Password hashing with pbkdf2_sha256
- Route protection on all API endpoints
- CORS configuration (restrict in production)
- HTTPS support via reverse proxy
- Default credentials documented with change instructions

### Migration
- **New Installations**: Use setup wizard on first access
- **Existing Users**: Config auto-detected, wizard skipped
- **CLI Coexistence**: `agent` CLI tools continue to work
- **Backward Compatible**: No breaking changes to ai-engine

## [4.3.0] - 2025-11-19

### Added
- **Holistic Tool Support for Pipelines (AAVA-85)**: Complete tool execution system across all pipeline types
  - Enabled all 6 tools (hangup, transfer, email, transcript, voicemail) for `local_hybrid` pipeline
  - Session history persistence for tool context
  - Explicit ARI hangup implementation
- **Comprehensive Documentation Structure**: Complete reorganization of project documentation
  - New `docs/contributing/` structure for developer documentation
  - Provider setup guides: `Provider-Deepgram-Setup.md`, `Provider-OpenAI-Setup.md`, `Provider-Google-Setup.md`
  - Developer guides: quickstart, architecture overview, architecture deep dive, common pitfalls
  - Technical references for all provider implementations
- **Community Integration**: Discord server integration (https://discord.gg/ysg8fphxUe)
- **Milestone 18**: Hybrid Pipelines Tool Implementation documentation

### Fixed
- **OpenAI Realtime Tool Schema Regression**: Corrected tool schema format for chat completions
- **Tool Execution Flow**: Resolved AttributeError and execution blocking issues
- **Playback Race Conditions**: Fixed audio cutoff during tool execution
- **Hangup Method**: Corrected method name (`hangup_channel()` vs `delete_channel()`)
- **Pydantic Compatibility**: Fixed v1/v2 compatibility (`model_dump` → `dict`)
- **Milestone Numbering**: Corrected duplicate milestone-8, renumbered monitoring stack to milestone-14

### Changed
- **Documentation Structure**: Reorganized docs into User, Provider, Operations, Developer, and Project sections
- **Merged Documentation**: Combined Deepgram API reference into implementation guide (single comprehensive doc)
- **Consolidated Guides**: CLI tools → `cli/README.md`, Queue setup → FreePBX Integration Guide
- **Renamed Files**: Clearer naming for pipeline implementations and architecture docs
- **Link Format**: All documentation links now use relative paths (GitHub-clickable)

### Removed
- **Obsolete Documentation**: 8 outdated docs removed (2,763 lines)
  - `call-framework.md`, `AudioSocket-Provider-Alignment.md`, `CLI_TOOLS_GUIDE.md`
  - `LOCAL_AI_SERVER_LOGGING_OPTIMIZATION.md`, `ASTERISK_QUEUE_SETUP.md`
  - `ExternalMedia_Deployment_Guide.md`, `deepgram-agent-api.md`
- **Broken References**: Replaced `linear-issues-community-features.md` with Discord server

## [4.2.1] - 2025-11-18

### Added

#### Streamlined Onboarding Experience
- **🚀 Interactive Setup Wizard**: New `agent quickstart` command guides first-time users through complete setup
  - Step-by-step provider selection (OpenAI, Deepgram, Google, Local Hybrid)
  - Real-time API key validation before saving
  - Asterisk ARI connection testing
  - Automatic dialplan snippet generation
  - Clear next steps and FreePBX integration instructions
- **🔧 Enhanced install.sh**: Improved installer with CLI integration
  - ARI connection validation after credentials input
  - Shows Asterisk version on successful connection
  - Offers CLI tool installation with platform auto-detection
  - Launches `agent dialplan` helper if CLI installed
  - Graceful fallbacks for unsupported platforms or download failures
- **📝 Dialplan Generation Helper**: New `agent dialplan` command
  - Generates provider-specific dialplan snippets
  - Supports all providers: OpenAI Realtime, Deepgram, Google Live, Local Hybrid
  - Shows FreePBX Custom Destination setup steps
  - Includes context override examples (AI_PROVIDER, AI_CONTEXT variables)
  - Print-only approach (no auto-write to files)
- **✅ Configuration Validation**: New `agent config validate` command
  - Validates YAML syntax and structure
  - Checks required fields and provider configurations
  - Verifies sample rate alignment across providers
  - Validates transport compatibility
  - Checks barge-in configuration
  - `--fix` flag for interactive auto-fix
  - `--strict` mode for CI/CD (treats warnings as errors)
  - Exit codes: 0 (valid), 1 (warnings), 2 (errors)
- **🩺 Doctor Auto-Fix**: Enhanced `agent doctor` with `--fix` flag
  - Focuses on YAML config validation issues
  - Guides users to `agent config validate --fix` for detailed repairs
  - Re-runs health checks after fixes applied

#### API and Connection Validation
- **API Key Validation**: Real-time validation before saving credentials
  - OpenAI: Validates against `/v1/models` endpoint, checks for GPT models
  - Deepgram: Validates against `/v1/projects` endpoint
  - Google: Format validation (length check)
  - Clear error messages with troubleshooting guidance
  - Network timeout handling (10 second limit)
- **ARI Connection Testing**: Validates Asterisk connectivity during setup
  - Tests connection to `/ari/asterisk/info`
  - Extracts and displays Asterisk version
  - Shows troubleshooting steps on failure
  - Continues with warning if validation fails

#### Documentation
- **CLI Tools Guide**: Updated with all new v4.2 commands
  - Comprehensive `agent quickstart` reference with example session
  - `agent dialplan` usage and output examples
  - `agent config validate` with validation checks and flags
  - Version bumped to v4.2
- **README.md**: Updated Quick Start section
  - Two-path approach: Interactive Quickstart vs Manual Setup
  - Highlights new `agent quickstart` wizard
  - Shows new CLI commands (`dialplan`, `config validate --fix`)
  - Updated version references to v4.2
- **Developer Experience**: Enhanced setup documentation
  - Clear separation between first-time and advanced user paths
  - Better CLI tool discovery and installation guidance

### Fixed

#### OpenAI Realtime Provider
- **Hangup Tool Reliability**: Fixed issue where calls wouldn't hang up when OpenAI failed to generate farewell audio
  - Now emits `HangupReady` immediately when `response.done` arrives without audio
  - Eliminated reliance on timeout-only fallback mechanism
  - Ensures consistent call termination regardless of OpenAI audio generation
- **Self-Interruption Prevention**: Resolved agent overhearing itself and interrupting mid-response
  - Increased `post_tts_end_protection_ms` from 100ms to 800ms (8x longer guard window)
  - Tuned `turn_detection.threshold` from 0.5 to 0.6 (less sensitive to agent's own voice)
  - Increased `turn_detection.silence_duration_ms` from 600ms to 1000ms (more patient turn-taking)
  - Result: Clean, natural conversation flow without choppy interruptions
- **Greeting Timing**: Attempted optimization of `session.updated` ACK timeout (reverted due to audio issues)

#### Local Hybrid Pipeline
- **Critical Sample Rate Fix**: Resolved Vosk STT recognition failure
  - Changed `external_media.format` from `slin` to `slin16` and `sample_rate` from 8000 to 16000
  - Enabled RTP server resampling to match Vosk's native 16kHz requirement
  - Audio now correctly resampled: 8kHz μ-law → decode → 16kHz PCM16 → Vosk
  - Result: Clear two-way conversation with accurate transcription
- **Audio Flow Debugging**: Added comprehensive debug logging for troubleshooting
  - Traces audio bytes, RMS levels, sample counts through full pipeline
  - Helps diagnose future audio routing or quality issues

#### Logging Optimization
- **Production Log Volume**: Reduced local-ai-server log noise
  - Implemented `LOCAL_DEBUG` environment flag to gate verbose audio flow logs
  - Moved detailed audio processing logs (`FEEDING VOSK`, RMS calculation) behind debug flag
  - Preserved essential logs (STT finals, LLM results, TTS output, connection events)
  - Result: ~90% log volume reduction in production with `LOCAL_DEBUG=0`
- **Configuration Clarity**: Improved `.env.example` documentation
  - Clear section headers distinguishing ai-engine vs local-ai-server settings
  - Explicit warnings about log volume impact of debug flags
  - Better guidance on production vs development logging levels

### Added

#### Documentation
- **Local Hybrid Golden Baseline**: Complete production-validated configuration reference
  - Performance metrics, architecture, sample rate fix details
  - Call quality assessment and tuning recommendations
  - See `docs/case-studies/Local-Hybrid-Golden-Baseline.md`
- **Logging Optimization Guide**: Comprehensive logging strategy documentation
  - Debug flag usage, log volume comparison, configuration examples
  - See `docs/LOCAL_AI_SERVER_LOGGING_OPTIMIZATION.md`

#### Unified Transfer Tool (AAVA-63, AAVA-74)
- **Unified Transfer System**: Single `transfer` tool replaces separate `transfer_call` and `transfer_to_queue` tools
  - **Extension Transfers**: Direct dial to specific agents (ARI `redirect`, channel stays in Stasis)
  - **Queue Transfers**: Transfer to ACD queues for next available agent (ARI `continue` to `ext-queues`)
  - **Ring Group Transfers**: Transfer to ring groups that ring multiple agents simultaneously (ARI `continue` to `ext-group`)
- **Smart Routing**: Automatic routing based on destination type configuration
- **Proper Cleanup Handling**: `transfer_active` flag prevents premature caller hangup for queue/ring group transfers
- **Production Verified**: All three transfer types validated on live production server
- **Configuration**: Unified `tools.transfer.destinations` structure with type-based routing

#### Voicemail Tool (AAVA-51)
- **Voicemail Routing**: New `leave_voicemail` tool sends callers to voicemail
  - Routes to FreePBX voicemail via `ext-local,vmu{extension},1` dialplan pattern
  - Uses ARI `continue()` pattern consistent with queue/ring group transfers
  - `transfer_active` flag prevents premature caller hangup
  - Configurable voicemail box extension number
- **Interactive Prompt Strategy**: Tool asks "Are you ready to leave a message now?" to work around FreePBX VoiceMail app behavior
  - VoiceMail app requires bidirectional RTP and voice activity before playing greeting
  - Without caller interaction, 5-8 second delay occurs before greeting plays
  - Caller response establishes RTP path and triggers greeting immediately
- **Comprehensive Documentation**: Detailed behavioral analysis and timeline evidence in module docstring
- **Production Verified**: Tested and deployed on live production server

### Changed
- **Breaking**: Removed `transfer_call` and `transfer_to_queue` tools in favor of unified `transfer` tool
- **Configuration Migration**: Update from separate tool configs to unified `transfer.destinations` structure

## [4.2.0] - 2025-11-14

### 🚀 Major Feature: Google Live Provider (Real-Time Agent)

Version 4.2 introduces the **Google Live provider** - a real-time bidirectional streaming agent powered by Gemini 2.5 Flash with native audio capabilities. This provider delivers ultra-low latency (<1 second) and true duplex communication, making it the fastest option in the Asterisk AI Voice Agent.

### Added

#### Google Live Provider (AAVA-75)
- **Real-Time Bidirectional Streaming**: Full-duplex communication with Gemini 2.5 Flash
  - Native audio processing (no separate STT/TTS pipeline)
  - Ultra-low latency: <1 second response time
  - True duplex: Natural interruptions and barge-in
  - WebSocket-based streaming communication
- **Provider Implementation**: `src/providers/google_live.py`
  - WebSocket connection to Gemini Live API
  - Bidirectional audio streaming with automatic resampling
  - Native tool execution via Google function declarations
  - Session management with context retention
- **Tool Adapter**: `src/tools/adapters/google.py`
  - Converts tools to Google function declaration format
  - Handles async tool execution in streaming mode
  - Sends tool responses back to Gemini
- **Audio Processing**: Automatic resampling for telephony compatibility
  - Input: 8kHz μ-law → 16kHz PCM16 → Gemini
  - Output: 24kHz PCM16 from Gemini → 8kHz μ-law → Asterisk
- **Configurable Parameters**: Full YAML configuration support
  - LLM generation parameters (temperature, max_output_tokens, top_p, top_k)
  - Response modalities (audio, text, audio_text)
  - Transcription toggles (enable_input_transcription, enable_output_transcription)
  - Voice selection (Aoede, Kore, Leda, Puck, Charon, etc.)
- **Golden Baseline**: Validated production-ready configuration
  - See `docs/GOOGLE_LIVE_GOLDEN_BASELINE.md` for complete reference
  - Call quality: Excellent, clean two-way conversation
  - Response latency: <1 second (fastest available)
  - All features validated: duplex, barge-in, tools, transcriptions

#### Transcription System (AAVA-75)
- **Dual Transcription Support**: User and AI speech transcription
  - `inputTranscription`: Captures user speech
  - `outputTranscription`: Captures AI speech
  - Turn-complete based: Saves only final utterances
  - Incremental fragment concatenation for complete transcripts
- **Email Summary Integration**: Complete conversation history in emails
  - Auto-triggered email summaries at call end
  - Manual transcript requests via `request_transcript` tool
  - Transcripts include both user and AI speech
- **Conversation History**: Full conversation tracking
  - Stored in session for context retention
  - Available for email summaries and transcript requests
  - Proper turn management with `turnComplete` flag

### Fixed

#### Transcript Email Timing (CRITICAL)
- **Issue**: `request_transcript` tool sent email immediately (mid-call), missing final conversation
- **Fix**: Defer transcript sending until call end
  - Store email address in session during call
  - Send complete transcript at call cleanup with full conversation history
  - Prevents incomplete transcripts missing final exchanges
- **Impact**: Transcripts now include complete conversation including goodbye

#### Call Ending Protocol
- **Issue**: AI didn't hang up calls after completing tasks, leaving silence
- **Fix**: Explicit call ending protocol in system prompts
  - Step-by-step protocol for detecting conversation end
  - "Is there anything else?" prompt after completing tasks
  - Immediate `hangup_call` tool execution on confirmation
  - Never leave calls hanging in silence
- **Impact**: Professional call termination, no manual hangup needed

#### Greeting Implementation
- **Issue**: Cannot pre-fill model responses in Gemini Live API
- **Fix**: Send user turn requesting AI to speak greeting
  - Changed from pre-filled model response to user request
  - AI generates and speaks personalized greeting naturally
  - Properly uses caller name in greeting
- **Impact**: Greetings now work correctly with caller personalization

#### Incremental Transcription Handling
- **Issue**: API sends word-by-word fragments, not cumulative text
- **Fix**: Concatenate fragments instead of replacing buffer
  - Buffer accumulates fragments until `turnComplete`
  - Prevents fragmented/incomplete transcriptions
  - Matches actual API behavior (differs from documentation)
- **Impact**: Complete, clean transcriptions of all speech

### Changed
- **Documentation**: Renamed `docs/GOOGLE_CLOUD_SETUP.md` → `docs/GOOGLE_PROVIDER_SETUP.md`
  - Updated to cover both Google Live and Cloud Pipeline modes
  - Added comprehensive setup instructions for both
  - Separate dialplan examples for each mode
- **Configuration Examples**: Updated `config/ai-agent.yaml`
  - Added `demo_google_live` context with full configuration
  - Includes all new configurable parameters with inline docs
  - Clear call ending protocol in system prompts

### Performance
- **Latency**: <1 second response time (fastest provider)
- **Audio Quality**: Excellent, natural conversation flow
- **Duplex Communication**: True full-duplex with seamless interruptions
- **Reliability**: Production-tested with clean call termination

### Lessons Learned
- Trust API turn completion signals over custom heuristics
- API behavior may differ from documentation - always validate with testing
- Defer email sending until call end for complete transcripts
- Be explicit about call ending protocols in system prompts
- Provide maximum user flexibility via YAML configuration

## [4.0.0] - 2025-10-29

### 🎉 Major Release: Modular Pipeline Architecture

Version 4.0 introduces a **production-ready modular pipeline architecture** that enables flexible combinations of Speech-to-Text (STT), Large Language Models (LLM), and Text-to-Speech (TTS) providers. This release represents a complete architectural evolution while maintaining backward compatibility with existing deployments.

### Added

#### Core Architecture
- **Modular Pipeline System**: Mix and match STT, LLM, and TTS providers
  - Local STT (Vosk) + Cloud LLM (OpenAI) + Local TTS (Piper)
  - Cloud STT (Deepgram) + Cloud LLM (OpenAI) + Cloud TTS (Deepgram)
  - Fully local pipeline (Vosk + Phi-3/Llama + Piper)
- **Unified Configuration Format**: Single YAML file for all pipeline and provider settings
- **Golden Baseline Configurations**: Three validated, production-ready configurations:
  - **OpenAI Realtime**: Cloud monolithic agent (fastest, <2s response)
  - **Deepgram Voice Agent**: Enterprise cloud agent with Think stage
  - **Local Hybrid**: Privacy-focused with local STT/TTS + cloud LLM

#### Audio Transport
- **Dual Transport Support**: AudioSocket (TCP) and ExternalMedia RTP (UDP)
- **Automatic Transport Selection**: Optimal transport chosen per configuration
- **Enhanced Audio Processing**: Improved resampling, echo cancellation, and codec handling
- **Pipeline Audio Routing**: Fixed audio path for pipeline configurations
- **Transport Compatibility Matrix**: Documented all configuration + transport combinations

#### Monitoring & Observability
- **Production Monitoring Stack**: Prometheus + Grafana with 5 pre-built dashboards
  - System Overview: Active calls, provider distribution
  - Call Quality: Turn latency (p50/p95/p99), processing time
  - Audio Quality: RMS levels, underflows, jitter buffer depth
  - Provider Performance: Provider-specific metrics and health
  - Barge-In Analysis: Interrupt behavior and timing
- **50+ Metrics**: Comprehensive call quality, audio quality, and system health metrics
- **Alert Rules**: Critical and warning alerts for production monitoring
- **Health Endpoint**: `/metrics` endpoint on port 15000 for Prometheus scraping

#### Installation & Setup
- **Interactive Installer**: `install.sh` with guided pipeline selection
  - Choose from 3 golden baseline configurations
  - Automatic dependency setup per configuration
  - Model downloads for local pipelines
  - Environment validation and configuration
- **Two-File Configuration Model**: 
  - `.env` for secrets and credentials (gitignored)
  - `config/ai-agent.yaml` for pipeline definitions (committed)
- **Streamlined User Journey**: From clone to first call in <15 minutes

#### Documentation
- **FreePBX Integration Guide**: Complete v4.0 guide with channel variables
  - `AI_CONTEXT`: Department/call-type specific routing
  - `AI_GREETING`: Per-call greeting customization
  - `AI_PERSONA`: Dynamic persona switching
  - Remote deployment configurations (NFS, Docker, Kubernetes)
  - Network and shared storage setup for distributed deployments
- **Configuration Reference**: Comprehensive YAML parameter documentation
- **Transport Compatibility Guide**: Validated configuration + transport combinations
- **Golden Baseline Case Studies**: Detailed performance analysis and tuning guides
- **Inline YAML Documentation**: Comprehensive comments with ranges and impacts

#### Developer Experience
- **CLI Tools**: Go-based `agent` command with 5 subcommands
  - `agent init`: Interactive setup wizard
  - `agent doctor`: Health diagnostics and validation
  - `agent demo`: Demo call functionality
  - `agent troubleshoot`: Interactive troubleshooting assistant
  - `agent version`: Version and build information
- **Enhanced Logging**: Structured logging with context and call tracking
- **RCA Tools**: Root cause analysis scripts for audio quality debugging
- **Test Infrastructure**: Baseline validation and regression testing
- **IDE Integration**: Full development context preserved in develop branch

### Changed

#### Configuration
- **YAML Structure**: Streamlined provider configuration format
- **Settings Consolidation**: Removed unused/duplicate settings (`llm.model`, `external_media.jitter_buffer_ms`)
- **downstream_mode Enforcement**: Now properly gates streaming vs file playback
- **Security Model**: Credentials **ONLY** in `.env`, never in YAML files

#### Audio Processing
- **VAD Configuration**: Optimized Voice Activity Detection for each provider
  - OpenAI Realtime: `webrtc_aggressiveness: 1` (balanced mode)
  - Server-side VAD support for providers that offer it
- **Barge-In System**: Enhanced interrupt detection with configurable thresholds
- **Audio Routing**: Fixed pipeline audio routing for AudioSocket and RTP transports

#### Performance
- **Response Times**: Validated response times for all golden baselines:
  - OpenAI Realtime: 0.5-1.5s typical
  - Deepgram Hybrid: <3s typical
  - Local Hybrid: 3-7s depending on hardware
- **Echo Cancellation**: Improved echo filtering with SSRC-based detection
- **Jitter Buffer**: Optimized buffer management for streaming playback

### Fixed

- **AudioSocket Pipeline Audio**: Fixed audio routing to STT adapters in pipeline mode
- **RTP Echo Loop**: Added SSRC-based filtering to prevent echo feedback
- **Provider Bytes Tracking**: Corrected audio chunk accounting for accurate pacing
- **Normalizer Consistency**: Fixed audio normalization for consistent output
- **Configuration Loading**: Ensured all config values properly honored at runtime
- **Sample Rate Handling**: Fixed provider-specific sample rate overrides

### Deprecated

- **Legacy YAML Templates**: Replaced with 3 golden baseline configurations
  - `ai-agent.openai-agent.yaml` → `ai-agent.golden-openai.yaml`
  - `ai-agent.deepgram-agent.yaml` → `ai-agent.golden-deepgram.yaml`
  - `ai-agent.hybrid.yaml` → `ai-agent.golden-local-hybrid.yaml`
- **Development Artifacts**: Moved to `archived/` folder (not tracked in git)

### Technical Details

#### System Requirements
- **Minimum**: 4 CPU cores, 8GB RAM (cloud configurations)
- **Recommended**: 8+ CPU cores, 16GB RAM (local pipelines)
- **GPU**: Optional for local-ai-server (improves LLM performance)

#### Compatibility
- **Asterisk**: 18+ required (for AudioSocket support)
- **FreePBX**: 15+ recommended
- **Python**: 3.10+
- **Docker**: 20.10+
- **Docker Compose**: 2.0+

#### Breaking Changes
**None** - This release maintains backward compatibility with existing deployments. Users can continue using existing configurations while adopting new features incrementally.

### Migration Guide

**No migration needed** - This is the first production release. There are no users on v3.0 requiring migration.

For new deployments:
1. Clone repository
2. Run `./install.sh` and select a golden baseline
3. Configure `.env` with your credentials
4. Deploy with `docker compose up -d`
5. Follow the FreePBX Integration Guide to configure Asterisk

### Contributors

- Haider Jarral (@hkjarral) - Architecture, implementation, documentation

### Links

- **Repository**: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk
- **Documentation**: [docs/README.md](docs/README.md)
- **FreePBX Guide**: [docs/FreePBX-Integration-Guide.md](docs/FreePBX-Integration-Guide.md)
- **Metrics/Observability**: [docs/MONITORING_GUIDE.md](docs/MONITORING_GUIDE.md)

---

## [4.1.0] - 2025-11-10

### 🎉 Tool Calling & Agent CLI Release

Version 4.1 introduces **unified tool calling architecture** enabling AI agents to perform actions like call transfers and email management, plus production-ready **Agent CLI tools** for operations.

### Added

#### Tool Calling System
- **Unified Tool Architecture**: Write tools once, use with any provider
  - Base classes: `Tool`, `ToolDefinition`, `ToolRegistry` (`src/tools/base.py`, 231 lines)
  - Execution context with session and ARI access (`src/tools/context.py`, 108 lines)
  - Singleton registry for tool management (`src/tools/registry.py`, 198 lines)
  - Provider adapters for Deepgram (202 lines) and OpenAI Realtime (215 lines)

#### Telephony Tools
- **Transfer Call Tool**: Warm and blind transfers with direct SIP origination
  - `src/tools/telephony/transfer.py` (504 lines)
  - Department name resolution (e.g., "support" → extension 6000)
  - Warm transfer: AI stays on line until agent answers
  - Blind transfer: Immediate redirect
  - Production validated: <150ms execution time
  - Call IDs: `1762731796.4233` (Deepgram), `1762734947.4251` (OpenAI)
- **Cancel Transfer Tool**: Cancel in-progress transfer before agent answers
  - `src/tools/telephony/cancel_transfer.py`
  - Allows caller to change mind during ring
- **Hangup Call Tool**: Graceful call termination with farewell message
  - `src/tools/telephony/hangup.py`
  - Customizable farewell message
  - Works with all providers

#### Email Tools
- **Request Transcript Tool**: Caller-initiated transcript delivery
  - `src/tools/business/request_transcript.py` (475 lines)
  - Email parsing from speech ("john dot smith at gmail dot com")
  - Domain validation via DNS MX record lookup
  - Confirmation flow (AI reads back email for verification)
  - Deduplication (prevents sending same email multiple times)
  - Admin receives BCC on all transcript requests
  - Resend API integration
- **Send Email Summary Tool**: Auto-send call summaries to admin
  - `src/tools/business/email_summary.py` (347 lines)
  - Triggered automatically after every call
  - Full conversation transcript with timestamps
  - Call metadata (duration, caller ID, date/time)
  - Professional HTML formatting
  - Admin email configuration in YAML

#### Agent CLI Tools
- **Binary Distribution System**:
  - Makefile build system for 5 platforms (Linux, macOS, Windows)
  - GitHub Actions CI/CD for automated releases (`.github/workflows/release-cli.yml`)
  - One-line installer: `curl -sSL ... | bash` (`scripts/install-cli.sh`, 223 lines)
  - SHA256 checksums for security verification
  - Automated binary uploads to GitHub releases
- **CLI Commands**:
  - `agent doctor`: System health checks and validation
  - `agent troubleshoot`: Call analysis and debugging
  - `agent demo`: Feature demonstrations
  - `agent init`: Interactive setup wizard
  - `agent version`: Build and version information
- **Platform Support**:
  - Linux AMD64/ARM64 (servers, Raspberry Pi, AWS Graviton)
  - macOS AMD64/ARM64 (Intel Macs and Apple Silicon M1/M2/M3)
  - Windows AMD64
  - Pre-built binaries with automatic platform detection

#### Conversation Tracking
- **Real-time Tracking**: Both Deepgram and OpenAI Realtime track conversation turns
  - `conversation_history` field in `CallSession` model
  - Tracks role (user/assistant), content, and timestamps
  - Enables email tools to include full transcripts
  - Pattern identical across providers (46-51 lines each)

### Improved

#### Warm Transfer Implementation
- **Direct SIP Endpoint Origination**: Eliminates Local channel complexity
  - Previous: Used `Local/{ext}@{context}/n` → caused unidirectional audio
  - Current: Direct SIP origination (e.g., `SIP/6000`)
  - Result: Perfect bidirectional audio confirmed
  - No Local channels created (verified in production)
- **4-Step Cleanup Sequence**:
  1. Remove AI channel from bridge (<50ms)
  2. Stop provider session gracefully (<30ms)
  3. Add agent SIP channel to bridge (<20ms)
  4. Update session metadata (<10ms)
  - Total: <150ms for complete transfer execution
- **Production Validation**:
  - Call duration: 38+ seconds after transfer (stable)
  - Bridge type: simple_bridge (optimal, 2 channels only)
  - Audio path: Direct (1 hop, minimal latency)
  - Files: `src/tools/telephony/transfer.py`, `src/engine.py` (transfer handler)

#### OpenAI Realtime Stability
- **VAD Re-enable Timing Fix**: Correct event for greeting protection
  - Issue: Used `response.audio.done` (fires per segment) → VAD enabled too early
  - Fix: Changed to `response.done` (fires when complete response generated)
  - Impact: Greeting now plays completely before accepting interruptions
  - Lines: `src/providers/openai_realtime.py` (1206-1219)
- **API Modality Constraints**: Documented OpenAI requirements
  - Supported: `["text"]` or `["audio", "text"]`
  - Not supported: `["audio"]` alone (API rejects)
  - Known limitation: May occasionally generate text-only responses
  - Mitigation: System handles gracefully with keepalive messages
- **Race Condition Handling**: Handles variable event arrival order
  - Sometimes: `response.done` arrives before audio deltas
  - Other times: Audio deltas arrive first
  - Solution: Check `had_audio_burst` flag, re-enable VAD regardless

### Fixed

- **AAVA-57**: Direct SIP endpoint origination for warm transfers
  - Root cause: Local channels caused audio direction mismatch
  - Solution: Direct `SIP/extension` origination
  - Evidence: Call logs show no Local channels, perfect audio
- **AAVA-58**: Local channel audio direction issue (RCA documented)
  - Symptom: Caller heard agent, but agent couldn't hear caller
  - Root cause: Audio path `caller → Local;2 → Local;1 → nowhere`
  - Solution: Eliminated Local channels entirely
- **AAVA-59**: AI provider cleanup during transfer
  - Issue: AI stayed in bridge after agent answered
  - Solution: Remove external media channel before adding agent
  - Result: Clean 2-channel bridge (caller + agent only)
- **AAVA-62**: OpenAI Realtime audio generation analysis and constraints
  - Issue #1: Greeting interrupted (VAD enabled too early)
  - Issue #2: 45-second silence (OpenAI generated text-only)
  - Solution: Correct VAD timing + documented API limitation
  - Commits: `85c4235`, `80efdcd`, `6dbd51e`
- **AAVA-52**: Email tools race conditions and missing await
  - Bug #1: `context.get_session()` called without `await`
  - Bug #2: Auto-summary triggered async, session removed first
  - Bug #3: Undefined `caller_id` variable
  - Bug #4: No email confirmation flow
  - Bug #5: Duplicate emails when caller corrected address
  - Commits: `1deed05`, `700993f`, `5579ddd`, `a2d9409`, `835ac05`

### Documentation

- **New Guides**:
  - `docs/TOOL_CALLING_GUIDE.md` - Comprehensive tool calling documentation
    - Overview and supported providers
    - All 5 tools with example conversations
    - Configuration details with option explanations
    - Dialplan setup requirements
    - Testing procedures
    - Production examples with evidence
    - Troubleshooting section
    - Architecture diagrams
  - Tool sections added to `docs/FreePBX-Integration-Guide.md`
  - Enhanced `docs/CLI_TOOLS_GUIDE.md` with binary installation
- **Updated**:
  - README with v4.1 features and tool examples
  - Architecture.md with tool calling section
  - Configuration comments in `config/ai-agent.yaml`
  - SECURITY.md with v4.1 support

### Known Limitations

- **OpenAI Realtime**: May occasionally generate text-only responses
  - Root cause: API limitation with `["audio", "text"]` modalities
  - Frequency: Varies (test call had 2/4 responses without audio)
  - Impact: Caller experiences brief silence
  - Mitigation: System handles gracefully with keepalive messages
  - Not fixable: Cannot force OpenAI to always generate audio
- **Tool Calling**: Currently Deepgram and OpenAI Realtime only
  - Custom Pipeline support planned for v4.3 (AAVA-56)
  - Other providers: Anthropic Claude, Google Gemini (v4.3+)

### Architecture Validation

**Provider-Agnostic Design Confirmed**:
- Same tool code (504 lines for transfer) works with both providers
- Only adapters differ (202 lines Deepgram, 215 lines OpenAI)
- Zero code duplication in tool logic
- Adding new providers requires <250 lines of adapter code

**Line Counts**:
- Tool calling framework: 537 lines (base + context + registry)
- Transfer call tool: 504 lines (shared by all providers)
- Email summary tool: 347 lines (shared)
- Request transcript tool: 475 lines (shared)
- Deepgram adapter: 202 lines
- OpenAI adapter: 215 lines
- **Total duplication**: 0 lines ✅

### Performance Metrics

**Transfer Tool**:
- Transfer execution: <150ms
- AI cleanup time: <100ms
- Bridge technology: simple_bridge (optimal)
- Audio path: Direct (1 hop)
- Call stability: 38+ seconds validated

**Email Tools**:
- Email validation: <100ms (DNS MX lookup)
- Email delivery: ~200ms (Resend API)
- Conversation tracking: Real-time (no performance impact)

### Contributors

- Haider Jarral (@hkjarral) - Tool architecture, transfers, email tools, CLI tools, documentation

### Links

- **Repository**: https://github.com/hkjarral/Asterisk-AI-Voice-Agent
- **Tool Calling Guide**: [docs/TOOL_CALLING_GUIDE.md](docs/TOOL_CALLING_GUIDE.md)
- **FreePBX Guide**: [docs/FreePBX-Integration-Guide.md](docs/FreePBX-Integration-Guide.md)
- **CLI Tools Guide**: [cli/README.md](cli/README.md)

---

## Version History

- **v6.4.2** (2026-04-25) - Microsoft Calendar V1 (Outlook/Microsoft 365), Google Calendar major overhaul (multi-account, JSON upload, DWD, Verify, native free/busy), reschedule reliability across providers, OpenAI Realtime duplicate-events fix, per-context tool_overrides fix, Google Live 30-voice catalog, date/time prompt placeholders
- **v6.4.1** (2026-04-09) - CPU latency optimization (streaming LLM→TTS overlap, pipeline filler, Qwen 2.5-1.5B), TTS phrase cache, OpenAI streaming, preflight hardening
- **v6.4.0** (2026-03-28) - Attended transfer streaming & screening, Sherpa offline STT, T-one STT, Silero TTS, HTTP wildcards, conversation timestamps, fullscreen UI
- **v6.3.2** (2026-03-12) - Azure Speech Service STT/TTS adapters, MiniMax LLM adapter, call recording playback, Google Calendar delete, security hardening
- **v6.3.1** (2026-02-23) - Local AI Server onboarding + model lifecycle hardening, tool gateway/guardrails, model catalog + UI rebuild flows, CLI verification tooling, expanded docs and audits
- **v6.2.2** (2026-02-20) - Vertex AI credentials auto-management, ADC graceful fallback, secrets dir permissions, install.sh YAML dupe fix, dashboard pipeline variant display
- **v6.2.1** (2026-02-19) - Google Vertex AI Live API Support, credential upload/verify/delete, preflight secrets dir check
- **v6.2.0** (2026-02-14) - Telnyx LLM provider, NumPy resampler, community hardening
- **v5.3.1** (2026-02-01) - Phase Tools (HTTP + webhooks) + Deepgram language + Admin UI + RCA enhancements + stability fixes
- **v5.2.5** (2026-01-28) - Stable Updates improvements + updater image publishing + AudioSocket default
- **v5.2.4** (2026-01-26) - Admin UI Docker Services hardening + remove background update checks
- **v5.2.3** (2026-01-26) - Agent update targets only impacted services on compose changes
- **v5.2.2** (2026-01-26) - Agent update explicit fetch refspec to avoid stale origin branches
- **v5.2.1** (2026-01-25) - Admin UI Updates page (branch preview/run), job history + rollback, safer updater runner
- **v5.1.7** (2026-01-24) - ExternalMedia greeting reliability, upstream squelch, hangup/transcript robustness
- **v5.1.6** (2026-01-20) - Admin UI + RCA improvements, CLI surface alignment, setup wizard fixes
- **v5.0.0** (2026-01-07) - Outbound Campaign Dialer (Alpha), Groq Speech, Ollama improvements, attended transfer
- **v4.6.0** (2025-12-29) - Admin UI config/health improvements, preflight enhancements
- **v4.5.2** (2025-12-16) - Local AI Server UX, MCP tools, Aviation ATIS
- **v4.5.1** (2025-12-13) - Admin UI improvements, wizard fixes, preflight enhancements
- **v4.5.0** (2025-12-11) - Admin UI stability, graceful shutdown, timer logging
- **v4.0.0** (2025-10-29) - Modular pipeline architecture, production monitoring, golden baselines
- **v3.0.0** (2025-09-16) - Modular pipeline architecture, file based playback

[Unreleased]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v8.0.5...HEAD
[8.0.5]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v8.0.4...v8.0.5
[8.0.4]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v8.0.3...v8.0.4
[8.0.3]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v8.0.2...v8.0.3
[8.0.2]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v8.0.1...v8.0.2
[8.0.1]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v8.0.0...v8.0.1
[8.0.0]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.7.7...v8.0.0
[7.6.1]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.6.0...v7.6.1
[7.6.0]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.6...v7.6.0
[7.5.6]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.5...v7.5.6
[7.5.5]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.4...v7.5.5
[7.5.4]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.3...v7.5.4
[7.5.3]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.2...v7.5.3
[7.5.2]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.1...v7.5.2
[7.5.1]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.5.0...v7.5.1
[7.5.0]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.4.1...v7.5.0
[7.4.1]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.4.0...v7.4.1
[7.4.0]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.3.5...v7.4.0
[7.3.5]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.3.4...v7.3.5
[7.3.4]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.3.3...v7.3.4
[7.3.3]: https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/compare/v7.3.2...v7.3.3
[7.3.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.3.1...v7.3.2
[7.3.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.3.0...v7.3.1
[7.3.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.2.1...v7.3.0
[7.2.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.2.0...v7.2.1
[7.2.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.1.2...v7.2.0
[7.1.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.1.1...v7.1.2
[7.1.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.0.1...v7.1.1
[7.0.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v7.0.0...v7.0.1
[7.0.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.5.4...v7.0.0
[6.5.4]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.5.3...v6.5.4
[6.5.3]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.5.2...v6.5.3
[6.5.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.5.1...v6.5.2
[6.5.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.5.0...v6.5.1
[6.5.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.4.2...v6.5.0
[6.4.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.4.1...v6.4.2
[6.4.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.4.0...v6.4.1
[6.4.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.3.2...v6.4.0
[6.3.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.3.1...v6.3.2
[6.3.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.2.2...v6.3.1
[6.2.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.2.1...v6.2.2
[6.2.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.2.0...v6.2.1
[6.2.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/compare/v6.1.1...v6.2.0
[6.1.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v6.1.1
[6.0.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v6.0.0
[5.3.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.3.1
[5.2.5]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.2.5
[5.2.4]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.2.4
[5.2.3]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.2.3
[5.2.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.2.2
[5.2.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.2.1
[5.1.7]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.1.7
[5.1.6]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.1.6
[5.0.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v5.0.0
[4.6.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v4.6.0
[4.5.2]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v4.5.2
[4.5.1]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v4.5.1
[4.5.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v4.5.0
[4.0.0]: https://github.com/hkjarral/Asterisk-AI-Voice-Agent/releases/tag/v4.0.0
