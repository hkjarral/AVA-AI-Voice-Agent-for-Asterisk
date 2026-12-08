# Golden Baselines — Quick References

This directory provides **quick reference links** for golden baselines, used in regressions, IDE rules, and rapid testing validations.

## Available Quick References

- **Deepgram Agent**: see `deepgram.md`
- **OpenAI Realtime**: see `openai.md`
- **Google Live**: see `google-live.md`
- **Current release validation**: see [v7.6.2-validation-matrix.md](v7.6.2-validation-matrix.md) for changed-path evidence, qualification limits, and the merge/tag gate
- **v7.0.1 Validation Matrix**: see `v7.0.1-validation-matrix.md` (historical baseline — 6 live provider calls, 2026-06-19)
- **v6.1.1 Validation Matrix**: see `v6.1.1-validation-matrix.md`
- **ElevenLabs Agent**: see [`docs/contributing/references/Provider-ElevenLabs-Implementation.md`](../../contributing/references/Provider-ElevenLabs-Implementation.md)
- **CAMB AI**: `config/ai-agent.golden-cambai.yaml` declares enabled `deepgram_stt` and `openai_llm` adapters alongside its existing CAMB AI TTS provider. Offline runtime checks validate routed component resolution with synthetic keys and refuse missing `DEEPGRAM_API_KEY`, `OPENAI_API_KEY`, or `CAMB_API_KEY`; live call quality is not established by these checks.
- **Local Hybrid**: `config/ai-agent.golden-local-hybrid.yaml` declares its enabled OpenAI LLM adapter; root configuration tests validate routed component resolution without provider connections.
- **Full Local GPU** (Kroko + Qwen 2.5 + Kokoro): see `local-gpu.md`

## Purpose

These lightweight files provide:
- Links to detailed case studies in `docs/case-studies/`
- Links to canonical logs in `logs/remote/`
- Quick validation checks to match baseline behavior
- References for IDE rules and testing frameworks

## For Detailed Documentation

For **complete production documentation** including configurations, metrics, lessons learned, and troubleshooting:

👉 **See: [`docs/case-studies/`](../../case-studies/)**

Use these quick references when guiding testing, RCA, or comparing against working behavior. Prefer these references over ad-hoc dated paths in prompts and rules.
