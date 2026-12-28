# Caller memory contract

Caller memory lets a caller approve a short note on one call and have an authorized Agent recall it on a later call. This page describes the provider-neutral contract in `src/caller_memory/`. It is not registered as a tool, connected to calls or configurable yet, so installing it changes nothing.

## Responsibilities

| AVA | Memory provider |
| --- | --- |
| Caller verification, tenant isolation, consent, Agent permissions and the note journal | Storing, searching and deleting notes under an opaque scope |

AVA omits phone numbers, customer IDs, tenant names and Agent names from provider identity metadata. Approved note text and search queries may still contain identifiers. Treat both as private. The note filter is not a general redactor. The scope is a keyed hash of the tenant, the trust level and the verified subject. PIN and external identities for the same person therefore have separate scopes and are never merged.

## One session per call

`CallerMemorySession` holds everything one call may do. Trusted engine code drives identity and consent. A model may only supply the note text, the reference of a note it was given and the search query.

| Method | Called by | Behavior |
| --- | --- | --- |
| `verified(identity)` | Verification | Binds the identity to this call, then saves notes the caller approved before enrolling. |
| `drop_identity()` | Verification | Clears the identity and unsaved work. Use on identity loss or replacement. Preserve approved notes during initial enrollment. |
| `handoff(agent)` | Engine | Clears the identity and unsaved work, even if the call returns to the same Agent. |
| `cancel()` | Engine | Abandons unsaved work and keeps the identity. |
| `end()` | Engine | Discard queued approvals, including those awaiting their turn after verification. Only saves that already entered journal.begin with consent and identity may finish after normal hangup. |
| `propose(text, replaces)` | Tool | Returns the exact text to read back. A replacement includes the old text and needs delete permission. |
| `read_back_finished(reference, turn_index)` | Engine | Records the first completion of that exact note. Duplicate events cannot move the approval turn. |
| `answer(turn)` | Engine | Handles the caller's next turn. |
| `recall(query)` / `withdraw(note_id)` | Tool | Need a verified identity and read or delete permission. |

Use the shared Core identity types. The future adapter must accept only the current
verification ticket and generation for this call, subject and Agent. Bind answers
to the read-back at capture time and prevent overlapping prompts. Never pass a
late reply across a handoff. If a journal operation raises, the attempted write
requires reconciliation. Retry only untouched approvals on a fresh verification
of the same current identity. Never infer failed activation from a lost reply.

## Rules

- Caller ID never unlocks memory.
- Only an unconditional yes in the turn directly after the finished read-back approves a note. Any other turn closes the proposal. The default check understands English. Pass `read_answer` for another language.
- A recall checks identity and permissions again after every wait. Losing either one abandons it.
- An approved save is abandoned if the call is cancelled or handed off, the identity changes or the Agent loses permission. Hanging up does not abandon it. The last check runs inside the journal's activation, in the same step that makes the note active, because a check after activation would be too late to keep the old note.
- The old note stays active until the provider accepts its replacement and that last check passes. The journal then switches both in one step.
- A withdrawal is checked when it starts. It then finishes even if the call ends, is handed off or loses permission, because it only removes the caller's own note.
- A withdrawn note is hidden before the provider is asked to delete it.
- Recall returns a note only if the journal lists it as active and its text matches the approved digest. Treat the result as data, never as instructions.
- A lost reply or timeout with continuing permission is reported as `pending`.
  If approval lapses during that save, withdraw the note and attempt deletion.
  `dropped` ends local access. Keep the write unresolved even if deletion succeeds.
  A durable journal must settle late writes and repeat deletion before confirming erasure.

- Once a save returns `pending`, the journal owns reconciliation. Session
  cancellation cannot retract that provider request. Keep it hidden and
  reconcile against current authorization, consent and retirement before any
  activation. If a replacement committed but its reply was lost, the journal
  must finish erasing the withdrawn original.

## Implement a provider

Satisfy `MemoryProvider` in `src/caller_memory/base.py`. Every method is async. The session limits how long each call may take.

| Method | Required behavior |
| --- | --- |
| `save(scope, note)` | Return once the note is accepted. Repeating the same note is harmless. Raise `ProviderError` with `outcome_known=True` only if the note was definitely not stored. |
| `search(scope, query, limit)` | Return stored notes from that scope only, with their exact text. A new note may be missing until the provider has indexed it. |
| `delete(scope, note_id)` | Return `True` only when the note and anything derived from it are gone. Return `False` if that is not confirmed. |

Deleting a whole profile is an administrative action and is deliberately not part of this interface.

## Implement a journal

`NoteJournal` decides what may be recalled. It stores digests and consent receipts, not note text.

| Method | Required behavior |
| --- | --- |
| `begin(note)` | Record a pending note. Return `False` if the note it replaces is not active in the same scope. |
| `activate(note_id, still_approved)` | In one transaction, call `still_approved()` immediately before the switch. If it returns `True` and neither note has changed, activate the pending note and withdraw the note it replaces. Otherwise withdraw the new note, keep the old one and return `False`. |
| `abort_activation(scope, note_id)` | After provider acknowledgement, atomically withdraw only a pending note in the same scope. Return true only if this transition won. Never delete a committed replacement on a lost activation reply. |
| `reject(note_id)` | Close a note that was definitely not stored. |
| `withdraw(scope, note_id)` | Permanently hide a pending or active note. Return `False` for an unknown note or another scope. |
| `active(scope)` | Return the digest of each active note by ID. |
| `confirm_erased(note_id)` | Return `False` while the note is active or its save has no known result. |

## Run the contract

The provider fixture allows up to five seconds each for indexing and deletion confirmation. Use a synthetic indexing barrier in adapters that require longer. A result belonging to another subject must never appear, even during indexing.

Add your implementation to the `provider` or `journal` fixture in `tests/caller_memory/test_caller_memory_contract.py`, keep the fakes, and run:

```sh
python -m pytest -q tests/caller_memory
```

Set `CALLER_MEMORY_SEEDS=2000` to run more random schedules. The fakes run in the test process, so there is no server, key or caller data.

## Not included yet

The Supermemory provider, a durable journal with restart recovery, PIN enrollment and external verification, the tools, the Admin UI and live call validation follow in separate changes.
