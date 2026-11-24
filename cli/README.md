# Agent CLI

Go command-line tools for setup, validation, diagnostics, post-call RCA, dialplan generation, and safe updates.

The operator-facing reference is [`docs/CLI_TOOLS_GUIDE.md`](../docs/CLI_TOOLS_GUIDE.md).

## Commands

Primary commands:

- `agent setup` — interactive configuration and dynamic provider/pipeline discovery
- `agent check` — standard health report and Local AI Server round-trip tests
- `agent rca` — deterministic call analysis with optional LLM interpretation
- `agent export backfill` — enqueue a historical range for the configured call export
- `agent config validate` — configuration validation
- `agent dialplan` — `AI_AGENT` dialplan snippet generator
- `agent update` — plan or apply a safe repository update
- `agent version` — version and build information

Hidden compatibility commands are `doctor`, `troubleshoot`, `init`, `quickstart`, and `demo`. They delegate to maintained command paths; removed legacy flag behavior returns an explicit error.

## Build

Prerequisites:

- Go 1.22 or newer
- Linux, macOS, or Windows

From the repository root:

```bash
make cli-build
./bin/agent version
```

Manual development build:

```bash
cd cli
go build -o ../bin/agent ./cmd/agent
```

Release builds inject `main.version` and `main.buildTime` through the Makefile. Build every supported artifact with:

```bash
make cli-release
```

## Test

```bash
cd cli
go test ./...
go vet ./...
```

The Local AI helper scripts must also compile on Python 3.6 because supported operator hosts may use an older host Python even though containers use a newer runtime:

```bash
python3 -m py_compile ../scripts/check_local_server.py ../scripts/local_test_report.py
```

For a live development-server check, build a Linux binary and run it from the repository root so it can find `.env`, configuration, Compose files, and helper scripts.

## Call stages from the Admin API

`agent rca` and `agent troubleshoot` can display recorded call stages before their log analysis. Give the CLI a current Admin UI bearer session using `AAVA_ADMIN_TOKEN_FILE` (a regular file readable only by its owner on Unix), or `AAVA_ADMIN_TOKEN`. Set these in the operator's shell. The project `.env` is reserved for application settings.

```sh
export AAVA_ADMIN_TOKEN_FILE="$HOME/.config/ava/admin-session"
agent rca --call "$CALL_ID"
```

The default Admin origin is `http://127.0.0.1:3003`. Set `AAVA_ADMIN_URL` to an HTTPS origin for a remote Admin UI. The optional JSON field `call_stages` contains the stage rows and the server's explanation. Without a current session or a reachable stages endpoint, the CLI continues with its existing log report.

## Backfill exported call history

With call export enabled and an authenticated Admin API session configured as above, enqueue a range by call start time. Both timestamps require a time zone. The start is inclusive and the end is exclusive.

```sh
agent export backfill --since 2026-03-01T00:00:00Z --until 2026-03-02T00:00:00Z
```

The count reports call versions newly added to the local queue. The exporter delivers them in the background. The command waits up to two minutes for the enqueue request. If the request times out, repeating the same range is safe.

## Structure

```text
cli/
├── cmd/agent/                 Cobra commands and update workflow
└── internal/
    ├── check/                 Standard diagnostics
    ├── config/                Configuration validation
    ├── dialplan/              Dialplan snippet generation
    ├── troubleshoot/          RCA, call-history enrichment, metrics, baselines
    └── wizard/                Setup and target discovery
```

## Design rules

- JSON modes keep stdout machine-readable; progress and warnings go to stderr.
- RCA derives call identity and outcome from Call History and uses logs only for call-scoped diagnostic evidence.
- LLM diagnosis is optional and must not replace deterministic findings.
- Setup writes operator overrides instead of freezing the base configuration.
- Update backups use SQLite's online backup API rather than copying live database files.
- Compatibility aliases must delegate to maintained implementations instead of carrying duplicate setup or diagnostic logic.

## Installation

Released binaries are installed through:

```bash
curl -sSL https://raw.githubusercontent.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/main/scripts/install-cli.sh | bash
```

See the [CLI Tools Guide](../docs/CLI_TOOLS_GUIDE.md) for command examples and troubleshooting semantics.
