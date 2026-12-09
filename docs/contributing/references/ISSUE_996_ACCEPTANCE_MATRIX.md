# Issue #996: message-save acceptance matrix

Maps the requirements of [message-save lifecycle contract v1](ISSUE_996_MESSAGE_SAVE_CONTRACT_V1.md)
to test IDs. Every row is a case of `tests/test_message_save_acceptance.py::test_matrix_row[<ID>]`;
`test_matrix_document_lists_the_same_rows_and_statuses` keeps this table and the test module in step.

The matrix has 91 requirement rows; the acceptance module collects 93 cases including
two checks of the matrix and its dependency wiring. Skipped cases are not delivered runtime functionality.

Statuses:

- `pending`: needs an interface that does not exist yet; the case is skipped with
  `#996 pending: <interface>`.
- `covered`: named test files hold the evidence (an existing suite, or tests added with this
  matrix); the case checks it is present.
- `live-only`: qualified on a real endpoint, receiver or PBX call, never by synthetic receipts.

Synthetic receipts prove deterministic behaviour only (contract section 8).

## Section 4: lifecycle

| ID | Requirement | Interface or evidence | Status |
| --- | --- | --- | --- |
| `L-01` | `draft` is live and nondurable; it may only become `queued` or be discarded. | MessageOperationStore lifecycle | pending |
| `L-02` | `queued` may only become `dispatching`, or `completed` with `cancelled`, `expired` or `blocked`. | MessageOperationStore lifecycle | pending |
| `L-03` | `dispatching` becomes `retry_wait` only with proven retry safety, otherwise `completed` with a classified outcome. | claim_ready/record_attempt | pending |
| `L-04` | `retry_wait` becomes `dispatching`, or `completed` on deadline or revocation. | claim_ready/record_attempt | pending |
| `L-05` | `completed` is terminal: later evidence is appended, only the current reconciler refines `accepted`/`uncertain`, never an automatic redispatch. | reconcile | pending |

## Section 4: outcomes, receipts and retry

| ID | Requirement | Interface or evidence | Status |
| --- | --- | --- | --- |
| `O-01` | `saved` needs an explicit qualified business acknowledgment; only then "Your message was saved." | receipt classification + status templates | pending |
| `O-02` | `accepted` is never saved or delivered; generic legacy success is at most `accepted`; after `accepted` no further send, only bounded lookup. | receipt classification + reconcile | pending |
| `O-03` | `delivered` needs explicit delivery acknowledgment and is never inferred from acceptance. | receipt classification | pending |
| `O-04` | `failed` needs authoritative failure or no-side-effect evidence. | receipt classification | pending |
| `O-05` | A timeout or deadline after possible I/O is `uncertain`, never `expired` or `failed`. | dispatch_detached timeout classification | pending |
| `O-06` | `cancelled` only by explicit cancellation before dispatch; it does not undo external work. | MessageDecision cancel_message + fences | pending |
| `O-07` | `expired` only when the deadline passes while definitely unsent. | deadline scheduler | pending |
| `O-08` | `blocked` when current policy, resource or schema eligibility denies dispatch before I/O. | dispatch_detached pre-I/O revalidation | pending |
| `O-09` | "Your message is queued for saving" only after durable admission commits. | admit + status templates | pending |
| `O-10` | Lookup attempts are read-only and bounded, never use the send path and never consume a send attempt. | reconcile lookup attempts | pending |
| `O-11` | A nonidempotent unknown send becomes `uncertain` with no automatic resend. | MessageSaveCapability retry_mode=never | pending |
| `O-12` | A stable receiver key is used only under a qualified dedup/lookup contract, across every attempt of one operation/revision. | MessageSaveCapability retry_mode=dedup_lookup | pending |
| `O-13` | Size, count, pending, deadline and timeout limits give an explicit safe rejection or outcome and never affect ordinary calls. | admit limits | pending |
| `O-14` | Lease and fence: a stale worker cannot update the aggregate; its late proof is appended to its own attempt. | claim_ready lease/fence | pending |
| `O-15` | An old or late result never overwrites cancellation, erasure or a newer decision. | record_attempt fences | pending |
| `O-16` | Speech per outcome is exactly the permitted template: saved, accepted ("saving is not confirmed"), delivered, failed, uncertain ("I can't confirm…"), and nothing stronger. | status templates | pending |
| `O-17` | Receiver network timeout clamp (proposed 30 seconds) and attempt cap (proposed three, only when retry-safe) are enforced; both are proposed limits, to be frozen after qualification. | dispatch_detached limits | pending |
| `O-18` | Count/size/deadline enforcement occurs before admission and under transactional capacity checks where concurrent admission can race. | admit limits | pending |
| `RX-01` | Reference receiver, dedup mode: same key gives the same result once, lookup by key, explicit `saved` vs `accepted`, changed content on a used key refused. | tests/test_message_save_receiver.py | covered |
| `RX-02` | Reference receiver, nonidempotent mode: reply dropped after apply (the uncertain path); a resend duplicates the side effect. | tests/test_message_save_receiver.py | covered |

## Section 5: hangup, revocation, crashes and restore

The first ten rows are the failure-boundary table; with two workers they are also the fault
injection required by section 8 (`X-11`).

| ID | Requirement | Interface or evidence | Status |
| --- | --- | --- | --- |
| `F-01` | Crash before admission commit: no dispatch, no durable acceptance. | admit | pending |
| `F-02` | Committed intent, proven before dispatch: claim, revalidate, resume. | claim_ready | pending |
| `F-03` | Dispatch marker committed but send uncertain: reconcile; safe dedup retry only, otherwise `uncertain`. | reconcile | pending |
| `F-04` | Request sent or response received but result commit lost: same ambiguity rule, never trust lost process memory. | reconcile | pending |
| `F-05` | Terminal result committed, projection or voice response lost: reproject the same evidence, never resend. | project_status | pending |
| `F-06` | Lease expires while the old request runs: local updates fenced, remote ambiguity remains. | claim_ready lease/fence | pending |
| `F-07` | Explicit cancel or supersede before I/O: fence and terminalize old work atomically. | MessageDecision cancel/update + fences | pending |
| `F-08` | Cancel or correction after possible I/O: evidence kept, no claim of external undo. | MessageDecision cancel/update + fences | pending |
| `F-09` | Privacy erase: fence and cancel unsent work, purge payload; dispatched work keeps a minimal noncontent tombstone and no-replay marker. | privacy erase in shared store | pending |
| `F-10` | Restore of an older snapshot: all restored work, including formerly unsent rows, is marked for reconciliation; never a blind resend. | restore marker | pending |
| `F-11` | Caller hangup suppresses further speech but does not cancel an admitted save. | engine hangup integration | pending |
| `F-12` | Agent disable/delete, tool access removal or changed receiver identity blocks unsent work; a replacement resource inherits no authority. | dispatch_detached pre-I/O revalidation | pending |
| `F-13` | Unverified or changed credential principal blocks unsent work with `credential_binding_unverified` / `credential_principal_changed`; no retargeting. | credential binding proof | pending |
| `F-14` | Feature or managed-mode off stops new admission only; active calls keep their captured mode. | tools.message_recovery.mode | pending |
| `F-15` | On restart, dispatching and expired leases are reconciled before workers resume; restore markers apply before workers start. | startup reconciliation scan | pending |
| `F-16` | An unsupported operation schema fails readiness explicitly before workers run. | operation schema compatibility gate | pending |
| `F-17` | Credential values and signed headers are never persisted; only credential references are stored and resolved just in time. | PreparedMessage credential references | pending |
| `F-18` | New-call target, prompt or unrelated-tool changes neither retarget nor invalidate admitted jobs; only the actual receiver/schema/account fingerprint counts. | receiver fingerprint | pending |

## Section 6: decision gate and truthful speech

| ID | Requirement | Interface or evidence | Status |
| --- | --- | --- | --- |
| `G-01` | Every eligible turn passes the typed decision gate before any generated text reaches TTS. | decide_turn | pending |
| `G-02` | Exactly one complete control call is parsed; accompanying content is rejected. | decide_turn | pending |
| `G-03` | Wrong or multiple function names are rejected. | decide_turn | pending |
| `G-04` | Invalid enums, fields or references are rejected. | decide_turn | pending |
| `G-05` | Truncated output is rejected. | decide_turn | pending |
| `G-06` | Timeout is rejected. | decide_turn | pending |
| `G-07` | The probe's parsing and classification of capability replies (single named call, truncation, timeout, wrong/multiple names, accompanying content) never over-claims support. | tests/test_probe_message_save_capability.py | covered |
| `G-08` | The control function is never a registered business tool. | decide_turn | pending |
| `G-09` | Malformed, ambiguous or incomplete proposals give clarification and no write; no tool-free prose fallback. | decide_turn | pending |
| `G-10` | Status, clarification and cancellation speech uses engine-owned templates from durable receipts; tool `speak` text or LLM prose cannot substitute. | status templates | pending |
| `G-11` | While a message is collecting, admitted, dispatching or uncertain, arbitrary prose that could override its status is suppressed. | decide_turn prose suppression | pending |
| `G-12` | Feature-off behaviour, payloads, timing and tool routing stay compatible; native-provider paths are untouched. | tools.message_recovery.mode | pending |
| `G-13` | Languages other than English need localized templates and real-model cases; no silent English fallback. | localized status templates | pending |
| `G-14` | Feature-off and feature-on TTFA p50/p95, decision completion, receiver acknowledgment latency and cost are measured per endpoint; a baseline over the goal is recorded as such. | probe + live TTFA qualification | live-only |
| `G-15` | Message references are server-issued and conversation-scoped; model-chosen operation IDs are invalid. | MessageDecision references | pending |
| `G-16` | Endpoint capabilities (named choice, `required`, parallel suppression, strict schemas, `response_format`, streamed single-call parsing) are probed on each exact endpoint/model, never presumed. | probe run per endpoint/model | live-only |
| `G-17` | Real-model qualification of false "saved" claims and missed message intent in natural conversation, with recorded error rates. | real-model regression qualification | live-only |

## Section 8: exit requirements

| ID | Requirement | Interface or evidence | Status |
| --- | --- | --- | --- |
| `X-01` | Every #976 case passes. See the dependency note below. | tests/test_pipeline_message_recovery.py | covered |
| `X-02` | Transfer regressions. | tests/test_pipeline_transfer_recovery.py | covered |
| `X-03` | Completion and DNC regressions: completion in the first file; DNC writes, idempotent retries, durable queueing and callback/DNC precedence in the second. | tests/test_conversation_completion.py, tests/test_vicidial_integration.py | covered |
| `X-04` | Callback regressions. | tests/test_record_callback_request.py | covered |
| `X-05` | Cleanup regressions. | tests/test_runtime_state_cleanup.py | covered |
| `X-06` | Feature-off provider regressions under the new mode setting. | tools.message_recovery.mode | pending |
| `X-07` | Migration tests for the operation tables. | message_operations migration | pending |
| `X-08` | History and export projection tests. | project_status + call export | pending |
| `X-09` | Privacy erasure, including parentless and history-off entries. | privacy erase in shared store | pending |
| `X-10` | Agent-policy `inherit\|off` narrowing tests. | Agent policy message_recovery scope | pending |
| `X-11` | Fault injection at each crash boundary (`F-01` to `F-10`) with two workers. | two-worker fault injection harness | pending |
| `X-12` | Lease expiry. | claim_ready lease/fence | pending |
| `X-13` | New caller data during a pending save. | MessageDecision update_message | pending |
| `X-14` | Correction before and after possible I/O. | MessageDecision update_message | pending |
| `X-15` | Late proof from an old worker. | record_attempt late evidence | pending |
| `X-16` | Recording off (`CALL_HISTORY_ENABLED=false`). | MessageOperationStore with history off | pending |
| `X-17` | Retention. | retention in shared store | pending |
| `X-18` | Resource revocation. | dispatch_detached pre-I/O revalidation | pending |
| `X-19` | Old-snapshot restore. | restore marker | pending |
| `P-01` | Terminal payloads are purged, including failed and uncertain outcomes; no journal payload or message body is served by APIs. | payload purge in shared store | pending |
| `P-02` | Logs, exports and CLI summaries contain no credentials, raw receiver responses or full transcripts. | log/export redaction | pending |
| `P-03` | Backup and restore (online snapshot and full restore) include the operation tables and restore markers from the configured SQLite path. | SQLite snapshot/restore paths | pending |
| `LQ-01` | Actual configured cloud and local models qualified, with exact endpoint/model/config and frozen revision. | cloud and local model qualification | live-only |
| `LQ-02` | Qualified receivers covering deduplicated retry and nonidempotent uncertainty. | qualified dedup and nonidempotent receivers | live-only |
| `LQ-03` | Authorized real PBX call: normal save. | real PBX call: normal save | live-only |
| `LQ-04` | Authorized real PBX call: sequential messages. | real PBX call: sequential messages | live-only |
| `LQ-05` | Authorized real PBX call: correction. | real PBX call: correction | live-only |
| `LQ-06` | Authorized real PBX call: interruption. | real PBX call: interruption | live-only |
| `LQ-07` | Authorized real PBX call: hangup continuation. | real PBX call: hangup continuation | live-only |
| `LQ-08` | Authorized real PBX call: honest uncertain speech. | real PBX call: honest uncertain speech | live-only |
| `LQ-09` | Authorized real PBX call: restart reconciliation. | real PBX call: restart reconciliation | live-only |

### `X-01` and #976

`X-01` depends on #976 (head aca60321: 102 `CALLER_REQUEST_CASES` rows); main 9b38cebd has 7
inline rows. `test_x01_reuses_the_existing_caller_request_rows` imports the rows from
`tests/test_pipeline_message_recovery.py` rather than copying them: `CALLER_REQUEST_CASES` when
present, otherwise the inline rows on `test_caller_message_request`.

## Capability probe and reference receiver

- `scripts/probe_message_save_capability.py` records, for one exact endpoint/model, the gate
  capabilities in `G-16` (its parsing is `G-07`) and the feature-off LLM first-token latency used by `G-14`. It feeds
  qualification; it does not qualify anything by itself. One socket watchdog interrupts
  connected TLS, response headers and body reads, including delayed EOF; late results are
  rejected after parsing and response cleanup too. DNS resolution and initial TCP connection
  establishment/address iteration happen before socket registration and cannot be interrupted
  by this watchdog; urllib's connection timeout still applies.
  The probe refuses every redirect, so no request (or API key) follows a 3xx to another URL;
  proxy settings from the environment and default certificate verification are
  unchanged. A check reports "yes" or "not refuted" only after every requested repeat has run,
  in both parallel-call cohorts; a budget- or guard-cut check is "inconclusive". Streamed
  replies are decoded as strict UTF-8, and an invalid byte is `bad_chunk`. The probe parses one
  completion only: an `--extra-body` `n` other than integer `1` is a usage error before any request, and a
  reply with more than one choice or a nonzero/malformed choice index is `invalid_response` (non-streamed)
  or `bad_chunk` (streamed), never pooled into one call. An omitted index counts as `0`, and empty-choice
  SSE usage frames are ignored.
- `tests/qualification/message_save_receiver.py` is the reference receiver behind `RX-01`, `RX-02`
  and `LQ-02` (test and qualification use only).
