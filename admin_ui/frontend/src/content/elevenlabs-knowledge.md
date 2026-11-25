# Connect hosted ElevenLabs to AVA Knowledge

Checked on November 24, 2026 against the published ElevenLabs controls and AVA's Agent editor. Have the operator who manages the hosted Agent complete the dashboard steps. Assigned passages can be sent to ElevenLabs during a call. Choose folders suitable for that service and the people who call this Agent.

1. In AVA, open **Agents** and edit the Agent using the hosted ElevenLabs provider. Check which ElevenLabs Agent ID its provider uses. Open that same Agent in the ElevenLabs dashboard.
2. In the hosted Agent's **Security** settings, open **Overrides** and enable **System prompt**. This lets AVA supply its instructions for using sources when it starts a conversation.
3. Open the hosted Agent's **Tools** section. Choose **Add Tool** and set the tool type to **Client**. If this Agent already has the tool, review its existing settings.
4. Enter the exact name `search_knowledge`. Describe its purpose, for example “Look up a caller’s question in the folders assigned to this AVA Agent.”
5. Add a parameter. Set **Identifier** to `query`, set **Data Type** to **String**, turn on **Required**, and describe it as the question to look up.
6. Turn on **Wait for response** so that the Agent can use the passages AVA returns. Save the tool, confirm it is assigned to the intended Agent, and publish the changes to the Agent version your installation uses.
7. Return to the AVA Agent editor. Under **Prompt**, enter the local instructions for this Agent. Under **Knowledge folders**, select a folder with a saved, indexed note. Save the Agent. The grant applies to new calls.
8. Open **Knowledge → Test a question**. In **Search as**, choose the saved Agent. Enter two or three distinctive words from a note in the assigned folder and select **Test question**. Check the source, section and passage. This checks local retrieval. The ElevenLabs dashboard still needs the tool and override from steps 2–6.

**Troubleshooting**

- **Knowledge is not active for this Agent.** Return to the saved AVA Agent. Confirm it has its own prompt and at least one available folder assigned.
- **No matching passages.** Check that the note is indexed and lives in the assigned folder. Try words from its title or section, then check the returned source.
- **AVA finds passages but the hosted Agent cannot use them.** Verify the active ElevenLabs Agent ID, the case-sensitive tool and parameter names, **Wait for response**, and the **System prompt** override. Confirm the deployed version includes the tool.

[ElevenLabs client tools](https://elevenlabs.io/docs/eleven-agents/customization/tools/client-tools) · [ElevenLabs overrides](https://elevenlabs.io/docs/eleven-agents/customization/personalization/overrides)
