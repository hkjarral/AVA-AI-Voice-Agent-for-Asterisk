# Documentation Index

For the current patch, see the [8.0.5 release notes](releases/v8.0.5.md), [validation matrix](baselines/golden/v8.0.5-validation-matrix.md) and [upgrade guide](UPGRADE_8.md). Commands require the published tag and artifacts.

## User Documentation

- **[Upgrade to 8.0](UPGRADE_8.md)** — Existing installations, local edits and recovery limits
- **[8.0 upgrades with an AI assistant](UPGRADE_8_FOR_AI_ASSISTANTS.md)** — Plan JSON and safe operating procedure

- **[v7.7.5 Migration](MIGRATION.md#v774-to-v775)** - Credential/API compatibility, Call History recovery, provider changes and inbound routing
- **[v7.7.7 Migration](MIGRATION.md#v776-to-v777)** - Last 7.x release: first-hop and Prepare for 8.0 fixes, the Deepgram Think model default, then the 7.7.6 preparation, update prerequisites, API compatibility and call changes
- **[First Successful Call](FIRST_CALL.md)** - Wizard, PBX routing and operator confirmation
- **[A2A Agent Tool](A2A-Agent-Tool.md)** - Optional per-Agent delegation and credential handling
- **[Docker Build Checks](BUILD_TROUBLESHOOTING.md)** - Builder selection, scoped fallback and recovery
- **[Local Transcription API](OpenAI-Compatible-Transcription.md)** - Authentication, local backends, bounds and live-call priority
- **[HTTP Tool Templates](HTTP-Tool-Templates.md)** - Phase-aware validation and no-send previews
- **[Appointment Booking Providers](Appointment-booking-providers.md)** - Reviewed MCP booking and optional native adapters
- **[Integration Backups](INTEGRATION_BACKUPS.md)** - Private journal/credential snapshots and recovery limits
- **[Agents Workspace](AGENTS_EXPERIENCE_ROLLOUT.md)** - Appearance, settings and rollback
- **[Pushover](Pushover.md)** - Named notifications, multiple recipients and delivery limits
- **[In-call Summaries](In-Call-Summaries.md)** - Selected providers, privacy and transfer timing
- **[Microsoft Calendar / Teams](Microsoft-calendar-tool.md)** - Optional meetings and protected lifecycle
- **[ARI Discovery](ARI-Endpoint-Discovery.md)** - Review/stage transfer destinations without changing calls

- **[Quick Start Guide](../README.md#quick-start)** - Prerequisites and the primary setup path
- **[Installation and Upgrade Guide](INSTALLATION.md)** - Fresh setup, v8.0.5 upgrade steps, the required v7.7.7 first hop, and older-installation updater recovery
- **[Admin UI Guide](ADMIN_UI_GUIDE.md)** - Web interface for configuration and monitoring
- **[FreePBX Integration Guide](FreePBX-Integration-Guide.md)** - Dialplan and queue configuration
- **[Outbound Calling (Alpha)](OUTBOUND_CALLING.md)** - Scheduled outbound campaigns, voicemail drop, consent gate
- **[VICIdial Remote Agents (Alpha)](Vicidial-Setup.md)** - VICIdial-owned campaigns routed to mapped AAVA Agents
- **[Configuration Reference](Configuration-Reference.md)** - All settings explained
- **[WebSocket Transport](WebSocket-Transport.md)** - Opt-in Asterisk Media WebSocket setup, authenticated loopback/WSS topology, qualification, and rollback
- **[Caller Inactivity Watchdog](Configuration-Reference.md#caller-inactivity-no_input)** - 30-second inbound silence protection, per-agent overrides, and safe terminal playback (v7.3.1+)
- **[Provider Catalog Updates](Provider-Catalog-Updates.md)** - Model/voice defaults, role isolation, account prerequisites and acceptance limits
- **[Agents](AGENTS.md)** - v7.4 Agent routing, dialplan selection, and per-Agent tool access
- **[Prepare for 8.0](PREPARE_FOR_8.md)** - Seven checks, advisory backups and the supported major-upgrade path
- **[v7.7.7 Validation Matrix](baselines/golden/v7.7.7-validation-matrix.md)** - Release evidence: automated checks, the FreePBX 17 first-hop re-run, security disposition
- **[v7.7.7 Release Notes](releases/v7.7.7.md)** - The first-hop, Prepare for 8.0 and Deepgram fixes and how to update
- **[v7.7.6 Validation Matrix](baselines/golden/v7.7.6-validation-matrix.md)** - Release evidence, first-hop record and security disposition
- **[v7.7.6 Release Notes](releases/v7.7.6.md)** - Changes, known limits and publication metadata
- **[v7.7.5 Validation Matrix](baselines/golden/v7.7.5-validation-matrix.md)** - Historical release evidence and release-only waiver
- **[v7.7.4 Validation Matrix](baselines/golden/v7.7.4-validation-matrix.md)** - Historical voice/calendar/lifecycle evidence and release-only security exception
- **[v7.7.3 Validation Matrix](baselines/golden/v7.7.3-validation-matrix.md)** - Historical transfer/recording evidence and security exception
- **[v7.7.2 Validation Matrix](baselines/golden/v7.7.2-validation-matrix.md)** - Historical onboarding, media, A2A and security evidence
- **[v7.7.1 Validation Matrix](baselines/golden/v7.7.1-validation-matrix.md)** - Recovery, transcription, template/pipeline fixes and fresh scoped waiver
- **[v7.7.0 Validation Matrix](baselines/golden/v7.7.0-validation-matrix.md)** - Historical integration and operator-workflow evidence
- **[v7.6.4 Validation Matrix](baselines/golden/v7.6.4-validation-matrix.md)** - HTTP-template safety, farewell/transfer recovery and compatible Admin updates
- **[v7.6.3 Validation Matrix](baselines/golden/v7.6.3-validation-matrix.md)** - Provider recovery, Local AI/MCP, security, documentation and release qualification
- **[v7.6.2 Validation Matrix](baselines/golden/v7.6.2-validation-matrix.md)** - Gemini 3.8 Live, Microsoft booking acceptance, Call History filter parity, and Admin UI evidence
- **[v7.6.1 Validation Matrix](baselines/golden/v7.6.1-validation-matrix.md)** - Fish Audio, calendar and credential handling, transfer safety, and dependency security evidence
- **[v7.6.0 Validation Matrix](baselines/golden/v7.6.0-validation-matrix.md)** - Asterisk Media WebSocket, call metadata, support-package privacy, and legacy-transport regression evidence
- **[v7.5.6 Validation Matrix](baselines/golden/v7.5.6-validation-matrix.md)** - outbound lead context, Agent-scoped hangup markers, and configured post-call summary LLM evidence
- **[v7.5.5 Validation Matrix](baselines/golden/v7.5.5-validation-matrix.md)** - Admin UI sidebar, post-call webhook variable, and extension availability mapping evidence
- **[v7.5.4 Validation Matrix](baselines/golden/v7.5.4-validation-matrix.md)** - diagnostic privacy, ARI fault recovery, Deepgram telephony compatibility, Docker status, and updater-state evidence
- **[v7.5.3 Validation Matrix](baselines/golden/v7.5.3-validation-matrix.md)** - audio recovery, transfer safety, post-deploy calls, and known-issue evidence
- **[v7.5.2 Validation Matrix](baselines/golden/v7.5.2-validation-matrix.md)** - 16 kHz AudioSocket, G.722 provider/pipeline calls, compatibility, and deployment evidence
- **[v7.5.1 Validation Matrix](baselines/golden/v7.5.1-validation-matrix.md)** - hotfix automation, UI update, and runtime verification evidence
- **[v7.4 Validation Matrix](baselines/golden/v7.4.0-validation-matrix.md)** - Agent migration and scoped-tools release evidence
- **[Voice Selection](VOICE_SELECTION.md)** - Per-agent voices (v7.3.0+): precedence, per-provider behavior, troubleshooting
- **[Tool Calling Guide](TOOL_CALLING_GUIDE.md)** - Using telephony and business tools
- **[Calendly Booking](Calendly-calendar-tool.md)** - Connect one Calendly account, qualify appointments, and recover uncertain bookings
- **[MCP Tool Integration](MCP_INTEGRATION.md)** - stdio and YAML-configured Streamable HTTP tools; Agent scope, restart and retry boundaries
- **[Home Assistant by phone](home-assistant.md)** - Ask about one test light through Home Assistant's MCP server
- **[Troubleshooting Guide](TROUBLESHOOTING_GUIDE.md)** - Common issues and solutions
- **[Migration Guide](MIGRATION.md)** - Upgrading between major versions
- **[Operator Migration Guide](OPERATOR_MIGRATION.md)** - Contexts → Agents import, recovery, and rollback boundaries for v7.4

## Provider Setup Guides

- **[Google Live API Setup](Provider-Google-Setup.md)** - Gemini Live native-audio full-agent integration
- **[Deepgram Voice Agent Setup](Provider-Deepgram-Setup.md)** - Deepgram all-in-one provider
- **[OpenAI Realtime API Setup](Provider-OpenAI-Setup.md)** - OpenAI GA `gpt-realtime` full-agent integration
- **[ElevenLabs Agent Setup](Provider-ElevenLabs-Setup.md)** - ElevenLabs Conversational AI with premium voices
- **[xAI Grok Voice Agent Setup](Provider-Grok-Setup.md)** - Grok realtime full-agent provider (μ-law @ 8 kHz, server VAD, tools, and long-session guidance)
- **[Gnani Evon setup](Provider-Gnani-Evon-Setup.md)** - Modular chat and tool calls with the existing OpenAI-compatible adapter
- **[Telnyx AI Inference Setup](Provider-Telnyx-Setup.md)** - OpenAI-compatible LLM via Telnyx
- **[Azure Speech Service Setup](Provider-Azure-Setup.md)** - Azure STT & TTS pipeline adapters
- **[MiniMax LLM Setup](Provider-MiniMax-Setup.md)** - MiniMax M3 LLM via OpenAI-compatible API
- **[Fish Audio TTS Setup](Provider-FishAudio-Setup.md)** - Streaming PCM modular TTS with managed credentials
- **[Multi-Instance Full-Agent Providers](Multi-Instance-Full-Agent-Providers.md)** - Run multiple instances of the same provider type with isolated credentials

## Local AI & GPU Setup

- **[Fully Local Setup](LOCAL_ONLY_SETUP.md)** - Canonical guide: CPU-only, GPU, and split-server topologies
- **[Ollama Setup](OLLAMA_SETUP.md)** - Self-hosted LLM via Ollama (no API key)
- **[Local Profiles](LOCAL_PROFILES.md)** - Build profiles (local-core, local-full, local-gpu)
- **[Hardware Requirements](HARDWARE_REQUIREMENTS.md)** - Specs, GPU sizing, cloud instance types

## Operations & Production

- **[Production Deployment](PRODUCTION_DEPLOYMENT.md)** - Security, networking, and best practices
- **[Monitoring Guide](MONITORING_GUIDE.md)** - Observability and BYO Prometheus
- **[Environment Variables](ENVIRONMENT_VARIABLES.md)** - `.env` reference (secrets + wiring)
- **[Supported Platforms](SUPPORTED_PLATFORMS.md)** - Host validation targets and legacy compatibility
- **[CLI Tools Reference](CLI_TOOLS_GUIDE.md)** - Agent command-line utilities

## Developer Documentation

- **[Contributing Guide](contributing/README.md)** - Start here for development
- **[Developer Onboarding](DEVELOPER_ONBOARDING.md)** - Repo orientation, directory map, and first tasks
- **[Quick Start for Devs](contributing/quickstart.md)** - Dev environment setup
- **[Architecture Overview](contributing/architecture-quickstart.md)** - System design (10-minute read)
- **[Architecture Deep Dive](contributing/architecture-deep-dive.md)** - Complete technical architecture
- **[Common Pitfalls](contributing/COMMON_PITFALLS.md)** - Real issues and solutions
- **[Milestones](contributing/milestones/)** - Development history and major features

## Project Information

- **[Roadmap](ROADMAP.md)** - What's next and how to contribute
- **[Milestone History](MILESTONE_HISTORY.md)** - Completed milestones 1-24
- **[Release Checklist](RELEASE_CHECKLIST.md)** - Manual golden-baseline gate
- **[Changelog](../CHANGELOG.md)** - Version history and release notes
- **[Security](../SECURITY.md)** - Security policy and vulnerability reporting
- **[Contributing Guidelines](../CONTRIBUTING.md)** - Git workflow and PR process
- **[Code of Conduct](../CODE_OF_CONDUCT.md)** - Community standards
- **[Governance](../GOVERNANCE.md)** - Decision-making and feature proposals

---

**New to the project?** Start with the [Quick Start Guide](../README.md), then [Installation](INSTALLATION.md), then [FreePBX Integration](FreePBX-Integration-Guide.md).
