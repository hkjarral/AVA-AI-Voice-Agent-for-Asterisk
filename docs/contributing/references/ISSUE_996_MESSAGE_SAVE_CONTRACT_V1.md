# Issue #996: message-save lifecycle contract v1

Versioned copy of the implementation contract posted by the maintainer on issue #996, copied
verbatim on 2026-12-08. It is a design proposal, not a description of current behaviour. Changes
to the contract are agreed on #996 first, then recorded here as a new version; do not edit this
copy in place. The test mapping is in the [acceptance matrix](ISSUE_996_ACCEPTANCE_MATRIX.md).

---

## Message-save lifecycle contract v1

This contract specifies reliable, authorized message saving for the existing modular voice pipeline. It joins ordinary model tool calls and message recovery under one durable execution owner, gates engine-owned message-status templates on durable evidence, and makes after-hangup/restart outcomes visible without adding a new operator workflow. It is a design proposal, not evidence that these guarantees exist today.

Code-reference baseline: #976 at `6d198f44`, compared with main `9b38`. File references describe that checked revision and should be re-anchored during implementation. Start the implementation draft from current main and make any dependency on #976 explicit.

## 1. Scope and ownership decisions

Initial scope is existing OpenAI-compatible modular cloud and local LLM adapters. Qualification belongs to an exact endpoint/model, tool receiver and relevant configuration; “OpenAI-compatible” is not a universal capability guarantee. Native full-agent providers and other modular adapters retain existing behavior and remain unqualified for this feature. Feature-off behavior, payloads, timing and tool routing must remain compatible.

An HTTP or MCP tool is eligible only after explicitly implementing message-save preparation, detached business execution and receipt classification. Tool names, descriptions, HTTP methods, HTTP 2xx and JSON-RPC IDs do not establish these capabilities. Existing business tools, builtins and telephony tools gain no detached execution or idempotency claim merely because they appear in the registry. No new container, broker, dashboard or messaging infrastructure is proposed.

The engine owns caller intent admission, live-turn fences, spoken output and the common executor integration. A dedicated SQLite store owns durable operations and attempts. Receiver adapters own transport-specific preparation, acknowledgment and reconciliation. SessionStore remains the only live-call state owner; durable jobs never fabricate a CallSession or obtain ARI access. Please choose the workstreams you are comfortable owning and record them in the issue and draft PR. I will help implement the remaining pieces and coordinate integration.

### Backward-compatible per-call mode

Propose `tools.message_recovery.mode: off|legacy|managed` as the single captured per-call mode. Existing `enabled` plus absent mode resolves to legacy when enabled, otherwise off; preserve all existing YAML fields on read/write. No silent migration into managed mode. Managed requires explicit opt-in and qualified adapter/receiver readiness, and never runs concurrently with legacy prose-triggered repair. Invalid/unsupported managed configuration fails closed, without tool-free prose fallback or legacy repair. New configuration affects new calls; active calls retain captured mode. Durable admitted jobs continue across disable/change as described below, except explicit revocation/erasure. Tools must label “Legacy best-effort” separately from “Managed unsupported/ready.”

## 2. Proposed interfaces and capability boundary

The following are proposed internal interfaces, not current APIs. Concrete typing must reject unknown enum values and unbounded data. Public execution endpoints are unnecessary.

| Interface/type | Required shape and responsibility |
| --- | --- |
| `MessageSaveCapability` | `version`, `prepare`, `detached_business`, `ack_contract`, `retry_mode: never\|dedup_lookup`, receiver fingerprint and bounded lookup contract. Capability comes from adapter implementation and qualification evidence, never a faux idempotency checkbox. |
| `MessageDecision` | Tagged union `reply(text)`, `clarify(reason_code)`, `propose_save(candidate)`, `update_message(ref, revision, changes)`, `cancel_message(ref, revision)`, `propose_tool(name,args)`. Message references are server-issued, conversation-scoped and bound to trusted caller-turn references; raw model-selected operation IDs are invalid. Proposals are not execution authority. |
| `PreparedMessage` | Server-generated `operation_id`, immutable conversation UUID and original history-record ID, invocation identity, request generation/revision, payload hash, bounded necessary caller spans/source IDs (never full source transcripts), Agent/tool/receiver fingerprints, captured nonsecret permission caps, credential references, bounded fully rendered payload and expiry. |
| `prepare_message(candidate, live_context)` | Resolve allowed tool, validate caller authorization and required fields, prepare exact destination/body, apply limits and current policy. Performs no receiver write; returns prepared payload or safe clarification/failure. |
| `admit(prepared)` | Short atomic transaction inserts operation and initial evidence, or returns existing logical invocation. Returns durable receipt only after commit. |
| `claim_ready(worker_id, now)` | Atomic state/lease claim increments fence and creates attempt. Returns immutable work item; never holds a transaction through external I/O. |
| `dispatch_detached(work, credentials)` | Business-only adapter accepting no live conversation or LLM client; returns classified receipt/evidence. Current deny checks and captured upper bounds must pass immediately before dispatch. |
| `record_attempt(op, attempt, fence, evidence)` | Append bounded sanitized evidence; only current eligible fence can update aggregate state. Late evidence is retained for current reconciler review. |
| `reconcile(op, evidence)` | Bounded receiver lookup or known-unsent decision; no free-form model inference of remote success. |
| `project_status(history_ref)` | Idempotent sanitized metadata projection; never creates a deleted/missing call record. |

Selected managed message-save invocations from normal calls, forced recovery and continuation tool calls enter the same engine claim path; there is no separate managed recovery direct-execute exception. Non-message business/telephony tools retain existing executor, schemas and ordering: there is no all-tool durable queue or background ARI execution. Existing recovery directly invokes tools (`src/engine.py:10174`), while normal dispatch uses the execution wrapper (`:20935`). Normal tool proposals normalize into the existing executor with the same allowlists, ordering, validation, redaction, stage observations and live ownership checks. The control protocol creates no dispatch door or background telephony path.

Use separate operation IDs for sequential messages in one conversation. Model replay and recovery for one logical request share its invocation identity/claim. The engine owns these IDs; model-provided IDs cannot choose another operation. Update/cancel proposals resolve only server-issued references against the frozen caller-turn snapshot and must pass revision/state fences before I/O; after possible I/O they cannot undo a send. Before external I/O, a caller correction increments revision and supersedes the old prepared payload atomically. After possible I/O, changing content cannot mutate the same receiver key: clarify whether a new message is requested and assign a distinct operation. A newer conversational turn alone does not cancel an already authorized admitted save.

## 3. Durable storage and admission

Use the same **configured call-history SQLite file**, adding dedicated `message_operations`, `message_attempts`, and `message_evidence` or projection tables. An independently initialized `MessageOperationStore` is mandatory whenever the feature is enabled, including `CALL_HISTORY_ENABLED=false`. Do not force call records or transcripts on. Per-call UI visibility requires recorded history. With history disabled, existing Tools shows aggregate health only; there is no synthetic call row, transcript, inbox workaround or privacy bypass. History `tool_calls` is a nonauthoritative projection; runnable intent cannot be reconstructed from redacted history arrays.

| Table | Minimum durable fields |
| --- | --- |
| `message_operations` | Operation/invocation IDs, immutable conversation/history references, generation/revision/hash, state/outcome/reason, identities/caps/credential references, prepared private payload, deadlines, lease/fence, timestamps, restore reconciliation marker. Unique logical invocation constraint. |
| `message_attempts` | Attempt ID/number, `work_kind: send\|lookup`, operation/revision, fence, boundary timestamps, safe transport classification, receiver key/reference, terminal evidence reference. |
| `message_evidence` / projection | Append-only bounded receipt/lookup facts and safe reason codes; idempotent projection version/ack, erase tombstone and restore marker. No raw model context, credentials or unrestricted receiver response. |

Immutable `CallSession` conversation UUID and original history-record ID (`src/core/models.py:242`, `:377`) prevent reused call/channel IDs from binding late results to a replacement call. No foreign-key requirement may force a history parent before call termination. Missing/deleted parents suppress projection without dropping the operation outcome or resurrecting history.

Extend the versioned migration mechanism (`src/core/call_history.py:220`, `:760`), but do not inherit optional-history migration fail-open admission. If mandatory operation schema, path, durability settings or writes are unavailable, fail feature admission closed with an honest failure; ordinary calls continue. Transactions run off the event loop, use bounded lock waits and commit before receiver I/O. Use WAL and `synchronous=FULL` for operation durability; check cross-process connection behavior because current history connections select `NORMAL` (`:780`). Never hold a SQLite lock during network/model waits.

All payload rendering and validation finishes before durable `queued` admission. Detached execution must need neither retained conversation nor a live LLM client. A partially collected request receives clarification, not a queued promise. A commit failure means no dispatch and no acceptance claim. Atomic terminal evidence plus history/export projection enqueue prevents lost result display; replaying a projection must never redispatch the business request.

## 4. Lifecycle, receipts and retry semantics

Lifecycle and business outcome are separate fields. `completed` means the worker has no remaining execution obligation, not that the message was saved.

| Lifecycle enum | Meaning and allowed next transition |
| --- | --- |
| `draft` | Live, nondurable collection/preparation only; may become queued or be discarded. |
| `queued` | Prepared authorized intent committed; may become dispatching, completed/cancelled, completed/expired or completed/blocked. |
| `dispatching` | Current attempt owns dispatch boundary; may become retry_wait only with proven retry safety, or completed with classified outcome. |
| `retry_wait` | Bounded safe retry/lookup pending; may become dispatching or completed on deadline/revocation. |
| `completed` | Terminal for sends. Later evidence is appended; only current authorized reconciliation may refine accepted or uncertain to saved/delivered/failed on verified receipts. No automatic redispatch. |

| Outcome enum | Required evidence and permitted speech |
| --- | --- |
| `saved` | Explicit qualified receiver business acknowledgment proves durable save. “Your message was saved.” |
| `accepted` | Receiver acknowledges acceptance only; generic legacy success qualifies at most here. “The service accepted your message; saving is not confirmed.” |
| `delivered` | Explicit qualified delivery acknowledgment; never inferred from acceptance. “Your message was delivered.” |
| `failed` | Authoritative failure/no side effect evidence. “I couldn't save your message.” |
| `uncertain` | Possible dispatch without authoritative terminal proof. “I can't confirm whether your message was saved.” |
| `cancelled` | Explicit cancellation before dispatch; does not undo external work. |
| `expired` | Deadline reached while definitely unsent. |
| `blocked` | Current policy/resource/schema eligibility denies dispatch before I/O. |

The outcome is nullable while pending. Queued speech says only “Your message is queued for saving,” after durable admission. Accepted is never saved/delivered, and acceptance must not trigger another send. Lookup attempts are read-only, bounded, and never reuse the send path or consume a send attempt/idempotency dispatch. After accepted, no further SEND is permitted, only bounded lookup; no perpetual polling. Timeout/deadline after possible I/O becomes uncertain, not expired/failed. Transport-specific proof of definitely-unsent failure may permit safe retry.

A lease and monotonically increasing fence protect local state against two workers and stale completions. They do not prevent duplicate external effects. Stable receiver keys are used only under an explicitly qualified deduplication/lookup contract, across every attempt for that immutable operation/revision. A nonidempotent unknown send becomes uncertain with no automatic resend. Late old-worker proof is appended to its attempt; the current reconciler alone changes the aggregate. Never let an old result overwrite cancellation, erasure or a newer decision.

Initial proposed limits, to be frozen after qualification: 16 KiB message content, 32 KiB prepared payload, 20 messages per call, 1,000 pending operations, two background jobs, three attempts only when retry-safe, 15-minute first-send/recovery deadline, and receiver network timeout clamped to 30 seconds. Each bound produces an explicit safe rejection/outcome; it must not affect ordinary calls. Count/size/deadline enforcement occurs before admission and under transactional capacity checks where concurrent admission can race.

## 5. Hangup, revocation, crashes and restore

Caller hangup suppresses further speech but does not cancel an authorized admitted business save. Feature disable stops new admission; existing pending work continues unless resource revocation or privacy erasure explicitly blocks it. UI help must distinguish feature disable from access revocation. Global/Agent managed-mode off stops new admission only; actual Agent disable/delete or selected-tool access removal revokes unsent work. New-call target, prompt or unrelated-tool changes neither retarget nor invalidate admitted jobs: fingerprint the actual receiver/schema/account rather than the entire global generation hash, and continue to the original authorized destination while it remains allowed. Never weaken HTTP live-cleanup guards or MCP private-context rules to make detached execution work; implement a separate validated business-only adapter.

Captured active-call policy remains an upper bound. Before unsent dispatch, recheck current deletion/disable state, Agent/tool access, capability/fingerprint and credential-reference validity. Deleting/disabling an Agent/tool, permission withdrawal or changed receiver identity blocks pending work. A replacement resource must not inherit an old operation's authority. Resolve current credentials just in time; persist references, never credential values or signed headers. Capture receiver account/principal binding identity and version: an endpoint URL plus secret reference does not establish identity. Same-resource credential rotation is compatible only after read-only identity proof confirms the original binding. If proof is unavailable or the principal/account changed, block unsent work with `credential_binding_unverified` or `credential_principal_changed`; never retarget a queued message to a new account.

| Failure boundary | Recovery requirement |
| --- | --- |
| Crash before admission commit | No dispatch; no durable acceptance. |
| Committed intent, proven before dispatch | Claim/revalidate and resume. |
| Dispatch marker committed but send uncertain | Reconcile; safe dedup retry only, otherwise uncertain. |
| Request sent or response received but result commit lost | Same ambiguity rule; never trust lost process memory. |
| Terminal result committed, projection/voice response lost | Reproject same evidence; never resend. |
| Lease expires while old request runs | Fence local updates; remote ambiguity remains. |
| Explicit cancel/supersede before I/O | Fence and terminalize old work atomically. |
| Cancel/correction after possible I/O | Preserve evidence; cannot claim external undo. |
| Privacy erase | Atomically fence/cancel unsent work and purge payload; dispatched work retains minimal noncontent tombstone/no-replay marker. |
| Restore older snapshot | Mark **all restored work** for reconciliation, including formerly ready/unsent rows: they may have executed after the snapshot. Never blind resend. |

On restart scan bounded eligible pages and reconcile dispatching/expired leases before safe resumption. Restore markers must survive backup/restore and be applied before workers start. Database rollback cannot undo a remote effect. Full matched snapshot restore is rollback; older code over forward-migrated data is unsafe and unsupported (`AVA.mdc`, version-path contract). Existing call-history code warns on a newer schema (`src/core/call_history.py:760`); it does not already enforce refusal for this proposed journal. Implement a new upgrade/readiness compatibility gate before workers run, with explicit operator failure on unsupported operation schema. Do not assume current old-engine behavior protects new journals or edit schemas to bypass compatibility checks.

## 6. Pre-TTS decision gate and truthful speech

This is the first implementation feasibility gate. Both current paths speak before executing tools: serial playback precedes dispatch (`src/engine.py:20820–20935`), while streaming consumes prose before tool deltas complete (`:20130–20240`; `src/pipelines/openai.py:767`, `:837`). Disabling streaming alone does not fix ordering; detecting “saved” after playback cannot retract audio.

Every turn in the enabled eligible scope must pass a typed decision/action gate before generated text reaches TTS. Spike `decide_turn(snapshot, allowed_schemas, options)` using one named internal control-function response in the primary completion where supported. Parse exactly one complete call; reject accompanying content, wrong/multiple names, invalid enums/fields/references, truncated output and timeout. Probe endpoint capabilities first: named choice, `required`, parallel suppression and strict schemas are not presumed. The control function is never a registered business tool. An unconstrained “is this a message turn?” classifier cannot provide a strict bypass-free guarantee. Reuse the primary completion where feasible; a second LLM request is not inherently required. Qualify tool choice, strict call parsing and partial-stream handling per endpoint/model. Do not assume JSON Schema `response_format` support merely from an OpenAI-compatible URL.

The agreed experience preserves natural ordinary conversation after the gate; while a message is collecting, admitted, dispatching or uncertain, suppress arbitrary prose that could override its status. Official operation-status, clarification and cancellation utterances use engine-owned templates driven by durable receipts/reason codes. Arbitrary tool `speak` text or free-form LLM continuation cannot substitute for operation status, and must not claim an unsupported result. Malformed, ambiguous or incomplete proposals yield clarification/no write; never fall back to removing tools and freely narrating status. Protect native-provider paths from these changes. Proposed language boundary: initial reference qualification is English, matching the current 92-case reference; qualify per model and Agent call language. Additional languages require localized engine status/clarification/cancellation templates and real-model cases before support claims, with no silent English fallback or generic multilingual promise.

A syntactically valid `reply(text)` can still falsely say “saved.” Syntax, regex filtering or a second classifier does not prove arbitrary prose true. Natural conversation retains model-quality risk, including missed intent and false claims, and requires error qualification; universal prevention is not promised. An all-scripted mode is out of scope; the chosen natural-conversation mode does not provide universal false-claim prevention. Typed proposals do not prove semantic correctness or perfect natural-language understanding. Deterministic guarantees cover state transitions, receipt classification and rendered status. Intent quality, correction handling and natural conversation require real-model regressions. The bounded spike must establish latency, interruption/stream behavior and per-turn cost before bulk implementation. Use the existing modular sub-two-second perceived-response goal as context; measure feature-off/on TTFA p50/p95, decision completion, receiver acknowledgment latency and model cost. Freeze endpoint-specific thresholds before closing this gate. If a local baseline already exceeds the goal, record that truthfully rather than declaring PASS. If the gate cannot meet the agreed target, pause feature work; do not silently switch to serial or unrestricted prose as a substitute guarantee.

## 7. Existing UI and read APIs

| Existing surface | Additive contract |
| --- | --- |
| Tools | Compact global off-by-default section; eligible target tool; capability/readiness and applied-generation state; after-hangup, restart and privacy help. Missing/deleted/disabled target stays invalid, never silently replaced. No idempotency checkbox. |
| Agents | `inherit\|off` narrowing only in existing policy JSON. Current `tool_configs_json` rejects the message_recovery scope; add matching validator, normalization, serializer, storage projection, runtime resolution and policy tests; global off/deny remains authoritative. Preserve unknown/signed fields during unrelated saves. |
| Call History Details/Timeline | Per-message status, safe reason, count and timestamps independent of overall call outcome. Existing refresh lifecycle reconciles updates. No inbox, retry/cancel buttons, body column or new dashboard. |

Use existing controls, semantic tokens, Lucide icons and light/dark styles. Give every new control/figure HelpTooltip context, labels, keyboard access and appropriate status/alert semantics. Reuse `/api/config/yaml`, generic `/api/tools/settings`, conflict receipts and Save & Apply (`ToolsPage.tsx:229`, `:308`, `:335`); no second configuration write/apply path.

Proposed reads are additive and metadata-only:

| Endpoint | Authorization/projection |
| --- | --- |
| Existing `GET /api/calls/{id}/details` | Add `message_saves` summary: count, outcome counts, pending count, observed_at. Existing calls.read and record scope. |
| Proposed `GET /api/calls/{ref}/message-saves?cursor=…&limit=20` | Maximum 20 rows/page, opaque continuation, record-scoped calls.read. Operation ref, state/outcome/reason, timestamps, attempt count and safe tool label only. Content remains separately protected by calls.content/redaction. |
| Proposed internal `/internal/message-saves/status` | Existing signed Admin-to-engine boundary; readiness/counts only. No unauthenticated loopback exception, tokens in browser or execution endpoint. |

Admin reads journal metadata off-thread without requiring a running engine. Server redaction and non-admin opaque identifier projection happen before JSON serialization; hiding client components is insufficient. No journal bodies, raw errors or responses reach the browser. Recording off does not create a new journal browsing screen.

## 8. Privacy, operational compatibility and qualification

Persist the minimum executable payload only while needed; purge terminal payloads including failed and uncertain outcomes; no journal payload or new message-body projection is served by APIs; existing retained Transcript/content access remains unchanged under calls.content/redaction. Align metadata retention with history, proposing a bounded 30-day metadata default when recording is off. Erasure and retention must fence work, purge private content and prevent history resurrection atomically in the shared store. Existing Call History privacy/delete-all and retention workflows must erase journal entries in the same transaction using reserved references/date filters, including parentless entries with recording off. Per-record deletion covers its bound operations; existing bulk purge handles entries with no targetable parent, without synthetic rows. The existing confirmation dialog shows affected pending count and cancel-unsent/purge effects, never claims to undo delivery. No new queue execution buttons/endpoints, and disabling recording does not cancel work. Backend tests cover parentless/history-off erasure. Existing file protection is the baseline; this contract makes no new encryption-at-rest claim. Clearly explain the message-saving purpose even when recording is disabled. Logs, exports and CLI summaries contain no credentials, raw responses or full transcripts. Existing calls.content, record scope and redaction never widen.

Back up the configured SQLite path and restore markers, not a guessed default or YAML alone. Validate operation schema/data/config compatibility in upgrade checks and record exact running engine/config fingerprints. Existing SQLite online snapshot and full restore paths must include the tables. Update tool/API/configuration, permissions, backup/restore, retention and troubleshooting documentation; existing export/CLI summaries may expose the same safe additive status, with no new CLI command.

Implementation phases are bounded: (1) speech/capability/latency spike with explicit go/no-go; (2) agreed acceptance tests and reference receiver; (3) durable store, shared executor, permission/reconciliation integration; (4) existing-surface UI/API/docs; (5) qualification at a frozen head. Run targeted tests after relevant changes, then final CI/review once per repository freeze policy.

Exit requires every #976 case (reported 92, verify exact command/head), transfer/completion/DNC/callback/cleanup and feature-off provider regressions; migration/history/export/privacy/Agent-policy tests; fault injection at each crash boundary with two workers, lease expiry, new caller data, correction and late proof; recording-off, retention, resource revocation and old-snapshot restore tests. Synthetic receipts prove deterministic behavior only.

Separately qualify actual configured cloud and local models with qualified receivers covering both deduplicated retry and nonidempotent uncertainty. Authorized real PBX calls must demonstrate normal save, sequential messages, correction, interruption, hangup continuation, honest uncertain speech and restart reconciliation. Record exact endpoint/model/receiver/config, frozen revision, sanitized evidence, call references, latency/cost and operator acceptance. Coordinate any paid or shared-environment qualification separately. Record only checks actually run; rollout requires the qualification gates and maintainer review.
