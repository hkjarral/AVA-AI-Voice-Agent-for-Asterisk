# Caller verification at tool dispatch

[Identity and policy](ISSUE_977_CALLER_VERIFICATION_V1.md) · [Runtime binding](../../../src/tools/caller_access.py) · [Synthetic examples](../../../tests/test_caller_access.py)

**Disabled by default.** This is the Core enforcement layer for
[#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977).
[Operator rules](../../Caller-Verification.md) narrow trusted policy. Without a
factory, a generation with restrictions installs a guard with no candidates
or proof source. Protected work stays blocked. For in-call actions the guard
checks the Agent's enabled tool list, including global opt-outs and platform
limits, and any narrower provider list. Pre/post-call jobs retain their
own phase-specific selectors. Existing installations gain no authentication by upgrading.

## How the call owner supplies policy

1. Trusted engine code supplies an optional `caller_access_factory` on a
   `ToolRuntimeGeneration`. The factory must create a new `CallerAccess` for the
   exact session after Agent resolution. YAML, caller metadata, model arguments
   and MCP output cannot supply this callable. Invalid setup fails closed.
2. Supply canonical Agent tool names and a synchronous resolver. It receives a
   canonical tool name and a detached copy of the arguments. Resolve an
   operator-approved resource and candidate from trusted state. Return
   `ToolAccess` with existing permissions, including global enables and resource
   limits, and a `VerificationPolicy` with global, Agent and tool requirements.
   Reject ambiguous targets and unknown policy. Never trust a model-supplied
   permission, subject or destination. For background jobs resolve the rule
   using empty arguments and deny any action that needs a live caller.
3. A verifier uses the call's `verification` session and the original
   `AccessRequest`. Only the current ticket can create proof. The dispatcher
   never collects credentials, prompts, replays an action or grants consent.
   Both VERIFY and DENY block dispatch here. A future orchestration layer must
   bind the approved action to the original attempt and re-evaluate before use.
4. Supply an asynchronous `is_current` callback for the authoritative subject.
   A negative, unavailable or timed-out check fails closed. A later grant cannot
   release a previous operation's result. An accepted external operation cannot
   be recalled. Reconcile uncertain delivery at the destination before retrying.

## Execution boundaries

The five provider tool adapters, engine event handler, modular calls,
continuations and recovered message saves use `execute_in_call_tool`. They
retain existing tool enablement, turn ownership and resource checks. Guarded
invocations also require the original session, Agent, registry, tool instance,
arguments, target and permission. A protected invocation requires a current
matching identity and a nonempty invocation ID (up to 512 characters).
The first 1,024 protected IDs are retained per call. Repeated IDs and overflow
are denied. This is per-call duplicate prevention. It cannot deduplicate a
new ID or replace a durable application-specific journal.

| Boundary | Additional check |
| --- | --- |
| Native metadata correction | Verify local permission and grant again inside the session-store lock before mutation. |
| In-call HTTP | Recheck before summary generation and sending. Suppress protected payload traces and disable redirects. |
| MCP | Recheck after context preparation. For stdio the deadline includes the write lock and final check. For Streamable HTTP check after discovery and before the tool POST. Enforce device scope on the server too. |
| Result | Revalidate before returning a protected response from dispatch. A stale result becomes a generic denial. |
| Pre-call, automatic email and post-call jobs | Never borrow live proof. Protected jobs are refused. |

On a bound call, history omits arguments, targets and messages for protected
invocations and all failures, including cancellation before authorization.

The engine's one-shot message recovery can finish an already admitted public
save after hangup. It uses the original call, Agent, receiver and arguments
and rejects a replacement owner. It cannot use a grant or dispatch a transfer.
Ordinary in-call requests without a resolvable owner are refused. An exception
from a protected tool reports an unknown outcome without transport diagnostics,
so modular follow-up execution can stop before the next action.

A public Live Agent handoff rechecks the selected extension against
`live_agent_transfer`. When delegating to a named destination it also requires
`blind_transfer` on the Agent allowlist and a public rule for that destination.
A direct extension does not need a blind-transfer default.

Other native tools remain available under their existing public permissions.
A protected tool without an explicit effect check is refused. Before opting a
new tool in, add checks after preparation and at each commit point, cover
cancellation and uncertain completion, and test that denial causes zero writes.
Do not hold the shared session-store lock across network waits.

Call replacement, handoff and cleanup retire proof. Reservations revoke the
current grant immediately. A public `cancel_transfer` can still cancel an
uncommitted transfer. After cancellation or a confirmed handoff rejection
the same owner can verify again. A fresh call starts empty. Never restore proof from history,
backups or transcripts. Future live integration must also cancel private media
and pending memory operations, handle late digits and prevent private data from
reaching speech, recordings, history and diagnostics after access loss.

## Coordination and testing

Oliver Maller owns the private keypad and PIN store work. Ishaan Gupta
contributed the independent memory contract. Core owns enrollment orchestration,
the policy binding and tool enforcement. The separate memory adapter must
honor both verification loss and memory-specific approval and erasure rules.
See [the agreed handoff](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977#issuecomment-8136538537).

Run `python -m pytest -q tests/test_caller_identity.py tests/test_caller_access.py tests/test_caller_policy.py tests/test_caller_enrollment.py`
and the tool, MCP, transfer and recovery suites. Synthetic tests exercise the
trusted factory and fake authority. They do not qualify a live verifier,
recording isolation, provider delivery, PIN storage, or recovery after restore.
