# Migration Guide

This guide covers upgrading between releases of Asterisk AI Voice Agent.

For a 7.x installation moving to 8.0, first update to v7.7.7, run Prepare for 8.0 and verify the existing phone route, then follow [Upgrading from 7.x to 8.0](#upgrading-from-7x-to-80). The credential and response changes in [Admin API changes](#upcoming-admin-api-changes) apply from v7.7.5.

<a id="v800-to-v801"></a>
<a id="v801-to-v802"></a>

<a id="v800-to-v802"></a>
<a id="v801-to-v804"></a>
<a id="v802-to-v804"></a>

<a id="v800-to-v803"></a>
<a id="v801-to-v803"></a>
<a id="v802-to-v803"></a>
<a id="v803-to-v804"></a>

<a id="v800-to-v804"></a>
<a id="v801-to-v805"></a>
<a id="v802-to-v805"></a>
<a id="v803-to-v805"></a>
<a id="v804-to-v805"></a>

## v8.0.0 to v8.0.5

Reload Admin after upgrading. [Caller verification](Caller-Verification.md) is off by default.
Leave protected actions disabled until a compatible verifier is available. Enabling a
requirement without one blocks the action. The new Google Live language hints are
optional. Local AI now retries unclear live Faster-Whisper audio at most once.
Test overlapping questions, interruption and hangup on your modular Agents.

Reload open Admin tabs before saving MCP settings. Older forms lack the stale-save safeguards.
When changing the command, working directory or environment, review caller context, error sharing and
verbatim speech permissions again. Rebuild Local AI using the original backend flags and keep the models
volume mounted. Review [speech dependency compatibility](LOCAL_ONLY_SETUP.md) before an offline upgrade.
If you use outbound media, verify that files are accessible inside the shared Asterisk media directory.


Upgrade directly from 8.0.0, 8.0.1, 8.0.2, 8.0.3 or 8.0.4. Keep your saved provider settings. Gemini Live 1 and Deepgram’s new managed models require explicit selection. OpenAI-compatible providers can now send an empty string or null for allowed parameterless tools, including hangup. Select [strict hangup mode](Configuration-Reference.md) if callers must express closing intent. Rebuild Admin and the updater to get the patched Docker plugins. Run the plan and update as the installation owner to preserve Git file ownership. Preserve private restore records if recovery has remapped your volumes. The 7.7.7 preparation and account transition apply only when entering 8.0 from 7.x.

1. Wait for the [published release and assets](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases). Review [changes and limitations](releases/v8.0.5.md). Obtain an [installation-specific recovery plan](BACKUP_8.md) before making changes. Full 8.0 recovery remains unqualified. Include configuration, credentials, accounts, databases, named volumes and matching source and images. The 7.7.7 recovery-copy steps apply only before the major upgrade.
2. Pause new calls and drain active calls. In the installation directory, run `git status --short --branch` and `git rev-parse --abbrev-ref HEAD`. If the latter prints `HEAD`, check that the installed commit matches the expected source tag and preserve any local changes. Create a branch at that same commit with `git checkout -b ava-patch-803 HEAD` (choose an unused name). Stop on any error or unexpected revision. A preview can succeed on a detached checkout even though applying a tag requires a branch. If already on a branch, stay on it.
3. Review `agent update --plan --ref v8.0.5` from the installation directory. On lxcfs, use the host CLI because Admin 8.0.0 can misread available RAM.
4. Review local edits, disk requirements, image rebuilds and service restarts before running `agent update --ref v8.0.5`. Rebuild the affected components, including Local AI when installed, so updated libraries take effect.
5. Confirm versions, Admin sign-in, agent settings, call history and a two-turn test call before reopening routes. If recovery is required, restore a coherent known-good installation. A source checkout alone cannot restore data.

<a id="v777-to-v801"></a>

<a id="v777-to-v802"></a>

<a id="v777-to-v803"></a>

<a id="v777-to-v804"></a>

## v7.7.7 to v8.0.5

Use the [installation procedure](INSTALLATION.md#upgrade-to-v805-existing-checkout) and the [verified host CLI](UPGRADE_8.md#route-2-host-cli). Older releases must reach 7.7.7 first. The major migration introduces named administrator accounts and explicit Agent text ownership. Preserve configured data paths, credentials, coherent database backups and Compose overrides. Keep deliberate empty Agent text unchanged. Restore the complete matching recovery copy if an upgrade fails.

<a id="v777-to-v800"></a>

For the original 8.0.0 upgrade, see the [archived 8.0.0 instructions](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v8.0.0/docs/MIGRATION.md#v777-to-v800) and [known preparation issues](UPGRADE_8.md#data-directory-group).

## v7.7.6 to v7.7.7

Use the [7.7.7 upgrade procedure](INSTALLATION.md#upgrade-to-v777-existing-checkout).
7.7.7 is the last 7.x release. It fixes what the 7.7.6 first hop exposed: the
Updates page no longer crashes after **Check updates** on servers whose storage
check reports no warnings (7.7.6 showed "Cannot read properties of undefined
(reading 'map')" and Prepare for 8.0 became unreachable); the first hop to a 7.7.x
tag on servers with the containerd image store (Docker 28 and later, FreePBX 17)
now proceeds with a warning instead of stopping on "External containerd capacity
is not verified"; a completed command-line update no longer leaves
`.agent/updates/update.lock` behind; and Prepare for 8.0 gives its server
observation eight seconds instead of two, so items 3 to 5 no longer report
"Not observed" on slower hosts. Three contributed fixes ride along: `agent setup`
no longer strips the quotes from `.env` values it did not change (lines an earlier
setup run already rewrote are not repaired; check them once by hand), it applies
the audio transport and AudioSocket port you choose by writing them to
`config/ai-agent.local.yaml`, and Call History transcript search finds non-English
text and phrases with quotes.

One default changes: new Deepgram Voice Agent configurations use `gpt-4o-mini` as
the Think model instead of `gpt-5.6-luna`, which failed on calls that use function
tools. Configurations that already set `think_model` keep their value; nothing is
rewritten. If your Deepgram Agent has no explicit `think_model` and you want to
keep `gpt-5.6-luna`, set it on the provider form before updating.

There is no data migration, no account change and no new service; the Compose
layout, Agents, Call History and settings are unchanged. The supported major path
is now **7.x → 7.7.7 → Prepare for 8.0 → 8.0**. Servers already on 7.7.6 update
from the command line (`agent update --ref v7.7.7`) because the 7.7.6 page usually
cannot start the update; servers on 7.7.5 or older follow the 7.7.6 section below
with `v7.7.7` as the target. If the storage check says the filesystem that holds
`/var/lib` is too small, grow it as described in
[troubleshooting](BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib);
do not move the containerd store. Remaining known limits are listed in the
[release notes](releases/v7.7.7.md#known-limits).

## v7.7.5 to v7.7.6

Use the [7.7.6 upgrade procedure](INSTALLATION.md#upgrade-to-v776-existing-checkout)
after publication. The candidate keeps the 7.x Compose layout and does not migrate
accounts or data or add a service. Preserve the existing private backup and local
change policies. The supported major path is **7.x → 7.7.7 → Prepare for 8.0 → 8.0**;
a direct jump from 7.7.5 or older is not the supported path. Older Stable Updates
pages may offer 8.0 directly once it is published; select **Advanced → release/7.7**
first. See [Prepare for 8.0](PREPARE_FOR_8.md).

- Updates and rollback measure Docker/storage/capacity and installation ownership
  before mutation. Web requires Docker 23 or later; update-only requirements do
  not apply to ordinary service restarts or Local AI rebuilds. Follow an explicit
  refusal or [ownership recovery](UPGRADE_7_7_6.md#update-file-ownership).
- Preparation uses seven current checks and a 15-minute saved result. Backup is
  advisory. A verified host-tool completion record is valid for 24 hours while
  its source/configuration/runtime selection still matches; own backups remain
  explicitly unverified. No Web action starts a full backup.
- `agent prepare-8` checks its executing CLI version. Web checks the matching
  updater helper’s built-in CLI metadata; it does not require an independently
  observed host CLI. Until the target release declares readiness, the offer is off.
- `PATCH /api/agents/{slug}` now returns HTTP 422 and saves nothing for unknown
  fields or `null` `display_name`/`prompt`. Clients echoing full Agent records must
  remove read-only fields; omit a field to keep its current value (#916, #917).
- Configuration export returns HTTP 503 without a ZIP when an existing Agents
  database cannot be snapshotted safely. Inspect `export_manifest.json` and treat
  absent Agents data explicitly rather than assuming every export includes it (#924).
- `barge_in.pre_greeting_input_suppress_ms` holds early caller input until greeting
  playback, for up to 8000 ms by default (0 disables it). Configure it under
  **Advanced → Barge-in**; it does not apply to native full-duplex modes (#919).
- OpenAI Realtime adds opt-in Semantic VAD/eagerness and input noise reduction.
  Server VAD remains the default. The unsupported Push to Talk option is removed (#927).
- Local AI TTS is filtered before downsampling, and locally loaded Kokoro models
  use CUDA when available, with a CPU fallback. The candidate’s actual GPU and
  handset-quality validation remain [pending in the matrix](baselines/golden/v7.7.6-validation-matrix.md).

There is no carried-over testing waiver or security exception from 7.7.5.
See the [7.7.6 checklist](RELEASE_CHECKLIST.md#v776-release-gates) and
[release candidate notes](releases/v7.7.6.md) for outstanding publication gates.

## v7.7.4 to v7.7.5

Use the [v7.7.5 upgrade procedure](INSTALLATION.md#upgrade-to-v775-existing-checkout)
after the tag and artifacts are published. Stop new admissions, drain calls and
replace Engine and Admin UI together. Update the host CLI/updater and installed
Local AI application images with their original profiles; keep models, managed
credentials, configuration overlays and intentionally stopped services. Hard-refresh
Admin UI so an old client does not interpret the new credential/API shapes.

- **Call History and private state.** Take coherent snapshots of the actual
  configured Agent/History stores and integration/privacy state before upgrade.
  Call History now uses transactional migration bookkeeping, retries concurrent
  startup and can keep recording compatible columns after an optional migration
  fails. Required privacy/erasure guards still fail closed. This is not a reason
  to skip backups or remove the Calendly marker. See [integration backups](INTEGRATION_BACKUPS.md).
- **Provider/model catalogs.** Explicit operator model/voice pins remain; new
  provider defaults and optional workflows change. Use the [catalog compatibility
  guide](Provider-Catalog-Updates.md) and its account/credential qualification
  limits. Google Extended Thinking has tool restrictions; a setup/API pass is
  not telephone-call acceptance. Install Kokoro voice/G2P assets before selecting
  those languages. Retain original Local AI backend flags and model volumes.
- **CPU Local AI security.** Rebuild installed CPU profiles to receive the
  `libzstd1` fix for CVE-2026-124851. Both builder/runtime explicitly install it
  and fail below `1.5.7+dfsg-1+deb13u1`, while retaining glibc/zlib floors. A stale
  security mirror blocks the build. This does not patch Bookworm services, GPU
  images or vendored Python dependencies. See [CPU package floors](LOCAL_ONLY_SETUP.md#cpu-image-security-updates).
- **Inbound inactivity fallback.** Hangup remains the default. An Agent can
  explicitly route timeout handling to a scoped extension, queue or ring group;
  changes apply to new calls. Outbound opt-in still hangs up. A missing or deleted
  destination never fuzzy-matches another route; uncertain handoffs are not
  replayed and can require PBX inspection. See [Agent controls](AGENTS.md#inbound-inactivity-fallback).
- **Fax and short acoustic bursts.** Confirmed inbound fax redirects preserve the
  caller while AVA releases its resources; transferred status does not prove fax
  reception. Short raw acoustic bursts preserve inbound inactivity budget rather
  than repeatedly renewing it. Sustained speech and recognized caller turns retain
  protection. See [FreePBX fax routing](FreePBX-Integration-Guide.md).
- **Grok calls.** A zero-audio cancelled greeting can retry once after quiet within
  its original recovery window; a real caller/new response wins. Deferred blind
  transfer skips duplicate speech only for the same completed, uninterrupted
  full handoff sentence and still waits for caller-facing audio drain.
- **Docker cleanup API.** `POST /api/system/docker/prune` returns HTTP 202 and
  `{job}`, replacing the old synchronous success response. Poll GET on the same
  route for active/latest progress; reload reconnects to the job. Do not submit a
  new deletion to recover a lost response. Volumes are protected; timeouts and
  nonzero exits retain partial results rather than claiming full reclamation.
  See [cleanup API](contributing/api-reference.md#docker-cleanup-jobs).
- **Rollback.** Retain the previous coherent image/configuration/database set.
  Restore compatible Engine/Admin/Local AI together and restore the intended
  inactivity behavior before downgrading: older engines do not implement fallback.
  Do not persist signed credential placeholders as real secrets or send the new
  presence-object API format to an older client/server. Downgrading does not
  reverse a fax/transfer, cleanup deletion or external side effect. Review the
  original schema/privacy contracts before restoring old database snapshots.

The maintainer approved a fresh [v7.7.5-only testing waiver](baselines/golden/v7.7.5-validation-matrix.md#scoped-acceptance-of-existing-evidence).
Live fax, fallback/watchdog, Grok transfer and Docker cleanup gaps remain explicit.
Required CI, image/security checks and review are not waived. The previous
security exception does not carry forward. The maintainer separately approved the
[fresh v7.7.5-only exception](baselines/golden/v7.7.5-validation-matrix.md#approved-v775-only-exception),
with release-maintainer remediation review due November 29, 2026 or before the
following stable tag, whichever comes first. The maintainer separately authorized
merge after final checks/reviews and tag publication only after exact-main
verification; release workflow/artifact verification remains required.
Supported trains remain 7.7.x and 7.6.x.

<a id="upcoming-admin-api-changes"></a>

### Admin API and credential compatibility

- Environment clients reading `GET /api/config/env` receive `{"set": true}` for a populated credential and `{"set": false}` for an empty one. An absent variable can still be absent from the response. Read ordinary settings as strings. To preserve a credential, omit it from the patch or echo its presence object. To replace it, send the new string in `POST /api/config/env`. Send JSON `null` to delete a credential. The API rejects the legacy `__DELETE__` string for credentials. Credential file paths remain editable as ordinary strings. If the configuration or credential-reference store cannot be read, the Environment page shows presence for every value. You can still replace or clear a setting while repairing the configuration.
- Tool and webhook URLs show only their scheme, host and port. Leave a stored URL untouched to keep it, or replace the entire URL. A URL supplied by an environment variable can have no visible origin. Raw Configuration uses signed placeholders for saved values. Renaming, cloning or reordering can preserve a stored credential at its saved destination while the value remains current. Enter a new credential when changing the destination. Reload the editor after a signing-key change. AVA masks passwords in connection URLs. Prompts, greetings, descriptions, lead variables and call metadata otherwise contain operator-supplied text. AVA does not scan that text for arbitrary credentials. Store credentials in their designated fields. Environment settings are classified by name and by password userinfo in connection URLs. Within Agent prompt and greeting text, a space after `«secret:` denotes a literal label, such as `«secret: example»`.
- To repair a damaged `config/ai-agent.local.yaml`, open **Raw Configuration → Repair override**. The editor retains simple settings it can mask safely. For an ambiguous document, enter a complete replacement override, or `{}` to use the shipped defaults. Saving requires confirmation, validates the resulting configuration and backs up the damaged bytes. Concurrent edits require a reload. For a damaged shipped `config/ai-agent.yaml`, repair that file on the server and reload.
- Switch backup scripts from `GET /api/config/export` to `POST /api/config/export` with a valid bearer session and the current operator password in the JSON body. Read the password from a protected input. The optional `include_secrets=true` query parameter adds the environment file. Treat every downloaded ZIP as sensitive because operator YAML may also contain credentials. A rejected password returns HTTP 401 and repeated failures can return HTTP 429 with a retry time.
- Configuration export now fails with HTTP 503 and no ZIP when an existing Agents database cannot be snapshotted. Clients must treat that as backup failure. Successful ZIPs include `export_manifest.json`; inspect `agents.status` instead of assuming that every ZIP includes Agents. A genuinely missing database is reported as `absent`, including in the status header and human-readable metadata. See the [export contract](contributing/api-reference.md#config-apiconfig).

### Login origins and lockout recovery

Behind a reverse proxy, set `AAVA_TRUSTED_PROXIES` to the IP addresses or CIDRs of the proxies that supply the client address. With it unset, login uses the socket peer. If a same-host proxy connects from `127.0.0.1`, every client shares that origin. Once the administrator signs in, strangers using that proxy can also attempt the account’s password during protected mode. Five failures lock the shared account and origin for 15 minutes.

For that topology, configure the proxy to supply the correct `X-Forwarded-For` chain, set `AAVA_TRUSTED_PROXIES=127.0.0.1` and recreate the Admin UI container to load the setting. Uvicorn’s redirects and access logs use `AAVA_TRUSTED_PROXIES` when set, otherwise `FORWARDED_ALLOW_IPS` or its default `127.0.0.1`.

Twenty failed logins to one account within 15 minutes put it in protected mode for 15 minutes. The account can still sign in from an address it used successfully in the past 30 days, subject to that account and address pair’s own five-failure limit. On first login, from a new address, or after 30 days without a successful login from that address, repeated batches of 20 failures every 15 minutes can keep the administrator locked out. Export password retries are counted separately for each signed-in session.

1. Try a known origin, or use a separately configured recovery administrator.
2. If neither is available, restrict access to the Admin UI to your management connection. Run `docker restart admin_ui` from the host to clear the in-memory limits and preserve the accounts. Sign in before reopening access.
3. If you also lost the password, follow the host password recovery procedure. [Password Management](../admin_ui/UI_Setup_Guide.md#password-management)

## v7.7.3 to v7.7.4

Use the current [v7.7.5 upgrade procedure](INSTALLATION.md#upgrade-to-v775-existing-checkout)
to reach the final 7.x starting point before 8.0. Stop new admissions and drain calls
before replacing Engine and Admin UI together. Rebuild installed Local AI CPU or
CUDA images with their original profiles; preserve model volumes, managed
credentials, state backups, configuration overlays and intentionally stopped
services. Update the host CLI/updater with the release and hard-refresh Admin UI.
No application database migration or automatic calendar-event backfill is added.

- **Calendar instants and availability.** `Z` and explicit offsets now preserve
  the supplied instant; naive inputs remain calendar-local. Review custom prompts
  that appended `Z` to local wall times or discarded offsets. Google/Microsoft
  slot grids handle repeated/nonexistent DST times and round subminute interval
  starts up. Google excludes elapsed starts and rejects past bookings. Existing
  events are not moved. See [datetime compatibility](Google-calendar-tool.md#datetime-contract-and-upgrade-compatibility).
- **Older title-prefix bookings.** New Google bookings carry a private AVA marker
  and remain busy after later calls/restarts without changing their titles.
  Older unmarked bookings need the documented one-time review and busy-prefix
  title repair in [booking identity and older appointments](Google-calendar-tool.md#booking-identity-all-day-events-and-older-appointments).
  AVA does not perform that repair automatically. Native free/busy remains a
  separate operator-selected mode; changing modes affects the whole calendar.
- **SenseVoice.** Optional Sherpa offline STT supports the documented SenseVoice
  export and language/ITN controls; it is not a change of default backend.
  Environment language/ITN edits or removals require Local AI recreation, while
  model controls follow their apply/verification path. Preserve language, ITN and
  mode choices when switching or rolling back. See [local model setup](LOCAL_ONLY_SETUP.md#sherpa-onnx-offline-sensevoice-vad-gated-multilingual).
- **CPU image glibc fix.** Both CPU Local AI stages explicitly install and verify
  `libc6`/`libc-bin` at `2.41-12+deb13u5` or newer. Rebuild installed CPU profiles
  with their existing flags; stale mirrors fail closed. Hosted scans removed all
  28 targeted package/advisory results (14 advisories). This does not fix the
  Ubuntu GPU image, Bookworm services or vendored packaging-tool findings. See
  [CPU image security updates](LOCAL_ONLY_SETUP.md#cpu-image-security-updates).
- **Local AI dependency set.** Shared pins are Torch 2.13.0, TorchAudio 2.11.0,
  Transformers 5.10.1 and Hugging Face Hub 1.27.0. Optional installs are constrained
  to this set; retain the original backend flags, including MeloTTS/T-one choices.
  CUDA Torch/TorchAudio use `cu126` wheels with the retained CUDA 12.4.1 image
  base. Hosted build/import/linkage checks do not qualify inference on a physical
  GPU. Check the deployed driver/backend combination before rollout; this release's
  scoped waiver records hardware acceptance as unverified. See [Local AI dependency compatibility](LOCAL_ONLY_SETUP.md#v774-dependency-and-gpu-compatibility).
- **Grok configuration.** Provider/Agent editors share 28 built-in voices and
  retain custom clone IDs. Routing an Agent with a recognized foreign-provider
  voice falls back to the selected Grok instance's default. Optional speed,
  reasoning, keyterm, language and pronunciation controls apply to new sessions;
  explicit model pins remain. Reset/inheritance rules and unsupported legacy
  turn-detection effects are in [Grok setup](Provider-Grok-Setup.md).
  Session resumption remains deferred.
- **Audio, handoff and recovery.** Configured provider input gain is smoothed with
  a noise floor and peak limiting; an unset/disabled gain remains disabled.
  Google engine-gated greetings and post-TTS protection follow caller-facing
  drain. Voicemail distinguishes accepted, rejected and uncertain ARI outcomes;
  uncertain handoffs must not be blindly replayed. Outbound campaigns with
  voicemail drop disabled retain that setting and do not play a recording.
  The outbound campaign feature remains alpha. See [tool lifecycle guidance](TOOL_CALLING_GUIDE.md).
- **Branch migration and rollback.** Release candidates are validated at an exact
  main commit; legacy development branches are retired. Follow
  [testing from source](contributing/testing-from-source.md) for checkout migration.
  Keep the previous image set and coherent backups. Restore compatible Engine,
  Admin and changed Local AI images together; remove unsupported optional Grok
  fields and restore saved SenseVoice/backend settings when reverting. Rollback
  does not undo calendar writes, title repairs or external handoffs, and reverting
  Local AI dependencies restores their earlier security exposure.

The supported trains remain 7.7.x and 7.6.x. Existing evidence is reused under the
fresh [v7.7.4-only testing waiver](baselines/golden/v7.7.4-validation-matrix.md#scoped-acceptance-of-existing-evidence).
Required CI/security checks remain mandatory. The approved
[v7.7.4-only security exception](baselines/golden/v7.7.4-validation-matrix.md#v774-only-security-exception)
records the remaining findings, exposure controls and release-maintainer
remediation review due 2026-11-29 or before the next stable tag, whichever comes
first. This is not package remediation, and the historical v7.7.3 approval is not
carried forward. v7.7.4 was subsequently published from `329661ea`; its
[release record](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/tag/v7.7.4)
records the later tag authorization and artifact verification.

## Upgrading from 7.x to 8.0

Start from **v7.7.7**, the last 7.x release. On 7.7.6 or older, follow
[Prepare for 8.0](PREPARE_FOR_8.md) to update to 7.7.7 and run preparation
before selecting the intended published 8.0 release or RC. Older-version
cautions below describe historical jobs and do not authorize skipping this step.

Start with [Upgrade to AVA 8.0](UPGRADE_8.md) for the numbered operator procedure. The sections below retain version-specific migration and recovery details.

**Agents and settings remains advisory in 8.0.5.** The updated CLI checks inline credential references and local endpoints using the running engine and configuration. Review unresolved settings before updating. The shipped 7.7.7 Admin page retains its older settings check. Use the [verified target CLI](UPGRADE_8.md#install-and-verify-the-selected-80-cli-before-preparation) for this hop. Run `agent prepare-8 --ref v8.0.5` and, after backup and preview, `agent update --ref v8.0.5`. Use one exact published tag throughout.

On 7.7.7, select **Check updates** once before opening **Prepare for 8.0**. This builds the source updater helper image; without it Prepare can say **“AVA 8.0 is not available yet.”** A host upgraded to 7.7.7 only through the CLI does not already have this helper. This makes target information available; it does not remove the 7.7.7 settings-check limitation or make the browser major-upgrade route supported.

### If an older Web updater reports a stash conflict during an image build

1. Open the failed job in **Updates** and read the end of its log. Older versions can report a stash conflict after they have already restored the operator configuration. If the log shows recovery succeeded and then a Docker build failed, preserve the stash and use the build error to guide recovery.
2. On the Docker host, run `docker system df` and `free -h` before retrying. A selected local provider can trigger a Local AI image build even when that service has never run. In one ARM64 rehearsal the compiler was killed with 4 GiB of RAM and no swap. The same workload completed with 4 GiB of RAM plus 6 GiB of swap. Disk and memory requirements vary with the selected images, architecture and build cache. Keep enough free space for the running images and the rollback backup.
3. If the Web request fails before a job appears, check whether the Admin process and the updater's checkout owner can both create and rename a file in `.agent/updates/jobs`. A rootless installation can map these to different host users. Repair only the affected job directory for those two identities, then retry after confirming that no job is running.
4. After a failed build, check `git rev-parse HEAD`, `docker compose ps` and the image IDs of the running Admin and engine. The checkout can already be at the target while the old containers still serve traffic. Do not use Rollback on the first historical 7.x job. Follow the supervisor recovery steps below with the independently verified off-checkout snapshot, then recheck source, images and saved state.

### Prepare external storage before the first hop

On Docker hosts with a separate containerd image store (Docker 28 and later, including FreePBX 17), the first hop can stop with "External containerd capacity is not verified" and ask you to run the storage probe. Fetch the probe from the exact target release ref before the 8.0 hop:

1. Set `AAVA_RECOVERY_REF` to the same verified published 8.0 release or RC tag used for preparation and the update. Do not use `main`.
2. Download the probe from that ref and run it as root from the AVA installation directory:

   ```bash
   AAVA_RECOVERY_REF='v8.0.5'
   AAVA_REPO='/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH'
   (
     set -e
     if ! [[ "$AAVA_RECOVERY_REF" =~ ^v8\.0\.[0-9]+(-rc[.-]?[0-9]+)?$ ]]; then
       printf '%s\n' 'Replace AAVA_RECOVERY_REF with the verified published 8.0 release or RC tag selected for this upgrade. Do not use main.' >&2
       exit 2
     fi
     case "$AAVA_REPO" in
       /REPLACE_*|'')
         printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
         exit 2 ;;
       /*) ;;
       *)
         printf '%s\n' 'Replace AAVA_REPO with the confirmed absolute installation path.' >&2
         exit 2 ;;
     esac
     AAVA_PROBE="$(mktemp)"
     trap 'rm -f -- "$AAVA_PROBE"' EXIT
     curl -fsSL "https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/$AAVA_RECOVERY_REF/cli/internal/updatepreflight/probe.py" -o "$AAVA_PROBE"
     cd "$AAVA_REPO"
     sudo python3 "$AAVA_PROBE" --prepare-external-storage
   )
   ```

3. Read the output. `"ok": true` means the store was verified; retry the first hop. If it prints the same "not verified" refusal, the store is not on the same filesystem as `/var/lib` or this is not a native rootful Docker host; do not move the store, and [get upgrade help](../README.md#community-and-support). If the retried hop then refuses because the filesystem has too little space, follow [grow the filesystem that holds /var/lib](BUILD_TROUBLESHOOTING.md#grow-the-filesystem-that-holds-varlib).
4. Repeat this preparation after Docker or containerd restarts or storage mount changes, before retrying the 8.0 hop.

`agent update --plan` and the Admin update preview refuse until this preparation is complete. A Docker or containerd restart invalidates the storage observation; repeat the probe before previewing again.

### Make and test a recovery copy before upgrading

Do this **while you are still on v7.7.7**, before the first 8.0 update. Use the Linux server that hosts this installation's Docker service, in the [root or rootless shell and persistent terminal described in the operator guide](UPGRADE_8.md#before-you-start). These tools require Bash, Python 3, Docker Compose v2 and access to the original local Docker daemon. A **named volume** is storage Docker manages outside the installation directory; the tool reports any such storage. A standard v7.7.5 install has no named volumes. External databases, PBX settings and storage the tool cannot map need a separate recovery plan.

On a **rootful** installation, enter `sudo -i` **before** setting `INSTALL`, `TOOLS` or `BACKUP`, creating the temporary tools directory, or downloading, checksum-checking and extracting the release asset. Run every recovery-tool download/check/extraction and backup/restore command in that **same root shell**. Variables set before `sudo -i` are not carried into the new shell: set the confirmed absolute paths again there. The tools must be owned by the account that runs them, or the backup completes but cannot publish its verification record. For **rootless Docker**, keep the original daemon-owning user and Docker context throughout; do not switch to root or add blanket `sudo`.

Allow about 10–30 minutes for a small backup, longer for large recordings, models or images. Services stop during the coherent copy and verification; large model directories increase that pause. The backup includes calls, accounts, keys, settings, Git history and local files. Keep it private, outside the installation. Do not delete images or source copies to make room.

1. **Enter the correct shell, then find the installation and obtain the published tools.** On rootful Docker, if `id -u` is not `0`, run this first in the persistent terminal (skip it for rootless Docker):

   ```bash
   sudo -i
   ```

   Stay in this shell for all the following recovery steps.  Use the engine's Compose working-directory label as shown in [Before you start](UPGRADE_8.md#before-you-start). In this example, replace `/absolute/path/to/AVA` with that confirmed path. Run each block only after the preceding block succeeds.

   ```bash
   INSTALL='/absolute/path/to/AVA'
   cd "$INSTALL" &&
   git -c safe.directory="$INSTALL" config --get remote.origin.url
   ```

   The official origin is `https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git` (SSH form: `git@github.com:hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git`). Confirm that the printed URL is this project or an explicitly reviewed release mirror; stop on an unfamiliar origin rather than silently replacing it. Do not share a URL containing a credential. Find the exact published 8.0 tag and commit on the [release page](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases). The following example uses `v8.0.5`; replace it throughout if the published tag differs. Until it is published, stay on v7.7.7.

   ```bash
   git -c safe.directory="$INSTALL" fetch origin tag v8.0.5 &&
   git -c safe.directory="$INSTALL" rev-parse --verify 'refs/tags/v8.0.5^{commit}'
   ```

   Keep the extracted tools with the backup. New recovery copies use format 2, which records optional service images even when a service has never started. Use this version of the tools to restore them. For an older format 1 copy, the tool checks that every image named by its saved configuration was recorded. If it cannot prove that, keep the copy and contact support before changing the installation.

   Compare the printed commit with that release. These commands do not switch the installed source. Download the release asset `ava-recovery-tools-v8.0.5.tar.gz` and verify its `.sha256` before extracting the complete tool bundle into its own private directory, outside both the installation and backup:

   ```bash
   TOOLS=$(mktemp -d /var/tmp/ava-recovery-tools.XXXXXXXX) &&
   (
     set -e
     umask 077
     cd "${TOOLS:?}"
     curl -fL --proto '=https' --tlsv1.2 -O https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/download/v8.0.5/ava-recovery-tools-v8.0.5.tar.gz
     curl -fL --proto '=https' --tlsv1.2 -O https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/download/v8.0.5/ava-recovery-tools-v8.0.5.tar.gz.sha256
     sha256sum -c ava-recovery-tools-v8.0.5.tar.gz.sha256
     tar -xzf ava-recovery-tools-v8.0.5.tar.gz
   ) && printf 'Recovery tools: %s\n' "$TOOLS"
   ```

   The restrictive `umask 077` applies only inside the extraction subshell; `TOOLS` remains available in this same shell. Before normal preparation, update or build commands, use `umask 0022` so their children do not create owner-only Git/build files. The backup tools retain their own private-file protections.

   Use the published release asset, not `git archive`: the source tree has an empty `tool-identity.json`, while the release bundle contains the generated tool identity.

   Save `TOOLS`, `INSTALL` and the checked release commit privately. `/var/tmp` can be cleaned by the server, commonly after about 30 days; do not rely on it as permanent storage. If the tools disappear, repeat this extraction from the **same verified tag** into a new directory, then set `TOOLS` to that directory. Do not substitute programs from the failed installed checkout.

   **First [install and verify the selected 8.0 CLI](UPGRADE_8.md#install-and-verify-the-selected-80-cli-before-preparation)** using the pinned `AGENT_VERSION` installer and explicit release `SHA256SUMS` check. This is required even if the older 7.7.6/7.7.7 CLI already has `prepare-8`: it retains the older settings gate and does not create the receipt directory; preparation does not self-update. For an RC, select that exact published tag, not `latest`. Then, before the backup, run preparation once from the confirmed installation so the private `data/upgrade-prep` receipt directory exists:

   ```bash
   umask 0022
   cd "$INSTALL" && agent prepare-8 --ref v8.0.5
   ```

   Review the report; resolve required items and keep calls paused. The settings check remains advisory as described above. The 7.7.7 Admin cannot show **Recovery backup: Verified** for a backup made with the 8.0 tools because their tool identities differ; this is expected and advisory. Retain the actual backup verification and restore dry-run results.

With the 8.0 CLI, `agent prepare-8` shows **Recovery backup: Ready** only when the completion record was published. A missing page/preparation record does not invalidate the verified recovery copy. The tool says:

> The backup was verified, but its page verification record is unavailable. Keep the copy; do not rerun the backup merely to publish a record.

Keep the actual backup verification and successful restore dry-run output; do not fabricate or replay a receipt.

   **Starting a new backup after a restore that remapped volumes?** The v8.0.1 tools cannot verify those volumes. Keep those tools with the original backup for restoring that copy. Use the published v8.0.5 bundle for a fresh backup with verified remappings (#1027). Keep the private restore records in place. If verification fails, protect newer data with an independent site backup and defer the upgrade.

   For the new operation, repeat step 1 with that exact published tag throughout. Verify the release commit, download the matching recovery archive and checksum, verify the checksum and extract into a **new** private directory. Set `TOOLS` to that directory only after verification succeeds. Use the matching CLI and preparation command for this target. Keep the new tools with the new backup for its restore preview and any later recovery.

2. **Choose a new backup path and check space.** The parent directory must exist; the final backup directory must not exist. This example uses a private parent on the server's main disk. Replace it with the actual recovery disk's existing mount path when using a separate disk. Do not create the final `$BACKUP` directory yourself.

   ```bash
   mkdir -p -m 700 /var/backups/ava &&
   BACKUP="/var/backups/ava/before-8-$(date -u +%Y%m%dT%H%M%SZ)" &&
   df -h "$INSTALL" /var/backups/ava &&
   bash "$TOOLS/scripts/ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run
   ```

   Check the reported path, project, ordered Compose files, source, running services, images and storage. `required_bytes` is the tool's estimated temporary free-space need; `available_bytes` is free space on the backup parent's filesystem. Available must cover required. Budget roughly **twice the installation size plus the saved images**, with extra space for named-volume capture and verification (the tool includes three times their measured contents plus a margin). On a one-disk server, backup storage and the later build consume the **same free space**. **Before starting the backup**, require at least `required_bytes + 14 GiB` free for engine + Admin, or `required_bytes + 30 GiB` with Local AI; 1 GiB = 1,073,741,824 bytes. These include only the minimum later-update allowances; larger snapshot inputs need more. After making the copy, repeat `df` and still leave the [update allowance](UPGRADE_8.md#capacity-numbers-to-check). The first job started by 7.7.5 may not reject a low-disk build; your own check is required.

   Read the preview's `engine_running_at_backup`, `not_running_at_backup` and `service_restore_notice`. Backup and restore resume only the services running at backup. A stopped or missing `ai_engine` is a legitimate saved state, but restore will not start it; a verified backup is not an engine-ready recovery point. Do not start extra services just to make the count look complete.

   The `absent_configured_images` list names each configured image alias with no image at backup. If 8.0 creates one later, restore refuses before changing the installation; AVA never automatically deletes or substitutes that newer image. Arrange a separately verified image recovery plan **before upgrading** if those aliases may be created.

   A refused layout is not a usable recovery point. Keep the running installation unchanged and [get upgrade help](../README.md#community-and-support) if the tool cannot map its actual files, project or storage. Do not bypass a refusal or hand-edit its metadata.

   **Remapped Compose volumes.** The updated backup tool verifies volume ownership and logical mapping against both the installed Compose configuration and the completed private `.ava-restore-*` transaction and result records in the installation's parent directory. Keep those private `.ava-restore-*` records intact while the remapped volumes remain in use. If a backup refuses because recovery evidence is missing, incomplete, stale, or belongs to another installation, retain the original backup and matching images, establish an independent site backup for later changes before the next upgrade, and do not bypass ownership checks.

3. **Pause new calls and finish current calls.** Follow [Pause new calls](UPGRADE_8.md#pause-new-calls), including any IVR or Misc Destination that reaches AVA. Confirm current calls have ended, stop other services writing to the same data, and wait for any updater to finish. Leave routing paused throughout the remaining checks.

4. **Make the copy from the persistent terminal.** The operator must run this in their own terminal and type both confirmations themselves. Do not pipe confirmation or use an assistant's noninteractive execution channel.

   ```bash
   bash "$TOOLS/scripts/ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --apply
   ```

   You will see a plan, then `Type CALLS BLOCKED AND FINISHED:`. Type **`CALLS BLOCKED AND FINISHED`** only after routing is paused and current calls have finished. The second prompt asks for the **exact installation path**, equal to `$INSTALL` with **no trailing slash**. The tool temporarily stops the selected services, captures and verifies the copy, and resumes the services that were running before the backup. Do not restart additional services yourself.

   Require the line **`Recovery copy verified. The exact prior services were resumed.`**; the rest of that line gives the private backup path and keeps calls blocked pending readiness checks. If the command fails, keep the failed copy and its messages. Confirm the original services resumed before any retry. Choose a **new** `$BACKUP` path for a later backup attempt; never erase the failed directory to reuse its name.

5. **Save the summary and prove that restore accepts this copy before upgrading.** The tool prints a short JSON summary and saves the same record as `$BACKUP/operator-summary.json`. It contains `source_commit`, `running_service_images`, `database_counts` keyed by relative database path, and `legacy_login_count`. Review the Agent and Call History table counts and saved login count. A zero is correct only when that store was empty beforehand; unexpected missing stores or zeros must be resolved before upgrading. A `null` login count means no legacy users file was observed, not a verified zero or a successful login.

   ```bash
   python3 -E -s -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1])),indent=2,sort_keys=True))' "$BACKUP/operator-summary.json"
   bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run
   ```

   Require the restore dry run to succeed **while still on 7.7.7** and while calls remain paused. A successful backup alone is not enough. Save that output with the summary; do not upgrade if restore refuses the saved files, profiles, image names or storage. The dry run does not restore or restart anything. Check normal service readiness after the backup and repeat free-space checks before starting the update. Keep a second private copy on independent storage if available. Any calls or edits after this recovery point belong to the newer installation.

### Rollback after an upgrade or re-upgrade

Use the same account and tools as for the recovery copy: on rootful Docker, enter `sudo -i` before setting the absolute `INSTALL`, `TOOLS` and `BACKUP` paths, and remain in that root shell through restore. If the tools must be downloaded again, repeat the [same-root-shell asset verification and extraction](#make-and-test-a-recovery-copy-before-upgrading) before running them; do not reuse an owner-extracted tools tree through `sudo`. Rootless Docker keeps its original daemon-owning shell.

**For the first update started by v7.7.5, use the saved copy, not its Rollback button.** Its old updater can follow a moving branch. Record the installed commit and job ID before updating; the destination version alone does not identify the updater that started a job. For a later job started by 8.0 itself, use Rollback only when offered for that newest eligible failed, cancelled or validation-failed job and its verified recovery point. A successful job has no Rollback button.

Allow about 10–30 minutes for a small restore, longer for image loading and large data/model directories. The tool needs free space **beside the installation** for a staged installation copy, plus image-loading space and at least 2 GiB of margin. When the installation and Docker use one filesystem, their needs add together. Follow the measured refusal rather than assuming this estimate fits. It preserves newer data in a private hidden `.ava-restore-*/post-upgrade` directory beside the install; retain that directory and the old backup. The tool does not merge newer records into the old databases.

1. **Pause incoming calls before the preview.** Follow [Pause new calls](UPGRADE_8.md#pause-new-calls), confirm current calls ended and the previous updater has finished. A restore dry run refuses active or unknown call state. Choose the recovery point deliberately: old agents, accounts and history become active again; logins created only in 8.0 will no longer work. Use an account that existed in the saved 7.7.7 copy. If newer records must remain active, stop and [get upgrade help](../README.md#community-and-support) before restoring.

2. **Preview from outside the installation, inside tmux or screen.** Set `TOOLS`, `INSTALL` and `BACKUP` to the exact saved absolute paths if this is a new shell. Keep the complete tools bundle and old backup intact. Check that the saved source, image IDs, project, full Compose file list and service set match the recovery point.

   ```bash
   cd / &&
   bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run
   ```

   If a job still appears running, do not remove its locks or edit its JSON. Follow [the stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused). Use only a guarded recovery option actually offered by this tool; otherwise preserve the refusal and [get upgrade help](../README.md#community-and-support). An older backup with incomplete image evidence or an image name that was absent before but now exists can be refused safely; do not delete or retag that image to bypass the check.

3. **Apply the reviewed restore.** The operator runs this in their own terminal and confirms the recovery point. You will see `Type RESTORE <12-char> to confirm:`; type `RESTORE ` followed by the **printed first 12 characters of the saved source commit**, not the newer source commit.

   ```bash
   bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --apply
   ```

   You will also see **`Private recovery record:`** followed by an absolute path. Copy and save that path and the **printed host command** privately. The tool restores the source and saved image names, creates new restored named volumes when needed, and starts and verifies the previously running services. Do not manually start everything or substitute a base-file Compose command.

   If the terminal says **“AVA put the pre-attempt installation back”**, AVA recovered the installation that was running when this restore started. That can still be the failed **8.0** installation. Keep calls paused, save the cause and recovery-record path, inspect the reported services, correct the specific refusal and run a new dry run before considering another apply. If recovery is incomplete, the terminal disconnects, or you cannot establish which source/services are active, preserve both directories and [get upgrade help](../README.md#community-and-support); do not blindly repeat apply or delete the recovery record.

4. **Check the restored copy against the saved summary.** The tool's read-only comparison prints normal JSON containing `source_commit`, `running_service_images`, `database_counts` keyed by relative file and `legacy_login_count`. Require `"matches": true`; the four compared fields appear inside `verified`. This compares with `$BACKUP/operator-summary.json` before a new call or settings change can alter those counts.

   ```bash
   cd "$INSTALL" &&
   bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --check-restored &&
   python3 -E -s -c 'import json,sys; m=json.load(open(sys.argv[1])); print("\n".join(s["name"]+" "+s["image_id"] for s in m["services"]))' "$BACKUP/recovery.json" &&
   docker inspect --format '{{.Id}} {{.Image}}' ai_engine
   ```

   The one-liner prints the saved service image IDs. Sign in using an original account and check the installed version, original Agent and Call History. Account counts do not prove a successful login, and container health does not prove a phone call.

5. **Test saved-image selection with the exact generated host command.** Copy and save the printed host command from the successful restore. It recreates only `ai_engine`, not all services; it is also saved under `host_engine_recreate_command` in the private `.ava-restore-*/result.json` beside the installation. If the saved engine was stopped or missing, keep it stopped and skip this start test until a separate start/readiness plan is approved. Otherwise run **that exact command** on the Docker host, then inspect the engine again:

   ```bash
   docker inspect --format '{{.Id}} {{.Image}}' ai_engine
   ```

   The container ID must change; its image ID must still match the saved engine image. Use the generated command, including its full ordered `-f` list, `--env-file`, project and any generated recovery override for restored named volumes. Do not copy a generic example, omit a generated file or replace it with `docker compose up`.

   The restored **7.7.5 Admin can drop an override during automatic recovery after a failed readiness check**. Until back on 8.0, restart services from the Docker host using the full printed command. If the engine is running but not ready, keep calls paused and investigate its PBX/provider connection; do not use the historical Admin restart to retry it. A normal container restart icon does not test saved-image selection.

6. **Return calls only after checks pass.** Restore the recorded PBX destination for a quiet test window, place the agreed test call, verify the intended Agent and two-way audio, and confirm the call appears in **Call History**. If it fails, restore the temporary destination. Keep both recovery copies until you accept the result. Before upgrading again, make a fresh verified backup and run its restore dry run on 7.7.7. A stopped newer service such as the bot must remain stopped; if the preview cannot account for it, keep the installation running and [get upgrade help](../README.md#community-and-support).

### If a recovery command was interrupted

Both backup and restore dry runs print tmux/screen setup advice. Ctrl-C in a dry run means no installation changes were made **by that dry run**; it does not undo a prior interrupted command. Keep calls blocked. Log in again using the account that started the session. If you originally used `sudo -i`, run `sudo -i` again, then `tmux attach -t ava-upgrade` (or `screen -r ava-upgrade`). Inspect the existing session first. Do not start a second updater or remove transaction files. If the restore process has actually ended, rerun the **identical restore paths** with `--dry-run`:

```bash
cd / &&
bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run
```

If the interrupted command included `--accept-stale-job`, repeat that option and its original job ID on **both** the dry run and the apply command.

If it reports `state: interrupted_restore`, preserve the printed private `transaction.json` path. In tmux/screen, run the same `--apply` command. It separately asks for **`BACK OUT <transaction suffix>`**; type exactly the phrase it prints. This action first puts back the version that was running **before the interrupted restore**, then returns `backed_out` and exits. It does not continue into a fresh restore. Verify that prior version's source, service images and access before reviewing another restore dry run. Calls remain blocked until readiness is established.

If the transaction is older, incomplete or cannot be verified, stop and [get upgrade help](../README.md#community-and-support) with the printed private record path and the safe cause text. Do not post private record contents or credentials, hand-edit the journal, move the directories back yourself, or keep repeating apply. After an interrupted backup, confirm original services resumed before choosing a new backup path; an existing partial folder is not a verified copy.

### If an interrupted backup refuses a new copy

Keep calls blocked and preserve the original partial folder and private record. First independently restore the same source, settings, image names, storage and original running/stopped services. Use the tool's actual instructions; do not delete its record, change which services should run or manually invent recovery metadata.

A current record with complete historical proof can admit **equivalent recreated containers** only through the exact selector printed by the refusal. An older record without that proof still refuses. Set `BACKUP` to a **new, unused path** as in the recovery-copy step above; the selector does not authorize reusing or erasing the partial folder. Replace `RECORD` below with the printed **64-character lowercase hexadecimal record digest**, not a job ID or container prefix:

```bash
RECORD=replace-with-the-exact-64-character-record-digest
bash "$TOOLS/scripts/ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run --accept-interrupted-backup "$RECORD"
```

Review the successful preview, then have the operator run the same paths and selector interactively:

```bash
bash "$TOOLS/scripts/ava-upgrade-backup.sh" --install "$INSTALL" --backup "$BACKUP" --apply --accept-interrupted-backup "$RECORD"
```

This option selects one unchanged record; it does not bypass live-idle, source, image, settings, storage or service-set checks and does not start a missing/stopped engine. The operator still types the normal call-drain and exact-path confirmations. If any proof is unavailable or the selector changes, stop and [get upgrade help](../README.md#community-and-support). After a successful new copy, repeat its restore dry run while still on 7.7.7.

### If an old job blocks restore

An old 7.x crash can leave one job recorded as `starting` or `running` after its process has ended. A status label alone is not proof it is safe to restore. First follow [the stopped-job checks](UPDATER_RECOVERY.md#when-cancellation-is-refused) on the original Docker server: wait **10 quiet minutes** with no changes to that exact job/log, require no updater or rollback container for this installation (even a **stopped** container can restart), and require the update/control **locks** to be free. If any identity, lock, container or timestamp cannot be verified, stop and [get upgrade help](../README.md#community-and-support).

If the tool identifies that exact stale legacy record, copy its complete **32-character lowercase hexadecimal job ID**, not a 12-character container prefix. Replace the `JOB` value below with that ID. Review the same restore with the explicit exception:

```bash
JOB=replace-with-the-exact-32-character-job-id
bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --dry-run --accept-stale-job "$JOB"
```

This flag **does not cancel**, delete or rewrite the journal. It permits only the named inactive legacy record for the verified installation and local Docker daemon; another active job, recent change, held lock, unavailable Docker or restartable helper still refuses. Apply repeats the checks under its locks and still requires the operator's normal interactive restore confirmation:

```bash
bash "$TOOLS/scripts/ava-restore-7x.sh" --install "$INSTALL" --backup "$BACKUP" --apply --accept-stale-job "$JOB"
```

If this restore was interrupted, repeat the same explicit job ID on the back-out command. AVA verifies it again and asks separately for confirmation. Follow the separately printed back-out instructions when `interrupted_restore` is reported.

### Common recovery refusals

| What you see | What to do |
| --- | --- |
| Backup folder already exists | Preserve it. Set `BACKUP` to a new path and repeat the dry run. |
| Parent folder missing | Create the intended private parent, check its actual disk/mount, then retry. Do not create the final backup folder. |
| Symlinked or overlapping path | Use the real absolute installation/tools/backup paths, outside one another; do not bypass the check. |
| Not an interactive terminal | Hand `--apply` to the operator in their own tmux/screen terminal. Do not pipe the phrases. |
| Calls active or state unknown | Keep new routing paused; finish current calls or restore the connection that measures them, then retry the dry run. |
| File owners cannot be preserved | On a standard root-managed install use its root shell. Keep a rootless service's original owner/socket; otherwise [get upgrade help](../README.md#community-and-support). Do not recursively chown the installation. |
| Unsupported Compose/storage or incomplete older backup evidence | Keep services unchanged and obtain a compatible recovery plan. A newer backup is useful only after the intended old installation is actually running. |
| Low disk space | Expand the correct filesystem or use a separate backup disk. Keep original images, old backup and post-upgrade copy. |

### Update resource and job-directory preflight

The **8.0** Web updater and its rollback require **Docker 23 or later**. The v7.7.5 updater has no such check. Before the first 7.7.5-to-8.0 job, confirm the Docker server version and follow the [operator upgrade instructions](UPGRADE_8.md#before-you-start). If Docker is older or its version cannot be verified, do not start either the browser or host CLI 7.7.5-to-8.0 update. Follow [Upgrade Docker first](UPGRADE_8.md#if-docker-is-older-than-23), take a fresh verified backup afterwards, and repeat its restore dry run. A historical CLI self-update is not a substitute for checking the Docker server version.

The disk figures below are conservative planning allowances, not measured build minima. Read-only native image-set sizes and the limits of the available build trace are recorded in [Understanding the update capacity check](UPDATER_PREFLIGHT.md). Web preview measurements may be reused for less than 60 seconds; actual writes always run fresh checks.


1. Review the selected rebuild services. Before preparing an updater image, AVA checks a 2 GiB Docker-host planning allowance; before reserving a Web job or changing the checkout, it checks the planned rebuild set. Add 6 GiB for the engine, 4 GiB for Admin, and 16 GiB for Local AI. For example, engine plus Admin needs 12 GiB; all three need 28 GiB. Keep at least 2 GiB free on the checkout filesystem for snapshots, or twice the measured private snapshot inputs if larger. These allowances are added together when checkout and Docker storage share a filesystem. These are conservative planning allowances, not universal image-build minima. Large private databases and concurrent builds need additional room. Unselected Local AI images do not add a memory requirement.
2. If you rebuild Local AI, look for **8 GiB available for the build** on the Docker host. AVA adds the RAM available right now to free swap and checks the total for you. If the check stops the update, add memory or swap and review the plan again. A host with less than 3.5 GiB of installed RAM also needs more physical memory. In our 4 GiB test guest the build ran out of memory without swap and completed with 6 GiB of swap.
3. Run `agent update-preflight --services ai_engine,admin_ui` on the installation host to check that example set without updating source or images. The CLI embeds the policy; Python 3 is required. The matching checkout script, `python3 cli/internal/updatepreflight/probe.py --project "$PWD" --services ai_engine,admin_ui`, is also suitable before manual recovery. The normal Web error displays measured available and required capacity. The filesystem measurement covers the DockerRootDir backing filesystem; separately mounted cache/blob stores require their own host-side capacity verification. Unsupported storage drivers and external containerd stores are refused. Remote daemons and external build workers are not measured using the Admin container's root filesystem: when their storage cannot be verified, run the check directly on the Docker host or select the ordinary default builder.
4. Both the normal Admin writer and checkout-owner runner must be able to create, atomically rename and delete a temporary job file in `.agent/updates/jobs`. On rootless Docker these may be different mapped users. If the check refuses, [get upgrade help](../README.md#community-and-support) to prepare that exact directory with shared group access and inherited group write for those two participants, then repeat the check. Do not recursively change the checkout owner, make the directory world-writable, or run the updater as root merely to bypass the refusal. A missing rootless spool with different writer identities requires this preparation before a Web update.

If disk space is short, expand the filesystem or move unrelated files to another disk. Keep running images, rollback images and backups. AVA leaves them and their permissions in place. Build requirements can vary with the compiler, model and platform.

Resource checks cannot reserve capacity against unrelated activity. A later build failure can still leave the checkout at the target while older containers remain running; inspect the actual job and running versions before recovery.
### Retrying a verified failed image build

On the first job started on 7.7.5, fix the specific failure and start the same update again, or use the verified recovery copy above. On a later job started by 8.0, after fixing the reported build or capacity problem, use **Updates → Retry the build** when AVA offers it for the failed run. Review the exact target and service list, then confirm. Retry keeps the same checked-out commit and pending build, requires zero active calls, and stops on tracked local changes. It does not enable a call override or update the host CLI.

AVA offers a retry only when it can confirm that the selected version, the files on disk, the saved update record and the selected services still match the failed attempt. If a later update has run or AVA cannot confirm those details, start a new update preview or follow the host recovery steps in this guide. Keep the original failed run and its backup: a successful rebuild is followed by the normal service replacement and health checks, and does not itself prove telephone-call readiness.


### Agent greeting and prompt

Open **Agents** and select the Agent to change its greeting or conversation instructions. The upgrade evaluates the greeting and prompt independently. It copies an inherited value onto the Agent only when it would produce the same text for every eligible provider, pipeline and caller, including under a 7.7.4 rollback. A provider can send braces literally while an Agent text template substitutes caller details. A dialplan `AI_PROVIDER` override can also select different text. Those fields continue to inherit at call time. Hosted persona text can remain managed in the provider’s own dashboard.

If you maintain YAML by hand, open the affected Agent before editing its former default. Once that field is owned by the Agent, edit it there. Shared provider and LLM defaults still affect Agents shown as inheriting them. The editor shows the available route values and lets you choose one as that Agent’s text. Migration leaves operator YAML intact and records materialized fields in Change History. The engine still imports pre-Agent YAML Contexts when it starts with an empty store. With an existing Agents database, editing an old Context entry by hand does not update its Agent row.

On a fresh wizard installation, the greeting and role are saved with the receptionist starter Agent. The standalone shell installer runs before that database exists and keeps its initial YAML settings. Those values continue to follow the routing and inheritance rules above. A configuration ZIP export can include `operator/agents.db`, which can contain private Agent prompts and other Agent data. Protect and store the archive accordingly. During ZIP import, AVA keeps the Agents database already installed on the target and checks that database for pending migration. Maintain a separate recovery procedure for the Agents database and private Admin state.

When rolling back to 7.7.4, retain the same data and configuration volumes. In 8.0, a blank field saved explicitly stays owned by that Agent. On return to 8.0, a 7.x edit that cleared a previously populated owned field returns it to inheritance. A changed, nonempty 7.x value stays with the Agent. Change History records the observed change.

### Retired configuration keys

| Existing YAML | 8.0 behavior |
| --- | --- |
| Root or provider `farewell_hangup_delay_sec` | Accepted and ignored. Playback completion determines hangup timing. The obsolete delay has no editor. |
| `vad.use_provider_vad` | Accepted. A true value with automatic VAD selects provider mode. An explicit local or provider mode takes precedence. Use `vad.vad_mode` for new edits. |
| `telenyx_llm` | Compatibility spelling for the existing Telnyx LLM adapter. Use `telnyx_llm` in new configurations. |

The engine reports configured deprecated keys at startup. The ignored delay and legacy VAD field remain loadable throughout 8.x, with schema removal planned for 9.0. The Telnyx spelling remains a working compatibility alias in 8.0. Direct upgrades from versions predating Agents retain their Context importer throughout 8.x.

### Saving, recovery and MCP

The Agent recovery YAML exporter redacts credential-bearing fields by default. `--redact` still works. Use `--include-secrets` only when you need the original unredacted configuration for a protected recovery copy. For MCP stdio servers, declare required credentials explicitly in the server’s `env` map. The subprocess inherits the limited runtime environment needed to launch. [MCP environment configuration](MCP_INTEGRATION.md)

### Admin UI changes

On **Pipelines**, selecting an active pipeline stages the change. Choose **Save Changes** or press Ctrl+S (Cmd+S on macOS) to apply the selection. **Reset** discards it.

Settings editors enable **Save Changes** after an edit. Returning a field to its saved value clears that edit. To apply an earlier environment change to running services, use the pending apply action on the **Environment** page.

## Upcoming Admin API changes

- Environment clients reading `GET /api/config/env` receive `{"set": true}` for a populated credential and `{"set": false}` for an empty one. An absent variable can still be absent from the response. Read ordinary settings as strings. To preserve a credential, omit it from the patch or echo its presence object. To replace it, send the new string in `POST /api/config/env`. Send JSON `null` to delete a credential. The API rejects the legacy `__DELETE__` string for credentials. Credential file paths remain editable as ordinary strings. If the configuration or credential-reference store cannot be read, the Environment page shows presence for every value. You can still replace or clear a setting while repairing the configuration.
- Tool and webhook URLs show only their scheme, host and port. Leave a stored URL untouched to keep it, or replace the entire URL. A URL supplied by an environment variable can have no visible origin. Raw Configuration uses signed placeholders for saved values. Renaming, cloning or reordering can preserve a stored credential at its saved destination while the value remains current. Enter a new credential when changing the destination. Reload the editor after a signing-key change. AVA masks passwords in connection URLs. Prompts, greetings, descriptions, lead variables and call metadata otherwise contain operator-supplied text. AVA does not scan that text for arbitrary credentials. Store credentials in their designated fields. Environment settings are classified by name and by password userinfo in connection URLs. Within Agent prompt and greeting text, a space after `«secret:` denotes a literal label, such as `«secret: example»`.
- To repair a damaged `config/ai-agent.local.yaml`, open **Raw Configuration → Repair override**. The editor retains simple settings it can mask safely. For an ambiguous document, enter a complete replacement override, or `{}` to use the shipped defaults. Saving requires confirmation, validates the resulting configuration and backs up the damaged bytes. Concurrent edits require a reload. For a damaged shipped `config/ai-agent.yaml`, repair that file on the server and reload.
- Switch backup scripts from `GET /api/config/export` to `POST /api/config/export` with a valid bearer session and the current operator password in the JSON body. Read the password from a protected input. The optional `include_secrets=true` query parameter adds the environment file. Treat every downloaded ZIP as sensitive because operator YAML may also contain credentials. A rejected password returns HTTP 401 and repeated failures can return HTTP 429 with a retry time.

### MCP subprocess environment

After upgrading, check any stdio MCP server that relied on engine environment variables. AVA passes the executable search path, home directory, locale, temporary directory and operating-system launch settings to each server. It also passes `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` and `NO_PROXY` in either uppercase or lowercase, plus `SSL_CERT_FILE`, `SSL_CERT_DIR`, `REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE` and `NODE_EXTRA_CA_CERTS`. Set application credentials and any additional variables explicitly in that server's `mcp.servers.<server>.env` configuration. Per-server values override inherited settings. Restart the engine to relaunch the subprocesses.

### Login origins and lockout recovery

Behind a reverse proxy, set `AAVA_TRUSTED_PROXIES` to the IP addresses or CIDRs of the proxies that supply the client address. With it unset, login uses the socket peer. If a same-host proxy connects from `127.0.0.1`, every client shares that origin. Once the administrator signs in, strangers using that proxy can also attempt the account’s password during protected mode. Five failures lock the shared account and origin for 15 minutes.

For that topology, configure the proxy to supply the correct `X-Forwarded-For` chain, set `AAVA_TRUSTED_PROXIES=127.0.0.1` and recreate the Admin UI container to load the setting. Uvicorn’s redirects and access logs use `AAVA_TRUSTED_PROXIES` when set, otherwise `FORWARDED_ALLOW_IPS` or its default `127.0.0.1`.

Twenty failed logins to one account within 15 minutes put it in protected mode for 15 minutes. The account can still sign in from an address it used successfully in the past 30 days, subject to that account and address pair’s own five-failure limit. On first login, from a new address, or after 30 days without a successful login from that address, repeated batches of 20 failures every 15 minutes can keep the administrator locked out. Export password retries are counted separately for each signed-in session.

1. Try a known origin, or use a separately configured recovery administrator.
2. If neither is available, restrict access to the Admin UI to your management connection. Run `docker restart admin_ui` from the host to clear the in-memory limits and preserve the accounts. Sign in before reopening access.
3. If you also lost the password, follow the host password recovery procedure. [Password Management](../admin_ui/UI_Setup_Guide.md#password-management)

## v7.7.2 to v7.7.3

Use the [published v7.7.3 upgrade](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.3/docs/INSTALLATION.md#upgrade-to-v773-existing-checkout). Stop new PBX admissions and drain calls before replacing services.
Update the Engine and Admin UI together, the host CLI/updater with the release,
and installed CPU or CUDA Local AI images using their original profiles. Retain
model volumes, managed credentials, Agents, configuration overlays, and stopped
optional services. Hard-refresh the browser after the Admin UI rebuild.

- **Transfer behavior.** An answered destination that hangs up before acceptance
  now returns the caller to the AI. Deferred full-agent transfers without a
  configured handoff announcement commit after four seconds without reply audio.
  This timer also arms after failed tool-result delivery. Caller speech and
  barge-in affect the timer. For slow first-audio providers, raise
  `tools.transfer.deferred_silent_commit_timeout_sec`; `0` disables it. Once
  reply audio starts, an unfinished reply without barge-in can still remain
  armed. See the [watchdog rules](Configuration-Reference.md#deferred-transfer-silent-reply-timeout-toolstransfer).
- **Announcement voices.** `tools.attended_transfer.tts_provider` optionally selects
  a configured pipeline TTS component, with `tts_options` for voice/language.
  Restart the Engine after adding or changing provider configuration. A selected
  provider fails closed when unavailable; preparation failure before dialing
  leaves the caller with the AI. `ai_briefing` still needs Local AI LLM capability
  and can fail after the destination answers. Language options are provider-specific.
  Caller-name/reason placeholders use only the caller-stated values supplied by
  the model; the default announcement is unchanged. Retain transfer templates
  and review their privacy implications. See [attended transfers](Configuration-Reference.md#attended-transfer-toolsattended_transfer).
- **Recording access.** Authenticated downloads and playback use the same WAV
  representation. Discovery rejects symlinks and ambiguous exact-ID matches.
  Operators using symlinked paths inside the recording tree need a direct
  read-only mount of the real files. Resolve duplicate ID associations, retry changing
  files after recording finishes, and note the 256 MiB source limit. History
  deletion does not erase the Asterisk files. There is no recording-catalog or
  database migration. See [recording access](ADMIN_UI_GUIDE.md#call-recording-playback-and-download).
- **Admin recovery.** Lost Save/Apply or update responses can mean an accepted
  operation. Use Refresh status or Recent Runs to reconcile it before another
  write. Drafts and accepted job IDs are preserved where supported. Navigation
  discards obsolete responses rather than letting them overwrite the current view.
- **Image and development dependencies.** WebSockets 17.4 requires the updated
  Engine and Local AI packages. The CUDA image now bundles Python 3.11.15 while
  retaining CUDA 12.4.1/cuDNN. Rebuild it with the original backend/architecture
  flags and preserve models. Physical-GPU inference is not established by the
  hosted build. Frontend source development uses Node 22, minimum 22.12 and below
  23, React 19 and clean typechecking. Docker supplies Node; operators need no
  host Node upgrade for the container deployment. See [Local AI](LOCAL_ONLY_SETUP.md)
  and [React migration](contributing/reviews/REACT_19_MIGRATION.md).
- **Rollback.** Keep the pre-upgrade image set and coherent state backups. Restore
  Engine, Admin and any changed Local AI images together, and preserve the saved
  configuration. Remove newly introduced optional transfer keys before running
  an older runtime when required. Rollback does not reverse an external transfer
  or delete recordings already downloaded. The recording/UI changes add no data
  migration; earlier-release privacy and Agent schema requirements still apply.

The 7.7.x and 7.6.x support trains continue. Existing validation is recorded by
revision in the [v7.7.3 matrix](baselines/golden/v7.7.3-validation-matrix.md).
The [v7.7.3-only security exception](baselines/golden/v7.7.3-validation-matrix.md#v773-only-security-exception)
records the remaining dependency and Bookworm findings, exposure limits and
follow-up deadline.

## v7.7.1 to v7.7.2

Use the [published v7.7.2 upgrade](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.2/docs/INSTALLATION.md#upgrade-to-v772-existing-checkout). Drain calls and update Engine and Admin UI
together. Use the target CLI and updater for updated build and recovery behavior.
Keep saved provider selections, transport and Audio Profile settings, models,
configuration overlays and intentionally stopped services.

- **Build and recovery.** Use the active Docker context's built-in builder or
  an explicitly selected `BUILDX_BUILDER`. Preserve Compose files, profiles and
  project across build and startup. The helper scopes the Bake entitlement
  retry to selected services. On success, startup uses `--no-build --pull never`.
  For existing checkouts and older helpers, see [build recovery](BUILD_TROUBLESHOOTING.md)
  and [legacy Compose instructions](CLI_TOOLS_GUIDE.md#standalone-compose-and-older-helpers).
- **Security.** Use the v7.7.2 Engine image for the patched Python dependencies.
  If you run CPU Local AI, update that image using the same build profile to
  receive Debian's `zlib1g` fix. Keep intentionally stopped services stopped.
  See the [Bookworm exception](baselines/golden/v7.7.2-validation-matrix.md#bookworm-exception-for-v772)
  for the remaining exposure in the Engine, Admin UI and updater images.
- **First-call setup.** `install.sh --ui` bootstraps management. The wizard saves
  non-secret progress separately in `data/operator/onboarding.json`. Existing
  Agents and pending legacy migration are preserved. Older versions ignore the
  progress file. Keep configuration backups for recovery from partial saves.
  See [First successful call](FIRST_CALL.md) for custom Stasis, remote media
  and PBX routing instructions.
- **A2A.** Rebuild the Engine to include the new SDK. A2A is optional, in-call,
  and assigned per Agent. Back up private managed credentials and their
  configuration references together. When reverting to an older runtime,
  retain the backup and remove unsupported A2A configuration and assignments
  from the active configuration if required. A local rollback does not undo
  remote tasks. See [A2A setup and credential cleanup](A2A-Agent-Tool.md).
- **Media.** AudioSocket squelch recovers first-frame speech with call-local
  speech detection. Media WebSocket pacing remains `legacy` unless an operator
  opts into `asterisk` on a qualified setup. Restore the saved pacing choice
  during rollback. OpenAI audio-tail admission respects interruption and
  completion ownership. See [media qualification](contributing/references/ISSUE_808_TESTING.md).
- **Calendar and YAML.** An identical in-process retry of an uncertain Microsoft
  create reuses the transaction ID and reads back the event before confirming it.
  After a restart,
  the same call ID and arguments can reproduce the transaction ID, but a new
  create attempt lacks the in-process readback. Follow the
  [restart recovery guide](Microsoft-calendar-tool.md#failures-concurrency-and-restart-recovery)
  before retrying an uncertain booking. The Admin writer preserves local YAML
  comments when it can verify the round trip, with documented plain-dump
  fallback cases.

Supported trains remain 7.7.x and 7.6.x. Existing verification is scoped by
revision and configuration in the [v7.7.2 matrix](baselines/golden/v7.7.2-validation-matrix.md).

## v7.7.0 to v7.7.1

This historical release added recovery and reliability work, local transcription,
and template-editor capabilities. Use the [published v7.7.1 guide](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/v7.7.1/docs/INSTALLATION.md#upgrade-to-v771-existing-checkout)
for that version's pinned instructions.

### Upgrade, images and persistent state

Drain calls and prevent new PBX admissions before upgrading. Update Engine
and Admin UI together, replace the host CLI/updater image, and update Local AI
when installed/selected. Its batch worker, protocol and optional Faster-Whisper
image packaging changed; retain build flags, model volumes and intentionally
stopped optional services. Hard-refresh browser assets after Admin replacement.

The new CLI/updater journals unfinished Docker work, retries at the same Git
revision, builds before recreation, and scopes the Compose/Bake host-network
entitlement fallback. Source revision, installed CLI, updater image and Docker
plugin versions are distinct. An old binary/image does not gain the fix from
new source alone. Use the target release CLI/pinned recovery script or the
[manual helper/Bake procedure](CLI_TOOLS_GUIDE.md#manual-builds-on-affected-composebuildx-versions).
Failed or unknown health on a running engine and unmapped database overrides
intentionally block automatic changes. Inference-only hosts require verified
remote drain before any explicit runtime override. Preserve the original
pre-advance update job/backup; a later retry can already point at the new source.

Call History adds the internal `calendly_erasure_required` column with a
conservative default for old rows/writers. Current writers use adapter footprints
for new rows, so unused installations do not accumulate new Calendly cleanup.
Required privacy migration fails closed. Opening older Calendly journals
backfills `calendly.db.configured`, retained through disconnect/journal absence.
Back up the actual History database, erasure queue, adapter journal/marker,
managed secrets and configuration coherently. An adapter snapshot alone is not
the complete recovery set. Never delete the marker, drop the flag or restore an
older booking journal merely to roll back application code. See
[integration backups](INTEGRATION_BACKUPS.md) and [booking providers](Appointment-booking-providers.md).

### Configuration and operator-visible changes

- [Local transcription](OpenAI-Compatible-Transcription.md) is optional and
  fails closed without separate speech credentials. Recreate Admin after setting
  them and match Local AI WebSocket authentication. No transcription UI or cloud
  fallback is added; subtitles use synthetic whole-file timing.
- [HTTP template validation](HTTP-Tool-Templates.md) checks enabled tools before
  staging/saving. Initial startup omits definitely invalid HTTP tools with safe
  diagnostics; valid tools still start. Invalid reloads retain the prior generation,
  and invalid Agent-inline templates retain fail-closed Agent policy. Review and
  fix templates rather than assuming old malformed JSON will still dispatch.
- HTTP `{transcript_json}` is an invocation-local snapshot independent of summary
  enablement. Pushover text has a different variable catalog; HTTP JSON placeholders
  are not supported there. Synthetic previews do not resolve secrets, generate
  summaries, send tests or establish receiver-side success.
- The modular Google LLM default becomes `models/gemini-3.8-flash` when omitted.
  Explicit saved selections remain; native Google Live defaults and Audio Profiles
  are unchanged. Sampling/candidate normalization and complete-answer selection
  are model-specific; see [provider controls](ADMIN_UI_GUIDE.md#providers).
- OpenAI-compatible streaming excludes pre/post-call tools. Ollama retains the
  resolved system prompt in bounded long-history requests. Neither is a new
  provider/transport qualification.
- Local Full waits for the exact Asterisk farewell playback's terminal state;
  `done` can include stopped/canceled playback and is not proof of audibility.
  Google Live can recover a pre-connection attended-transfer failure after the
  original tool response. Initiation is not completion. Strict two-attempt
  policy, physical-extension acceptance and the original #793 PBX cause remain
  follow-up; no automatic retry or general after-human-transfer hook is added.

### Acceptance and rollback limits

The maintainer explicitly approved a fresh v7.7.1 waiver of additional deployment,
runtime, live-call and upgrade testing, including exact-candidate call acceptance
and the successful-call baseline requirement. Existing evidence and unverified
cases remain labelled as such in the [validation matrix](baselines/golden/v7.7.1-validation-matrix.md).
Required CI, automated checks, reviews and security assessment are not waived.
This waiver applied specifically to v7.7.1.

Keep current state/models/credentials when reverting code or images. Reconcile
uncertain external writes with staff before any data recovery; restoring local
state cannot prove that a remote booking or notification never happened. Supported
release trains remain 7.7.x and 7.6.x; this patch does not end 7.6.x support.

## v7.6.4 to v7.7.0

v7.7.0 adds Calendly booking, named Pushover tools, in-call HTTP summaries,
opt-in Teams meetings, refreshed Agents/Tools editors, endpoint discovery,
greeting readiness, and transfer/pipeline fixes. This is additive functionality;
existing provider, model, transport, Audio Profile and saved Agent defaults remain.

### Upgrade and persistent state

Drain calls and follow the [pinned upgrade path](INSTALLATION.md#upgrade-to-v770-existing-checkout).
Rebuild/recreate `ai_engine` and `admin_ui`, then hard-refresh browsers.
Local AI source/dependencies are unchanged from v7.6.4; preserve its profile/models.
The standalone Admin backend now requires Python 3.11, matching the primary image.
Admin WebSockets remains direct even with ambient proxies; Engine/Local AI
WebSocket versions are not upgraded by that Admin-only dependency change.

Unlike v7.6.4, this release has additive state:
- Agent initialization adds nullable `avatar_preset` and `avatar_image` columns.
  Appearance is SQLite data, not voice selection or runtime YAML.
- Calendly adds `data/operator/calendly.db` and a protected token. Preserve
  replay/duplicate barriers and pending Call History erasure work.
- Named Pushover tools reference private immutable files under `secrets/`.

Back up actual SQLite paths coherently, credentials, configuration and overlays.
Use the target CLI/recovery script and [integration backup instructions](INTEGRATION_BACKUPS.md).
The backup-safety prerequisite merged in PR #775 (`8c336951`) and is included in v7.7.0.
Custom mounts and unsupported host SQLite require a verified manual snapshot.

### Operator workflows and limits

- [Agents](AGENTS_EXPERIENCE_ROLLOUT.md): cards/list and a routed editor preserve
  unsaved edits; saves PATCH changed fields only. Existing browser tabs need refresh.
- Tools: **Update tool** stages HTTP/native edits; **Save & Apply** saves/publishes
  new-call generations. Active calls retain their captured settings.
- [Calendly](Calendly-calendar-tool.md): explicitly assigned, disabled until setup,
  one account and qualified one-to-one appointments. Slot selection, canonical recap
  and fresh approval precede submission; uncertain writes never replay. Subsequent
  cancellation/rescheduling remains in Calendly/staff.
- [Pushover](Pushover.md): named phase tools, recipient rows, explicit tests,
  one summary per invocation and per-recipient outcomes. API acceptance does not
  establish phone display; overlapping groups can duplicate delivery.
- [In-call summaries](In-Call-Summaries.md): selected LLM and AVA conversation so far.
  Invoke before transfer when needed. No general post-human-transfer hook is added.
- [Teams](Microsoft-calendar-tool.md): opt-in calendar-backed meetings preserve
  ownership, ETags and generated meeting content. Join readiness, invitation delivery
  and RSVP acceptance are separate observations.
- [ARI discovery](ARI-Endpoint-Discovery.md): only reviewed candidates are staged;
  no automatic PBX extension creation or Agent permission expansion.
- Greeting readiness defaults disabled. Google's separate `playback_prefill_ms`
  defaults zero and trades latency for buffering; neither repairs missing inbound media.

### Rollback and acceptance

Keep current databases, credentials and booking journal while reverting application
images. Never remove avatar columns or automatically restore an older journal.
Pause booking, remove unsupported tool/policy references before older code starts,
and reconcile remote activity before any data restore. Old UI ignores appearance;
return to `/agents` if a new editor deep link is unavailable.

The maintainer accepted existing evidence and waived additional deployment,
runtime/live-call and upgrade testing. Automated gates remain required. Teams and
other unqualified lanes are not relabelled as passes; see the [v7.7.0 matrix](baselines/golden/v7.7.0-validation-matrix.md).
The approved support transition retains 7.6.x/7.7.x; 7.5.x support ends only when
v7.7.0 is published. Dated metadata stages the release, not publication.

## v7.6.3 to v7.6.4

v7.6.4 contains HTTP-tool template hardening, farewell/transfer recovery fixes,
and compatible Admin dependency updates. No database migration or change to
saved Agents, providers, models, transports or Audio Profile defaults is required.

Drain calls and preserve configuration, SQLite data, credentials, calendar OAuth
caches and local Compose overlays using the
[upgrade guide](INSTALLATION.md#upgrade-to-v764-existing-checkout). Rebuild/recreate
`ai_engine` and `admin_ui` together, then hard-refresh the browser. Local AI code
and its dependency profile are unchanged from v7.6.3; retain existing Local AI
services and model volumes. Earlier upgrades must follow the intervening sections.

### HTTP tool templates

Before upgrading, review pre-call lookups, in-call HTTP tools and post-call
webhooks against the [template compatibility rules](TOOL_CALLING_GUIDE.md#http-template-safety-and-compatibility):

- Substitutions run once, only against the operator-authored template. Inserted
  caller/model data and enrichment cannot introduce further placeholders.
- Built-in call context and enrichment remain protected from model-argument
  overrides, including when a protected field is empty. Use declared tool
  parameters for independent model inputs rather than shadowing context names.
- Absent Content-Type means JSON. Quote text placeholders inside JSON strings;
  unquoted placeholders must resolve to one valid JSON value. Invalid JSON is
  rejected before sending. Existing serialized transcript/summary placeholders
  remain supported.
- Raw text requires explicit `Content-Type: text/plain`. Form bodies retain
  field encoding. XML, multipart and other unsupported body formats fail closed.
- Keep the URL origin in operator configuration or an environment reference.
  Per-call values supply encoded URL components, not a whole URL or multiple path
  segments. Dot path segments are rejected. Do not pre-encode `query_params`.
- The Admin HTTP **Test** preview uses a separate implementation. A successful
  preview does not establish compatibility with the engine's runtime renderer.

### Farewell and transfer recovery

Google fallback uses the completed turn, while Google/Grok marker matching uses
word/phrase boundaries. A pending deferred transfer takes priority over
`HangupReady`; superseded hangup timers and provider farewell state are retired.
Drain timeout recovery can play its apology and continue the conversation.
Failed commits cancel their exact action without automatic replay; replacements
survive older failures, and later independent hangups remain possible.

Google marker heuristics remain off by default. Existing opt-in settings are
preserved; ambiguous phrases such as "all set" can still cause false positives.
See the [Google farewell guidance](Provider-Google-Setup.md#marker-based-hangup-heuristics).

### Admin dependencies and custom telemetry

The Admin backend updates FastAPI to 0.143.0 and Pydantic to 2.14.0; the
supported container Python version remains 3.11. No database migration or
provider, transport, model, or saved Agent default changes are introduced by
these dependency updates. Rebuild the Admin image and hard-refresh its frontend
after upgrading.

FastAPI 0.143 makes automatic OpenTelemetry exporter configuration opt-in.
The standard AVA deployment does not configure these exporters and requires no
change. If a custom Admin deployment relies on FastAPI automatically consuming
`OTEL_*` variables, install the matching `fastapi[opentelemetry]==0.143.0`
extra (or equivalent SDK and OTLP exporter packages) in your custom Admin image,
and pass `FASTAPI_OTEL_AUTO_CONFIGURE=true` to that container. The standard image
does not include this extra. Otherwise, keep configuring providers/exporters
yourself. See the
[upstream release notes](https://github.com/fastapi/fastapi/releases/tag/0.143.0).

### Rollback

Drain calls, restore v7.6.3 code/images and pre-upgrade configuration, and retain
Agent databases, model volumes, credentials and OAuth caches. No database
downgrade is required. Code rollback cannot undo remote HTTP effects, bookings
or completed transfers; reconcile ambiguous outcomes before retrying.
Rolling back also removes HTTP template hardening: restrict or disable affected
HTTP tools until a fixed release is restored. Remove custom FastAPI telemetry
changes only if the older image/configuration does not support them.

The [v7.6.4 validation matrix](baselines/golden/v7.6.4-validation-matrix.md)
records the included PR evidence and the remaining final-candidate acceptance
and publication gates. Previous-release waivers are not new acceptance evidence.

## v7.6.2 to v7.6.3

v7.6.3 is an in-place reliability, security, and operator-documentation release.
It does not migrate databases, reassign Agents, or change saved provider,
transport, Audio Profile, or Google model selections.

Drain calls and back up configuration, SQLite stores, calendar OAuth caches,
provider secrets and local Compose overlays using the
[upgrade guide](INSTALLATION.md#upgrade-to-v763-existing-checkout). Then:

1. Rebuild/recreate `ai_engine` and `admin_ui`. Rebuild/recreate
   `local_ai_server` **if your deployment uses it**: Whisper idle-finalization
   code changed. Preserve your CPU/GPU build profile and model volumes; do not
   start the optional local service on a cloud-only installation.
2. Cloud startup connection recovery is opt-in. Existing installations retain
   a 10-second opening timeout, zero retries and no aggregate deadline.
   Expert controls affect initial connection only, not established-call
   recovery or terminal failure routing. See [connection recovery](Provider-Connection-Recovery.md).
3. Google Developer long-response playback defaults off, requires a saved
   provider setting and engine restart, and is ignored on Vertex connections.
   It cannot recover audio never received from Google. See the
   [Google guide](Provider-Google-Setup.md#long-response-playback-developer-api-opt-in).
4. Provider tests now honor explicit endpoints, roles and provider-scoped
   credentials. Fix invalid/custom endpoint configuration instead of relying
   on an implicit fallback to a public service. Speech probes may establish
   reachability only, not transcription or synthesis quality.
5. Streamable HTTP MCP is configured in YAML with environment-referenced auth
   headers; the Admin UI editor still supports stdio only. Restart the engine
   outside calls after connection changes. Ambiguous remote tool outcomes are
   not replayed automatically; reconcile side effects on the remote service
   before retrying. See [MCP integration](MCP_INTEGRATION.md).
6. Admin dependency/security updates include React Router 7. Hard-refresh the
   rebuilt UI and confirm Call History deep-link opening/closing. DTMF remains
   delivered to native handlers but no longer appears as raw digits in logs.
   Google deferred-transfer repeat suppression does not remove a duplicate
   transcript or prevent a repeat queued before an opt-in playback drain.

Rollback requires no database downgrade. Drain calls, restore the v7.6.2
code/images and pre-upgrade configuration, and remove any newly adopted HTTP MCP
or optional provider settings not supported by the older code. Preserve model
volumes, Agent data, calendar identities and OAuth caches. External tool effects,
appointments and invitations are not undone by a code rollback.

The [v7.6.3 validation matrix](baselines/golden/v7.6.3-validation-matrix.md)
separates merged-feature evidence from pending exact-candidate tag acceptance.
Previous-release acceptance is not silently carried forward as a new pass.

## v7.6.1 to v7.6.2

v7.6.2 is an in-place feature and reliability release. It adds opt-in Gemini 3.8
Live, Microsoft Calendar invitations and same-call booking changes, shared Call
History filters, and Admin UI accessibility/readability improvements. There is
no database migration, dependency update, or change to saved Agent assignments,
selected providers, transport, Audio Profiles, or shipped Google Live model
defaults in this release.

Before upgrading, drain active calls and back up operator configuration, SQLite
data and calendar token caches using the [installation guide](INSTALLATION.md#upgrade-to-v762-existing-checkout).
Then:

1. Rebuild/recreate `ai_engine` and `admin_ui` together. The bundled
   `local_ai_server` is unchanged; do not start/recreate it solely for this
   release. Do not interrupt an active calendar booking conversation.
2. Preserve Microsoft account identities, OAuth caches, saved calendar IDs and
   Agent tool scopes. Verification reads the saved calendar directly and never
   chooses another/default calendar. A legacy `account_identity_mismatch`
   requires an operator to confirm the intended account and correct its
   configured identity to the cached MSAL username, not select a different user
   or reconnect as a workaround. Expired/revoked authorization still requires
   reconnecting.
3. Microsoft invitations remain disabled until explicitly enabled. Working
   hours guide suggestions; enforcing hours/days/horizon is a separate opt-in.
   Existing appointment-only create arguments remain supported. Review any
   integrations using arbitrary-ID deletion or private event bodies: mutations
   now require consent and tracked current-call ownership, and generic event
   reads omit invitation bodies. Later-call/untracked mutations require staff.
   Saved Agent prompts are not rewritten; calendar runtime guidance applies to
   full-agent and modular/hybrid providers. See the
   [calendar guide](Microsoft-calendar-tool.md#upgrading-existing-installations).
4. Gemini 3.8 Live is opt-in and Audio Only, with model-aware Vertex regions.
   Existing model defaults remain unchanged. Attached calls qualify the scoped
   Vertex `us-central1` paths, not every region, Developer API workload or
   provider/transport combination. Review the
   [Google](Provider-Google-Setup.md) and [Vertex](Provider-Vertex-Setup.md) guides
   before changing a production model.
5. Call History list, statistics and CSV/JSON exports now share all active
   filters. Multiple outcomes and **Only / Hide**, tool usage and duration
   filters are available; hiding outcomes retains calls with no outcome. A
   single `outcome` parameter remains compatible. No historical data is rewritten.
6. `farewell_hangup_delay_sec` is deprecated and ignored. Existing YAML values
   and the tools API remain accepted; its UI controls and shipped value are
   removed. Hangup still drains caller-facing audio, including the modular
   pipeline farewell fallback; Local AI's separate farewell controls remain.

Rollback requires no database downgrade. Drain calls and restore the v7.6.1
images/code and pre-update configuration backup, especially after adopting
Gemini 3.8-specific settings. Microsoft calendar IDs/caches need no conversion.
Existing Graph events and invitations remain: never delete appointments as
rollback cleanup. Same-call booking ownership is bounded/in-memory and cannot
survive a restart or code rollback; staff must handle untracked changes.
Invitation request success still does not establish delivery or acceptance, and
availability checks are not distributed exclusive reservations.

The maintainer confirmed the [#686 acceptance plan](Microsoft-calendar-tool.md#acceptance-plan-and-rollout)
was tested and validated for this release on 2026-10-02. See the
[v7.6.2 matrix](baselines/golden/v7.6.2-validation-matrix.md) for evidence and
qualification boundaries; this confirmation is not a blanket provider sweep.

## v7.6.0 to v7.6.1

v7.6.1 is an in-place feature, reliability, and security release. It adds the
opt-in Fish Audio modular TTS provider and realtime WebSocket streaming, improves
calendar result delivery and Google credential status, hardens attended-transfer
ownership and deferred-transfer audio drain, and updates `msgpack` to 1.2.1. It
does not migrate databases, reassign Agents, or change the selected provider,
transport, Audio Profile, or transfer destination on upgrade.

Before upgrading, drain or complete active calls and back up the normal operator
configuration and SQLite data. Then:

1. Rebuild and recreate `ai_engine` and `admin_ui`. The bundled
   `local_ai_server` is unchanged and does not need to be recreated for this
   release.
2. Existing providers and pipelines remain selected. Fish Audio is opt-in: add
   and test its provider-scoped API key, model, endpoint, and HTTP or realtime
   WebSocket transport before assigning it to an Agent or production pipeline.
3. Review deferred-transfer timing if the deployment has a custom policy. The
   transfer-specific drain ceiling now defaults to 15 seconds and fails closed:
   if caller-facing handoff audio cannot drain, AVA cancels the exact pending
   transfer and resumes the active AI voice instead of committing a truncated
   handoff.
4. For FreePBX pickup groups, confirm the pickup device still receives the
   configured screening prompt and must press the configured acceptance digit.
   AVA now transfers ownership to the pickup channel before the original ringing
   leg is destroyed.
5. Verify Google provider credential status and any Google or Microsoft Calendar
   tools used by the deployment. Calendar responses now preserve an allowlisted,
   bounded set of event and availability fields for every voice provider.

Rollback uses the v7.6.0 images and the pre-update configuration backup; there is
no database downgrade. Before rollback, drain calls and restore the v7.6.0
configuration backup, especially if Fish Audio providers, pipeline assignments,
or v7.6.1-only transfer controls were added. Older strict schemas may reject
unknown provider types or settings even when they are not selected.

## v7.5.6 to v7.6.0

v7.6.0 is an in-place minor release. It adds an opt-in Asterisk Media
WebSocket transport, bounded call metadata and call-local correction, and
privacy-safe call troubleshooting packages. It does not change the selected
transport, default Audio Profile, Agent assignment, provider credential, or
tool authorization on upgrade.

On first AI Engine startup, `call_history.db` receives three nullable text
columns: `call_metadata`, `call_metadata_updates`, and
`diagnostics_snapshot`. The migration is additive and automatic. Existing
rows remain valid with empty metadata and no settings snapshot; no `agents.db`
migration or manual SQL is required.

Before upgrading, drain or complete active calls and back up the normal
operator configuration and SQLite data. Then:

1. Rebuild and recreate `ai_engine` and `admin_ui`. Rebuild and recreate
   `local_ai_server` only when the deployment uses the bundled Local AI
   service; leave it absent or stopped on remote-only and split-server
   deployments.
2. Existing AudioSocket and ExternalMedia RTP installations continue using
   their saved transport. To opt into WebSocket, first qualify the exact
   Asterisk release, provider, codec, and topology; configure a source
   allowlist and normally authentication; add the matching per-call Asterisk
   WebSocket client; drain calls; then recreate the AI Engine. Only OpenAI
   Realtime with `ulaw` on Asterisk 22.10.1/FreePBX 17 has a live qualified
   smoke in this release. See [WebSocket Transport](WebSocket-Transport.md).
3. Call metadata persistence remains off until individual pre-call HTTP output
   fields are selected. Marking a field correctable defines the call-local
   schema but does not grant an Agent the `update_call_metadata` tool. Test the
   selected fields, exact Call History filters, exports, and post-call webhook
   data before relying on them operationally.
4. New calls capture an allowlisted effective-settings snapshot for
   troubleshooting. Historical calls remain usable but cannot reconstruct a
   snapshot that was never recorded. The legacy general log-export endpoint
   now returns a bounded, sanitized one-hour system package instead of an
   unbounded raw archive.
5. After the update, make controlled calls on every provider/transport pair
   the deployment intends to keep in service. Confirm greetings, two-way
   speech, interruption, applicable tools or transfers, intentional hangup,
   one terminal Call History record, and no orphan channels or media legs.
   Download a call package and verify it is useful without exposing caller
   identity, credentials, prompts, secret values, or recordings.

Rollback uses the prior tagged images and the pre-update configuration backup;
there is no database downgrade. The additive Call History columns may remain
and are ignored by older code. Before downgrading a WebSocket-enabled install,
drain calls, select and verify AudioSocket or ExternalMedia RTP, and restore a
configuration compatible with the prior release. In particular, remove or
reset WebSocket-only settings such as `control_format: auto/plain`, because
older strict schemas may reject them even when another transport is selected.

## v7.5.5 to v7.5.6

v7.5.6 is an in-place feature and reliability release with no database
migration, Agent reassignment, provider credential rewrite, or default Audio
Profile change. It changes outbound call setup, adds optional Agent hangup
policy fields, and adds optional configured-LLM fields to post-call webhooks.

Before upgrading, pause AAVA-managed outbound campaigns and back up the normal
operator configuration and SQLite data. Then:

1. Rebuild and recreate `admin_ui` and `ai_engine`. Rebuild and recreate
   `local_ai_server` in the same maintenance window only when this deployment
   uses the bundled Local AI service; leave it absent or stopped on remote-only
   and split-server deployments. Full Local calls with a non-default Agent
   hangup policy require a matching Local AI Server version; mixed versions
   fail call setup instead of silently discarding the override.
2. Existing Agents continue to inherit the global `hangup_call` markers. To
   opt in, configure an Agent's Hangup Guardrail to extend or replace those
   markers. Each new call captures its effective list; active calls do not
   change when the Agent is edited.
3. Existing post-call webhooks that generate summaries without a
   `summary_provider` retain the legacy `OPENAI_API_KEY` and `gpt-4o-mini`
   behavior. An explicitly selected modular LLM must be enabled and ready; a
   summary failure never falls back to another provider, while
   the webhook still runs with an empty `{summary}`.
4. If you use outbound lead `custom_vars`, keep the canonical serialized JSON
   at or below 8,192 bytes and exclude credentials. The engine now confirms
   the exact context after answer and before AMD; missing, corrupt, oversized,
   or unconfirmed nonempty context fails the attempt before an AI session
   starts.
5. Run a supervised outbound HUMAN call with a distinctive, non-sensitive
   context value and confirm the selected Agent receives it exactly. Also test
   each configured summary provider and each Agent hangup-policy strategy used
   in production before resuming traffic.

The originate-variable correction also restores the documented outbound
identity, routing, AudioSocket, predial-transfer, AMD, consent, and campaign
metadata sent through ARI's `variables` object. FreePBX operators should verify
the configured outbound identity, route, and caller ID after the upgrade.

Rollback uses the prior tagged images and the pre-update configuration backup;
there is no database downgrade. Pause campaigns before rollback so in-flight
calls stay on one engine version. Rollback now aborts before service changes
when the updater cannot verify the active-call count; restore AI Engine health
and retry. `AAVA_UPDATE_FORCE_ACTIVE_CALLS=true` is an emergency override that
may interrupt calls and must be used only after independently confirming that
continuation is safer than waiting. Restore the configuration backup as well
if you added v7.5.6-only Agent hangup or webhook summary settings.

## v7.5.4 to v7.5.5

v7.5.5 is an in-place feature release with no database migration, Agent
reassignment, provider credential change, or default Audio Profile change.

After upgrading:

1. Rebuild and recreate `admin_ui` and `ai_engine`.
2. If you use `check_extension_status`, review the new global "State Value
   Mapping" (Tools → Check Extension Status) and any per-extension
   "Availability Signals" you want to configure (Live Agents → advanced
   routing). Existing behavior is preserved by documented defaults; values
   not explicitly listed as Free or Busy are treated as not available
   (fail-closed) — confirm this matches your prior expectations if you relied
   on undocumented device-state values resolving to "available."
3. No action required for the collapsible sidebar or post-call webhook
   variable changes — both are additive and backward compatible.

Rollback uses the normal prior tagged images and the pre-update configuration
backup. There is no database downgrade step.

## v7.5.3 to v7.5.4

v7.5.4 is an in-place patch release with no database migration, Agent
reassignment, provider credential change, or default Audio Profile change.

After upgrading:

1. Rebuild and recreate `admin_ui` and `ai_engine`. The Admin UI recreation is
   required to install Docker SDK 7.1 and remove the false **Install Docker**
   guidance from v7.5.3. Recreate `local_ai_server` only when its image or local
   stack is intentionally part of the update.
2. Confirm `DIAG_ENABLE_TAPS=false` (and legacy `AAVA_AUDIO_DIAGNOSTICS` unset or
   false) for production. Disabled calls create no per-call diagnostic audio,
   but disabling diagnostics never deletes historical WAVs. The empty restricted
   `/tmp/ai-engine-captures` root may exist. Custom diagnostic roots must be owned
   by the engine user and cannot traverse unsafe writable or symlinked components.
3. Restart the AI Engine after changing `asterisk.ws_ping_interval_sec` or
   `asterisk.ws_ping_timeout_sec`. Both default to 10 seconds, producing a nominal
   20-second silent-failure detection bound before reconnect.
4. Review Deepgram Agent model, `agent_language`, and Aura voice selections.
   AAVA supports Flux English/Multilingual, Nova-3, and the legacy English
   Nova-2 Phone Call path across the documented seven-language Aura surface.
   Unknown or language-mismatched voices now fail before the provider session
   opens instead of silently falling back.
5. Preview updates that include Local AI. A missing and unselected service stays
   absent; a selected missing service may start; an installed stopped service is
   rebuilt image-only and stays stopped. Incomplete detection or
   `--rebuild=all` alone does not authorize creating or starting an absent Local
   AI service. Rollback preserves the stopped state.

The call-history redaction modes introduced since v7.5.3 affect only future
tool-result persistence. Existing redactions are not reversible and historical
rows are not rewritten.

Rollback uses the normal prior tagged images and the pre-update configuration
backup. There is no database downgrade step. Diagnostic artifacts written while
the opt-in was enabled must be removed separately according to the operator's
data-retention policy.

## v7.5.2 to v7.5.3

v7.5.3 is an in-place patch release with no database migration, Agent reassignment,
provider credential change, or default Audio Profile change.

After upgrading:

1. Rebuild and recreate `admin_ui` and `ai_engine`; recreate `local_ai_server` when
   using the bundled local stack so every service records the same release checkout.
2. Verify ARI, AudioSocket, enabled providers, configured pipelines, and local models
   are healthy before returning calls to service.
3. Use **Restore audio defaults** in an individual Provider, Audio Profile, or modular
   Pipeline editor when you need to remove stale audio overrides. Restore is deliberately
   scoped and does not change credentials, models, prompts, voices, Agent assignments,
   provider identity, or pipeline composition.
4. Existing transfer destinations require no migration. Queue, ring-group, and extension
   handoffs now report success only after a confirmed Asterisk continuation and retain
   ownership when the transport result is indeterminate.

Known UI-only issue: a clean Admin UI rebuild can show **Action Required** and
`Docker: --` because of the Docker SDK/Requests adapter mismatch tracked in
[#585](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/585).
If the Docker socket, containers, Compose, and AAVA health checks are working, do not
run the suggested **Install Docker** action.

Rollback is the normal tagged-release rollback. Restored audio values are ordinary
operator configuration changes; use the generated backup or restore the prior local
configuration if those values also need to be rolled back.

## v7.5.1 to v7.5.2

v7.5.2 is an in-place, backward-compatible audio release. It does not migrate
databases, rewrite Agent assignments, or change the default Audio Profile.
Existing Agents remain on their current 8 kHz behavior after upgrade.

After upgrading:

1. Rebuild and recreate `ai_engine`, `local_ai_server`, and `admin_ui` so the
   engine, Local protocol, and profile controls use the same release.
2. Verify the engine and Local AI health endpoints before returning calls to
   service.
3. Keep current PSTN/G.711 and ExternalMedia RTP Agents on
   `telephony_ulaw_8k` or `telephony_enhanced_8k`.
4. Opt in to `wideband_pcm_16k` only after confirming AudioSocket, a supported
   Asterisk version (20.17+, 21.12+, 22.7+, or 23.1+), and a caller leg that
   actually negotiates a wideband codec such as G.722.
5. Make a controlled test call and confirm the Transport Card reports
   `slin16@16000` before enabling additional Agents.

Rollback requires no database action: assign the Agent back to an 8 kHz Audio
Profile and apply the configuration. Local Kokoro can emit a truthful 16 kHz
contract, but CPU latency is hardware-dependent; Piper is the validated Local
TTS baseline for interactive calls.

## v7.5.0 to v7.5.1

v7.5.1 is an in-place hotfix with no database migration, audio-profile change,
or provider-default change. Follow the normal tagged-release update procedure
once the release is published.

After upgrading:

1. Recreate both `admin_ui` and `ai_engine` so the UI, API classification, and
   runtime reconciliation use the same v7.5.1 code.
2. Open **Tools & Capabilities**. Tool-only changes should show **Apply Changes**
   and hot reload into a new immutable tool generation; they should not request
   an AI Engine restart.
3. Open **System → Environment**, save a harmless environment edit, and apply it
   only when no calls are active. If replacement preparation or Compose fails,
   the UI reports whether the previous service stayed available or was restored.
4. Verify `ai_engine` health before returning the system to production traffic.

Managed-tool `DELETE /api/tools/managed/{name}` now returns HTTP 200 with the
deleted resource name and apply metadata instead of an empty HTTP 204 response.
Clients that accepted any 2xx response remain compatible; clients pinned to 204
must accept the structured 200 response.

The transcript fix applies only to future OpenAI Realtime and Grok calls. It
does not alter historical Call History records.

## v7.4.1 to v7.5.0

Released 2026-07-22. Follow the
[current upgrade procedure](INSTALLATION.md),
including the local-change decision, Compose validation, backup, and post-update checks.

### Audio transport and profiles

- Existing Agents keep their assigned Audio Profile. The established
  `telephony_ulaw_8k` profile retains compatibility downsampling behavior.
- `telephony_enhanced_8k` is opt-in. Assign it per Agent to use stateful,
  band-limited 16/24 kHz-to-8 kHz downsampling while preserving the existing
  8 kHz Asterisk wire contract.
- Hosted-provider and modular-pipeline output settings inherit the selected
  per-call Audio Profile unless an explicit narrower override is configured.
- Roll back the audio change by assigning the Agent back to
  `telephony_ulaw_8k`; no database or transport migration is required.

Review Agents after the upgrade and do not assume the enhanced profile was
assigned automatically.

The VICIdial integration now uses VICIdial's native Remote Agent lifecycle. VICIdial originates
and owns customer calls; AAVA supplies the mapped AI conversation and requests terminal actions
through the Agent and Non-Agent APIs.

This replaces the experimental direct-origination setup that used
`AAVA_OUTBOUND_PBX_TYPE=vicidial`, a VICIdial carrier context, and AAVA's own Call Scheduling
campaign engine. That legacy value remains readable for one migration release, is hidden from
new UI selection, and emits a startup warning. Do not rely on it beyond the next major release.

### Before upgrading

1. Back up `.env`, `data/operator/vicidial.db` if it already exists, the VICIdial database using
   VICIdial's supported backup procedure, and the relevant Asterisk/FreePBX configuration.
2. Record the existing VICIdial campaign, in-groups, statuses, carrier/DID routes, Remote Agent
   users, Phone extension, SIP/RTP topology, and server timezone.
3. Keep production carrier and DID routing under VICIdial. The new integration does not import,
   replace, or directly modify those objects.

### Migrate from direct origination

1. Upgrade and rebuild/recreate `ai_engine` and `admin_ui` together.
2. Create a dedicated least-privilege VICIdial API user and place its username/password in AAVA
   environment variables.
3. Create a dedicated VICIdial Phone, contiguous Remote Agent user range, and Remote Agent entry.
4. Create the AAVA-facing FreePBX trunk/registration and verify at least two registration and
   qualification cycles.
5. In **Call Scheduling → VICIdial Remote Agents**, create the connection and mapping, then apply
   the generated exact trusted dialplan context.
6. Reproduce only valid VICIdial statuses, DNC/callback policy, and cold-transfer destinations in
   the mapping allowlist. AAVA does not create missing production VICIdial statuses.
7. Run one-line outbound and any configured inbound acceptance calls before enabling additional
   lines. Verify VICIdial terminal records and Remote Agent return to `READY`, not only audio.
8. After the Remote Agent path passes, change `AAVA_OUTBOUND_PBX_TYPE` to `freepbx` or `generic`
   as appropriate and retire the old AAVA-native campaign that targeted VICIdial's carrier
   dialplan.

There is no automatic migration because the trusted SIP topology, VICIdial campaign ownership,
API permissions, statuses, and compliance policies require operator verification. See
[VICIdial Remote Agent Setup](Vicidial-Setup.md) for the complete setup and acceptance sequence.

## v7.3.x to v7.4.0

v7.4 removes Contexts as a product and runtime model. Agents in
`data/operator/agents.db` are the only persona/routing source after startup.

### Before upgrading

1. Follow the [current upgrade procedure](INSTALLATION.md),
   including the documented older-installation updater recovery path.
2. Back up `data/operator/agents.db`, `data/call_history.db`, `.env`, operator YAML,
   `config/users.json`, and any legacy `config/contexts/` files.
3. Record intentional tracked source changes and choose `retain`, `overwrite`, or
   `abort`; v7.4 will not choose silently.

### Contexts become Agents

- On first AI Engine startup, a lock-protected compatibility bridge reads the merged
  legacy Context configuration, validates the entire import, builds a temporary
  database, performs an integrity check, and atomically installs it only when the
  Agent store is empty.
- A populated `agents.db` is never reseeded or overwritten. Invalid legacy data blocks
  startup instead of producing a partial Agent set.
- `/contexts` shows a one-time retirement notice and redirects operators to **Agents**.
- `AI_CONTEXT` remains a deprecated display-name-first compatibility selector for old
  dialplans. Change new and maintained dialplans to `AI_AGENT=<agent-slug>`.
- Fresh installations receive Receptionist, Sales, and Support. Existing installations
  are not replaced with those defaults.
- The retired bundled `demo_project_expert` sample is excluded from migration so it
  cannot become a fresh installation's default Agent. Rename an intentionally customized
  copy before upgrading if it should be treated as operator configuration.

See [Operator Migration](OPERATOR_MIGRATION.md) for import, recovery, and rollback details.

### Tool inventory and Agent access

Transfer destinations, Google calendars, Microsoft accounts/calendars, and voicemail
destinations are configured globally under **Tools**. Access is then set on each Agent:

- **Inherit** exposes the applicable global inventory.
- **Allow selected** exposes only the selected resource keys.
- **Deny** exposes none of that tool family.

Legacy single-calendar/account and `tools.leave_voicemail.extension` configurations are
materialized as a compatible `default` resource. Review every Agent after migration,
especially Agents that previously used Context `tool_overrides`. A stale or empty allow
list fails closed; a globally disabled tool cannot be enabled by an Agent.

Tool names and Call History records are unchanged (`transfer_call`, calendar operations,
and `leave_voicemail`), so existing Call History filters and reports remain compatible.

### Save & Apply without restarting AI Engine

**Tools → Save & Apply** validates and publishes a new immutable tool generation for new
calls. Calls already in progress continue on their captured generation. If validation or
generation construction fails, the last good generation keeps running.

Provider, pipeline, VAD, streaming, environment/credential, Python-code, and MCP process
changes still require the restart/reload action shown by their own page. Tool inventory
reload does not imply those domains are hot-reloadable.

### Required post-upgrade checks

1. Confirm all expected Agents, prompts, providers/pipelines, and the default Agent.
2. Review Agent access for the four scoped tool families.
3. Save & Apply one harmless Tools edit and confirm the tool generation advances.
4. Place a test call for at least one hosted provider and verify allowed tool execution.
5. Confirm the call and canonical tool name appear in Call History.
6. Run `agent check` and inspect recent `ai_engine` and `admin_ui` logs.

## v7.3.1 to v7.3.2

v7.3.2 is a stabilization-only patch with no required schema migration and no
new provider additions. Existing provider keys, agent slugs, dialplan variables,
and transport settings remain compatible.

Notable upgrade behavior:

- Named Grok instances inherit the canonical `grok` voice, audio, and
  turn-detection settings before applying instance-specific credentials and
  metadata. Add an explicit value on the named instance only when it should
  intentionally differ from the canonical block.
- Grok caller-inactivity announcements use xAI `force_message`; no operator
  configuration change is required.
- `on_provider_failure: dialplan_redirect` is opt-in. Existing installations
  retain `announce_hangup` unless explicitly changed. Validate the redirect
  context/extension/priority on the target PBX before enabling it.
- Updater ownership, rollback, dirty-worktree handling, and validation retries
  are hardened without changing the normal `agent update` or Admin UI workflow.

Review the [v7.3.2 validation matrix](baselines/golden/v7.3.2-validation-matrix.md),
take backups, and deploy the published `v7.3.2` tag rather than an untagged
branch.

## v7.x to v7.2.0

**Fully back-compatible.** v7.2.0 is additive — no config, schema, or behavioral changes for existing deployments.

### What's new (opt-in)

- **Live-status hub** — the Admin UI dashboard now aggregates system component status via `/api/live-status` and `/api/live-status/stream` (SSE). No operator action required; the background probe loop starts automatically. Optionally set `LIVE_STATUS_PUSH_TOKEN` in `.env` to enable push updates from `ai_engine` and `local_ai_server` (see [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md#live-status-dashboard)).

### Upgrade

```bash
git fetch --tags
git checkout v7.2.0
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate admin_ui
```

## v6.4.2 to v6.5.x

**Fully back-compatible.** v6.5.0, v6.5.1, v6.5.2, v6.5.3, and v6.5.4 are additive — no required config changes, no breaking schema changes, no behavioral changes for existing single-instance deployments. v6.5.2 does introduce one **breaking change for multi-instance deployments**: short provider aliases (`AI_PROVIDER=openai`, `AI_PROVIDER=google`, `provider: deepgram_agent`) are now rejected at config load — use exact provider instance keys instead. v6.5.3 is a **mandatory hotfix** for OpenAI Realtime users (OpenAI sunset the Beta API on 2026-05-12, so any deployment running v6.5.2 or earlier with OpenAI Realtime will fail until upgraded). v6.5.4 follows up by bringing all remaining code paths (Pydantic defaults, Admin UI templates, wizard backend, etc.) in line with the post-2026-05 GA reality — see "New in v6.5.4" below.

```bash
# Standard upgrade
git fetch --tags
git checkout v6.5.4
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.5.0 (opt-in):
- **Local LLM tool-gated response (#368)** — new WS message types `tool_context` / `tool_result` v2 used automatically when local LLM is the active backend; no config changes for existing deployments.
- **Deepgram Flux v2 + nova-3 default flip** — if you were relying on the implicit `nova-2` default in YAML, behavior is unchanged (the runtime hardcoded `nova-3` regardless of YAML before this flip). Only matters if you intentionally pinned `nova-2` in YAML.
- **Gemini 3.1 Flash Live** — verified compatible, no engine changes. Model picker now offers `gemini-3.1-flash-live-preview` alongside the existing `gemini-2.5-*` options.
- **HTTP-tool-test `.env`-first guard (#370)** — no migration; Admin UI Environment-page edits to `AAVA_HTTP_TOOL_TEST_*` now take effect without an `ai_engine` restart (was a bug, now fixed).

New in v6.5.1 (opt-in):
- **CPU-demo profile** — Faster-Whisper `tiny.en` + Piper + Qwen 0.5B is now selectable end-to-end via the Admin UI Models page. Pre-existing STT/TTS/LLM selections are unaffected.
- **New env vars (all default-safe)** — `FASTER_WHISPER_DEVICE` (default `cpu`), `FASTER_WHISPER_COMPUTE_TYPE` (default `int8`), `LOCAL_ENABLE_FILLER_AUDIO` (default `false`), `LOCAL_LLM_STREAMING_TTS_OVERLAP` (default `true`). See [ENVIRONMENT_VARIABLES.md](ENVIRONMENT_VARIABLES.md#local-ai-server-local-pipelines).
- **Runtime toggles** — Filler Audio and LLM/TTS Overlap can be flipped from the Models page without a model reload (filler-audio enable triggers a quick TTS pre-synthesis; disable clears the cache).
- **Local provider hot-path hardening** — internal change, no operator-visible config; if you observed audio glitching on `local_ai_server` reconnect events under v6.5.0, those should be fixed.

New in v6.5.2:
- **xAI Grok Voice Agent realtime provider (NEW)** — fifth full-agent realtime provider. Single-instance setup: set `XAI_API_KEY` in `.env` and add a `grok:` block to `config/ai-agent.yaml`. Multi-instance setup: create instances like `acme_grok` / `globex_grok` with `type: grok` and per-instance `api_key_file: /app/project/secrets/providers/<key>/api-key`. See [Provider-Grok-Setup.md](Provider-Grok-Setup.md) and [Multi-Instance-Full-Agent-Providers.md](Multi-Instance-Full-Agent-Providers.md). AAVA retains a conservative 28-minute warning from older xAI limits; xAI's current model page lists a 120-minute maximum session.
- **Multi-instance full-agent providers (NEW)** — operators can now configure multiple instances of the same full-agent provider type with isolated credentials (e.g. `acme_google_live` + `globex_google_live` both using `type: google_live`). Single-instance YAML (legacy `openai_realtime:` / `google_live:` / `deepgram:` / `elevenlabs:` / `grok:` block where the YAML key equals the kind) continues to work unchanged.
- **Per-instance credentials UX in Admin UI** — Add/Edit Provider modal exposes a uniform paste-style credentials uploader across all full-agent providers. Credential files are written under `/app/project/secrets/providers/<provider_key>/`. EnvPage adds a new "Per-Instance Provider Credentials" section that surfaces credential file presence per provider.
- **Browser playback for `.ulaw` recordings** — the Call Details modal now plays compact `.ulaw` recordings (and uppercase `.WAV`, compressed WAV, and `.gsm` via `sox`) in addition to PCM `.wav`. New env var `AAVA_RECORDING_TRANSCODE_TIMEOUT_SEC` (default `120`) for the `sox` transcode timeout.
- **Dashboard System Topology** — debounced indicators so transient probe blips don't flip dots red; ai_engine and local_ai_server probe timeouts bumped to 5s; provider cards grouped by type with multi-instance sub-rows; layout polish.
- **HelpTooltip backfill (~260 inline tooltips)** — provider forms, Setup Wizard, LLM/MCP/Profiles/Models pages all gain inline help. Tooltip popovers are viewport-aware and flip to render below the trigger when the icon is near the top of a scrolled modal.

**Breaking change in v6.5.2 (multi-instance deployments only):** Short provider aliases `AI_PROVIDER=openai`, `AI_PROVIDER=google`, and YAML `provider: deepgram_agent` are removed and now fail config validation instead of silently selecting an ambiguous provider when multiple provider instances exist.

| Old (rejected) | New (required) |
|---|---|
| `AI_PROVIDER=openai` | `AI_PROVIDER=openai_realtime` |
| `AI_PROVIDER=google` | `AI_PROVIDER=google_live` |
| `provider: deepgram_agent` | `provider: deepgram` |

Single-instance deployments using the canonical block names (`openai_realtime:` / `google_live:` / `deepgram:` / `elevenlabs:` / `grok:` where the YAML key equals the kind) are unaffected — only the short aliases are rejected. Audit your Asterisk dialplan `Set(AI_PROVIDER=…)` lines and any `contexts.<name>.provider:` YAML keys before upgrading.

No removed config options outside the alias removal above. No required schema migrations. No required Docker volume migrations.

New in v6.5.4 (OpenAI Realtime GA cleanup follow-up to v6.5.3):
- **Pydantic defaults** in `src/config.py` now default OpenAI Realtime to `api_version: ga` + `model: gpt-realtime`. Fresh wizard installs no longer create broken configs.
- **Admin UI "Add Provider" template** for OpenAI Realtime seeds GA defaults. The model dropdown removes the 5 sunset preview options and exposes 3 new GA models (`gpt-realtime-1.5`, `gpt-realtime-2`, `gpt-realtime-mini`).
- **Legacy preview values in operator YAML** render in a "Custom (legacy — will not connect)" optgroup with a yellow warning banner — operators can see at a glance which provider configs are broken by the OpenAI sunset, without us auto-rewriting their YAML.
- **Engine warning**: one-shot log line when `api_version: beta` is detected (gated by an instance flag so it fires exactly once per provider lifetime, not per reconnect attempt). This makes the cause of OpenAI's `beta_api_shape_disabled` rejection unambiguous in logs.
- **No new required action for operators**: if you already migrated per the v6.5.3 notes, v6.5.4 is a no-op for your running config. If you're still on a sunset preview model pinned in `ai-agent.local.yaml`, the Admin UI now shows you which provider is broken; switch the model to `gpt-realtime` (or another GA option) per `docs/Provider-OpenAI-Setup.md`.

New in v6.5.3 (hotfix — mandatory for OpenAI Realtime users):
- **OpenAI Realtime: GA API + `gpt-realtime` model are now the shipped defaults.** OpenAI sunset the Realtime Beta API on 2026-05-12 and removed `gpt-4o-realtime-preview-2024-12-17` on 2026-05-07. The shipped `config/ai-agent.yaml` previously pinned `api_version: beta` + that preview model; v6.5.3 flips them to `api_version: ga` + `model: gpt-realtime`.
- **Action required for operators with explicit overrides:** if your `config/ai-agent.local.yaml` (or any custom config) pins `api_version: beta` or `model: gpt-4o-realtime-preview-2024-12-17` (or any other `gpt-4o-realtime-preview-*` snapshot), **remove that override** or update it to GA — OpenAI returns `error.code: beta_api_shape_disabled` and closes the WebSocket otherwise.
- No code change. The provider's GA wire-protocol path has shipped since v6.0.0.
- Refs: [OpenAI deprecations](https://developers.openai.com/api/docs/deprecations), [gpt-realtime model](https://platform.openai.com/docs/models/gpt-realtime).

## v6.4.1 to v6.4.2

**Mostly back-compatible.** New features are additive or opt-in. A handful of
Google Calendar default-value changes affect operators who relied on the
previous backend defaults; explicit YAML configs are unchanged.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.4.2:
- **Microsoft Calendar V1 (NEW)** — Outlook / Microsoft 365 calendar integration via device-code OAuth. Opt-in: configure under `tools.microsoft_calendar.accounts.default` and bind to a context via `contexts.<name>.tool_overrides.microsoft_calendar.selected_accounts`. Setup guide: [docs/Microsoft-calendar-tool.md](Microsoft-calendar-tool.md).
- **Google Calendar — major overhaul**
  - Multi-account / per-context binding (#338): legacy single-calendar root fields still work as a fallback materialized as `calendars.default`. New nested shape: `tools.google_calendar.calendars.<key>.{credentials_path, calendar_id, timezone, subject?}`.
  - JSON upload + auto-discover from the Tools UI.
  - Domain-Wide Delegation support via optional `subject` per calendar.
  - Tools UI Verify with distinct error codes (`forbidden_calendar`, `calendar_not_found`, `auth_failed`, `dwd_not_configured`, etc.).
  - Native free/busy mode: blank/absent `free_prefix` switches to `freebusy.query()` intersected with a working-hours mask.
- **Reschedule reliability across all providers** — server-side `event_id` resolution + 400/404 fallback for both Google and Microsoft Calendar tools.
- **Date/time prompt placeholders** — `{today}`, `{current_date}`, `{current_weekday}`, `{current_time}`, `{current_datetime_iso}` resolved per-call inside `_apply_prompt_template_substitution`.
- **Google Live — full 30-voice catalog** in the Admin UI voice picker (#349).

Bug fixes that may change observable behavior:
- **OpenAI Realtime — duplicate events (3x) on fast tools** — fast tools no longer create duplicate calendar bookings. Race-condition fix between fast tool execution and `response.done` commit.
- **Per-context `tool_overrides` now actually take effect** on OpenAI Realtime, Deepgram, and Google Live (was silently ignored — only ElevenLabs honored it). If you have `selected_calendars`, custom transfer destinations, or webhook URLs configured per-context, they will now apply on the next call.

### Behavior changes operators should review

Google Calendar default-value changes — operators with explicit YAML keep their
existing values; those relying on backend defaults will see new behavior. Full
detail in [CHANGELOG.md](../CHANGELOG.md) under *Migration notes
(calendar-improvements branch)*. Quick summary:

| Setting | Old default | New default | If you want old behavior |
|---|---|---|---|
| `tools.google_calendar.min_slot_duration_minutes` | 15 | 30 | Set explicitly to `15` |
| `tools.google_calendar.max_slots_returned` | (unbounded) | 3 | Set to `0` to disable cap |
| `tools.google_calendar.max_event_duration_minutes` | (unbounded) | 240 | Set to `0` to disable cap |
| `tools.google_calendar.free_prefix` blank/absent | title-prefix mode (default `'Open'`) | native free/busy + working-hours mask | Set `free_prefix: 'Open'` (or any non-empty string) explicitly |

The slot-list message format and `create_event` success message have been
extended (extra timezone/duration/event_id guidance) but the legacy `"Free
slot starts:"` and `"Event created"` prefixes are preserved verbatim, so
prompt templates that pattern-match on those substrings keep working.

To stay on exact pre-PR behavior:

```yaml
tools:
  google_calendar:
    free_prefix: Open                  # keep title-prefix mode
    busy_prefix: Busy                  # keep busy-block scanning
    min_slot_duration_minutes: 15      # restore pre-6.4.2 slot grid
    max_slots_returned: 0              # disable slot cap (return all)
    max_event_duration_minutes: 0      # disable duration cap
```

## v6.4.0 to v6.4.1

**No breaking changes.** All new features are additive or opt-in.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.4.1:
- CPU latency optimization (streaming LLM→TTS overlap, pipeline filler audio)
- Qwen 2.5-1.5B Instruct as recommended CPU LLM (~15-30 tok/s vs Phi-3's ~0.8 tok/s)
- Direct PCM→µ-law conversion in all 5 TTS backends (eliminates WAV roundtrip)
- TTS phrase cache (LRU, 256 entries) — opt-in via `LOCAL_TTS_PHRASE_CACHE_ENABLED=true`
- LLM streaming in Local AI Server and OpenAI LLM adapter
- Admin UI Latency Optimization settings on Streaming page
- Preflight hardening: GPU install gated behind `--apply-fixes`, Buildx detection, RAM/disk/network checks, all runtime ports validated

To enable the new TTS phrase cache:
```bash
# In .env
LOCAL_TTS_PHRASE_CACHE_ENABLED=true
```

## v6.3.2 to v6.4.0

**No breaking changes.** All new features are additive or opt-in.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.4.0:
- Attended transfer streaming & screening modes (`basic_tts`, `ai_briefing`, `caller_recording`)
- Sherpa offline STT with VAD-gated transducer mode (`SHERPA_MODEL_TYPE=offline`)
- T-one STT backend for Russian telephony ASR (`LOCAL_STT_BACKEND=tone`)
- Silero TTS backend with multi-language support (`LOCAL_TTS_BACKEND=silero`)
- HTTP tool JSONPath `[*]` wildcard array extraction
- Per-message conversation timestamps in Call Log UI
- Fullscreen toggle for dashboard panels
- Provider-agnostic runtime tool guidance for transfer targets
- Live Agents UI redesign with auto-polling

If you want the new Russian speech backends, rebuild with build args:
```bash
# T-one STT (Russian)
docker compose build --build-arg INCLUDE_TONE=true local_ai_server

# Silero TTS (Russian + multi-language)
docker compose build --build-arg INCLUDE_SILERO=true local_ai_server

# Both
docker compose build --build-arg INCLUDE_TONE=true --build-arg INCLUDE_SILERO=true local_ai_server
```

Deprecated configs (still functional, will be removed in a future release):
- `tools.attended_transfer.ai_summary` → use `screening_mode: ai_briefing`
- `tools.attended_transfer.pass_caller_info_to_context` → use `screening_mode: basic_tts`
- `transfer_call` / `transfer_to_queue` legacy tools → use unified `blind_transfer`

## v6.3.1 to v6.3.2

**No breaking changes.** All new features are additive or opt-in.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.3.2:
- Microsoft Azure Speech Service STT & TTS pipeline adapters (REST batch, WebSocket streaming, SSML synthesis)
- MiniMax LLM M2.7 pipeline adapter via OpenAI-compatible API
- Call Recording Playback in Admin UI Call Details modal
- Google Calendar delete() with timezone fixes
- Azure SSRF prevention, PII logging discipline, input validation hardening

## v6.2.x to v6.3.1

**No breaking changes.** All new features are additive or opt-in.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.3.1:
- Local AI Server: backend enable/rebuild flow, expanded model catalog, GGUF validation, checksum sidecars
- GPU ergonomics: `LOCAL_LLM_GPU_LAYERS=-1` auto-detection, GPU compose overlay improvements
- CPU-first onboarding: defaults to `runtime_mode=minimal` on CPU-only hosts
- Security hardening: path traversal protection, concurrent rebuild race fix, active-call guard on model switch
- Structured local tool gateway with hangup guardrails
- CLI `agent check --local` / `--remote` for Local AI Server validation
- New STT backends: Whisper.cpp (`LOCAL_STT_BACKEND=whisper_cpp`)
- New TTS backend: MeloTTS (`LOCAL_TTS_BACKEND=melotts`)

If you use `local_ai_server` with optional backends, rebuild to pick up new capabilities:
```bash
docker compose build --build-arg INCLUDE_FASTER_WHISPER=true --build-arg INCLUDE_WHISPER_CPP=true local_ai_server
```

## v6.1.1 to v6.2.0

**No breaking changes.** All new features are additive or opt-in.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.2.0:
- NumPy audio resampler replaces legacy `audioop.ratecv` (fixes crackling)
- Google Live native audio latest model support (`gemini-2.5-flash-native-audio-latest`)
- Google Live VAD tuning, TTS gating, farewell/hangup hardening
- Telnyx AI Inference LLM pipeline provider (`telnyx_llm`)
- Agent CLI `check --fix` auto-repair
- Admin UI tool catalog and Google Live settings
- 13 call termination fixes across all providers

## v6.0.0 to v6.1.1

**No breaking changes.** All new features are additive or opt-in.

```bash
# Standard upgrade
git pull
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate
```

New in v6.1.1:
- Operator config overrides via `config/ai-agent.local.yaml` (optional, git-ignored)
- Live agent transfer tool (opt-in via tool allowlist)
- Experimental ViciDial outbound dialer configuration notes (opt-in via `.env`)

## v5.x to v6.0.0

### Breaking Changes

1. **OpenAI Realtime API version default changed to GA**
   - The default `api_version` is now `ga` (was `beta`)
   - GA uses nested audio schema (`audio.input.format` / `audio.output.format` with MIME types)
   - **To keep old behavior**: Set `api_version: beta` explicitly in your provider config

2. **Email template autoescaping enabled**
   - `template_renderer.py` now uses `autoescape=True` by default
   - Custom HTML templates that use raw HTML variables need Jinja2's `| safe` filter

### Upgrade Steps

```bash
# 1. Backup your configuration
cp .env .env.backup
cp config/ai-agent.yaml config/ai-agent.yaml.backup

# 2. Pull the latest code
git pull

# 3. Run preflight to update environment
sudo ./preflight.sh --apply-fixes

# 4. Rebuild and restart all containers
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate

# 5. Verify health
curl http://localhost:15000/health
agent check
```

If you were using `api_version: beta` explicitly, no OpenAI changes are needed. If you relied on the default, review your OpenAI provider config.

## v4.x to v6.0.0

### Major Changes

- **Config schema v4**: Milestone 13 migrated configuration format. Run `scripts/migrate_config_v4.py --dry-run` to preview changes, then `--apply` to migrate.
- **Diagnostic settings moved to `.env`**: Settings like `DIAG_EGRESS_SWAP_MODE`, `DIAG_ENABLE_TAPS`, and `STREAMING_LOG_LEVEL` are now environment variables, not YAML keys.
- **Prometheus/Grafana removed**: The monitoring stack is no longer shipped. Use Admin UI Call History for per-call debugging and bring your own Prometheus if needed.
- **Admin UI added**: Web interface on port 3003 for configuration and monitoring.
- **Multiple new providers**: Google Live, ElevenLabs Agent added since v4.x.
- **Tool calling system**: Unified tool framework with telephony and business tools.

### Upgrade Steps

```bash
# 1. Backup everything
cp -r config/ config.backup/
cp .env .env.backup

# 2. Pull the latest code
git pull

# 3. Run config migration (preview first)
python scripts/migrate_config_v4.py --dry-run
python scripts/migrate_config_v4.py --apply

# 4. Run preflight
sudo ./preflight.sh --apply-fixes

# 5. Rebuild containers
docker compose -p asterisk-ai-voice-agent up -d --build --force-recreate

# 6. Verify
agent check
curl http://localhost:15000/health
```

### Post-Migration

- Access Admin UI at `http://localhost:3003` (first-run password is printed to the admin_ui logs: `docker compose -p asterisk-ai-voice-agent logs admin_ui | grep -i password`; you'll be required to change it at first login)
- Review your provider configuration in the Admin UI Setup Wizard
- Check Call History for your first test call to verify everything works

## General Upgrade Procedure

For any version upgrade:

1. **Prepare** a maintenance window: pause/reroute new PBX calls and drain existing calls. Record the current Git/CLI versions, local changes, Compose files/project, running services, and the release you intend to install. Read that release's migration/rollback boundaries.
2. **Back up** configuration, users, overlays, managed secrets and coherent SQLite snapshots of the actual Agent/History/integration paths, including any environment overrides. Live DB/WAL file copies are not coherent backups. Prefer a release CLI/updater containing the required backup fixes; see [installation backup prerequisites](INSTALLATION.md#upgrade-to-v770-existing-checkout).
3. **Update** using `agent update --plan --ref <release>` followed by `agent update --ref <release>`, or fetch and fast-forward to the chosen release after preserving local edits. Do not use destructive reset/clean commands as a routine upgrade step.
4. **Run preflight**: `sudo ./preflight.sh --apply-fixes` and resolve failures.
5. **Build, then recreate** only the affected services. Use the [manual Compose/Bake procedure](CLI_TOOLS_GUIDE.md#manual-builds-on-affected-composebuildx-versions) when not using the updater; keep stopped optional services stopped and use the same Compose files/project for both steps.
6. **Verify**: `agent check`, service readiness, a hard-refresh of Admin UI, and a test call. Keep the original backups until validation is complete. A retry at the same Git commit may still require unfinished Docker actions.

For detailed release notes, see [CHANGELOG.md](../CHANGELOG.md).
