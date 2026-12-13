## Summary

Describe the changes in this PR. What problem does it solve or what feature does it add?

## Related Issue(s)

- GitHub issue(s): <!-- e.g. #123; write "closes #123" to auto-close on merge -->

## Implementation Notes

- Key files touched (code/config/docs):
  - 
- High-level design decisions:
  - 

If you used an AI coding assistant primed with `AVA.mdc` (the project's AI-assistant context file) to plan this work, summarize the agreed plan briefly.

For changes to state or external effects, which existing component owns them?
What fails safely if setup, retry or cleanup is interrupted?

## Testing

List the tests and checks you performed:

- [ ] Unit tests (specify commands)
- [ ] Integration / manual tests
- [ ] `agent check`
- [ ] `agent rca`
- [ ] `./scripts/rca_collect.sh` (if applicable)

For telephony changes, include:

- Sanitized evidence references (keep raw call IDs and logs private):
  - 
- Providers/pipelines involved:
  - 
- Brief call behavior summary (any issues, notable findings):
  - 

## Review Checkpoints

- [ ] Draft opened after a coherent vertical slice was ready to review
- [ ] Review fixes were pushed as a cohesive batch
- [ ] Final head is frozen, the PR is ready, and the final CI gate has passed
- [ ] `@coderabbitai full review` completed on the frozen head
- [ ] Optional `codex-review` label/manual workflow completed on the frozen head, if requested
- [ ] All actionable conversations are resolved

See the [pull-request workflow](../docs/contributing/PULL_REQUEST_WORKFLOW.md) for the expected review and CI sequence.

## Documentation

Which docs were updated (if any)?

- [ ] `docs/contributing/architecture-deep-dive.md`
- [ ] `docs/ROADMAP.md` / `docs/milestones/*`
- [ ] `docs/TOOL_CALLING_GUIDE.md`
- [ ] Provider/tool-specific docs
- [ ] `docs/DEVELOPER_ONBOARDING.md` / other onboarding content
- [ ] `CHANGELOG.md`

If no docs were needed, explain why.
