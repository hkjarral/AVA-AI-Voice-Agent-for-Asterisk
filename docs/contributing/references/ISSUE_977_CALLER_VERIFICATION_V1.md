# Core caller identity contract

[Design and work sign-up on #977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977#issuecomment-8132194294) · [Core types](../../../src/core/caller_identity.py) · [Synthetic examples](../../../tests/test_caller_identity.py)

**Disabled by default.** Core now uses this contract in the
[tool dispatch guard](CALLER_ACCESS_DISPATCH.md). Tests supply a trusted
policy factory. [Operator rules](../../Caller-Verification.md) can restrict
access. There is no live PIN collection, store or verifier here. Do not rely on this
contract alone to protect a deployed action.

## Before dispatch

Core must resolve the canonical tool, resource, arguments, tenant and Agent from
trusted state. Check global disables, the Agent allowlist, resource permissions
and any required consent independently. Model output, tool results, caller ID
and MCP text cannot supply proof or set permissions. A number may locate a
candidate. Missing or ambiguous profiles cannot unlock protected data.

Create one fresh `CallScope` and `VerificationSession` per owning call and Agent.
Keep them with the `CallSession` owner under `SessionStore`. Serialize
all operations on its event loop. Never copy, persist or restore them. Create a
fresh immutable `AccessRequest` for each action. Keep its exact resolved
arguments with the owner, outside the identity object. Even identical requests
have distinct identities. Discard a superseded action and revoke its challenge
before changing arguments, target or owner.

| Inputs to `check` | Decision |
| --- | --- |
| Wrong owner, closed call, invalid policy or missing existing permission | DENY |
| Same request with a pending challenge and a changed policy | DENY and revoke the challenge |
| No verification rule at any level and ordinary permission granted | ALLOW |
| Protected but disabled, no matching candidate, or conflicting requirements | DENY |
| Permitted method and candidate without a matching live grant | VERIFY |
| Permitted method and candidate with a matching live grant and fresh permission | ALLOW |

After revocation, evaluate any new request from scratch under the current
policy. A retry has no inherited permission or proof.

Use the intersection of global, Agent and tool requirements. NONE adds no
restriction. EITHER accepts PIN or EXTERNAL. PIN plus EXTERNAL denies both.
For instance a PIN can identify a local preference profile. Reading a customer
record can require EXTERNAL plus access to that specific record. Matching
subject text across methods or tenants never links accounts. Invalid protected
configuration must block the operation. Never replace a parsing error with the
default public policy.

## Challenge and lifetime

1. Only VERIFY can start a challenge. `begin` replaces the previous grant or
   challenge and returns an opaque, single-use ticket. Keep it inside Core.
   The trusted verifier must independently check the proof and bind its result
   to that attempt. Pass failure as `None`. Never pass the candidate as proof.
2. `complete` requires the current ticket, original request, exact verified
   tenant, opaque subject and method, unchanged policy and fresh permission.
   A wrong result consumes the current attempt. A late reply for a different
   ticket cannot disturb the new one. Success records identity only.
3. Recompute permissions and call `check` after waits, immediately before
   dispatch, before releasing private results and before writes. An ALLOW
   result is a point-in-time decision. Action confirmation, consent, retry
   safety and idempotency remain the operation owner's responsibility.
4. Challenge timeout starts at issue. Grant lifetime starts at verification
   and never slides. Both use monotonic seconds and expire on access at the
   deadline. The future owner must also cancel timers, media and queued work
   on timeout, and invoke `revoke()` on profile reset, cancellation or policy
   changes. Revoke on transfer reservation. Call `close()` on definitive ownership loss or termination. Start empty on
   restart, even when identifiers repeat.
5. Apply the same check to every execution route including retries, recovery,
   native, HTTP, MCP and modular continuations. Deny unsupported protected
   routes. Keep subject and action data out of logs and receipts. Suppressing
   object representations does not make serialization safe.

## Private keypad entry

[`PrivateKeypadEntry`](../../../src/core/private_keypad.py) collects one six-digit PIN for one ticket. It is tested
with [synthetic media and a synthetic verifier](../../../tests/test_private_keypad.py). **No live path uses it.**
Without a PIN candidate it refuses before the challenge starts, also when the policy accepts EITHER.

1. It requires isolation of recording, transcription and upstream audio through `KeypadMedia.isolate` before the first prompt. If
   that is not confirmed, or stops being true later, it refuses and discards the input.
2. While it is active, `digit` consumes every key, so none reaches ordinary keypad turns.
3. An entry that is not exactly six digits is cleared and the whole PIN is asked for again, on the same ticket and
   the original deadline. The number of prompts is bounded. A submitted wrong PIN consumes the ticket.
4. `cancel` on transfer, handoff or hangup discards the input and grants nothing.
5. Once isolation has started, restore is attempted once. Media with a new owner is left alone. A failed restore is
   raised and grants nothing. Identity is recorded only after a successful restore.

Live use still requires a `KeypadMedia` for each transport and provider, key routing,
a protected verifier with profile limits and a trusted policy binding. Refuse entry
if recording isolation is uncertain, including recordings started by the dialplan.
Never stop or restart a recorder owned elsewhere. Call `cancel` if isolation ends
before `restore` because privacy is sampled between steps and on key presses.

Cancel entry even during restore. Revoke proof on a reversible transfer and close
the verification session on definitive handoff or hangup. Discard buffered tones
before resuming media and drop late digits from an unfinished PIN in the event
router. After restore the keypad itself no longer consumes them.

## Integration boundaries and credit

Thanks to [Oliver Maller](https://github.com/olliemaller) for the shared
verification proposal on [#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977)
and [Ishaan](https://github.com/ishaanxgupta) for the identity shape and PIN
privacy discussion on [#1050](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1050).
Please claim one piece on #977 and confirm ownership before starting.

- Maintainers coordinate the Core contract, dispatch enforcement and external
  verifier. Private keypad entry needs a separate media and recording review.
- Admin owns the [caller PIN store](ISSUE_977_CALLER_PIN_STORE_V1.md), its limits and reset.
- Keep #1050 independent. The later [memory adapter](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/997)
  maps only a current verified identity using tenant, subject and the explicit
  `pin` or `external` trust value. Never release waiting writes on a stale reply.
  Propagate identity loss and preserve memory's separate consent and teardown rules.
  No second verifier belongs in memory.

Run `python -m pytest -q tests/test_caller_identity.py tests/test_private_keypad.py tests/test_caller_access.py`
for deterministic examples. Live verification, recording isolation and additional
native effects still need separate implementation and qualification.
