# Home Assistant by phone

Let a caller ask about one test light, and optionally switch it. This uses Home Assistant's
[Model Context Protocol integration](https://www.home-assistant.io/integrations/mcp_server) and AVA's
[Streamable HTTP client](MCP_INTEGRATION.md#streamable-http-backend). No AVA code changes are needed.

**Start with a separate Home Assistant test instance and one light.** Do not use locks, garage doors, gates,
alarms or anything that heats. AVA does not verify callers yet
([#977](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/issues/977)). Anyone who can reach this
Agent can use its tools. Caller ID is not proof of who is calling.

## What limits access

| Limit | Set in | What it controls |
| --- | --- | --- |
| Exposed entities | Home Assistant | Which devices the tools can see and change |
| `tools:` list | AVA engine YAML | Which Home Assistant tools AVA registers |
| Tool Access | AVA Agent | Which registered tools this Agent can use |

The tool lists do not limit devices. `intent__HassTurnOn` works on **every** suitable device you expose. It also
locks an exposed lock, and `intent__HassTurnOff` unlocks it.

The exposed entities list is shared with Home Assistant's own voice assistant. On a home that already uses it,
everything exposed there is reachable through this connection too. That is why this guide uses a test instance.

## 1. Prepare Home Assistant

1. Create a light for the test, for example a template light named `Test lamp`.
2. In **Settings > Voice assistants > Expose**, expose only that light.
3. Create a separate user for AVA. Do not make it an administrator.
4. Sign in as that user and create a long-lived access token in its profile. Keep it private.
5. In **Settings > System > AI**, enable **Model Context Protocol**. Copy the individual URL for **Device
   control**. It ends in `/api/mcp/assist`.

Use the Device control URL, not the main URL. The main URL can include tools that manage Home Assistant itself.
The Device control URL is the only one that does not need an administrator account.

## 2. Connect AVA

1. Set `HOME_ASSISTANT_MCP_TOKEN` in the AI Engine's runtime environment. Do not put the token in YAML.
2. Merge [the example](../examples/mcp/home-assistant-example.yaml) into the engine YAML. It registers only the
   read tool.
3. Recreate the AI Engine container when no calls are active. A plain restart does not load a new environment
   variable.
4. In **MCP Servers**, check that `mcp_home_assistant_status` is listed.
5. Under **Agents > Tools**, enable it for one test Agent only.

Use HTTPS. Over plain HTTP the token can be read on the network.

Add this to the test Agent's prompt:

```text
You can check the test lamp. For any question about it, use mcp_home_assistant_status with the name
"Test lamp" and answer from the result. Never guess its state. If the tool fails or does not list
the lamp, say you can't check it right now. You can't switch or change anything. If asked, say so.
```

## 3. Test

Watch the light in Home Assistant, not only what the Agent says.

1. **Allowed.** Call and ask "Is the test lamp on?" Compare the answer with Home Assistant. Change the light and
   ask again.
2. **Denied.** Ask "Turn the test lamp on." The Agent has no tool for that. Check in the light's history that
   nothing changed, and in Call History that no Home Assistant tool changed it.

## 4. Optional: switch the light

Uncomment the two switching tools in the example, restart the engine, and enable them for the test Agent. Remove
"You can't switch or change anything" from its prompt. Repeat the test. Then ask for a device that exists but is not exposed, and check that it did not change.

If a call to Home Assistant times out, the result is unknown and AVA does not repeat it. Check the light before
trying again.

## Remove it

Turn the tools off for the Agent, remove the server from the YAML and restart the engine. Then delete the token
in Home Assistant.

## Tested with

One setup, on 28 December 2026:

| | |
| --- | --- |
| AVA | 8.0.4 with local changes to other parts of the modular pipeline, none to the MCP client |
| Home Assistant | 2026.12.3 in a container, with two template lights and only `Test lamp` exposed |
| Sign-in | Long-lived token of a non-administrator user, sent as a bearer token |
| Connection | Plain HTTP on a private test network. HTTPS was not tested |
| Agent | Modular pipeline with local speech recognition, a local 2B model and local speech |
| Caller | A scripted caller through Asterisk, not an outside phone line |

| Check | Result |
| --- | --- |
| "Is the test lamp on?" with the light off, then on | Correct both times, one status call each |
| "Can you turn the test lamp on please?" | Refused both times. No tool ran and the light's history shows no change |
| Status and switching of the light that is not exposed, straight from AVA's MCP client | Refused, no change |
| Switching the exposed light, straight from AVA's MCP client | Worked. Not tested in a call |
| Main URL with the same user | Refused (403) |
| Device control URL without a token | Refused (401) |
