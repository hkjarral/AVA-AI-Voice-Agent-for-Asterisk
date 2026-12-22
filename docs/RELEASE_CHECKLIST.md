# Release Checklist (Golden Baselines)

CI is the hard gate for code quality (unit tests + lint/compile checks). Real-call “golden baselines” are the hard gate for **behavior**.

## Local CodeQL pre-tag gate

Immediately before tagging, run this read-only command for the exact current
main revision. CI success does not exempt preexisting alerts. All open CodeQL
high/critical alerts on main block by default.

```bash
python3 scripts/check_release_codeql.py --release v8.0.4 --sha "$(git rev-parse HEAD)"
```

The authenticated `gh` session requires read access to code scanning. The gate
reads every page, verifies the latest scan for each observed CodeQL category,
requires `/language:python`, checks the scan SHA and error status, and rechecks
main before success. Missing scans, access/schema errors and stale scans block.
Add new required categories to the gate when adding languages to CodeQL.
No GitHub writes or additional CI permissions are involved.

For explicit maintainer acceptance of a remaining item, create an owner-only
JSON file outside the repository. Use the reviewed release, commit, alert numbers, maintainer and rationale in place of these examples.

```json
{
  "release": "v8.0.4",
  "sha": "<40-character-main-SHA>",
  "acceptances": [
    {"number": 123, "maintainer": "<login>", "reason": "<specific reviewed rationale>"}
  ]
}
```

Use `chmod 600 /private/path/release-acceptance.json`, then add
`--acceptance-file /private/path/release-acceptance.json` to the command. Every
remaining high/critical alert needs a separate number, maintainer and nonempty
rationale. Duplicate, stale or wrong-release acceptances fail. The file records
a maintainer decision; the script does not authenticate the named maintainer.
Keep this file private with release evidence; never commit or upload it. Output
contains alert numbers and gate status only, never raw API errors, alert text or
private reasons. There is no blanket preexisting-alert exemption. Acceptance
does not dismiss alerts, authorize tagging, or replace the other release gates.
Rerun after any main change.

## Check the authenticated Updates page

Run both checks on an approved test installation. Use the candidate before
tagging and repeat after deploying the published tag. Record the exact build,
checkout, result and any unavailable observations in the validation matrix.

- [ ] Before tagging, sign in as an administrator and open **Updates**. Select **Check updates** and wait for the status and preview to settle.
- [ ] After deployment, repeat in a fresh authenticated session. Use **Force refresh** to bypass the previous status cache.
- [ ] At both stages compare the packaged Admin version and commit with the deployed build. Check the installation separately with `git rev-parse HEAD` and `git describe --tags --exact-match HEAD`. A checkout between tags has no exact release tag.
- [ ] Compare release discovery and preview with `agent update --plan` for the same target. Confirm a failed lookup identifies the failed step and disables unsafe actions. Record a failed lookup as an open qualification gap. Image readiness alone does not prove a successful helper start.
- [ ] Compare **Jobs** with actual CLI and web outcomes. Check that a private backup alone cannot offer UI rollback and that a confirmed 8.x patch installation has no 7.x preparation prompt. Check `agent doctor` for the separate temporary container result.

Do not select **Proceed**, retry a build or start a rollback during these checks.
Keep credentials, raw screenshots and installation paths private.

## Rehearse before preparing a tag

In a clean, trusted checkout with local release tags, Python 3.11 and GitHub CLI
read access, run the following example with the proposed and previous versions.
Keep the output private and outside the checkout.

~~~sh
python3 -m scripts.maintainer_report release --target 8.0.3 --previous 8.0.2
~~~

The report links squash PRs, lists exact push attempts and job outcomes, runs
the existing documentation checks, and previews version edits without writing
them. Treat a missing scan, inaccessible alert inventory, skipped job or absent
runtime record as an evidence gap. The documentation checks examine the current
checkout. A pass for a previous version cannot qualify the proposed version.
The report always holds for human review. A successful command indicates
collection completed and may include blockers.

Read the proposed notes against merged changes, check attribution and preserve
independent version, migration and source-floor tests. Verify public ancestry,
the tested tree, reviewed head and exact-candidate matrix before deciding on
publication. Use the [maintainer workflow](contributing/PULL_REQUEST_WORKFLOW.md#local-maintainer-reports)
to record security decisions. Repeat the checks below on the final revision.

## Contributor credit before tagging

- Compare the previous tag with the release commit. Check PR authors, co-authors, linked reports and original PRs integrated through another branch. Include code, tests, documentation and reported findings. Verify GitHub identities against the original submissions.
- For each contributor, check the **README Contributors badge** and the matching **CONTRIBUTORS.md** row. Add missing badges and update existing rows with the work and original PR or issue links. Use a commit link for an unverified profile. Preserve prior credits and co-author trailers.
- Thank contributors in the changelog and release notes. Check the public release text against this list. Run `python -m pytest tests/test_readme_documentation.py tests/test_release_documentation.py` and verify the rendered links on the exact main commit before tagging.

## CI Gate (Must Pass)

Select and record an exact release candidate on the reviewed release branch. Verify that commit's
checks and tag it only after the applicable release gates pass.

- GitHub Actions `CI` workflow green
- Admin UI frontend lint, Vitest, and production build green on the pull request
- Admin UI backend test job green
- Docker image size checks green
- Trivy scan artifacts uploaded (critical/high/medium)
- Release-candidate revision recorded; live-call evidence must run on that exact
  revision (or be repeated after any call-path change)

## Manual Golden Baselines (Must Pass Before Tagging)

### v8.0.0 release gates

Use the [8.0.0 matrix](baselines/golden/v8.0.0-validation-matrix.md) and
[release security disposition](releases/v8.0.0.md#security-disposition).
The matrix records the actual December results and their revisions. Preserve
the distinction between originated **SMOKE** calls without caller speech,
live qualification and **NOT RUN** cases. Keep file backups distinct from VM
snapshots and a restore dry run distinct from a completed restore. Recheck
all dependency dispositions for the next release.

### v7.7.7 release gates

Use the [7.7.7 validation matrix](baselines/golden/v7.7.7-validation-matrix.md).
7.7.7 is the last 7.x release: the Updates page crash (#942), the five 7.7.6
first-hop findings (#943–#947), the Deepgram Think model default, one
development-only dependency bump and three contributed fixes to `agent setup` and
transcript search (#957, #956, #958). Publication requires:

- Exact candidate CI on `release/7.7` (CI, Regression Hardening, Trivy) and PR CI
  on every merged fix, plus `python3 scripts/check_release_docs.py` in default and
  `--release` modes on the release-preparation commit.
- The 7.7.5 first hop re-run on the designated FreePBX 17 test box against the
  head that carries every update-path change (the three contributed fixes merged
  after it touch the wizard and the Call History query only, and are covered by
  their tests and PR CI), through the documented CLI fallback with the `release/7.7` ref: the
  unprepared external store must warn and proceed instead of refusing, the update
  lock must be gone after completion, and the service health, data and Admin UI
  must survive. Recorded in the matrix before the tag.
- No live-call run is claimed for 7.7.7. The 7.7.6 live-call rows stand for the
  code they exercised; the Deepgram default is covered by its catalog test. A
  failed or missing call is never recorded as a pass.
- The 7.7.6 → `v7.7.7` tag hop on the box and the browser check of the Updates
  page after it are post-tag entries in the matrix, not pre-tag gates.
- Security: the v7.7.6-only exception's review falls due at this tag. Settle the
  v7.7.7-only carry-over explicitly in the matrix before publication and dispatch
  the post-tag Trivy run on the `v7.7.7` ref.
- Candidate documentation uses `## [7.7.7] - <date>` only once the owner supplies
  the real date and the reviewed source SHA; the six post-publication facts are the
  only placeholders allowed to remain, as for 7.7.6.

### Historical v7.7.6 release gates

Use the [7.7.6 validation matrix](baselines/golden/v7.7.6-validation-matrix.md).
The candidate is not a completed owner validation. There is **no VM matrix** and
no carried-over live-call/testing waiver. Publication requires the gates below:

- Exact candidate CI: six required workflows, relevant Engine/Admin/frontend/Go
  suites, image checks, public hygiene and `python3 scripts/check_release_docs.py`.
- The owner restores the designated FreePBX 17 test box’s 7.7.5 snapshot, then
  uses the coordinated first-hop flow through **Updates → Advanced → `release/7.7`**,
  with the named source 7.7.5 CLI fallback if old Web discovery is blocked. Confirm old-helper
  compatibility, preserved settings/data and post-update service health. Do not
  initiate a restore or deploy before the coordinated handoff.
- Prepare for 8.0: current pass/failure/unknown fixtures for all seven items;
  advisory missing/stale/own-backup behavior; verified host completion record;
  expired/changed preparation; target-unavailable copy; CLI/Web parity and safe
  interrupted-job recovery. The owner reviews the mounted page before tagging.
- A full **37-call** exact-candidate run: 19 provider/transport matrix calls and
  18 changed-path calls. Include
  #905/#907/#908/#910/#919/#927/#928/#929/#932; OpenAI
  Realtime must cover Semantic VAD and input noise reduction. Every row retains
  its result and revision; failures are not silently replaced by retries.
- The box stays on 7.7.6. The later 8.0 hop is tested at the 8.0 release candidate,
  not as part of this handoff. Real rootful/rootless layout claims require their
  actual qualification; synthetic tests do not establish those deployments.
- The v7.7.5-only security exception has expired. Complete a fresh scan and
  [7.7.6 security disposition](baselines/golden/v7.7.6-validation-matrix.md#security-disposition),
  preserve scanned digests and settle any new v7.7.6-only exception explicitly.
  No residual finding is silently waived.
- Keep `release/7.7` reachable under Advanced after 8.0 is published.
- Candidate documentation uses `## [7.7.6] - Unreleased`. Before the tag workflows,
  the owner supplies the real date, reviewed source SHA and security disposition,
  empties generic `[Unreleased]`, and passes `python3 scripts/check_release_docs.py --release`.
  The reviewed source SHA is not a self-hash of the later documentation update.
  No pre-publication fact or placeholder may be moved into the post-publication
  section to bypass this check. A candidate check is not publication approval.
- After successful tag builds, fill only the four GHCR index digests and two
  GitHub Actions tag-workflow URLs in the release notes’ single **Post-publication
  verification** section. Run `python3 scripts/check_release_docs.py --verify-published`
  by hand, or dispatch the **Verify Published Release** workflow against the branch
  or commit that carries the filled-in notes: it requires final digest/URL formats
  and no pending publication facts.
  Before then those six specifically named placeholders may remain; no other
  field, contributor identity or checksum-verification result is invented.

### Approved v7.7.6-only security exception

The v7.7.5-only exception has expired. The maintainer approved only the residual
inventory in the [v7.7.6 security disposition](baselines/golden/v7.7.6-validation-matrix.md#security-disposition):
manifest alerts, retained Python packaging tools, vendor-built Docker CLI plugin
modules, the updater's pinned golang.org/x/sys module, Local AI passwd/login.defs,
copied-Dockerfile configuration findings and the disclosed unfixed Debian inventory.
No earlier waiver applies. Remediation review is due **2026-12-31 or the next
stable tag, whichever comes first**. New findings require separate assessment.

Go 1.26, the zlib/zstd/PAM floors and urllib3 2.8 are fixes, not waived items.
The matrix preserves the original source SHA, local image IDs, architecture,
scanner/database versions and limits. Admin CI build/scan/SARIF coverage is added;
require new exact-head six-green CI and an Admin-only confirming scan before the
maintenance-branch push. Do not relabel the prior image IDs as the new candidate.
The Local AI passwd/login.defs floor and copied Admin Dockerfile cleanup defer to 8.0.

Every base uses a floating tag: **rescan at tag time**, inspect released CLI
artifact toolchains, and record actual published registry digests in addition to
the local image IDs. Finalize the security disposition before publication and
verify published digest/workflow facts after successful builds. Security acceptance
does not authorize a tag, publication, or a live-call waiver.

### Historical v7.7.5 evidence acceptance

For v7.7.5, use the [historical validation matrix](baselines/golden/v7.7.5-validation-matrix.md).
The maintainer approved a fresh v7.7.5-only waiver of additional deployment,
runtime, live-call and upgrade testing, including exact-candidate acceptance and
a successful-call golden baseline. Retain original revisions and unverified lanes
for fax, fallback/watchdog, Grok transfers, Docker cleanup and optional providers.
Required CI, automated/image checks, security assessment and review are not waived.
The v7.7.4 security exception does not carry forward. The maintainer separately
approved the [v7.7.5-only exception](baselines/golden/v7.7.5-validation-matrix.md#approved-v775-only-exception)
for the recorded residual baseline. Release maintainers review remediation by
November 29, 2026 or before the following stable tag, whichever comes first.
New findings require separate assessment. The maintainer separately authorized
#902 merge after final checks/reviews, followed by exact-main verification and
`v7.7.5` publication from that verified commit. Verify release workflows/artifacts.

### Historical v7.7.4 evidence acceptance

The [v7.7.4 matrix](baselines/golden/v7.7.4-validation-matrix.md) retains its original
pre-publication checkpoints and release-only waiver/exception. The later
[v7.7.4 release record](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/tag/v7.7.4)
records authorized publication from `329661ea` and verified workflows/artifacts.
Its exception was limited to v7.7.4, with remediation review due November 29, 2026
or before the next stable tag, whichever comes first. It does not authorize v7.7.5.

### Historical v7.7.3 evidence acceptance

For v7.7.3, use the [historical validation matrix](baselines/golden/v7.7.3-validation-matrix.md).
The maintainer approved reuse of existing testing evidence for this release.
Additional runtime, deployment, live-call and upgrade testing, including an
exact-candidate successful-call baseline, is waived for v7.7.3. Keep original
revisions, fixtures, operator reports and unverified lanes visible. Required CI,
image/security checks and review remain required. The maintainer authorized
merge and tag after successful main checks. The
[v7.7.3-only security exception](baselines/golden/v7.7.3-validation-matrix.md#v773-only-security-exception)
covers the recorded residual findings and expires before a later stable tag.

### Historical v7.7.2 evidence acceptance

For v7.7.2, use the [historical validation matrix](baselines/golden/v7.7.2-validation-matrix.md).
For v7.7.2, the maintainer accepted existing runtime and upgrade evidence in place
of additional exact-candidate calls and deployment tests. Record the source
revision, configuration and limits for each evidence item.
The [security disposition](baselines/golden/v7.7.2-validation-matrix.md#security)
documents the v7.7.2-only Bookworm exception. The exact main revision still
requires green CI and a release-candidate image scan before tagging.

### Historical v7.7.1 waiver

See the [historical v7.7.1 validation matrix](baselines/golden/v7.7.1-validation-matrix.md).
The maintainer explicitly approved a fresh scoped waiver of additional deployment,
runtime, live-call and upgrade testing, including the CI Gate's exact-revision
live-call evidence and the successful-call requirement below. Reused evidence,
skipped cases and unverified lanes remain labelled, not new exact-candidate passes.
Required CI, automated/image checks, security assessment and review are not waived.
The supported release trains were 7.7.x/7.6.x. This waiver applied to v7.7.1.

### Historical v7.7.0 waiver

For v7.7.0, use its [historical validation matrix](baselines/golden/v7.7.0-validation-matrix.md).
The maintainer explicitly approved reuse of the existing evidence and waived
the CI Gate's exact-revision live-call evidence and additional deployment,
live-call, runtime and upgrade testing for this release. This also waives the
successful-call requirement below for v7.7.0.
The rows remain reused evidence or waived/untested, not exact-candidate passes.
Required CI, automated checks and security review are not waived. The backup
safety PR must merge first; refresh and revalidate the release PR against that
base before merging it. Both merges and the tag require separate approval.
Keep the outstanding 7.5 security-backport disposition separate: mitigation
guidance is published, but a backport is not claimed. The general manual gates
below remain the default for releases without an explicit scoped waiver.

Run at least one successful call for each baseline you intend to claim as supported.

**A call “passes” if:**

- Greeting is played completely (no dead air / cut-off)
- At least 2 user turns are transcribed and responded to correctly
- No obvious audio corruption (robotic artifacts, repeated segments, severe clipping)
- Clean hangup (no orphan channels / stuck Stasis sessions)
- No new `ERROR` spam in `ai_engine` during the call

**Record for each call:**

- Host OS + version
- Asterisk/FreePBX version
- Provider + transport
- Config snippet (redacted)
- Any warnings in logs
- Matrix row in `docs/baselines/golden/` — refresh per release: copy the most recent `v*-validation-matrix.md` to `v<NEW>-validation-matrix.md` and fill in the row for each provider/transport pair you validated. The on-disk format is pinned by the existing files in that directory.
- Structured `RCA_CALL_START` and `RCA_CALL_END` events, media-RX confirmation,
  revision, and post-call health. Archive raw evidence locally and record its
  non-sensitive evidence label in the matrix.

### Providers (AudioSocket)

- Deepgram Voice Agent (AudioSocket)
- OpenAI Realtime (AudioSocket)
- Google Live (AudioSocket)
- ElevenLabs Agent (AudioSocket)
- Local full (AudioSocket) OR Local core profile

### Providers (ExternalMedia RTP)

- Revalidate every provider/pipeline pair still claimed by
  `docs/Transport-Mode-Compatibility.md` and the provider setup guides. A
  historical pass is not sufficient for a new release candidate.

## v7.5.0 Audio Transport Gate

- Use `docs/baselines/golden/v7.5.0-validation-matrix.md`; record the exact
  candidate revision, Audio Profile, provider/pipeline, transport, call ID,
  archive label, objective media result, lifecycle result, and maintainer verdict.
- Confirm `telephony_ulaw_8k` remains the compatibility default and that
  `telephony_enhanced_8k` is opt-in, per-call, and immediately reversible by
  Agent reassignment.
- Validate every provider/pipeline claimed for the enhanced profile. Mark
  unavailable or waived lanes explicitly as untested; do not infer support from
  a different provider or from automated DSP tests alone.
- Remove diagnostic-only environment, tap, recording, and Compose overrides
  before the release-candidate freeze, then repeat the focused automated gate.
- Exercise a real update from the prior stable release through the Admin UI,
  including Compose validation, ownership recovery, service recreation, CLI
  update, post-update health, and at least one call on the deployed release head.

## v7.4.0 Agent Tools Gate

- Use `docs/baselines/golden/v7.4.0-validation-matrix.md`; retain exact call IDs,
  provider/Agent, tool generation, Call History evidence, cleanup, and post-call health.
- Verify upgrade from an actual v7.3.0–v7.3.3 checkout using the documented target-CLI
  bootstrap and each relevant local-change policy. Confirm the Admin UI planner no longer
  fails opaquely and updater backups contain both SQLite stores.
- Verify the atomic Context import with valid, invalid, empty, and already-populated Agent
  stores. Confirm `/contexts` shows its one-time notice and current navigation is Agent-only.
- Verify a genuinely empty setup creates only Receptionist, Sales, and Support, while an
  existing Agent store is never seeded or overwritten.
- Exercise allowed and denied/stale policies for transfer, Google Calendar, Microsoft
  Calendar, and voicemail. Confirm schema exposure, execution, audit metadata, and Call
  History agree on the effective Agent snapshot.
- Reload Tools during an active call. The active call must retain its captured generation,
  the next call must use the new generation, and invalid reload must preserve the last good
  generation without restarting AI Engine.
- Reproduce Tools Save & Apply from the deployed Admin UI container to prove temporary-file
  validation and atomic replacement permissions work on the supported checkout layout.
- Run provider/transport smoke calls after the tool work to exclude greeting, barge-in,
  farewell, transfer, cleanup, and post-call-hook regressions.

## v7.3.2 Stabilization Gate

- Use `docs/baselines/golden/v7.3.2-validation-matrix.md`; every required row
  must be `PASS`, `FAIL`, or explicitly removed from supported documentation.
- Verify the setup wizard can save a provider, create/select an agent, produce
  its dialplan snippet, and complete the first call without raw-YAML edits.
- Verify an invalid explicit pipeline records `pipeline_resolution_failed` and
  does not start the default provider.
- Verify `dialplan_redirect` provider-failure handling on the development PBX:
  continuation occurs once, auxiliary media is cleaned up, and the caller is
  not hung up. Also force continuation failure and confirm prompt/hangup fallback.
- Run updater update, validation-failure recovery, rollback, repeated rollback,
  and dirty-worktree/stash-conflict scenarios on the disposable development
  server. Do not use the production call host for destructive updater tests.
- Run `python3 scripts/index_call_archives.py --format markdown` and confirm the
  candidate revision has evidence for every matrix row without exposing caller
  identity, transcripts, prompts, or tool arguments.

### v7.3.2 release evidence status

- The supervised AudioSocket and ExternalMedia sweep has accepted evidence for
  every configured provider/pipeline pair, with exact call IDs and revisions in
  the matrix.
- Grok ExternalMedia has targeted current-candidate coverage for clean
  interruption, replacement-turn context, inactivity announcements, terminal
  drain, and `no_input_timeout` cleanup.
- Earlier accepted calls remain provisional until replayed on the frozen code
  candidate, as explicitly marked in the matrix.
- Setup-wizard first-run, deployed provider-failure redirect/fallback, and the
  final destructive updater/rollback sequence remain release-tag blockers.
- GitHub Actions remains authoritative for coverage, image-size, and security
  scanner jobs; local results do not replace green PR checks.

The `v7.3.2` tag is based on runtime merge `f49e35e0`; its release-prep commit
changes documentation metadata only. Outstanding strict-candidate replay debt
remains visible in the validation matrix rather than being rewritten as a pass.

## Post-release Hygiene

- Update `CHANGELOG.md`
- Ensure `docs/baselines/golden/` matches current known-good behavior
- Update `docs/SUPPORTED_PLATFORMS.md` with newly verified host and PBX combinations, including the revision and any untested paths

## Documentation Checklist (current release)

- [ ] `python3 scripts/check_release_docs.py` passes on the frozen release head
- [ ] In the release commit that finalizes `CHANGELOG.md` and empties `[Unreleased]`, replace the recovery help's verified-tag placeholder with the exact release being cut. Run the release-doc checker before tagging; after publication, verify that tag's raw recovery-script URL serves those corrected bytes.
- [ ] `docs/INSTALLATION.md` contains the target release, exact pinned recovery commands, Compose preflight, and partial-deployment recovery path
- [ ] After publishing the corrected 8.0 release or RC tag, state that exact tag in the [ownership recovery section](UPGRADE_8.md#update-file-ownership) and the Updates ownership notice and copy template. Verify `https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/<TAG>/scripts/update-recover.sh` serves the corrected script from that tag before recommending it.
- [ ] `docs/MIGRATION.md` marks the target release as shipped and describes its operator-visible migration/compatibility boundaries
- [ ] `SECURITY.md` lists the two most recent minor release trains as supported
- [ ] `docs/ROADMAP.md` and `docs/contributing/README.md` identify the target as latest stable
- [ ] `docs/README.md` links verify with no broken renamed/deleted files
- [ ] README, CHANGELOG, migration notes, and the release validation matrix describe the same scope and compatibility boundaries
- [ ] Provider, PBX, tool, and architecture examples use `AI_AGENT`; `AI_CONTEXT` remains only where deprecation/legacy behavior is being explained
- [ ] `AVA.mdc` is reviewed for Agent-only routing, tool generations, provider roster, guardrails, and its verification stamp
- [ ] Merged human contributors have matching README avatars/badges and `CONTRIBUTORS.md` credit; renamed profiles and historical omissions are reconciled without inventing identities
- [ ] Release notes credit the shipped PR authors and preserve co-authors; historical credit corrections are not presented as new runtime features
- [ ] GitHub-rendered README is visually checked for readable contributor badges and a Core-first Quick Start; homepage/demo and Operator preview boundaries are unchanged

### 7.7.6 first-hop qualification

The candidate must cover the target-versioned CLI bootstrap from source 7.7.5, qualified Admin preparation identity, and additive `release/7.7` refspec recovery, native-host remote discovery, mount-specific capacity preview, verified insufficient capacity refusal, and truthful post-checkout source/image recovery. An untouched 7.7.5 Web page can need the [named CLI fallback](UPGRADE_7_7_6.md#source-775-cli-fallback); target fixes do not establish an entirely Web first hop. In a healthy packaged installation, Prepare items 1–5 must pass while unavailable backup/8.0 remain not observed and Finish stays disabled. An untagged candidate can retain the Dashboard's nearest `v7.7.5` label.

These remain qualification requirements until their candidate evidence is accepted. Automated tests do not establish box validation or the complete 37-call run. The all-service build allowance is 17 GiB for the qualified default CPU profile (2 base + 3 engine + 4 Admin + 8 Local AI), or 25 GiB with the 16 GiB Local AI allowance for GPU/custom/unknown profiles, plus backup space. Native AMD64 cold/cached-warm measurements inform these allowances; GPU and custom Local AI profiles remain unmeasured. See the [measurement method and limits](BUILD_TROUBLESHOOTING.md#update-storage-capacity).
