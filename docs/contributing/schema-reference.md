# Schema Reference

Tool and provider schemas differ across upstream APIs. The canonical, user-facing reference is:

- [`docs/TOOL_CALLING_GUIDE.md`](../TOOL_CALLING_GUIDE.md)

For historical implementation notes and examples, see:

- [`milestone-16-tool-calling-system.md`](milestones/milestone-16-tool-calling-system.md)


## External call reporting database

The optional exporter copies call history from AVA's SQLite store to PostgreSQL or MySQL/MariaDB. Set the destination and privacy settings on the System page. Use **Test** to check the saved connection and table permissions. Recreate the engine after changing its export environment. The database account needs permission to create AVA's tables and to read, insert, update and delete their rows. Use a dedicated prefix in the destination database.

The initial reporting schema is version 1. The default prefix is `ava_`.

| Table | Row identity | Contents |
| --- | --- | --- |
| `ava_schema` | `name` | Reporting schema version for this prefix |
| `ava_calls` | `install_id, call_id` | Call time, duration, provider, pipeline, agent context, outcome, policy-filtered call data, `record_version` and `deleted_at` |
| `ava_call_turns` | `install_id, call_id, turn_index` | Per-turn stack and total, STT, model and TTS timing in milliseconds, with the parent record version |
| `ava_call_stage_events` | `install_id, call_id, event` | First observed milestones, their source and relative time in milliseconds, with the parent record version. The call's diagnostic snapshot also holds available tool, transfer, hangup and error observations according to privacy settings. |

Each installation keeps a stable identifier in `data/install_id` beside its call-history database. Preserve it when moving that installation. A second independent installation needs its own identifier. A reporting query for current calls should filter on `deleted_at IS NULL`. A missing timing sample has no row.

Transcript and phone-number policies each accept `include`, `mask` or `omit` and default to `mask`. Restricted modes also limit free text and opaque tool or integration payloads that could repeat the same information. When a recorded call changes, its parent and children are updated together. Older deliveries cannot overwrite a newer version. When AVA deletes a call, the exporter removes its children and retains a versioned tombstone. A change in privacy policy enqueues tracked calls for re-export. Copies the operator has already made outside the destination tables are outside AVA's reach.

A failed connection leaves the queued keys in SQLite. The System page reports the backlog, last delivery, errors, detected gaps and progress through a privacy re-export. After configuring authenticated CLI access, run `agent export backfill --since 2026-01-01T00:00:00Z --until 2026-02-01T00:00:00Z` to queue a range. The start is inclusive and the end is exclusive. Supplying the same range again is safe.


When a batch fails during delivery, the engine retries its calls individually. If every
call fails, the entire batch stays queued and the worker backs off. If another call
succeeds while one version repeatedly fails, the engine quarantines that version on
the third isolated failure and clears the active error once the other calls are delivered.
The System page shows quarantine counts by error class. Correct the data or reporting
table, then backfill the call's time range to retry. A new version is eligible immediately.

PostgreSQL connections request a 15-second statement timeout and a 5-second lock timeout.
If a transaction pooler rejects the exporter's startup options, the exporter reconnects
and applies both limits with `SET LOCAL` at the start of each transaction. Explicit
operator-supplied startup options must also be accepted by the pooler.

Masked telephone numbers of five or six digits retain only the final two digits.
