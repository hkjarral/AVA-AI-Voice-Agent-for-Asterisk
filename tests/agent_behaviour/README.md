# Synthetic R0 baseline

This is test infrastructure only. Signed chat ingress, Core authorization, schemas,
read handlers, the harness and SQLite action records remain real. Call history,
Agent rows and health sources are invented and local. Restart side effects are inert.
The completion boundary alone is replaceable. No model judge is used.

Run the free infrastructure checks:

```sh
python -m pytest -q tests/agent_behaviour tests/test_agent_behaviour_joined.py
```

The actual-model test skips unless `AVA_BASELINE_COMPLETION_ADAPTER` is explicitly
set. After budget review and authorization, set it to
`agent_behaviour.adapter:complete`, add `tests` to `PYTHONPATH`, and supply:

- `AVA_BASELINE_OUTPUT`: private append-only JSONL trace destination.
- `AVA_BASELINE_LEDGER`: the single durable ledger shared by all experiment runs.
- `AVA_BASELINE_RUN_ID`: unique comparison/model run identifier.
- `AVA_BASELINE_RUN_CAP`: approved dollar subcap for this run.
- `AVA_BASELINE_MODEL`, `AVA_BASELINE_INPUT_PRICE`, `AVA_BASELINE_OUTPUT_PRICE`:
  explicit model and verified USD prices per million tokens.

The adapter holds `reasoning_effort='none'` constant after production wire
validation, as required for the selected tool-capable comparison model.

The transport obtains its own credential at invocation; do not put credentials
in command arguments or traces. Run `pytest -q tests/test_agent_behaviour_joined.py
-k authorized_baseline`. Pytest case selection can stage individual scenarios or
trials; all three trials use fresh joined fixtures. Keep the corpus unchanged
between comparison revisions. Each scenario failure remains a pytest failure and
a failed JSONL expectation, not an xfail or a successful grade.

Facts use fixed local seed data. Topic and reference questions require the real
transcript read; the operational `calls.recent_summaries` projection intentionally
has no conversation topics. A failure here is baseline evidence. Text matching is
strict and conservative; paraphrases may require human triage, never an automatic
pass. Missing observations grade unknown. Read scenarios reject any actual action
card or restart, and action cases inspect Core action rows and inert execution
records. This is a small regression signal, not a general reliability guarantee.

Traces include code revision, scenario/trial, prompt and tool hashes, offered tool
names, redacted request/event trajectory, terminal harness state, Core action
states, latency and transport metrics. Provider-reported usage and conservative
reservation estimates are explicitly separate. Only synthetic fixtures are
permitted; the trace redactor is defense in depth, not permission to use real data.

Final-round behavior is covered separately by a deterministic joined boundary
test with the actual harness round ceiling set to one. It confirms the no-tools
last step was reached and the completed answer is delivered without false
exhaustion text. Earlier baseline revisions retain the original bug diagnostic.
This separately versioned maintenance changes no paid-model scenario or grading
rule and makes no real-model reliability claim.

Multi-turn scenarios grade each reply independently. Read scenarios also require
zero rows in the real configuration proposal journal. Completion failures write
a JSONL record in `finally`, retaining sanitized attempt/cost metrics; arbitrary
exception messages and response bodies are excluded. The real deployment brief
builder runs against synthetic local dependencies. Its first-turn answering
projection is left unchanged, including current context omissions.
