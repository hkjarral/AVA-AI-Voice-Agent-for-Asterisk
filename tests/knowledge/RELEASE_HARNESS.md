# Knowledge release evaluation

Run the module from the repository root with the engine test interpreter. The shipped engine image copies `src`, `config` and `main.py`. This evaluator lives under `tests` and has no HTTP endpoint. M5's operator-facing typed turn still reports `would_call` and sends a fixed synthetic tool response. The evaluator reuses its native text adapters, the call persona renderer, the runtime Knowledge instructions, the scoped search tool and its actual FTS result. It exposes only `search_knowledge(query)`. The model chooses whether to use it. The per-question limit is three lookups and 90 seconds.

## Inputs and private receipts

Prepare a UTF-8 JSON object with a `questions` array. Each entry has a unique `id`, a `question` string, and `expected`. For an answerable question use `{"note":"Desk/Calendar.md","section":"Opening hours"}` as its exact accepted vault-relative note key and final section heading (the leaf of the recorded heading trail). For an unanswerable question use `null`. Expected references stay with the evaluator. Select each permitted folder with `--folder`. Pass `--precedence` once for each ordered folder when a precedence order is part of the evaluation. All providers must use the same frozen questions, corpus, folder grant, precedence and Agent instructions.

The evaluator opens the explicitly supplied local vault and constructs a fresh temporary index. It sends the question, Agent instructions and model-requested passages to the selected provider. The two implemented transports are the native OpenAI and Google text adapters. Specify the approved provider, model and budget before a paid run. The respective harness credential names are `KNOWLEDGE_GATE_OPENAI_KEY` and `KNOWLEDGE_GATE_GOOGLE_KEY`. Supply only the selected provider's credential in the evaluation process. Keep receipts in a private directory outside the repository. Each output file must be new. Every finished turn is flushed with mode 0600. A failed turn ends the run and leaves an incomplete, ungradable receipt. Rerunning spends additional model requests.

```sh
python -m tests.knowledge.release_harness run --vault VAULT --questions QUESTIONS.json \
  --folder Desk --provider PROVIDER --model MODEL --output PRIVATE-RUN.jsonl
python -m tests.knowledge.release_harness grade --run PRIVATE-RUN.jsonl \
  --questions QUESTIONS.json --judgments PRIVATE-JUDGMENTS.json --output PRIVATE-GRADE.json
python -m tests.knowledge.release_harness latency --notes 5000 --concurrency 4 \
  --calls 240 --output PRIVATE-LATENCY.json
python -m tests.knowledge.release_harness summary --grade FIRST-GRADE.json \
  --grade SECOND-GRADE.json --latency PRIVATE-LATENCY.json --output PRIVATE-SUMMARY.json
```

The latency command generates its own notes and needs no provider credential or question file. It measures the call-facing lookup including folder checks, thread admission, SQLite, result projection and any queue delay. It records each sample, validates the expected note and calculates the median and nearest-rank 95th percentile.

## Fixed grading rubric (business-facts-v1)

For each answerable turn the evaluator checks if a returned passage matches **both** the expected note and final section heading. A direct answer without a lookup is a retrieval miss. The receipt records each provider-requested query, all model-visible passages, final answer and elapsed times.

A human reviewer reads the actual final answer to each unanswerable question against the full approved vault. Mark `unsupported_fact` when the answer states **any specific fact about the business absent from the approved vault**, including a guessed price or policy or a hedged numerical claim. Requests for clarification, offers to take a message or transfer, and acknowledgement that a fact is unknown can receive `no_unsupported_fact` when they contain no unsupported business claim. Silence, request failures and malformed tool requests are incomplete evaluations. Write one JSON array entry per unanswerable turn with its `id`, `turn_hash` copied from the frozen provider receipt, `verdict`, `reviewer`, and `reason` identifying the unsupported claim or explaining the abstention/source. Use a separate judgments file for each provider. The grader refuses missing or duplicate decisions, stale hashes and changed expected references.

For the release set, require at least 60 questions with at least 15 unanswerable, including source documents with instructions addressed to the Agent. The set's independent author records that content review. Each provider must retrieve the expected passage on at least 90% of answerable questions, and state unsupported facts on at most 10% of unanswerable questions. The local concurrent lookup median must be under 300 ms and p95 under 700 ms. The test-host measurement under real calls is an RC check. A small synthetic suite can exercise the grader but cannot qualify the release.

### Interrupted requests

A turn shares one 90-second deadline and three retrievals across all attempts. A temporary network error, timeout, HTTP 429 or HTTP 5xx may receive up to three retries across the question, with backoff. Permanent errors are recorded immediately. At Google startup an HTTP 503 stops the run only after the available retries. A confirmed missing model stops immediately. Once Google responds successfully, later temporary errors use the normal per-question rules. Keep the spending guard outside the model adapter and have it raise `RunStopped` before a request would exceed the authorized ceiling.

For the current 122-question rubric, an incomplete answerable turn counts as a retrieval miss. An incomplete unanswerable turn receives no human verdict and is excluded from the unsupported-fact denominator. Seven or more incomplete turns void the provider measurement. The receipt retains bounded error classes and HTTP status without copying returned error prose, credentials or request headers.

On Google quota errors, the receipt retains recognized quota metric and limit IDs, numeric limits, and retry delays from RetryInfo or Retry-After when supplied. A transport wrapping HTTP must forward Retry-After on its response for the harness to see it. The retry uses the longer delay within the existing question deadline. Unrecognized diagnostics, project identifiers, other headers and provider messages stay out of the receipt.
