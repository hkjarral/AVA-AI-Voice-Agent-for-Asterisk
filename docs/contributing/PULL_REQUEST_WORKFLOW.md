# Pull Request and CI Workflow

This workflow keeps feedback early while avoiding a full review and Docker build for every intermediate commit.

## Lifecycle

1. Create a focused branch from the latest `main` and build a coherent vertical slice.
2. Open a **draft** pull request. Code changes run fast tests, lint, compilation, secret checks, CLI builds and CodeQL on main-targeted PRs. Superseded runs for the same PR are canceled.
3. Continue implementation and local testing. Do not request a bot review for every push.
4. When the implementation and documentation are complete, freeze the PR head and mark the draft ready. The ready transition runs final CI. Apply `full-ci` instead only when final validation must run while the PR remains a draft.
5. On that frozen ready head, comment `@coderabbitai full review` once. If a Codex review is useful, add the `codex-review` label or run the **Codex Targeted Review** workflow manually for the PR number. Do not push while either final review is pending.
6. Review both results together. Address only current, actionable findings. If a final fix is required, push one cohesive batch; the ready PR reruns final CI automatically. Request another final review only when the change materially invalidates the prior result.
7. Recheck the frozen head after final checks pass and actionable conversations are resolved. Squash-merge it into `main` when authorized.

## CI stages

| Stage | Trigger | Required work |
| --- | --- | --- |
| Draft / fast | Every PR push with code checks selected | Core Python tests and coverage, Admin backend tests, Admin frontend lint/typecheck/tests/build, secret scan, source compilation, CLI cross-compile/tests, CodeQL |
| Final | Ready-for-review transition, optional draft `full-ci` label, non-draft PR open/update, manual run, or protected-branch push | Everything above plus Docker image builds and size budgets |

CI compares the tested merge to the event base and checks both merge parents.
Only the explicit prose list in `.github/workflows/ci.yml` may skip the code
jobs. Keep that list aligned with Regression Hardening. Release documents,
generated schemas, API references, packaged Markdown and unknown paths run the
code jobs. Unavailable history defaults to full selection for the current stage.
Release documentation checks run even for prose. `full-ci` also forces the code
jobs for a prose-only PR. An invalid or missing classifier output blocks the gate.

The stable `PR gate` check aggregates the CI jobs. It accepts an intentionally skipped Docker job on an ordinary draft, but requires that job to pass for a non-draft PR with code checks selected or any `full-ci` PR. A canceled or failed dependency fails the gate. The normal final path is the ready transition, which enforces final validation without depending on a label convention. `full-ci` is an explicit override for the less common case where maintainers need the same validation while keeping the PR in draft.

Path-scoped security and image workflows continue to run when their files change. All PR workflows use per-PR concurrency so a newer commit cancels a superseded run instead of consuming runner time in parallel.

### Main pushes and manual regression checks

CI owns the main push checks. Regression Hardening remains available via
**Run workflow** for an independent rerun and still runs on eligible
`release/*` pushes. A manual run has its own `regression-coverage-reports`
artifact. Use `coverage-reports` from CI for an ordinary push. Both retain the
XML and HTML root reports for 30 days. No in-repository automation consumed
the duplicate artifact at consolidation.

Ten successful, first-attempt main pushes from `40fac36f` through `cf441b6e`
had matching root selection, pass, skip and deselection counts, reported
coverage (72.72–73.41%) and frontend pass counts across both workflows.
Both used Ubuntu, Python 3.11, Node 22 and Go 1.26. Both built the engine
and the same minimal Local AI profile. CI also performs recovery and size
checks. CI now retains the explicit native Go build alongside Go tests,
pinned parser fixtures and cross-builds, and applies the stricter 26.5%
coverage floor. The job duration sum for the second workflow was about 238
runner-minutes over those ten pushes. This is a historical comparison.
It excludes failed and repeated runs and does not predict PR latency.

For drift, compare both workflows on the same trusted SHA using manual
dispatch. Check commands, dependency setup, runner versions, test results,
artifacts and their consumers. Restore `main` to the Regression Hardening
push branches if a required check is missing while the difference is resolved.

## Local maintainer reports

From trusted, up-to-date main with Python 3.11, Git and authenticated GitHub CLI,
run the batch below when reviewing the weekly dependency queue. Fetch main first
and keep output in a private directory. No scheduled job or write access is needed.

~~~sh
python3 -m scripts.maintainer_report dependencies
~~~

The report reads open Dependabot PRs and current alerts. It compares direct
manifest edits against main, counts changed lock entries and highlights package
overlap. Missing permissions block a security decision. Review prior dispositions
in [#220](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/220),
including license and model holds. Inspect every changed file before calling an
update superseded. The script does not execute PR code, resolve dependencies,
check artifact contents or decide compatibility. Check results can be historical.
Recheck the base, head, merge tree, review threads and required runs before acting.

For an eligible candidate, run the root test union and separate clean runtime
installs, compare resolved versions and use pip check. The early diagnostic only
recognizes conflicting unconditional numeric pins. Leave ranges and markers to
the resolver. For frontend changes use npm ci, review the lockfile parents,
integrity and scripts and test the production build. Check platform support,
upstream behavior, security, licenses and rollback before proposing a merge.

For post-call summary provider changes, use the [shared cases](../../tests/fixtures/summary_providers.json).
They check Admin validation and local YAML reload against real engine registry
selection with a fake transport. Run both suites in their usual environments.

~~~sh
python -m pytest tests/test_post_call_summary.py
(cd admin_ui/backend && PYTHONPATH=. python -m pytest tests/test_provider_settings_save_validation.py tests/test_yaml_secret_placeholders.py)
~~~

These are offline configuration and lifecycle tests. For changed network or
media behavior also verify the affected route with a supervised call. For a
[release rehearsal](../RELEASE_CHECKLIST.md#rehearse-before-preparing-a-tag),
use the same short handoff. Record the trusted source, revision pair, tree,
contract changed, checks run or skipped and why, runtime identity, sanitized
evidence, remaining risk, disposition and next authorized action. Reuse this
record for subsequent reviews and keep operational details private.

## Review commands

- `codex-review` label — run the opt-in Codex Targeted Review workflow. Use this only on a frozen head when a targeted AI review is useful.
- **Codex Targeted Review** manual workflow — run the same opt-in Codex review by PR number from the Actions tab.
- `@coderabbitai full review` — request a fresh CodeRabbit review of the frozen final diff.
- `@coderabbitai pause` / `@coderabbitai resume` — override automatic CodeRabbit review behavior when needed.

The optional targeted Codex workflow requires the `OPENAI_API_KEY` repository
secret and a `CODEX_REVIEW_MODEL` repository variable naming a Responses API model
available to that key's project (currently `gpt-6-luna`). It is an advisory, bounded
**diff-only** review, not a test run or whole-repository/caller-lifecycle review.
The model receives public PR changes as data through the OpenAI Responses API,
with tools disabled and response storage disabled. It cannot execute PR code,
load PR-controlled agent instructions, or access runner credentials.

### Review token budgets and incomplete responses

Responses API output budgets include both hidden reasoning and the written
review. The helper starts with 12,000 tokens (previously 6,000). Only a response
with `status: incomplete` and `incomplete_details.reason: max_output_tokens`
gets one fresh attempt with a 25,000-token budget. The same pinned diff is used;
public visibility and exact head/base are checked again before resubmission.
Each request has a four-minute timeout; the review job has a ten-minute ceiling.
Total requested output capacity is bounded to 37,000 tokens over two attempts.
Refusals, content filters, API errors, timeouts and other failed states do not
trigger the budget retry. Partial text is never published as a successful review.

Logs contain only allowlisted response status/reason and integer output/reasoning
token counts, plus attempt and budget. They exclude response text, hidden
reasoning, response IDs, raw error messages and API error bodies. The previous
failure logs discarded the API's reason and usage, so the historical failures
cannot be conclusively attributed to token exhaustion; the new diagnostics
separate that failure from filtering or other API states on future runs.

See [reasoning token allocation](https://developers.openai.com/api/docs/guides/reasoning#allocating-space-for-reasoning)
for why a short written review can still exhaust its output budget.

### Fork reviews and trust boundaries

- A maintainer with write permission applies `codex-review` on the frozen head.
  **Codex Review Request** runs without secrets, checkout, artifacts or write
  permissions. Its completion starts **Codex Targeted Review** from the default
  branch. The trusted workflow checks the source run, original/rerun actors,
  label and exact PR head before using the model key.
- Alternatively, dispatch **Codex Targeted Review** from **main**, supplying the
  PR number. Manual runs from another branch are skipped. Reapply the label or
  dispatch again after a material fix; requests are not automatically refreshed.
- Only the public `hkjarral/AVA-AI-Voice-Agent-for-Asterisk` repository and public
  PR heads are supported. A visibility change causes refusal, not transmission
  of private code. The helper reads the diff through GitHub, never checks out,
  installs, builds or executes fork content, and ignores PR titles as instructions.
- Read-only analysis and write-capable publication run in separate jobs. The
  publisher has no model key, rechecks the exact base/head, suppresses duplicate
  comments for that pair, and never posts a successful review after failure.
  A late push can still make an already-published comment historical: always
  compare the displayed SHA with the current PR head.
- Missing configuration, unavailable models, oversized diffs (180 KB), incomplete
  responses, permission errors and changed revisions fail with an Actions error.
  A failed/absent review is not approval. Review large changes manually or split
  them into coherent PRs; do not silently truncate them.

The label handoff becomes active only after both workflow files are on the default
branch. Before merge, run the helper's synthetic trust-boundary tests; after an
authorized merge, smoke-test the label route on a maintainer-approved public fork
PR and confirm the published base/head. Do not use `pull_request_target` to run
fork scripts with secrets.

References: [GitHub privileged-workflow security](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)
and [OpenAI Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create).

CodeRabbit and Codex reviews are advisory. The protected branch requires the consolidated CI gate, CodeQL, a pull request, and resolved conversations. Maintainers retain an emergency administrator bypass; force pushes and branch deletion remain blocked.

## Maintainer checklist

- Confirm the PR is linked to its issue and the changelog is current.
- Confirm test evidence matches the risk, including call IDs for telephony changes.
- Confirm the final reviews, if requested, and final CI refer to the current head SHA.
- Resolve or explicitly defer every actionable conversation before merge.
- Use squash merge so the protected branch receives one coherent commit.
