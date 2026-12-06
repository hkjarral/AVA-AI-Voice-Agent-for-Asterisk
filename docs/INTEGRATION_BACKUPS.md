# Integration backup and rollback safety

For v7.7.5, browser/API configuration exports require the signed-in operator's current
password. Follow the [backup API migration](MIGRATION.md#upcoming-admin-api-changes);
coherent SQLite preservation remains necessary for integration recovery. While
writers are running, use SQLite's online backup API, including committed WAL data.
The separate full-backup tool instead stops and verifies every writer, copies the
stopped installation with its database sidecars, and checks database integrity on
private verification copies. Both mechanisms are supported; copying only a live
database's main file is not.

The updated CLI and pinned recovery script preserve `secrets/` (including immutable
provider/Pushover credentials and the Calendly token) with owner-only files inside
a private backup directory. They snapshot `data/operator/calendly.db` through
SQLite's online backup API, including committed WAL data, and verify integrity.
They also preserve the non-secret `calendly.db.configured` privacy marker, which
must survive disconnect and temporary journal absence. They do not copy a live
journal's main file alone or restart either service.
Missing integrations are skipped; an unreadable/corrupt existing journal, unsafe
symlink, or failed copy stops the update before checkout changes.

Each preservation pass creates a separate private `integration-state.*` directory
inside the normal backup tree. An overwrite-mode refresh does not overwrite the
earlier snapshot. Failed/partial snapshots are not a completed recovery set.

Python 3.7+ with SQLite's backup API is required wherever the helper runs when
integration state exists (journal, managed secrets or configured overrides).
The new updater image includes this runtime. Rebuild an older updater from the
target source or select the target release image before UI updates; old images
cannot gain Python through CLI self-update. The CLI skips the helper when no
integration state exists, even without Python. If the host cannot read the journal, make a private, verified snapshot
using the application's Python/SQLite runtime and resolve host compatibility before
retrying; do not bypass the failure or replace it with a raw live-file copy.
An old CLI does not gain this behavior merely by checking out new source. Use the
target release CLI or pinned recovery script, as described in the installation guide.

Standard Compose mounts map `/app/data/` to checkout `data/` and `/app/project/`
to checkout paths. `CALENDLY_DB_PATH` and `CALENDLY_TOKEN_PATH` from the process or
`.env` are supported within these paths or within the checkout. Expanded paths,
external mounts and symlinked state require an explicitly verified manual backup;
the helper refuses to guess a mapping. Compose-only path overrides are not discovered
by the host helper: verify actual service settings and snapshot relocated state
manually before invoking either updater. The same requirement applies to relocated
Agents/Call History stores. Preserve actual configured paths and ownership.

Backups contain private credentials and booking information. Keep them out of Git,
exports, support bundles and public PRs. Credential files and the journal are separate
snapshots, not one distributed transaction; do not rotate credentials or change
connections during the maintenance window. Validate connection identity/revision
after recovery; a mismatch must remain disabled until staff resolves it.

Call History's queued erasures and internal legacy-erasure flag live in its own
configured SQLite database. Preserve that database with a consistent WAL-aware
snapshot as well; an adapter journal/credential snapshot alone is not the full
privacy recovery set. The additive flag is ignored safely by older application
code, whose inserts retain the conservative default until upgraded writers resume.

## Application rollback is not state rollback

Keep the current persistent volumes, journal, operation barriers and credentials
when reverting application images. Disable Calendly admissions first; let already
admitted requests settle or remain visible for staff recovery. Remove unsupported
Calendly tool/policy references before starting older code. Do not automatically
restore a journal or credentials snapshot during source rollback: a remote booking
may have succeeded after that snapshot, and restoring it can erase replay protection.

For confirmed data damage only, stop all writers/readers before restoring a verified
SQLite backup, preserve the damaged database and sidecars privately, and reconcile
all remote operations after the backup timestamp. Keep booking disabled until staff
has reviewed that interval and validated credential identity. Local restore does
not cancel appointments or establish that a submission never happened.

Agent avatars remain part of `agents.db`; YAML exports are not an appearance backup.
See [Agents rollback](AGENTS_EXPERIENCE_ROLLOUT.md) and
[Calendly storage/recovery](Calendly-calendar-tool.md#storage-privacy-and-recovery).


## Named operator access in the Admin configuration ZIP

The configuration export requires the current administrator's password. Select **Include credentials** to include the environment file and a versioned logical snapshot of named accounts and scoped API tokens. The snapshot contains password verifiers and API token hashes, roles, extra capabilities, disabled state, token scopes and expiry. Store the ZIP privately. The manifest identifies which members were included.

Importing a ZIP with `operator/accounts.json` requires the current administrator’s password again. When confirmed, it replaces the named accounts and scoped tokens along with the selected configuration files. Named users must sign in again. Previously revoked local tokens stay revoked when the same credential appears in the snapshot. Tokens whose named creator is missing from the restored accounts are retained as revoked. The backend issues a fresh assistant credential in its private directory during restore. Chat pairing uses the separate bot trust volume. The host-managed recovery login remains available.

Configuration-only exports and backups from older releases leave operator access in place. An interrupted import is resolved through the grouped import recovery in Change History. Restoring a scoped token hash allows its existing holder to use the token if its scopes, expiry and revocation permit it. The archive cannot display or reissue its original bearer string.

## Operator chat memory

A stopped backup of the private Admin volume includes conversation turns, saved notes and their account, link and audience bindings in `accounts.db`. Stop Admin before taking the volume snapshot. Preserve the directory with its owner and mode 0700 and the database with mode 0600. Keep the snapshot on the operator’s trusted storage. Restore the stopped volume with its companion configuration and trust volumes to the same installation. Check SQLite integrity before starting Admin. Expired conversations are discarded on first access or by the hourly sweep. Saved notes survive until the person deletes them, unlinks their last chat or deletes their account.

The configuration ZIP and support bundles exclude conversation text, saved notes, channel identities and links. Restoring a credential-inclusive configuration ZIP replaces named accounts, which clears their existing links and memory. A full-volume snapshot also restores whatever notes, links and grants existed at capture time. Reconcile deletions and access changes before reconnecting messaging channels.

The business profile lives in site YAML under `operator_assistant.business_profile`. The configuration backup and restore include it. Change History records edits and supports undo. Keep the site YAML across code rollback. Older assistants ignore the optional field.

| Upgrade or recovery path | What to verify |
| --- | --- |
| Upgrade a pre-memory Admin volume | Existing accounts and chat links still resolve. The additive migration starts conversation memory and notes empty. |
| Restart with the same private volume | A linked direct chat retains up to ten recent exchanges and its saved notes. A conversation that was idle for 24 hours returns empty. |
| Roll back application code | Keep the volume. A pre-memory release ignores the new tables. Its account access edits and removal of links still invalidate memory through SQLite triggers. On a 7.x recovery-only install the private chat state stays offline. |
| Return to the current release | Reapply the same volume. Verify the current account and linked channel before checking recent context and listing notes. |
| Disaster recovery | Verify the stopped-volume backup, restore the whole installation privately, review historical grants and deletions, and check both a scoped conversation and an explicitly saved note. |

[Back up or restore AVA configuration from Raw YAML](configuration-backup.md).
