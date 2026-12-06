# Contributing to Asterisk AI Voice Agent

Thank you for your interest in contributing! All contributions are welcome — code, documentation, bug reports, tests, ideas, and feedback.

By participating, you agree to our [Code of Conduct](CODE_OF_CONDUCT.md).

## Why Contribute?

**You can start without coding or Git experience.** Your AI coding assistant can
help you understand the project, make changes, and prepare a contribution; tests
and review establish readiness.

- **You know telephony better than most developers** — your Asterisk experience is rare and valuable
- **Get help with code and Git** — describe your goal to a repository-aware AI assistant and work through the relevant steps
- **Validate on your deployment** — use your server with an agreed test/restart window, build a lab, or request live validation from a willing community tester
- **One file to get your AI up to speed** — load [AVA.mdc](AVA.mdc) into your assistant; it carries the project map, guardrails, and workflow
- **Get recognized** — your name in our Contributors list, release notes, and Discord
- **Shape YOUR tool** — contribute features YOU actually need in your day-to-day operations

**New to open source?** Start with [Developer Onboarding](docs/DEVELOPER_ONBOARDING.md) and the [Quick Start Guide](docs/contributing/quickstart.md), and ask in [Discord](https://discord.gg/ysg8fphxUe) #contributing — we're happy to walk you through your first PR.

## AVA Bot

We currently accept outside contributions to AVA Core and its documentation. Maintainers develop the separately licensed `ava_bot/` directory, including channels in `ava_bot/channels/` and the agent lane in `ava_bot/harness/`. Both modules ship in the one optional AVA Bot service under Elastic License 2.0; Core remains MIT. Outside contributions to that directory are currently closed. Please open a discussion if you would like to contribute a channel.

## What We're Looking For

| Contribution Type | Examples | Good Starting Point? |
|-------------------|----------|---------------------|
| **Documentation** | Fix typos, improve guides, add examples | Yes |
| **Tests** | Add unit tests, increase coverage (currently ~28%) | Yes |
| **Bug fixes** | Fix reported issues | Yes |
| **Tools** | New telephony or business tools (SMS, calendar, etc.) | Intermediate |
| **Providers** | New STT/LLM/TTS pipeline adapters (Azure, Claude, etc.) | Intermediate |
| **Admin UI** | Frontend features, accessibility, UX improvements | Intermediate |
| **CLI** | New commands, help text improvements | Intermediate |
| **CI/CD** | Workflow improvements, automated checks | Intermediate |

## Finding Work

- **Good first issues**: [GitHub Issues labeled `good first issue`](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues?q=label%3A%22good+first+issue%22)
- **Help wanted**: [GitHub Issues labeled `help wanted`](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues?q=label%3A%22help+wanted%22)
- **Roadmap**: See [docs/ROADMAP.md](docs/ROADMAP.md) for planned milestones with difficulty levels
- **Discord**: Join [our server](https://discord.gg/ysg8fphxUe) and ask in #contributing

### A note on `good first issue` tickets

These are reserved for contributors making their first PR to AVA. If you've already had a PR merged — thank you — please pick up an issue without the `good first issue` label next time. This keeps the onboarding lane clear for people making their first contribution.

## Getting Started

**New to the project?** Start here:

1. **[Developer Onboarding](docs/DEVELOPER_ONBOARDING.md)** - Project overview, directory map, first tasks
2. **[Quick Start Guide](docs/contributing/quickstart.md)** - Set up your dev environment (15 min)
3. **[Architecture Overview](docs/contributing/architecture-quickstart.md)** - Understand the system (10 min)
4. **[Common Pitfalls](docs/contributing/COMMON_PITFALLS.md)** - Avoid these mistakes

**For complete developer documentation**, see [docs/contributing/](docs/contributing/README.md).

## Branches and Workflow

Start contributions from current upstream `main`.

Recommended flow:

1. Fork the repository and create a feature branch from the latest `main` — **one branch per PR** (never stack multiple PRs on the same branch; each PR should contain only its own commits)
2. Make your changes in small, focused commits
3. Open a Pull Request (PR) against `main`
4. Include a clear description and testing notes
5. A maintainer will review, run CI/manual checks, and merge

Validate golden baselines on the exact release candidate from `main` before
tagging that commit. Follow the [release checklist](docs/RELEASE_CHECKLIST.md).

## Development Setup

### Option A: AI-Assisted Setup (Recommended for Operators)

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
```

Then open the folder in your AI coding assistant, reference [AVA.mdc](AVA.mdc),
and describe your goal. Ask it to read the applicable `AGENTS.md` and any existing
`CLAUDE.md`, inspect the checkout, and establish access to your actual deployment.
Follow the [beginner quickstart](docs/contributing/quickstart.md) for forks/branches,
IDE loading, and options without a PBX, and the
[development workflow](docs/contributing/ai-assisted-workflow.md) for SSH, deployment,
browser/call verification, and merge readiness. For call problems, use the
[diagnostic playbook](docs/contributing/debugging-guide.md); logging changes are
user-controlled and raw evidence stays private.

### Option B: Traditional Setup (For Developers)

```bash
git clone https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
./install.sh   # fresh installation only; inspect existing deployments first
```

For Local/Hybrid profiles, run `make model-setup` when prompted to download models.

## Code Style & Quality

- Use Python 3.11 for the Core Engine requirements and local tests.
  The CPU and CUDA Local AI images also package Python 3.11.
- Prefer small, composable functions and clear error handling.
- Add or update documentation where behavior changes.
- See [code-style.md](docs/contributing/code-style.md) for details.

## Tests & Verification

```bash
# Run Python tests
pytest tests/ -v

# Verify health
curl http://127.0.0.1:15000/health

# Full diagnostics
agent check
```

See [testing-guide.md](docs/contributing/testing-guide.md) for more detail.

## Commit Messages

- Use clear, descriptive messages (Conventional Commits encouraged but not required)
- Reference related issues where applicable (e.g., `Fixes #123`)

## Proposing Features

For new features or significant changes:

1. Open a [GitHub Discussion](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/discussions) in "Ideas"
2. If accepted, create a milestone spec using the [template](docs/contributing/milestones/TEMPLATE.md)
3. Submit as a Draft PR for review

See [GOVERNANCE.md](GOVERNANCE.md) for the full decision-making process.

## Review Expectations

- Follow the [PR and CI workflow](docs/contributing/PULL_REQUEST_WORKFLOW.md): coherent draft, completed validation/docs, frozen final head, and one final review cycle with cohesive fixes.
- If live testing is unavailable, a coherent draft may request it explicitly; required live evidence remains a readiness condition.
- PRs are typically reviewed within a few days
- The maintainer may request changes or suggest a different approach
- CI must pass before merge
- Documentation updates are expected for behavior changes

## Reporting Issues

Use [GitHub Issues](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues) with:
- Steps to reproduce
- Relevant logs (`agent check`, `agent rca`)
- Environment details (OS, Docker version, Asterisk version)
- Redacted config if relevant

## Issue Labels

We use labels to categorize issues:

| Label | Description |
|-------|-------------|
| `good first issue` | Good for newcomers — [first-PR policy](#a-note-on-good-first-issue-tickets) |
| `help wanted` | Extra attention needed |
| `difficulty: beginner` | No Asterisk experience needed |
| `difficulty: intermediate` | Some domain knowledge needed |
| `difficulty: advanced` | Deep telephony/provider knowledge |
| `area: docs` | Documentation |
| `area: admin-ui` | Admin UI (React/TypeScript) |
| `area: engine` | Core Python engine |
| `area: cli` | Go CLI tool |
| `area: providers` | Provider integrations |
| `area: tools` | Tool calling system |
| `area: local-ai` | Local AI server |

## File Naming Conventions

- Operator-facing docs: `UPPER_SNAKE.md` (e.g., `ADMIN_UI_GUIDE.md`)
- Reference/setup docs: `Title-Case-Hyphens.md` (e.g., `Provider-Azure-Setup.md`)
- Don't rename existing files (breaks external links)

---

Thanks again for helping improve the project!
