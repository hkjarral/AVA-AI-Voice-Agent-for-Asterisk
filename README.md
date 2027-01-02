<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner_dark_mode.png?v=9">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner_light_mode.png?v=9">
  <img alt="AVA Core — AI Voice Agent for Asterisk" src="assets/banner_light_mode.png?v=9" width="100%">
</picture>

[![Version](https://img.shields.io/badge/version-8.0.5-blue.svg)](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases)
[![CI](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/actions/workflows/ci.yml)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Discord](https://dcbadge.limes.pink/api/server/ysg8fphxUe?style=plastic)](https://discord.gg/ysg8fphxUe)

</div>

AVA Core is an open-source AI voice agent for Asterisk and FreePBX. Build phone
agents using realtime voice providers or modular speech-to-text, language-model,
and text-to-speech pipelines, managed through a self-hosted Admin UI.

AVA 8.0.5 queues overlapping modular replies, limits live transcription retries and adds optional Google Live language hints. From 8.0.0 through 8.0.4, follow the [patch upgrade steps](docs/MIGRATION.md#v800-to-v805). From 7.x, reach **v7.7.7** first and follow the [8.0 upgrade guide](docs/UPGRADE_8.md).
Use the published `v8.0.5` tag only after its artifacts are available. See the
[release notes](docs/releases/v8.0.5.md) and [validation matrix](docs/baselines/golden/v8.0.5-validation-matrix.md) for actual qualification and known limits.

> **Managing multiple PBXs or customer installations?** [Explore AVA Operator](https://operator.agent6789.com/?utm_source=github&utm_medium=readme&utm_campaign=ava_operator_preview&utm_content=core_readme) — the commercial multi-installation management layer built around AVA Core, currently available as an early-access preview. AVA Core remains MIT-licensed, free, and fully functional on its own.

<a id="-table-of-contents"></a>

[Quick Start](#quick-start) · [Capabilities](#capabilities) · [Demo](#demo) ·
[Documentation](#documentation) · [Contributing](#contributing) · [Community](#community-and-support)

<a id="-quick-start"></a>
<a id="-requirements"></a>

## Quick Start

For a fresh installation, use a Linux x86_64 host with Docker Compose v2 and an
Asterisk 18+ / FreePBX system with ARI enabled. Web updates and rollback require
Docker 23 or later. On older Docker, use the guarded host CLI only when
`agent update-preflight` passes. Cloud configurations start with
2 CPU cores and 4 GB RAM; local inference needs additional resources. Check
[supported platforms](docs/SUPPORTED_PLATFORMS.md) and
[transport compatibility](docs/Transport-Mode-Compatibility.md) first; some
transports require newer Asterisk versions or additional modules.

**Already running AVA?** Follow the
[v8.0.5 upgrade guide](docs/INSTALLATION.md#upgrade-to-v805-existing-checkout)
instead of cloning another installation. Coming from 7.x? Update to 7.7.7 first, then run [Prepare for 8.0](docs/PREPARE_FOR_8.md).

On the AVA host:

Use the commands below once v8.0.5 appears in GitHub Releases. Until then, use
the guide from the latest published release. v7.7.1 and earlier checkouts use
the [older-checkout recovery](docs/CLI_TOOLS_GUIDE.md#standalone-compose-and-older-helpers).

```bash
git clone --branch v8.0.5 https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk.git
cd AVA-AI-Voice-Agent-for-Asterisk
sudo ./preflight.sh --apply-fixes
./install.sh --ui
```

Review preflight's findings before continuing. The installer rechecks Docker
build readiness as your current user, prepares `.env`, and builds/starts only the
Admin UI. It selects Compose automatically and handles the scoped
`network.host` entitlement retry. Builds use the active Docker context's built-in
builder unless you explicitly set `BUILDX_BUILDER`. No preliminary `docker pull`
or custom insecure builder is required. See [build troubleshooting](docs/BUILD_TROUBLESHOOTING.md).

Open `http://<server-ip>:3003`. Retrieve the one-time admin password:

```bash
docker logs admin_ui | grep -i password
```

Sign in as **admin** and change the password at first login. **Restrict port 3003 to trusted access** using
a firewall, VPN, or an authenticated TLS reverse proxy; do not expose plain HTTP
admin access to the public internet.

Complete the Setup Wizard, then follow [First successful call](docs/FIRST_CALL.md)
for engine readiness, the generated dialplan, FreePBX/plain-Asterisk routing, and
a verified two-way conversation. Saving settings alone does not complete setup.
The guide also covers CLI/manual installation, permissions, and recovery;
[local AI setup](docs/LOCAL_ONLY_SETUP.md) covers CPU/GPU configurations.

### OpenAI-compatible transcription

The Admin API can expose local STT through authenticated OpenAI-compatible
endpoints, without cloud fallback or a transcription UI. See the
[transcription guide](docs/OpenAI-Compatible-Transcription.md) for setup,
supported backends, limits and live-call priority.

<a id="-features"></a>
<a id="-why-asterisk-ai-voice-agent"></a>
<a id="-ai-powered-actions"></a>
<a id="-admin-ui"></a>

## Capabilities

- **Realtime or modular voice:** use a full voice-agent provider, or select
  separate STT, LLM, and TTS backends.
- **Self-hosted management:** configure providers and Agents, inspect Call
  History, filter/export records, and manage updates through the Admin UI.
- **Telephony tools:** transfers, extension availability, voicemail, and hangup
  controls integrated with Asterisk.
- **Business integrations:** Google/Microsoft calendars, opt-in Teams meetings,
  Calendly booking, Pushover, email, HTTP summaries, MCP, and optional
  [A2A delegation](docs/A2A-Agent-Tool.md) with per-Agent access controls.
- **Cloud, hybrid, or local operation:** choose where audio and model inference
  run. Hybrid deployments still send the configured inputs to cloud services.
- **Operational diagnostics:** CLI health checks, sanitized support packages,
  metrics, and documented upgrade/recovery paths.

### Providers and deployment modes

| Mode | Options | Setup |
| --- | --- | --- |
| Realtime voice agents | Deepgram, OpenAI Realtime, Google Live/Vertex, ElevenLabs, xAI Grok | [Provider guides](docs/README.md#provider-setup-guides) |
| Modular pipelines | Mix supported STT, LLM and TTS adapters, including OpenAI-compatible endpoints | [Pipeline configuration](docs/Configuration-Reference.md#pipeline-configurations) |
| Local or hybrid | Local speech and/or LLM inference, optional GPU acceleration and remote local-model servers | [Local setup](docs/LOCAL_ONLY_SETUP.md) |

Model availability, tools, latency, and transport support vary by configuration.
Use the [compatibility matrix](docs/Transport-Mode-Compatibility.md) and
[release validation evidence](docs/baselines/golden/v8.0.5-validation-matrix.md)
rather than assuming every provider/transport combination is qualified.

AudioSocket and ExternalMedia RTP are configuration-dependent; Media WebSocket
is opt-in and has additional Asterisk requirements. See the
[WebSocket guide](docs/WebSocket-Transport.md).
[Outbound campaigns](docs/OUTBOUND_CALLING.md) and
[VICIdial integration](docs/Vicidial-Setup.md) remain alpha;
[FreeSWITCH setup](docs/FS-PBX-Setup-Instructions.md) is community-maintained.

<a id="-demo"></a>

## Demo

[![AVA 8.0 overview](https://img.youtube.com/vi/58RrhXvWLBo/hqdefault.jpg)](https://youtu.be/58RrhXvWLBo "AVA 8.0 Overview: Named Users, AVA Bot, Knowledge and Updates")

[AVA 8.0 overview](https://youtu.be/58RrhXvWLBo) (7 min: Users & Roles, AVA Bot, Ask AVA, live transcript, Knowledge, Updates) ·
[v6.1 deep dive](https://youtu.be/fDZ_yMNenJc)

[Demo homepage](https://demo.agent6789.com) ·
[Setup videos](https://www.youtube.com/@Jugaarooo)

Try the US demo lines and follow the current voice menu:

- **Standard voice:** (925) 736-6718
- **HD voice:** (909) 788-2282

HD voice requires a G.722-capable carrier/device path and the opt-in
`wideband_pcm_16k` Audio Profile; other calls fall back to standard telephony
audio. The 8.0 overview is a quick tour of the release; the v6.1 deep dive
predates the current UI and model list.

<a id="-documentation"></a>
<a id="-agent-cli-tools"></a>
<a id="-advanced-setup-cli"></a>
<a id="-configuration"></a>
<a id="-project-architecture"></a>

## Documentation

Upgrading an existing installation? Start with [the 8.0 upgrade guide](docs/UPGRADE_8.md), including the v7.7.7 starting release and historical recovery limits.

| I want to… | Start here |
| --- | --- |
| Install, upgrade, or recover | [Installation](docs/INSTALLATION.md) · [Migration notes](docs/MIGRATION.md) |
| Connect my PBX | [FreePBX guide](docs/FreePBX-Integration-Guide.md) · [Transport matrix](docs/Transport-Mode-Compatibility.md) |
| Configure providers and Agents | [Admin UI](docs/ADMIN_UI_GUIDE.md) · [Agents](docs/AGENTS.md) · [Configuration](docs/Configuration-Reference.md) |
| Add actions and integrations | [Tools](docs/TOOL_CALLING_GUIDE.md) · [MCP](docs/MCP_INTEGRATION.md) |
| Operate and troubleshoot | [CLI](docs/CLI_TOOLS_GUIDE.md) · [Troubleshooting](docs/TROUBLESHOOTING_GUIDE.md) · [Monitoring](docs/MONITORING_GUIDE.md) |
| Understand or extend the code | [Architecture](docs/contributing/architecture-quickstart.md) · [Developer guides](docs/contributing/README.md) |

The core services are `ai_engine` and `admin_ui`; `local_ai_server` and
`updater` are optional. Run only the services required by your deployment.

[All documentation](docs/README.md) · [Roadmap](docs/ROADMAP.md) ·
[Security policy](SECURITY.md) ·
[Ask DeepWiki](https://deepwiki.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk)

<a id="-whats-new"></a>

### v8.0.5 highlights

- Modular replies wait for the previous speaker. A caller interruption retires queued speech.
- Live Faster-Whisper limits retries to one. Google Live supports optional [caller language hints](docs/Provider-Google-Setup.md#caller-transcription-language-hints).
- [Caller verification](docs/Caller-Verification.md) adds permission checks. Live PIN enrollment and caller memory remain unavailable.
- Administrators can use the read-only API reference when documentation is enabled.

### v8.0.4 highlights

- On modular calls with `tools.keypad_input.enabled: true`, each accepted key resets the inactivity timer. Keypad input is off by default.
- Admin preserves hidden MCP settings for an unchanged command and keeps revoked permissions off. Reload old Admin tabs before editing.
- Local AI uses a matched Transformers and Hugging Face Hub pair. Rebuild with your original backend options.
- See the [release notes](docs/releases/v8.0.4.md) for security changes and test coverage.

### v8.0.3 highlights

- Keep talking after interrupting an agent. Overlapping turns have separate tool results, and malformed tool requests cannot become empty hangup calls.
- Select Gemini Live 1 or Deepgram’s managed Luna and Terra models without changing existing defaults.
- See the installed Admin build, checkout and updater status separately. Check local pipeline readiness and recover from Faster-Whisper GPU allocation failures on CPU.
- Rebuild Admin and the updater for the Docker plugin security fixes. See the [release notes](docs/releases/v8.0.3.md).

### v8.0.2 highlights

- Try Gemini 4 Live fast mode with a Google Developer API key. Saved providers keep their models.
- New OpenAI wizard entries use GPT-Realtime-2.1 and GPT-6 Luna. Native summaries and CLI diagnosis use GPT-6 Luna.
- Streamed speech and call history filter hidden model text. A retry gets its own playback queue.
- The vault tolerates a device change when identity checks pass. Repeat backups can recognize verified remapped volumes. See the [recovery limits](docs/BACKUP_8.md).

### v8.0.1 highlights

- The host CLI recognizes the installer’s Asterisk group. Web update checks avoid a false 64 MiB reading on lxcfs.
- Calls keep their own streaming audio state and tool configuration across follow-ups.
- Admin uses PyJWT and locally bundled editor assets. Review the [release notes](docs/releases/v8.0.1.md) before rebuilding.

### v8.0.0 highlights

- Named administrators, explicit Agent text ownership and a refreshed operator interface.
- Knowledge tools and optional AVA Bot, separately licensed under Elastic License 2.0 and never automatically enabled.
- Supported upgrade from 7.7.7 with current preparation and forward-only data migration.
- See [8.0.0 release notes](docs/releases/v8.0.0.md) for security disposition and honest smoke/live qualification limits.

### v7.7.7 highlights

- Last 7.x release; replaces 7.7.6 as the stepping stone to AVA 8.0.
- Fixes the 7.7.6 Updates page, which crashed after **Check updates** on servers whose storage check reported no warnings and took Prepare for 8.0 down with it.
- First hop from 7.7.5 on servers with the containerd image store (Docker 28+, FreePBX 17): the 7.7.x target is accepted with a warning instead of a refusal, the refusal text and storage guides are followable, and a completed command-line update no longer leaves `update.lock` behind.
- Prepare for 8.0 gives its server observation a realistic budget, so Agents and settings, active calls and backup are observed on slower hosts.
- Deepgram Voice Agent: new configurations default to the `gpt-4o-mini` Think model, which works with function tools; existing settings are unchanged.
- `agent setup` leaves quoted `.env` values it did not change intact and applies the audio transport and port you choose; Call History transcript search finds non-English text (contributed by Abhishek Sharma).

### v7.7.6 highlights

- Prepare for 8.0 on Updates, with seven checks and advisory backup verification.
- Matching `agent prepare-8` checks and guarded major updates with current preparation.
- Update-only preflight and ownership recovery, with the 7.x Compose layout retained.
- Google greeting, OpenAI Semantic VAD/noise reduction and Local AI speech improvements.

7.7.6 was published on 2026-12-05 after 14 validated live calls; its validation
matrix records what was and was not run.

See the [changelog](CHANGELOG.md) for detailed changes and contributor credit,
[GitHub Releases](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases)
for artifacts, and [migration notes](docs/MIGRATION.md#v776-to-v777) before upgrading.
Earlier release notes remain in the changelog and versioned repository history.

<a id="-contributing"></a>

## Contributing

Code, documentation, tests, bug reports, and real-world validation are welcome.
Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the
[developer quickstart](docs/contributing/quickstart.md).
Include reproducible evidence and follow the
[PR review workflow](docs/contributing/PULL_REQUEST_WORKFLOW.md).
Documentation and many automated tests do not require a PBX.

If you use an AI coding assistant, [AVA.mdc](AVA.mdc) provides optional project
context. All contributions still require appropriate testing and review.

## Contributors

<table>
<tr>
<td width="20%" align="center" valign="top" title="hkjarral · Architecture, Code"><a href="https://github.com/hkjarral"><img src="https://github.com/hkjarral.png" width="40" alt="hkjarral"><br><sub><b>hkjarral</b></sub></a><br><sub>Architecture</sub></td>
<td width="20%" align="center" valign="top" title="Abhishek · Telnyx LLM Provider"><a href="https://github.com/a692570"><img src="https://github.com/a692570.png" width="40" alt="a692570"><br><sub><b>Abhishek</b></sub></a><br><sub>Telnyx LLM</sub></td>
<td width="20%" align="center" valign="top" title="turgutguvercin · NumPy Resampler"><a href="https://github.com/turgutguvercin"><img src="https://github.com/turgutguvercin.png" width="40" alt="turgutguvercin"><br><sub><b>turgutguvercin</b></sub></a><br><sub>Resampling</sub></td>
<td width="20%" align="center" valign="top" title="Scarjit · Code"><a href="https://github.com/Scarjit"><img src="https://github.com/Scarjit.png" width="40" alt="Scarjit"><br><sub><b>Scarjit</b></sub></a><br><sub>Core code</sub></td>
<td width="20%" align="center" valign="top" title="egorky · Azure STT/TTS Provider"><a href="https://github.com/egorky"><img src="https://github.com/egorky.png" width="40" alt="egorky"><br><sub><b>egorky</b></sub></a><br><sub>Azure speech</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="alemstrom · Docs — PBX Setup"><a href="https://github.com/alemstrom"><img src="https://github.com/alemstrom.png" width="40" alt="alemstrom"><br><sub><b>alemstrom</b></sub></a><br><sub>PBX setup</sub></td>
<td width="20%" align="center" valign="top" title="gcsuri · Code — Google Calendar"><a href="https://github.com/gcsuri"><img src="https://github.com/gcsuri.png" width="40" alt="gcsuri"><br><sub><b>gcsuri</b></sub></a><br><sub>Calendar</sub></td>
<td width="20%" align="center" valign="top" title="octo-patch · MiniMax LLM Provider"><a href="https://github.com/octo-patch"><img src="https://github.com/octo-patch.png" width="40" alt="octo-patch"><br><sub><b>octo-patch</b></sub></a><br><sub>MiniMax LLM</sub></td>
<td width="20%" align="center" valign="top" title="neilruaro-camb · CAMB AI TTS Provider"><a href="https://github.com/neilruaro-camb"><img src="https://github.com/neilruaro-camb.png" width="40" alt="neilruaro-camb"><br><sub><b>neilruaro-camb</b></sub></a><br><sub>CAMB AI</sub></td>
<td width="20%" align="center" valign="top" title="Ai-chan-0411 · Transcript Search, Health Badges"><a href="https://github.com/Ai-chan-0411"><img src="https://github.com/Ai-chan-0411.png" width="40" alt="Ai-chan-0411"><br><sub><b>Ai-chan-0411</b></sub></a><br><sub>Call history</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="exaland · Outbound .ULAW Compatibility"><a href="https://github.com/exaland"><img src="https://github.com/exaland.png" width="40" alt="exaland"><br><sub><b>exaland</b></sub></a><br><sub>Audio formats</sub></td>
<td width="20%" align="center" valign="top" title="YosefAdPro · Agents API/OpenAPI"><a href="https://github.com/YosefAdPro"><img src="https://github.com/YosefAdPro.png" width="40" alt="YosefAdPro"><br><sub><b>YosefAdPro</b></sub></a><br><sub>Agents API</sub></td>
<td width="20%" align="center" valign="top" title="Chris Wilson · Transfers, AudioSocket, Calendar, Admin UI"><a href="https://github.com/cswilsnetex"><img src="https://github.com/cswilsnetex.png" width="40" alt="cswilsnetex"><br><sub><b>Chris Wilson</b></sub></a><br><sub>Call transfers</sub></td>
<td width="20%" align="center" valign="top" title="Rea-PC08 · Fish Audio TTS, Call History Filters"><a href="https://github.com/Rea-PC08"><img src="https://github.com/Rea-PC08.png" width="40" alt="Rea-PC08"><br><sub><b>Rea-PC08</b></sub></a><br><sub>Fish Audio</sub></td>
<td width="20%" align="center" valign="top" title="Arnav Patil · Admin UI Accessibility, Numeric Alignment, Empty States"><a href="https://github.com/arnavp27"><img src="https://github.com/arnavp27.png" width="40" alt="arnavp27"><br><sub><b>Arnav Patil</b></sub></a><br><sub>Accessibility</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="Alce · OpenAI Streaming Timeouts"><a href="https://github.com/alceops"><img src="https://github.com/alceops.png" width="40" alt="alceops"><br><sub><b>Alce</b></sub></a><br><sub>OpenAI streaming</sub></td>
<td width="20%" align="center" valign="top" title="Joey Roth · OpenAI Tool-call Tests"><a href="https://github.com/Genmin"><img src="https://github.com/Genmin.png" width="40" alt="Genmin"><br><sub><b>Joey Roth</b></sub></a><br><sub>Tool tests</sub></td>
<td width="20%" align="center" valign="top" title="Ivan Garcia · Azure STT/TTS, OpenAI GA Tools"><a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/commit/3053c616"><img src="https://img.shields.io/badge/contributor-Ivan%20Garcia-blue" width="118" alt="Ivan Garcia contributor badge"><br><sub><b>Ivan Garcia</b></sub></a><br><sub>Azure &amp; OpenAI</sub></td>
<td width="20%" align="center" valign="top" title="alexcastgonz · OpenAI Pipeline Tools and Model Compatibility, Google/Ollama, CLI, Repeat Backups"><a href="https://github.com/pcbeingused33"><img src="https://github.com/pcbeingused33.png" width="40" alt="pcbeingused33"><br><sub><b>alexcastgonz</b></sub></a><br><sub>Tools &amp; backups</sub></td>
<td width="20%" align="center" valign="top" title="lucamancusodev · Transfer Reports, Notification Requirements"><a href="https://github.com/lucamancusodev"><img src="https://github.com/lucamancusodev.png" width="40" alt="lucamancusodev"><br><sub><b>lucamancusodev</b></sub></a><br><sub>Transfer reports</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="pi0n00r · Local AI, Transcription, MCP, A2A"><a href="https://github.com/pi0n00r"><img src="https://github.com/pi0n00r.png" width="40" alt="pi0n00r"><br><sub><b>pi0n00r</b></sub></a><br><sub>Local AI &amp; MCP</sub></td>
<td width="20%" align="center" valign="top" title="MVECoder · Grok, Fax and Lifecycle Reports"><a href="https://github.com/MVECoder"><img src="https://github.com/MVECoder.png" width="40" alt="MVECoder"><br><sub><b>MVECoder</b></sub></a><br><sub>Call reports</sub></td>
<td width="20%" align="center" valign="top" title="NC · Local AI Environment Parser"><a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/commit/06f039dcf293128fa55478cb4bbd584fadf8f131"><img src="https://img.shields.io/badge/contributor-NC-blue" width="118" alt="NC contributor badge"><br><sub><b>NC</b></sub></a><br><sub>Local config</sub></td>
<td width="20%" align="center" valign="top" title="Michael (theluckystrike) · Farewell Hangup Fix"><a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/commit/9576c996f05c452a486cce1ad3e6b0f80f2e3496"><img src="https://img.shields.io/badge/contributor-theluckystrike-blue" width="118" alt="theluckystrike contributor badge"><br><sub><b>Michael (theluckystrike)</b></sub></a><br><sub>Farewell fix</sub></td>
<td width="20%" align="center" valign="top" title="Kevin Rossen · HTTP Template Security"><a href="https://github.com/kevinrossen"><img src="https://github.com/kevinrossen.png" width="40" alt="kevinrossen"><br><sub><b>Kevin Rossen</b></sub></a><br><sub>HTTP security</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="Kai (abaichuan1017) · Local Pipeline Diagnostics Docs"><a href="https://github.com/abaichuan1017"><img src="https://github.com/abaichuan1017.png" width="40" alt="abaichuan1017"><br><sub><b>Kai (abaichuan1017)</b></sub></a><br><sub>Pipeline docs</sub></td>
<td width="20%" align="center" valign="top" title="Andrew-Engelbrecht · Inactivity Fallback Proposal and Upgrade Report"><a href="https://github.com/Andrew-Engelbrecht"><img src="https://github.com/Andrew-Engelbrecht.png" width="40" alt="Andrew-Engelbrecht"><br><sub><b>Andrew-Engelbrecht</b></sub></a><br><sub>Inactivity proposal</sub></td>
<td width="20%" align="center" valign="top" title="jjaroztegi · Media Reports and Reproduction"><a href="https://github.com/jjaroztegi"><img src="https://github.com/jjaroztegi.png" width="40" alt="jjaroztegi"><br><sub><b>jjaroztegi</b></sub></a><br><sub>Media reports</sub></td>
<td width="20%" align="center" valign="top" title="ibewackofreak · Docker Bootstrap Report"><a href="https://github.com/ibewackofreak"><img src="https://github.com/ibewackofreak.png" width="40" alt="ibewackofreak"><br><sub><b>ibewackofreak</b></sub></a><br><sub>Docker report</sub></td>
<td width="20%" align="center" valign="top" title="lucivan212 · Recording Access Proposal"><a href="https://github.com/lucivan212"><img src="https://github.com/lucivan212.png" width="40" alt="lucivan212"><br><sub><b>lucivan212</b></sub></a><br><sub>Recording proposal</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="comedianhhh · SenseVoice STT"><a href="https://github.com/comedianhhh"><img src="https://github.com/comedianhhh.png" width="40" alt="comedianhhh"><br><sub><b>comedianhhh</b></sub></a><br><sub>SenseVoice</sub></td>
<td width="20%" align="center" valign="top" title="LauraGPT · SenseVoice Proposal"><a href="https://github.com/LauraGPT"><img src="https://github.com/LauraGPT.png" width="40" alt="LauraGPT"><br><sub><b>LauraGPT</b></sub></a><br><sub>STT proposal</sub></td>
<td width="20%" align="center" valign="top" title="olliemaller · Local AI Audio, Kokoro GPU, Vault and Speech Filtering, Pipeline Barge-In, Queued Replies, Pipeline Status, Whisper Recovery and Live Retries, Home Assistant, Caller Verification and Keypad"><a href="https://github.com/olliemaller"><img src="https://github.com/olliemaller.png" width="40" alt="olliemaller"><br><sub><b>olliemaller</b></sub></a><br><sub>Audio &amp; verification</sub></td>
<td width="20%" align="center" valign="top" title="Max-SVC · Completion Destinations Proposal"><a href="https://github.com/Max-SVC"><img src="https://github.com/Max-SVC.png" width="40" alt="Max-SVC"><br><sub><b>Max-SVC</b></sub></a><br><sub>Routing proposal</sub></td>
<td width="20%" align="center" valign="top" title="mgmarino54-afk · Semantic VAD Proposal"><a href="https://github.com/mgmarino54-afk"><img src="https://github.com/mgmarino54-afk.png" width="40" alt="mgmarino54-afk"><br><sub><b>mgmarino54-afk</b></sub></a><br><sub>VAD proposal</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="stickytick · Google Live MCP Schema Report"><a href="https://github.com/stickytick"><img src="https://github.com/stickytick.png" width="40" alt="stickytick"><br><sub><b>stickytick</b></sub></a><br><sub>MCP report</sub></td>
<td width="20%" align="center" valign="top" title="Abhishek Sharma · Transcript Search, Setup Transport, .env Quoting"><a href="https://github.com/abhisheksharma001"><img src="https://github.com/abhisheksharma001.png" width="40" alt="abhisheksharma001"><br><sub><b>Abhishek Sharma</b></sub></a><br><sub>Transcript search</sub></td>
<td width="20%" align="center" valign="top" title="Anand Biju · OpenAI Webhook Summaries"><a href="https://github.com/Anandb71"><img src="https://github.com/Anandb71.png" width="40" alt="Anandb71"><br><sub><b>Anand Biju</b></sub></a><br><sub>Webhook summaries</sub></td>
<td width="20%" align="center" valign="top" title="phloya · Gemini 4 Live Report"><a href="https://github.com/phloya"><img src="https://github.com/phloya.png" width="40" alt="phloya"><br><sub><b>phloya</b></sub></a><br><sub>Gemini report</sub></td>
<td width="20%" align="center" valign="top" title="mohamed-younis-eg · Docker Upgrade Diagnosis"><a href="https://github.com/mohamed-younis-eg"><img src="https://github.com/mohamed-younis-eg.png" width="40" alt="mohamed-younis-eg"><br><sub><b>mohamed-younis-eg</b></sub></a><br><sub>Upgrade reports</sub></td>
</tr>
<tr>
<td width="20%" align="center" valign="top" title="nemesistms · Pipeline Readiness"><a href="https://github.com/nemesistms"><img src="https://github.com/nemesistms.png" width="40" alt="nemesistms"><br><sub><b>nemesistms</b></sub></a><br><sub>Pipeline readiness</sub></td>
<td width="20%" align="center" valign="top" title="ishaanxgupta · Caller Memory, Identity and Privacy"><a href="https://github.com/ishaanxgupta"><img src="https://github.com/ishaanxgupta.png" width="40" alt="ishaanxgupta"><br><sub><b>ishaanxgupta</b></sub></a><br><sub>Caller memory</sub></td>
<td width="20%" align="center" valign="top" title="gudge25 · Google Live Transcription Hints"><a href="https://github.com/gudge25"><img src="https://github.com/gudge25.png" width="40" alt="gudge25"><br><sub><b>gudge25</b></sub></a><br><sub>Language hints</sub></td>
</tr>
</table>

See [CONTRIBUTORS.md](CONTRIBUTORS.md) for contribution details and historical
credit. Commit-linked badges preserve attribution when no GitHub profile is
linked; they do not imply a verified account identity.

Additional commit-author credit:
[![Debian contributor badge](https://img.shields.io/badge/contributor-Debian-blue)](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/commit/8af035c7dedb1698bac0062833b913d068032985).
This preserves an unmapped Git author label, not a verified additional person.

## AVA Operator

AVA Operator helps MSPs and operators manage AI voice across multiple Asterisk and FreePBX installations from one console. It builds on AVA Core while remaining a separate commercial product.

[Explore the early-access preview →](https://operator.agent6789.com/?utm_source=github&utm_medium=readme&utm_campaign=ava_operator_preview&utm_content=core_readme)

<a id="-community"></a>
<a id="-support-this-project"></a>

## Community and support

[Discord](https://discord.gg/ysg8fphxUe) ·
[Issues](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues) ·
[Discussions](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/discussions)

AVA Core is independently maintained. [GitHub Sponsors](https://github.com/sponsors/hkjarral)
and [Ko-fi](https://ko-fi.com/asteriskaivoiceagent) support compatibility testing,
maintenance, and release infrastructure.
[Book a consultation](https://meetify.com/aava1) for dedicated help.

Need professional installation, troubleshooting, integrations or managed support? [Explore AVA services by Jugaar](https://jugaar.llc/ava-support?utm_source=github&utm_medium=referral&utm_campaign=ava_readme).

<a id="star-history"></a>

[Product Hunt](https://www.producthunt.com/products/ava-ai-voice-agent-for-asterisk) ·
[Star history](https://www.star-history.com/?repos=hkjarral%2FAVA-AI-Voice-Agent-for-Asterisk&type=date&legend=top-left)

<a id="-license"></a>

## Licensing

AVA Core and its telephony features use the [MIT License](LICENSE). AVA Bot is one separate, optional service under the [Elastic License 2.0](ava_bot/LICENSE), including its chat channels and agent lane (`ava_bot/harness/`). Enabling AVA Bot runs this non-MIT component; the agent lane requires its own installation intent and enablement. Administrators can run MIT Core and telephony independently. Upgrades never install an absent optional service.
