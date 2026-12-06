# Prepare for AVA 8.0

**For the 7.7.7 → 8.0.0 upgrade, follow the [current operator guide and CLI route](UPGRADE_8.md#route-2-host-cli).** “Agents and settings” is advisory in 8.0.0 and can show **Not checked** on standard inline `${VAR}` credential keys and local `${LOCAL_WS_URL}` endpoints; this check will be corrected in 8.0.1. The shipped 7.7.7 Admin cannot pass this item, so its browser Finish flow is not the supported route for this hop. **Before the first preparation run, [install and verify the selected 8.0 CLI](UPGRADE_8.md#install-and-verify-the-selected-80-cli-before-preparation)**, even if your older CLI has `prepare-8`. Use the pinned `AGENT_VERSION` installer and explicit release `SHA256SUMS` check there; for an RC select that exact published tag, not `latest`. Preparation does not self-update, and the stock 7.7.6/7.7.7 command retains the older settings gate and does not create the receipt directory. Then run `agent prepare-8 --ref v8.0.0`, followed by the reviewed CLI update described in that guide.

On 7.7.7, select **Check updates** once before opening Prepare: it builds the source helper image, which a CLI-only upgrade to 7.7.7 does not already provide. Without it the page can say **“AVA 8.0 is not available yet.”** Building the helper does not fix the frozen 7.7.7 settings gate.

Every supported 7.x upgrade reaches AVA 8.0 in three steps:

1. Update to **7.7.7**.
2. Run **Prepare for 8.0**, resolve required items, and choose how you will back up.
3. Update to AVA 8.0 when it is published and ready for this server.

This guide covers step 2. Until the target release is available, the page says
**“AVA 8.0 is not available yet.”** You can still check the installation and
address local problems. No 8.0 tag or download is implied by this guide.

## Before you start

1. Install 7.7.7 using the [upgrade guide](INSTALLATION.md#upgrade-to-v777-existing-checkout).
   If you run 7.7.6 or older after Stable starts offering 8.0, choose
   **Updates → Advanced → `release/7.7`** first. A direct jump is unsupported.
2. Sign in to the Admin UI with an enabled administrator account.
3. For a full backup, arrange a quiet period, a persistent SSH terminal and the
   account/Docker context that run AVA. On a standard rootful installation that
   account is root. Do not change Docker context just to get a passing result.
4. Keep enough private storage for the backup. Allow about 10–30 minutes for a
   small copy; larger copies take longer. Making a backup stops AVA temporarily.

## What the check does

The check observes server/storage capacity and access, existing accounts, Agents
and settings, the engine’s active-call count, a backup completion record and the
selected release’s requirements. It can use short measurement containers and
write/remove temporary access-test files. It may open SQLite read transactions;
SQLite can leave empty WAL/SHM sidecars, as it does during normal operation. CLI preparation also creates the private `data/upgrade-prep` proof directory and can fetch target release metadata.

Configuration and credential source bytes stay inside bounded local observers.
The report does not display passwords, credential values, prompts, raw account
rows or private runtime identities. It does not contact AI providers to test keys.

Checking does not change settings or accounts, migrate data, repair ownership,
stop AVA, make a backup, restore a copy or start an update. The separate host
backup command deliberately stops and resumes services after its confirmations.

## Run the check

The browser controls below describe the Prepare screen and remain available in 8.x. On shipped 7.7.7, inspect its observations if useful, but use the CLI route above for the 8.0.0 hop; **Finish preparation** cannot clear its settings-check limitation.

1. Open **System → Updates → Prepare for 8.0**.
2. Choose the update target you intend to use. Click **Check this server**, or
   **Check again** after an earlier result. The first check also loads update
   information if necessary.
3. Read all seven numbered items below. Each gives its result, reason, checked
   time and next step. Previous results are marked as previous checks while a
   new check is running or unavailable.
4. Resolve required items needing attention and check again; Agents and settings is advisory in 8.0.0. A check does not repeat a backup.
5. Review your backup choice. Backup is recommended, never enforced on its own.
6. When the release and local checks qualify, **Finish preparation** saves a
   short-lived result without updating anything. Starting an 8.0 update also
   saves a fresh result immediately before submission.

### What the results mean

| Result | Meaning and next step |
| --- | --- |
| **Pass** | This item passed the stated observation at the shown time. Read its scope; a backup does not certify every upgrade condition. |
| **Attention** | Review the reason and correct the installation where needed. Required server/access/account/call issues can prevent preparation; Agents and settings is advisory in 8.0.0. |
| **Needs action** | A failing required condition needs correction before a supported major update. |
| **Not observed** | AVA could not obtain a qualified result. Check again and follow the item’s guidance. |
| **Not checked** | No current observation is available. Click **Check this server** or **Check again**. |

Backup alone never disables the otherwise-qualified offer. A stale or missing
backup remains unverified; it is never changed to Pass to allow an update.

## 1. Server and storage

AVA checks Docker, the storage layout, available space, memory and swap. It
compares capacity with the work and saved images needed by the updater. A fresh
measurement runs again before mutation; a preview is not lasting permission.

1. Read the refusal or attention message before retrying.
2. If space is low, ask the server administrator to remove only known unused
   resources. Do not delete update jobs, locks, private recovery copies or live volumes.
3. Web updates and rollback require Docker **23 or later**. Follow the displayed
   Docker upgrade or guarded host-CLI instructions. Compose must support the
   project’s normal build policy; a future 8.0 release also declares its minimum
   Docker/Compose versions.
4. If the server cannot be checked, restore Docker access and check again.

These update requirements do not apply to an ordinary service restart or a Local
AI rebuild. See [supported platforms](SUPPORTED_PLATFORMS.md#update-prerequisites).

## 2. Installation access

AVA checks access and ownership for the selected installation. It does not repair
ownership automatically.

1. For an ownership refusal, follow [Update file ownership](UPGRADE_7_7_6.md#update-file-ownership).
   Use the corrected 7.7.7 first-hop instructions for a 7.x installation.
2. Keep new calls paused and preserve the previous update’s evidence. Do not
   delete locks or hand-edit a saved job to bypass an unknown operation.
3. Check again after the access problem is resolved. If it remains, get help.

## 3. People and sign-in

The account observation reports whether the current account format can be read
and whether it needs review. It does not convert accounts. Know your current
administrator password before updating.

The future target release declares whether account changes are included. When
it declares they are not included, the fixed note is:

> 8.0 keeps your current admin account; create a named user for each person after the upgrade.

Do not infer account conversion from an 8.0 tag name. Follow that release’s
actual sign-in instructions when it is published.

The command-line tool on the server is checked when you run `agent prepare-8`.
The Web route checks the matching updater helper’s built-in CLI version instead;
it does not block on an independently observed host CLI. Missing or inadequate
helper metadata leaves release readiness unknown.

## 4. Agents and settings

This item is advisory in 8.0.0: standard inline `${VAR}` keys and local `${LOCAL_WS_URL}` endpoints can show **Not checked**. Do not change working settings merely to clear this result. The observations and review suggestions below do not block recording or the 8.0.0 CLI upgrade. AVA validates settings at startup; retain a verified recovery copy in case it cannot start. The check will be corrected in 8.0.1.

AVA checks bounded Agent/configuration metadata, override behavior, selected
providers/pipelines and credential presence. It does not make a provider call.

1. Review older context settings pending import into Agents.
2. Resolve duplicate Agent identifiers and unsupported/older Agent metadata.
3. Correct an Agent route referring to a missing provider or pipeline.
4. Add missing credentials in the provider’s settings. If credentials cannot be
   observed, review their configuration and access rather than posting their values.
5. Review genuinely invalid or conflicting settings; checking again need not clear the advisory result in 8.0.0.

A readable Agent list alone does not prove every provider is configured correctly.

## 5. Active calls

The page shows the count reported by the engine at the checked time. This is an
advisory observation, not independent proof of the phone system’s call state.

1. In the PBX, send new calls to a maintenance destination.
2. Wait for current calls to finish.
3. Check again immediately before the backup or update.
4. Also confirm on the phone system that no calls are active. If the engine’s
   count is unknown, restore the observation before a supported major update.

Active-call protection cannot be overridden for the 8.0 upgrade. A 7.x override
selection does not carry into a major update.

## 6. Backup

You may use AVA’s full recovery tool or your own whole-server backup. Either way,
keep the copy private and know how you will restore it.

> AVA checks the backup tool's own verification record. It does not read the backup contents.

### Choice A: AVA’s host backup tool

On a **rootful** installation, enter `sudo -i` **before** setting `INSTALL`, `TOOLS` or `BACKUP`, creating the temporary tools directory, or downloading, checksum-checking and extracting the release asset. Run every recovery-tool download/check/extraction and backup/restore command in that **same root shell**. Variables set before `sudo -i` are not carried into the new shell: set the confirmed absolute paths again there. The tools must be owned by the account that runs them, or the backup completes but cannot publish its verification record. For **rootless Docker**, keep the original daemon-owning user and Docker context throughout; do not switch to root or add blanket `sudo`.

With the 8.0 CLI, `agent prepare-8` shows **Recovery backup: Ready** only when the completion record was published. A missing page/preparation record does not invalidate the verified recovery copy. The tool says:

> The backup was verified, but its page verification record is unavailable. Keep the copy; do not rerun the backup merely to publish a record.

Keep the actual backup verification and successful restore dry-run output; do not fabricate or replay a receipt.

For the 8.0.0 hop, use the [canonical recovery-copy sequence](MIGRATION.md#make-and-test-a-recovery-copy-before-upgrading): download `ava-recovery-tools-v8.0.0.tar.gz` and its `.sha256` release asset, verify before extraction, and run `agent prepare-8 --ref v8.0.0` once **before** the backup to create its private receipt directory. Do not use `git archive`, whose source identity file is empty. The 7.7.7 Admin cannot show **Recovery backup: Verified** for the 8.0 tools’ different identity; this is expected and advisory. Keep the actual backup verification and restore dry-run results. The 7.7.7 asset and Web templates below describe that older release’s matching receipt flow.

The host full-backup and restore launchers support **Python 3.6 or newer** with a working standard-library `sqlite3` module, available as `python3` on the command path. They copy the installation with services stopped and do not require SQLite’s online backup API. The Web page does not inspect the host Python version; without a qualifying verification record, backup remains **Not observed**. Online integration snapshots during an update have a separate Python/SQLite prerequisite; see [integration backups](INTEGRATION_BACKUPS.md).

1. Obtain the **complete published recovery-tool bundle**, verify its checksum
   against the trusted release assets, and extract it outside the installation.
   The release asset is named `ava-recovery-tools-v7.7.7.tar.gz`, with its matching
   `.sha256` file. Use the published 7.7.7 asset. Do not
   guess a URL, substitute `main`, download one script or use a partially updated bundle.
2. Keep both launchers, all **seven** `upgrade_recovery` modules and the bundle’s
   root `tool-identity.json` together. See [the verified restore procedure](UPGRADE_7_7_6.md#supported-verified-restore).
3. Block new calls and drain current calls. Connect to the original server in a
   persistent SSH terminal using the installation’s account and Docker context.
4. Expand **Host backup command template** on the page. Replace every placeholder
   with the verified extracted tool directory, confirmed installation directory
   and a **new private backup destination outside the installation**:

   ```bash
   TOOLS='/REPLACE_WITH_VERIFIED_EXTRACTED_TOOL_BUNDLE'
   INSTALL='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
   BACKUP='/REPLACE_WITH_NEW_PRIVATE_BACKUP_PATH_OUTSIDE_INSTALL'
   case "$TOOLS:$INSTALL:$BACKUP" in *REPLACE_WITH*) echo 'Replace all placeholders after reviewing the guide.'; exit 1;; esac
   bash "$TOOLS/scripts/ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --apply
   ```

   The unchanged template stops without running a backup. Omitting `--apply`
   requests the tool’s preview; review it first if you need to inspect its plan.
5. Read and answer the tool’s real terminal confirmations. It stops services,
   verifies the private copy and resumes the exact previously running services.
   Do not close the terminal. The page does not launch or drive this operation.
6. Return to the page and click **Verify completed backup**. A successful record
   shows its completion time, age and backup path. It counts for at most **24 hours**
   and only while source, configuration and runtime selection still match.
7. Keep the copy through the upgrade and post-update calls. If the tool reports
   that the copy was verified but page verification is unavailable, keep that copy
   and the resumed services. Do not automatically repeat a successful backup.

The preview checks both the backup destination and the temporary workspace chosen
by `TMPDIR` (or the system default). Verification extracts one named volume at a
time and makes private SQLite copies there; free space on a separate backup disk
does not provide space on the temporary filesystem. A capacity refusal names the
filesystem that needs room. Choose a private, writable temporary workspace with
enough free space before retrying; do not delete the only recovery copy.

The call guard uses the engine's configured health endpoint: environment overrides,
then YAML `health.host`/`health.port`, then defaults. If that endpoint cannot be
verified, the tool refuses before stopping services. Resolve the named endpoint
problem and preview again; an unavailable check is not evidence of zero calls.

Unsupported or unproved UID/mount layouts remain unverified. A record made by the
same trusted operator UID says: **“This verification record is trusted from the
server operator.”** This is an ownership boundary, not a cryptographic signature.
Rootful/rootless support is not inferred from a Docker label alone.

If there are too many completion records, follow the page’s instruction to move
older records out of `data/upgrade-prep/backup-receipts` on the server and check
again. The reader does not delete or overwrite records for you.

### Choice B: Your own backup

1. Block new calls and let current calls finish.
2. Take your own whole-server backup, such as a VM snapshot, and verify that you
   can restore it.
3. Select **“I have my own current backup of this server (for example a VM snapshot
   taken after calls stopped)”**.
4. Review **“Your own backup (not verified by AVA)”**. The server records the
   acknowledgement time when preparation is saved. Clearing the checkbox removes
   that acknowledgement from the next saved preparation.

Restore that operator-owned backup/snapshot if needed. AVA cannot verify its
contents or offer to restore it.

When no backup is verified, the offer and summary show:

> You have not verified a backup. If the upgrade fails, you may not be able to go back.

This warning stays nonblocking, including when neither backup choice is selected.

## 7. AVA 8.0 release

AVA resolves the chosen target once and reads its release-owned requirements
from that exact commit. Before an 8.0 tag exists, or when those requirements are
missing or invalid, readiness is unknown and the offer stays off:

> AVA 8.0 is not available yet.

Check again after publication. A future target can declare an account note and
CLI/Docker/Compose minimums; a tag name alone is not proof of readiness.

## Keep preparation current

The saved result lasts **15 minutes** and is bound to the checked installation,
source, target, configuration and selected services. The update repeats safety
checks before changing anything and applies the exact recorded target commit.

- **“This check has expired. Check again.”** Check again, then review and retry.
- **“Something changed since this check. Check again.”** Check again and refresh
  the update preview. Do not reuse a previous result for another target.
- If a reply is lost or update status is uncertain, follow **Recent Runs** and the
  original job. Do not submit another update to discover whether the first started.
  See [interrupted updates](UPGRADE_7_7_6.md#follow-an-interrupted-update).

Checking does not repeat the backup. A separate verified backup keeps its own
24-hour limit. Restore is always a separate deliberate operation.

## Use the command line

First [install and verify the selected 8.0 CLI](UPGRADE_8.md#install-and-verify-the-selected-80-cli-before-preparation), even if a previous CLI already provides this command. Then, from the AVA installation directory on the Docker host:

Use `umask 0022` for normal preparation/update/build commands; keep any `umask 077` inside the recovery-asset extraction subshell. Private backup files remain protected by the backup tools.

```bash
umask 0022
agent prepare-8
agent prepare-8 --ref v8.0.0 --json
```

The default target is `v8.0.0`; this is a check, not an assertion that the tag is
published. `--json` prints the bounded machine-readable report. The command checks
its own executing CLI version against the target requirement; if it is too old,
update the `agent` command-line tool to the version named by the refusal first.
No required `agent prepare-8 --record` command is introduced.

`agent update` saves preparation immediately before a major update. Use its
`--own-backup` option only to acknowledge your own backup, explicitly unverified.
`--skip-prepare` skips only the check that AVA 8.0 is published and ready for this
server. Required server/storage, ownership, accounts and active-call checks still apply, as do source and admission protections. Target readiness is required unless this unsupported option is used. Agents and settings remains observed and recorded but is advisory in 8.0.0. The unsupported
skip is recorded; it does not turn an unknown release into a verified one.

## Get help

Share the AVA version, what you were doing and a redacted screenshot/report through
[Community and support](../README.md#community-and-support). Never post passwords,
keys, `.env`, private backup files, phone numbers or server addresses. Preserve the
original update job and recovery copy while investigating an uncertain operation.

### Server storage and first-hop recovery

Review the actual Docker and containerd filesystems, not just the Dashboard's disk figure. Moving Docker's data-root does not relocate a separate containerd image store, and the store must stay on the filesystem that holds `/var/lib`. If that filesystem is too small (on FreePBX 17 it is the 19 GiB `/var` volume), follow [grow the filesystem that holds /var/lib](BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib); see [storage capacity](BUILD_TROUBLESHOOTING.md#update-storage-capacity) for how the preview measures it.

A healthy ordinary installation should observe **Pass** for required server/storage, installation access, people/sign-in and active calls. Agents/settings can remain **Not checked** and advisory in 8.0.0. An absent backup and unavailable 8.0 release remain **Not observed**; **Finish preparation** remains disabled until an eligible 8.0 release exists. A missing engine observation must not erase readable accounts or configuration results. Checks are observations, not a live-call acceptance test.

Prepare displays the selected build allowance and each observed filesystem’s mount point, available space and required space before an update. Unavailable measurements are not proof of sufficient capacity.

If the older 7.7.5 Updates page cannot discover the maintenance branch, fetch the target-versioned recovery script through the named [source 7.7.5 CLI fallback](UPGRADE_7_7_6.md#source-775-cli-fallback). The old page cannot be fixed retroactively by target-version code.
