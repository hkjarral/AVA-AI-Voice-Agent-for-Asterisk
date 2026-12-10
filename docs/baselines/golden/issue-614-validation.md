# Issue #614 Outbound Post-Answer Safety-Net Validation

Issue-scoped validation evidence for fail-closed verification of post-answer
outbound safety-net channel-variable writes, bounded read-back reconciliation,
consent enforcement on AMD return, and restart recovery across the AMD hop.
This record is not a release validation gate: live PBX scenarios that have not
yet been executed against Asterisk are explicitly marked **NOT RUN** until live
call-ID evidence is collected before merge. The automated suites listed below
have not been run for this revision either; their gates stay **NOT RUN** until a
CI job or attached run output for this exact revision supports a result.

## Candidate

- **Issue:** #614 (`fix(outbound): harden post-answer safety-net writes with fail-closed verification`)
- **Base:** `main`
- **Database migration:** additive, on startup. `OutboundStore` adds a nullable
  `outbound_attempts.agent_routing_method` column (the per-attempt routing snapshot)
  and backfills it once for unfinished attempts (`ended_at_utc IS NULL`) from the
  routing in effect at migration time: the lead's `agent_routing_method` when the lead
  has a `context_override`, otherwise the campaign's, normalized to `ai_agent` or
  `ai_context`. Attempts still missing a snapshot fail closed
  (`routing_snapshot_missing`) on restart recovery and hybrid attach.
- **Action ownership migration:** nullable `outbound_attempts.action_owner`, required
  before the store becomes ready. An atomic claim binds the current attempt to its
  actual channel before HUMAN attachment or MACHINE action. Claims are cleared with
  terminal persistence; live or uncertain foreign claims are not reclaimed by age or
  boot-token difference. Recovery requires confirmed claimed-channel absence and a
  transactional token/channel match; an operator drain must establish that channel
  absence rather than independently authorize clearing a claim.
- **Configuration migration:** none (existing `aava-outbound-amd` dialplan contract preserved)
- **Live target:** pending Asterisk 20 live call-ID pass (e.g., `voiprnd` or contributor lab)

## Automated gates

| Gate | Result |
|---|---|
| ARI tri-state channel variable write tests | NOT RUN — no local or CI run recorded for this revision; covers `tests/test_ari_client_dialplan_validation.py` (`set_channel_var_result` 2xx/4xx/5xx/3xx/malformed/exception + backward-compatible `set_channel_var`) |
| Post-answer safety-net lifecycle & failure-mode tests | NOT RUN — no local or CI run recorded for this revision; covers `tests/test_outbound_safety_net.py` (happy paths, 4xx rejections, 5xx/exception reconciliation, 404 channel disappearance, consent fail-closed, HUMAN routing refresh, cleanup idempotency, log/error redaction, ringing & AMD restart recovery) |
| Outbound `custom_vars` isolation & confirmation tests | NOT RUN — no local or CI run recorded for this revision; covers `tests/test_outbound_custom_vars.py` |
| Outbound voicemail toggle & completion ownership tests | NOT RUN — no local or CI run recorded for this revision; covers `tests/test_outbound_voicemail_toggle.py` |
| Outbound scheduler & AMD handoff safety tests | NOT RUN — no local or CI run recorded for this revision; covers `tests/test_outbound_scheduler_safety.py` |
| Outbound SQLite store & runtime-context recovery tests | NOT RUN — no local or CI run recorded for this revision; covers `tests/test_outbound_store.py` (campaign vs. lead `agent_routing_method` recovery) |
| Combined focused outbound suite | NOT RUN — no local or CI run recorded for this revision; command: `pytest -v tests/test_ari_client_dialplan_validation.py tests/test_outbound_safety_net.py tests/test_outbound_custom_vars.py tests/test_outbound_voicemail_toggle.py tests/test_outbound_scheduler_safety.py tests/test_outbound_store.py` |

## Live call-path matrix

| Scenario | Call ID / evidence | Result |
|---|---|---|
| HUMAN (consent disabled): post-answer safety-net writes verified and routed to selected Agent | Live PBX pass required before merge. Simulated handler coverage only: `test_happy_path_answer_to_amd_to_human[0]` verifies safety-net variables and invokes the mocked hybrid attach handler; selected-Agent connection remains pending live validation | NOT RUN — live Asterisk call-ID pass pending |
| HUMAN (consent accepted): `AAVA_CONSENT_ENABLED="1"` read-back confirmed, DTMF `1` accepted, Agent connected | Live PBX pass required before merge. Simulated handler coverage only: `test_happy_path_answer_to_amd_to_human[1]` checks the `AAVA_CONSENT_ENABLED="1"` read-back and passes `"1"` and `"accepted"` directly to the AMD handler with AI attachment mocked; DTMF acceptance and Agent connection are not exercised and remain pending live validation | NOT RUN — live Asterisk call-ID pass pending |
| Consent denied (`2`) and consent timeout (no DTMF): idempotent `canceled` cleanup without AI attach | Live PBX pass required before merge; automated lifecycle covered by `test_consent_denied_and_timeout_use_idempotent_completion_with_retries` | NOT RUN — live Asterisk call-ID pass pending |
| MACHINE (voicemail drop enabled and disabled): `AAVA_VM_ENABLED` verified and voicemail policy honored | Live PBX pass required before merge; automated lifecycle covered by `test_happy_path_answer_to_amd_to_machine` | NOT RUN — live Asterisk call-ID pass pending |
| Required post-answer variable rejected (`4xx`) or unconfirmed (`5xx`/read-back failure): fails closed before AMD | `test_explicit_4xx_rejection_on_required_var_fails_closed`; `test_indeterminate_write_reconciles_when_readback_matches`; `test_indeterminate_write_missing_var_retries_once`; `test_indeterminate_write_and_indeterminate_readback_retains_ownership_and_fails_closed` | NOT RUN — automated test, result pending a recorded run; expected: automated verification of rejection, read-back reconciliation, single retry, and fail-closed cleanup |
| Channel disappearance (`404 Channel not found`) on required, recoverable, or optional write | `test_channel_disappearance_404_aborts_amd_even_for_optional_vars` | NOT RUN — automated test, result pending a recorded run; expected: aborts AMD handoff, records actionable error, and cleans up idempotently |
| Consent fail-closed guarantees (campaign lookup/flag error, `AAVA_CONSENT_ENABLED` read-back mismatch, `skipped`/empty HUMAN return) | `test_post_answer_campaign_lookup_or_flag_error_fails_closed`; `test_consent_enabled_readback_mismatch_fails_closed_even_after_204_write`; `test_human_amd_return_blocks_skipped_or_empty_consent_when_enabled`; `test_human_amd_return_fails_closed_when_campaign_unavailable_or_corrupt` | NOT RUN — automated test, result pending a recorded run; expected: never degrades enabled consent to disabled/default HUMAN path |
| Recoverable metadata hydration on HUMAN attach (`AAVA_CAMPAIGN_ID`, `AAVA_LEAD_ID`, `AAVA_OUTBOUND_PHONE`) | `test_explicit_4xx_non404_rejection_on_recoverable_or_optional_warns_without_values_and_continues`; `test_hybrid_attach_hydrates_missing_recoverable_metadata` | NOT RUN — automated test, result pending a recorded run; expected: warns without leaking raw values and hydrates missing fields from attempt/lead state |
| Engine restart while ringing and across AMD dialplan hop | `test_restart_while_ringing_recovers_campaign_ai_agent_routing_and_hands_off`; `test_restart_during_amd_hop_recovers_and_enforces_policy`; `test_restart_during_amd_hop_fails_closed_on_missing_or_corrupt_metadata` | NOT RUN — automated test, result pending a recorded run; expected: preserves campaign vs. lead `agent_routing_method` and enforces policy fail-closed |
| Post-test ARI/session/channel health after live campaign pass | Pending live PBX run (`runtime/health-after.json`) | NOT RUN — live Asterisk pass pending |

## Privacy and failure evidence

- **NOT RUN (automated, result pending a recorded run):** The two Engine-level privacy tests listed here mock
  the ARI write and do not inspect ARI transport logs or persisted SQLite rows.
  `test_post_rejection_duplicates_keep_engine_logs_and_mocked_error_private`
  checks captured Engine logs and the `error_message` argument passed to the mocked
  `finish_attempt()` for its supplied phone, name and custom-variable inputs.
  `test_explicit_4xx_non404_rejection_on_recoverable_or_optional_warns_without_values_and_continues`
  checks captured Engine warnings for its supplied phone/name inputs and asserts
  that no attempt is finalized.
- **NOT RUN (automated, result pending a recorded run):** Duplicate `ChannelDestroyed`, late `outbound_amd`, and stale-attempt
  watchdog runs after rejection are covered by tests asserting they do not overwrite `outcome="error"` or disturb a
  replacement attempt owner; failed hangup retains ownership until retry succeeds.

## Compatibility and rollback

- `ARIClient.set_channel_var() -> bool` retains its existing signature and return
  contract for unrelated callers (`TALK_DETECT`, VICIdial `AI_AGENT` override).
- Additive SQLite migrations: nullable `outbound_attempts.agent_routing_method`
  and its one-time backfill of unfinished attempts, plus nullable
  `outbound_attempts.action_owner` (see Candidate). Both columns are required before
  the store is ready. No Asterisk dialplan change is required.
- Coordinate Engine and Admin Store versions across every process sharing the
  outbound database before campaigns resume. Pause campaigns and drain all outbound
  calls on every Engine, including ringing calls and calls in AMD, before restoring
  the prior images. Do not resume a mixed-version Engine/Admin deployment. Pausing alone
  does not finish in-flight calls; the prior engine cannot recover attempt metadata
  for a call returning from AMD after it restarts. No database downgrade is required,
  since the prior image does not read the added nullable columns or honor action claims.
- Before re-upgrading from an older image that does not write routing snapshots,
  pause outbound campaigns and drain all outbound calls. Attempts created by that
  older writer have NULL snapshots even if the additive column remains after
  rollback; the next startup does not infer their original method from current
  lead or campaign settings, and unfinished attempts fail closed.
