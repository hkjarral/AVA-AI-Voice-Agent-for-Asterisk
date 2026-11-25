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

## Save and verify in AVA

5. Keep the newly issued key in your approved password manager. Use the field on the AVA screen you are setting up. In the wizard, paste the key into the selected provider's password field and choose **Test** where offered. This contacts the selected provider. A successful credential check verifies access to the tested resource.
6. On a saved provider's credential card, choose **Upload** or **Replace**, paste the value in the protected field and select **Save**. A new provider must be saved before attaching a per-instance key. For a shared environment credential, follow **Set in Environment page**, replace the named value, **Save Changes**, and apply the prompted service changes during a safe window.
7. Reopen the AVA form and check the saved credential marker. If a key expired or was revoked, issue a replacement in the same provider project and update the same AVA field. If sharing access across installations is unintended, issue a separate key for each one.
