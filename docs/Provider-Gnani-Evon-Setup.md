# Use Gnani Evon in a modular pipeline

Evon can supply the language model in an AVA pipeline. Keep the STT and TTS components you already use. The [Gnani chat API](https://docs.gnani.ai/api/LLM/openai-compatibility.md) supports streamed text and function calls. AVA controls which tools an Agent may use.

1. In **Providers**, create a modular **LLM** using the **OpenAI-Compatible** subtype. Name the instance `gnani_llm`.
2. Set **Chat API Base URL** to `https://api.vachana.ai/v1`, **Model** to `evon-v3.5`, and **Reasoning Effort** to `none`. This disables thinking for short spoken replies.
3. Save the provider and attach a Gnani API key using the provider's credential card, or set `GNANI_API_KEY` in the installation’s private `.env` file and use the environment reference below. Keep the key out of YAML and source control.
4. Use **Test Connection** or the saved credential check. Each test sends one short, synthetic chat request and consumes some quota. A successful result verifies inference. A 401 or 403 indicates a credential or permission problem. Check the account's [rate and token limits](https://docs.gnani.ai/api/LLM/limits.md) if you see a 429.
5. Select `gnani_llm` as the LLM on the **Pipelines** page. Clear any LLM model or base URL override left from a previous provider. Assign the pipeline to an Agent, apply the changes and start a new test call. If you changed the engine environment, recreate the service during a suitable window.

An equivalent provider entry using an environment reference is shown below.

```yaml
providers:
  gnani_llm:
    type: openai
    capabilities: [llm]
    enabled: true
    api_key_env: GNANI_API_KEY
    chat_base_url: https://api.vachana.ai/v1
    chat_model: evon-v3.5
    reasoning_effort: none
```
