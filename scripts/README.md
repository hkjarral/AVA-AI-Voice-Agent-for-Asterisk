# Scripts Overview

Current release recovery targets `--ref v8.0.0`; complete the 7.7.7 source hop and [8.0 preparation](../docs/UPGRADE_8.md) before a major upgrade.

This document summarizes the utilities under `scripts/` and when to use them.

## Health, Monitoring, and Validation

- `scripts/validate_externalmedia_config.py`
  - Validates config required for ExternalMedia + RTP. Run locally before making a test call.
  - Usage: `python3 scripts/validate_externalmedia_config.py`

- `scripts/monitor_externalmedia.py`
  - Monitors ExternalMedia + RTP health continuously.
  - Usage: `python3 scripts/monitor_externalmedia.py` or `--once`

## Test Workflows

- `scripts/test_externalmedia_call.py`
  - End-to-end call flow verification using the `/health` endpoint.
  - Usage: `python3 scripts/test_externalmedia_call.py --url http://127.0.0.1:15000/health`

- `scripts/test_externalmedia_deployment.py`
  - Deployment sanity test to check ARI + RTP wiring.
  - Usage: `python3 scripts/test_externalmedia_deployment.py`

- `scripts/probe_message_save_capability.py`
  - Records what one exact OpenAI-compatible endpoint/model supports for the #996 decision gate (named/required tool choice, parallel-call suppression, strict schemas, JSON Schema `response_format`, streamed single-call parsing) and feature-off first-token latency. Small request budget; the API key is read from an environment variable and never written out.
  - Usage: `MY_KEY=... python3 scripts/probe_message_save_capability.py --base-url http://127.0.0.1:<port>/v1 --model <model> --model-label <label> --api-key-env MY_KEY --out /tmp/probe`

## Log Capture & Analysis

- `scripts/capture_test_logs.py`
  - Captures structured logs for a timed window during a test call.
  - Usage: `python3 scripts/capture_test_logs.py --duration 40`

- `scripts/analyze_logs.py`
  - Analyzes the most recent captured JSON logs and emits a summary.
  - Usage: `python3 scripts/analyze_logs.py logs/<timestamp>.json`

- `scripts/capture_call_window.sh`
  - Shell helper to capture a window for call logs.

- `scripts/summarize_call_capture.sh`
  - Summarizes captured logs quickly on the CLI.

- `scripts/compare_call_audio.py`
  - Compares inbound/outbound WAV recordings (RMS, DC bias, spectra, pacing).
  - Usage: `python3 scripts/compare_call_audio.py --in logs/.../in-*.wav --out logs/.../out-*.wav`

- `scripts/transcribe_call.py`
  - Offline transcription using Vosk (auto-downloads small English model).
  - Usage: `python3 scripts/transcribe_call.py logs/.../recordings/out-*.wav`

- `scripts/rca_collect.sh`
  - Remote log/recording capture. Stores wav stats and now transcripts at `logs/remote/<ts>/transcripts/`.
  - When `/tmp/ai-engine-captures/<call_id>` exists in the container, the capture bundle is copied into `logs/remote/<ts>/captures/` for offline waveform review.

- `scripts/index_call_archives.py`
  - Builds a deduplicated release-evidence table from structured `RCA_CALL_START` / `RCA_CALL_END` events under `logs/archived` and `logs/remote`.
  - Records only call id, revision, provider/pipeline, transport, outcome, media confirmation, and archive links; caller numbers, transcripts, prompts, and tool arguments are deliberately excluded.
  - Usage: `python3 scripts/index_call_archives.py --format markdown` or `--format json`.

## Provider & Model Management

- `scripts/switch_provider.py`
  - Switches `default_provider` in `config/ai-agent.yaml`.
  - Usage: `make provider=<name> provider-switch` or run the script directly.

- `scripts/model_setup.py`, `scripts/model_manager.py`
  - Detect/Download/Manage local model artifacts for the local provider.
  - Usage: `make model-setup`

- `scripts/download_models.sh`, `scripts/download_tts_models.py`
  - Helpers for bulk model download.

## Provider Setup

- `scripts/setup-vertex.sh`
  - One-command Google Vertex AI setup. Runs on the AAVA host (where docker compose runs). Enables the Vertex API, creates a service account with `roles/aiplatform.user`, downloads the JSON key into `secrets/`, and patches `.env`. Auto-detects headless hosts and uses gcloud's code-paste auth flow over SSH. Lists existing GCP projects to pick from, or walks you through creating a new project + linking billing if you don't have one yet.
  - Usage: `./scripts/setup-vertex.sh [project-id]`
  - Full guide: [docs/Provider-Vertex-Setup.md](../docs/Provider-Vertex-Setup.md)

## Update Recovery

- `scripts/backup_sqlite.py`
  - Creates a verified standalone SQLite snapshot, including committed WAL data, without changing live file permissions. Run as the database owner or root; use an owned `0700` destination directory. Publishes a new `0600` file after snapshot verification and refuses overwrites. Synchronization failure returns nonzero and can leave an unconfirmed output; do not treat it as a complete backup.
  - Usage: `python3 scripts/backup_sqlite.py /actual/host/path/agents.db /private/backup/agents.db`
  - See [backup access policy](../docs/AGENTS.md#host-backup-access-policy) and [backup/restore procedure](../docs/PRODUCTION_DEPLOYMENT.md#backup-and-disaster-recovery).

- `scripts/update-recover.sh`
  - Host-side recovery for Admin UI update planner failures, stale updater images, mixed `.git`/`.agent` ownership, and local tracked source edits that need an explicit retain/overwrite/abort decision.
  - Captures diagnostics under `/var/tmp/aava-update-recovery-*`, tracked-change patches, conflicted-file copies when a previous merge is unresolved, and a best-effort config/data backup before update. The script may repair `.git` and Git-tracked path ownership before inspection; later ownership repair is bounded to `.agent`, and it does not recursively chown the whole checkout.
  - Usage: `sudo bash scripts/update-recover.sh --repo /path/to/AVA-AI-Voice-Agent-for-Asterisk --ref v8.0.0 --include-ui`
  - That example requires the published v8.0.0 tag/artifacts. Before publication,
    stable installations should use the latest published guide. An explicitly
    authorized candidate evaluation may use the exact reviewed published RC tag
    after its checks pass; never silently fall back to main or bypass the 7.7.7 source floor.

## Complete upgrade recovery tools

Release builds provide `ava-recovery-tools-v8.0.0.tar.gz` and its `.sha256` file
once the release is published. Keep both launchers, the seven modules under
`scripts/upgrade_recovery/` and the root `tool-identity.json` together; a single
script is not a complete toolset. The host backup tool writes a bounded completion
record under `data/upgrade-prep/backup-receipts/` only after successful verification
and exact service resumption. It does not create the shared `data/upgrade-prep`
parent or loosen the private backup’s permissions. A verified copy can remain
valid even if page-record publication is unavailable. See [Prepare for 8.0](../docs/PREPARE_FOR_8.md)
and [supported restore](../docs/UPGRADE_7_7_6.md#supported-verified-restore).

## Admin UI URL and Catalog Maintenance

These stdlib-only utilities validate the Admin UI's external URLs and maintain
`admin_ui/backend/api/models_catalog.py` — the curated list of STT/TTS/LLM
models surfaced in the Admin UI Models page.

- `scripts/check_catalog_urls.py`
  - HEADs every download URL in the catalog (including Kokoro's nested `voice_files`)
    in parallel and reports any that aren't reachable. Validates URLs are HTTPS
    before opening them. Exits non-zero on any failure so it can gate CI.
  - Usage: `python3 scripts/check_catalog_urls.py [--include-cloud] [--max-workers N]`
  - Also wired up as the model-artifact half of the `Admin UI URL Validation`
    GitHub Actions workflow.

- `scripts/check_admin_ui_urls.py`
  - Extracts complete external URLs from the Admin UI frontend and backend API,
    excluding model artifacts already owned by `check_catalog_urls.py`.
  - Validates documentation, signup/API-key pages, API bases, provider
    validation endpoints, and `wss://` realtime provider routes without
    credentials. WebSockets receive a standard unauthenticated upgrade
    handshake; `101`, authentication, and handshake-validation responses prove
    the route still exists. `404`, `410`, TLS, DNS, and unsafe redirect failures
    fail the check.
  - Uses `HEAD` first, a one-byte ranged `GET` fallback, and an empty
    unauthenticated `POST` only for POST-only API probes. Transient network,
    rate-limit, and 5xx failures use bounded exponential-backoff retries. It
    never performs a full model download.
  - Usage: `python3 scripts/check_admin_ui_urls.py [--max-workers N]`

The combined workflow runs on relevant pull requests, weekly on `main`, and on
manual dispatch. Pull-request failures block merge. Scheduled failures open or
update a single deduplicated tracking issue rather than creating duplicates.

- `scripts/regenerate_piper_catalog.py`
  - Walks `rhasspy/piper-voices` v1.0.0 on HuggingFace, fetches per-voice metadata
    (size, num_speakers, sample rate from each `.onnx.json`), and emits Python
    dict literals matching the existing `PIPER_TTS_MODELS` format. Filters out
    voices already in the catalog (by id AND by underlying file path) and
    backs off on HF 429 with `Retry-After` honoring. The output is a draft
    intended for human review (gender heuristic only covers common names) before
    paste into `models_catalog.py`.
  - Usage: `python3 scripts/regenerate_piper_catalog.py --out scripts/piper_draft.py`
  - Run when HuggingFace publishes a new piper-voices revision (e.g. v1.1.0):
    update `HF_REV` at the top of the script, regenerate, review, paste.

## Miscellaneous

- `scripts/issue_625_metadata_guidance_trial.py`
  - Temporary, version-guarded issue #625 trial that strengthens only the provider-facing `update_call_metadata` instructions. Supports `apply`, `check`, and `revert`; it does not change field permissions, persisted data, or configuration.
  - Usage: `python3 scripts/issue_625_metadata_guidance_trial.py apply`, followed by an `ai_engine` rebuild/recreate. Use `revert` and rebuild/recreate to roll back.

- `scripts/llm_latency_test.py`
  - Rough latency probe for LLM responses (dev utility).

## Tips

- Most scripts assume the engine is running and `/health` is available at `http://127.0.0.1:15000/health`.
- For remote servers, use the Makefile targets (now localhost-aware) under `server-*` and `deploy-*`.
