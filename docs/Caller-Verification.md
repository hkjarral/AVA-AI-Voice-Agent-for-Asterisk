# Caller verification policy

**Off by default. No live verifier is connected.** Use these controls to
restrict tools. A protected action will be denied on this build. Callers
cannot yet set a PIN or complete a challenge. Keep sensitive resources
behind their existing access controls.

## Configure a restriction

1. In Admin, open **Tools → In-call → Caller verification**. Start with one
   tool on a test installation. Pick its registered name, then a method.
   Choosing a name alone makes no change.
2. Check the global and Agent rules too. They affect every matching tool,
   including hangup, transfer, pre-call lookups and post-call jobs. A
   background job cannot use an in-call grant. Leave the global requirement
   at **None** if public actions must stay available. System Phone uses
   separate operator authorization for its fixed tools and is outside this policy.
3. Save and apply the configuration. A policy-only change supports hot reload.
   Check the apply result. Use matching Admin and engine versions. An older
   engine may ignore the whole section even after a successful reload. Admin
   compares the saved policy to the running generation. If unconfirmed, keep
   sensitive tools disabled until the correct engine acknowledges the policy. Calls already admitted retain their previous policy,
   including any previous access. End those calls separately if access must
   stop immediately. On an edit conflict, reload and compare the latest rules
   before saving again.
4. To undo the restriction, remove the rule or select **Inherit** and apply.
   Turning verification off leaves protected actions blocked. Removing a rule
   never overrides another restriction or grants Agent permissions.

Use the Agent slug and canonical tool name. The engine recognizes Agent slugs
of 1–64 lowercase letters, digits or underscores for this policy. The editor
disables unsupported identifiers without truncating them. For example, use
`blind_transfer` for provider requests named `transfer_call`. A rule for a
missing name is retained, applies again if that name returns and does not
follow a rename. Review rules before renaming or reusing an Agent or tool.
When updating a policy through `POST /api/config/yaml`, include the last
read policy in `caller_policy_base` (an empty object on first creation).
A stale policy change returns HTTP 409. An invalid saved section can be
repaired in Raw Configuration using the original value as the baseline.
Check that the saved and applied `caller_policy_revision` values match.
Environment references must resolve consistently in Admin and the engine.
The catalog reflects the running engine. Check exact names in YAML for
Agent-local tools outside the catalog.

## Example for a test installation

This example blocks the named tool for all Agents, and **all tools** for
the Agent named `desk` until a compatible verifier is connected.

```yaml
caller_verification:
  enabled: true
  default: none
  agents:
    desk: either
  tools:
    customer_lookup: external
  ttl_seconds: 300
  challenge_seconds: 30
  allow_preference_enrollment: false
```

- Omit the section to keep existing behavior. The default is `none`, both
  switches are false, both maps are empty and the example shows the default
  time limits. Use integer seconds, 1–3600 for a grant and 1–120 for a
  challenge. An integration can impose shorter limits.
- Each rule narrows the methods allowed. `either` accepts `pin` or `external`.
  In the example, `desk` would need external verification for
  `customer_lookup`. Combining PIN only with external only denies both.
  Even with a future verifier, protected dispatch requires a tool with
  explicit commit checks. Currently only in-call HTTP, MCP and metadata
  correction declare that support. Other protected tools remain blocked.
  Use external verification and independent resource authorization for
  account data. Knowing a local PIN proves control of a preference profile.
- Settings contain no PIN, verifier address, credential, caller number or
  subject. Do not put them in YAML, prompts or tool arguments. Enrollment
  requires a trusted connection and explicit consent. It never signs anyone
  in, links accounts, or retries a pending action.

## Integration and recovery

Core's [dispatch guard](contributing/references/CALLER_ACCESS_DISPATCH.md)
and [enrollment flow](../src/core/caller_enrollment.py) use synthetic adapters
in tests. The latter accepts an eligible inbound voice call only. The
trusted adapter must distinguish confirmed absence from lookup failure.
An existing profile goes to verification. For a new profile the adapter must
confirm matching private entries and safe media restoration, then recheck
ownership and consent before an atomic create-only write. Bind the receipt
to the same attempt, tenant, call and Agent. Reconcile an uncertain write
with Admin before retrying. Always discard private state. A successful
enrollment still requires fresh verification and separate permission for
each memory operation.

The planned Admin vault is a dedicated private volume outside `admin_state`.
Only Admin may mount it. After a restore, missing state or uncertainty,
invalidate old credentials even if the database and vault match. Block protected
access pending audited administrator confirmation of reconciliation and
require fresh enrollment. Keep provider erasure pending until confirmed.
These are requirements for the separate Admin integration.

Thanks to [Oliver Maller](https://github.com/olliemaller) for the verification
proposal, private keypad work and [PIN store PR](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1088),
and [Ishaan Gupta](https://github.com/ishaanxgupta) for the
[memory contract](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/pull/1050).
Follow [#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977)
for the remaining integration and qualification work.
