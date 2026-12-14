# Set up provider credentials

Checked on November 24, 2026 against the provider documentation and the AVA credential controls.

## OpenAI

1. Open the [OpenAI API keys page](https://platform.openai.com/api-keys). Select the organization and project that AVA will use.
2. Choose **Create new secret key**, give it a name for this AVA installation, and select the intended project. For a managed service identity, have a project administrator issue its key.
3. Review permissions. The setup wizard reads the project's model list; the deployed provider also needs permission to use the selected Realtime, text or audio API. Create the key and copy the value while it is shown.
4. Use **OpenAI API Key** in AVA. Follow the storage and verification steps below. A key that can list models may still lack access to a selected endpoint or model. For a permission error, check the key's endpoint permissions and the project's allowed models.

[OpenAI project key permissions](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)

## Groq

1. Open the [Groq Console API Keys page](https://console.groq.com/keys) and select the organization that will run AVA's requests.
2. Select **Create API Key**, enter an identifying name and choose the expiry appropriate for the installation. Create the key.
3. Copy the key into your approved password manager. In the AVA setup wizard choose the **Groq** LLM for the local hybrid pipeline, then find **Groq API Key**.
4. Follow the storage and verification steps below. The wizard reads Groq's model list. If the test succeeds but a model request fails, check model availability, project access and limits for that organization.

[Groq key setup](https://console.groq.com/docs/quickstart)

## Deepgram

1. Open the [Deepgram Console](https://console.deepgram.com/). Select the **Project** whose service and usage you want AVA to use.
2. Open **API Keys**, create a key, and name it for this installation. Choose a role that permits the intended speech or Voice Agent requests and allows the project check used by the wizard.
3. Copy the displayed key into your approved password manager before closing the dialog. Confirm the chosen project and expiration.
4. Use **Deepgram API Key** in AVA and follow the steps below. If the key is rejected, check that it is active in the correct project. If authentication succeeds but speech fails, check that project's access to the selected model or Voice Agent service.

[Deepgram project and key setup](https://developers.deepgram.com/docs/create-additional-api-keys)

## Google Gemini

1. Open [Google AI Studio API Keys](https://aistudio.google.com/apikey) with the account authorized for the intended Google Cloud project. This procedure is for Gemini API key mode.
2. If the existing project is missing, open **Dashboard → Projects → Import projects**, select the project, then choose **Import**. Return to **API Keys**.
3. Choose **Create API key**, identify the project and copy the generated key to your approved password manager. Ask the project owner if key creation is unavailable.
4. Select Gemini API key mode in AVA, use **Google API Key**, then follow the steps below. If the wizard shows a permission or model availability error, check Gemini API restrictions on the key and Live model access for that project. Vertex service-account mode has its own credentials and regional settings.

[Google Gemini key and project setup](https://ai.google.dev/gemini-api/docs/api-key)

## ElevenLabs

1. Open the intended ElevenLabs workspace. For a personal key open the [API Keys settings](https://elevenlabs.io/app/developers/api-keys). For an installation using a service account, ask its workspace administrator to open **Workspace settings → Service Accounts** and choose the assigned identity.
2. Create a key, give it an installation-specific name and grant access to the API features in use. A hosted Agent setup needs access to that Agent; speech-only setups use the selected speech feature.
3. Save the key in your approved password manager. For a hosted Agent, open the exact Agent under **Agents**, copy its **Agent ID** and enter it in AVA's **Agent ID** field. The ID and API key have separate fields.
4. Enter **ElevenLabs API Key** in AVA, then follow the steps below. If key validation works but the Agent check fails, verify the ID belongs to this workspace and that the key can access it. If the key has IP restrictions, check the allowed AVA server address.

[ElevenLabs workspace keys](https://elevenlabs.io/docs/overview/administration/workspaces/api-keys)

## xAI

1. Open the [xAI Console](https://console.x.ai/) and select the team that should receive this installation's usage.
2. Under **API Keys**, create a standard API key for AVA and give it a name. Select the permitted API endpoints and models for the Grok provider you configured.
3. Copy the generated key into your approved password manager. Use **xAI API Key** in the AVA Grok form.
4. Follow the storage and verification steps below. If authentication is refused, check that the key belongs to the right team and is active. If only a particular model or speech feature fails, review its permissions and the team's quota.

[xAI API quickstart](https://docs.x.ai/developers/quickstart)

## Vertex AI

1. In Google Cloud Console, select the billed project for the AVA Agent. Open the **Vertex AI API** page in the API Library and enable it for this project. Note the project ID and the region where your selected Live model is available.
2. Open **IAM & Admin → Service Accounts**. Choose the account dedicated to AVA or create one. Ask the project administrator to grant the intended service account **Vertex AI User** on this project.
3. If your organization's policy permits downloaded keys, open that service account's **Keys** tab. Select **Add key → Create new key → JSON**, then download the file into protected storage. If key creation is disabled, consult the project administrator about an approved credential arrangement.
4. In AVA, open your saved Google Live provider and turn on **Use Vertex AI**. Choose **Upload Service Account JSON** and select the downloaded file. Check the displayed account and project. For an existing host-managed credential, use its configured protected file path.
5. Check **GCP Project ID**, choose a supported **region** and model, save the provider, then select **Verify Credentials**. Follow any required service apply prompt. A credential check and model availability are separate checks.
6. On a permission error, check the enabled API, project and role of the service account in the file. If the model cannot be found, check availability for the selected region. If the editor shows an unreferenced file, use **Upload Service Account JSON** on the intended provider again and save its path.

[Google Cloud service account keys](https://cloud.google.com/iam/docs/keys-create-delete) · [Vertex authentication](https://cloud.google.com/vertex-ai/generative-ai/docs/start/gcp-auth)

## Azure Speech

1. In Azure Portal, open the Speech resource for your installation. If your organization has no resource, ask its Azure administrator to create one in the subscription and region approved for this traffic.
2. Open **Keys and Endpoint** on the resource. Copy one active key into your password manager and note the exact region identifier shown for this resource.
3. Have the AVA host operator set the protected environment variable `AZURE_SPEECH_KEY` for this installation. In the AVA Azure provider, choose the matching **Azure Region** and save the provider. Apply the environment change when safe.
4. Verify the selected speech adapter using the installation's normal test pipeline and synthetic speech. If the service rejects the key, check that the region belongs to the same resource as the key. For a missing voice or feature, verify its availability in that region.

[Azure Speech resources and regions](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/regions)

## Fish Audio

1. Open the Fish Audio developer console and select the approved account. Verified accounts can open **Get Started** to create a key.
2. Select **Get your API key** and copy the one-time value into your password manager. Return to **API Keys** to manage or revoke it.
3. Open the AVA modular Fish Audio TTS provider. Save the provider first if necessary, then select **Upload Fish Audio API Key**, paste the key and select **Save**. If using a shared credential, configure `FISH_AUDIO_API_KEY` through your approved environment settings.
4. Reopen the provider and check its saved marker and selected Fish Audio model and voice reference. If synthesis is refused, verify key status, service access and that the reference belongs to an available voice. A stored marker only confirms the credential was saved.

[Fish Audio developer key instructions](https://docs.fish.audio/developer-guide/getting-started/api-key)

## Kroko Cloud

1. Open the [Kroko dashboard](https://app.kroko.ai/) using the account approved for transcription. Use these steps for hosted Kroko STT.
2. Open the API key controls and choose **Generate new API key**. Copy the newly displayed key to your password manager before closing the page.
3. In AVA's wizard or local speech provider, select Kroko's cloud/API mode. Set the secure **Kroko URL** supplied by the service and paste the value in **Kroko API Key** in the wizard or Environment. In the provider YAML-backed field, reference `${KROKO_API_KEY}`.
4. Save and apply the configuration. Test the selected STT service with synthetic speech and check the recognized words. For an authentication close, check the key and cloud endpoint. For embedded mode, select the installed local model and its endpoint instead of configuring a cloud key.

[Kroko hosted transcription and key controls](https://docs.kroko.ai/api/)

## Kokoro API

1. Ask the operator of the remote Kokoro speech server for its OpenAI-compatible speech endpoint, an available voice, and the authentication method. The operator who configured that server issues any required bearer credential.
2. Store the provided bearer key in your password manager. Confirm the endpoint belongs to the same server and that the AVA speech service can reach it.
3. In AVA choose Kokoro **API** mode. Enter the remote service's base URL and, if required by that service, paste its key in **Kokoro API Key**. Save and apply the configuration.
4. Test a short synthetic phrase with the selected voice through that installation's speech test. If it fails to connect, check the base URL and route from the speech service. For a rejected request, verify the server's bearer policy and voice name with its operator.

## Gnani

1. Create a Gnani API key for your installation in the [Gnani developer portal](https://app.gnani.ai/).
2. Select **OpenAI-Compatible** under modular LLM. For Evon, set **Chat API Base URL** to `https://api.vachana.ai/v1` and **Model** to `evon-v3.5`.
3. Set **Reasoning Effort** to `none` for short spoken answers. Store the key on the provider instance or set `GNANI_API_KEY` in the installation’s private `.env` and reference that variable on the instance.
4. Use **Test Connection** in the provider editor. Each test sends one short chat request and uses inference quota. [Gnani chat API](https://docs.gnani.ai/api/LLM/openai-compatibility.md)

## DeepSeek

1. Sign in to the DeepSeek Platform account that will pay for AVA's API usage. Open **API keys**. [DeepSeek key management](https://platform.deepseek.com/api_keys)
2. Create an API key for the installation. Give it a recognizable name and copy its value into your password manager.
3. In AVA select the **DeepSeek** LLM. Check that **Chat API Base URL** uses the official HTTPS origin `api.deepseek.com`, then select a model available to your DeepSeek account.
4. Attach the key to the saved provider or configure its named environment reference. For an authentication or balance error, check this API account's key and available balance. [DeepSeek API setup](https://api-docs.deepseek.com/)

## Telnyx

1. Sign in to your organization's Telnyx Portal, open your account menu, then choose **Account Settings → API Keys**. [Telnyx Portal](https://portal.telnyx.com/)
2. Choose **Create API Key** to issue a v2 key. Set its expiry according to your account's policy. Copy it into your password manager while the value is visible. [Telnyx key instructions](https://support.telnyx.com/en/articles/4305158-api-keys-and-how-to-use-them)
3. In AVA choose **Telnyx AI Inference**. Verify the Telnyx API URL and choose a model your account can access.
4. Use the saved provider's key card, or, for a configuration referencing `TELNYX_API_KEY`, set that value in **Environment**. When the selected external model needs another provider's key, use the integration secret identifier saved in Telnyx for the **External Model Key Ref** field. Telnyx-hosted models can leave that reference empty.

## MiniMax

1. Sign in to the MiniMax API Platform using the account authorized for AVA. Open **API Keys**. [MiniMax key management](https://platform.minimax.io/console/keys)
2. For a standard API account choose **Create new secret key** and copy the value into your password manager. If your organization uses a subscription, confirm its supported endpoint, model and available seat or credits with the administrator. [MiniMax prerequisites](https://platform.minimax.io/docs/guides/quickstart-preparation)
3. Choose **MiniMax** in the AVA LLM provider form. Verify the API URL and model against the account that issued the key.
4. Save the provider and attach its key. If MiniMax reports a quota or access error, check the selected model, the API account balance or subscription entitlement before replacing a working credential.

## Google Cloud Speech-to-Text

1. In Google Cloud Console select the project for speech recognition. Enable **Cloud Speech-to-Text API** in **APIs & Services → Library** and have the project administrator confirm billing and the service account's speech recognition access. [Google Cloud Speech-to-Text authentication](https://docs.cloud.google.com/speech-to-text/docs/v1/authentication)
2. Ask the administrator to provision a service-account JSON credential using your organization's approved procedure, and mount it read-only where the AVA engine can read it. Keep the JSON contents in protected storage. [Google service account keys](https://docs.cloud.google.com/iam/docs/keys-create-delete)
3. In the modular provider choose **Google Cloud STT**, confirm the speech endpoint and language, then use **Additional Configuration Fields → Add Field** to set `credentials_path` to the absolute path inside the engine. The path is stored in configuration. Clear any explicit API key for this provider when using service-account authentication.
4. Save and apply the provider, then test recognition with a short synthetic phrase. If access is denied, confirm the engine can read the mounted file, the account can recognize speech and the Speech-to-Text API is enabled in that account's project. [Google speech access roles](https://docs.cloud.google.com/speech-to-text/docs/v1/iam)

## Google Cloud Text-to-Speech

1. In Google Cloud Console select the project for synthesized speech. Enable **Cloud Text-to-Speech API** in **APIs & Services → Library**. Ask the project administrator to confirm billing and access to the intended voice. [Google Cloud Text-to-Speech authentication](https://docs.cloud.google.com/text-to-speech/docs/authentication)
2. Ask the project administrator to supply an approved service account for AVA. Provision its JSON credential as a protected, read-only file at a path available inside the engine. Keep the contents out of the provider form. [Google service account keys](https://docs.cloud.google.com/iam/docs/keys-create-delete)
3. In **Providers**, choose the **Google Cloud TTS** subtype, select the voice, and use **Additional Configuration Fields → Add Field** to set `credentials_path` to the file's absolute engine-side path. Clear any explicit **API Key** on this instance when using a service account.
4. Save and apply the provider. Try a short synthetic phrase through the selected pipeline. For a permission error, verify the enabled API, project and engine file access. For a voice error, confirm the voice name and language with the Google Cloud operator.

## CAMB AI

1. Sign in to CAMB.AI Studio using the account with access to the intended model. Open **Account settings** and find the API key controls. [CAMB.AI authentication](https://docs.camb.ai/getting-started/authentication)
2. Generate the key and copy its value into your password manager. Confirm which numeric voice ID and MARS speech model the account can use. [CAMB streaming speech](https://docs.camb.ai/api-reference/endpoint/create-tts-stream)
3. In AVA **Environment** set `CAMB_API_KEY`, save the change and apply it to the engine in a safe window. In **Providers → CAMB AI** enter `${CAMB_API_KEY}` in **API Key** and select the voice ID, speech model and language.
4. Save the provider and test a short synthetic phrase. For rejected credentials check the account and key. For a permission or voice error check the account's access to that model and numeric voice ID.

## Local AI Server

1. Ask the operator of the local inference server for its WebSocket address and whether it requires a token. For a separate server the operator sets `LOCAL_WS_AUTH_TOKEN` in that server's protected environment before restarting it.
2. Exchange the installation token through the organization's secret manager. Configure the matching `LOCAL_WS_AUTH_TOKEN` on the engine. A server listening beyond loopback requires authentication and restricted network access.
3. In the local modular provider enter the server's **WebSocket URL** and the environment reference `${LOCAL_WS_AUTH_TOKEN}` under **Auth Token**. For an intentionally unauthenticated loopback server leave the token empty. Save and apply the settings.
4. Run the installation's local speech or model test. For a connection failure check the address and route from the engine. For a rejected handshake ask the server operator to check that both sides loaded the same current token. The installation guide in `docs/LOCAL_ONLY_SETUP.md` includes the two-server configuration and the WebSocket test.

## your inference endpoint

1. Check the configured API address and identify the operator responsible for that host. Ask them for the permitted API base URL, a supported model ID and the authentication method used for AVA.
2. Obtain any required credential from that operator's portal or deployment administrator. Confirm that the supplied key is intended for the configured hostname. Store it in your password manager.
3. Select the correct provider type and set its base URL and model. Save the provider and attach its key in the credential card where offered. For a modular audio field using an environment reference, enter that reference in **API Key** and store the endpoint's actual key in **Environment**. Check each configured audio endpoint before using its transport. For an intentionally unauthenticated, trusted self-hosted OpenAI-compatible LLM, the AVA card documents the literal placeholder `not-needed`.
4. Run a short synthetic request against the selected endpoint. For a connection failure, check the address and network route from the engine. If authentication or model selection fails, confirm the key, permissions and model ID with the endpoint operator.

## Save and verify in AVA

5. Keep the newly issued key in your approved password manager. Use the field on the AVA screen you are setting up. In the wizard, paste the key into the selected provider's password field and choose **Test** where offered. This contacts the selected provider. A successful credential check verifies access to the tested resource.
6. On a saved provider's credential card, choose **Upload** or **Replace**, paste the value in the protected field and select **Save**. A new provider must be saved before attaching a per-instance key. For a shared environment credential, follow **Set in Environment page**, replace the named value, **Save Changes**, and apply the prompted service changes during a safe window.
7. Reopen the AVA form and check the saved credential marker. If a key expired or was revoked, issue a replacement in the same provider project and update the same AVA field. If sharing access across installations is unintended, issue a separate key for each one.
