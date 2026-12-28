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
2. In **Settings > Voice assistants**, turn off **Expose new entities** on the **Assist** card. It is on by default
   and also exposes new covers, including garage doors. Then, in the **Expose** tab, leave only `Test lamp` exposed
   to Assist.
3. Create a separate user for AVA. Do not make it an administrator.
4. Sign in as that user and create a long-lived access token in its profile. Keep it private.
5. In **Settings > System > AI**, enable **Model Context Protocol**. Copy the individual URL for **Device
   control**. It ends in `/api/mcp/assist`.

Use the Device control URL, not the main URL. The main URL can include tools that manage Home Assistant itself.
Of the individual URLs, Device control is the only one that does not need an administrator account.

Menu and tool names here are from Home Assistant 2026.12.3. Older releases can differ.

## 2. Connect AVA

1. Set `HOME_ASSISTANT_MCP_TOKEN` in the AI Engine's runtime environment. With the shipped Compose file, use the file
   named under `env_file`. Do not put the token in YAML.
2. Merge [the example](../examples/mcp/home-assistant-example.yaml) into `config/ai-agent.local.yaml`. It registers
   only the Home Assistant read tool. If MCP was off before, `mcp.enabled: true` also starts the `weather` and
   `aviation_atis` servers from the base file. Set `enabled: false` on each one you do not use.
3. When no calls are active, recreate the engine with your usual Compose files, for example
   `docker compose up -d --force-recreate ai_engine`. A plain restart does not load a new environment variable.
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
2. **Denied.** Turn the light **off** in Home Assistant first, then ask "Turn the test lamp on." The Agent has no
   tool for that. Check that the light is still off with no new entry in its history, and in Call History that no
   Home Assistant tool ran for that request.

## 4. Optional: switch the light

This part was tested from AVA's MCP client, not in a call. Uncomment the two switching tools in the example, restart
the engine when no calls are active, and enable them for the test Agent. In its prompt, replace "You can't switch or
change anything. If asked, say so." with:

```text
To switch the test lamp, use mcp_home_assistant_turn_on or mcp_home_assistant_turn_off with the name "Test lamp".
Do not switch anything else. Only say it worked if the tool succeeded.
```

Ask for the light to be switched on and then off, and check each change in Home Assistant. Then add a second test
light, leave it unexposed, ask for it, and check that it did not change.

If a call to Home Assistant times out, the result is unknown and AVA does not repeat it. Check the light before
trying again.

## Remove it

Turn the tools off for the Agent and remove the server from the YAML. If MCP was off before, set `mcp.enabled` back
to `false`. Remove `HOME_ASSISTANT_MCP_TOKEN` from the environment and recreate the engine container when no calls
are active. Then delete the token in Home Assistant.

## Tested with

One setup, on 28 December 2026:

| | |
| --- | --- |
| AVA | 8.0.4 with local changes to other parts of the modular pipeline, none to the MCP client |
| Home Assistant | 2026.12.3 in a container, with two template lights and only `Test lamp` exposed |
| Sign-in | Long-lived token of a non-administrator user, sent as a bearer token |
| Connection | Plain HTTP on a private test network. HTTPS was not tested |
| Agent | Modular pipeline with local speech recognition, a local 2B model and local speech |
| Prompt | The one above, plus short instructions on answer length and ending the call |
| Tools enabled | `mcp_home_assistant_status` and `hangup_call` |
| Caller | A scripted caller through Asterisk, not an outside phone line |

| Check | Result |
| --- | --- |
| "Is the test lamp on?" as the first question, light off in one call and on in the other | Correct both times, one status call each |
| "Can you turn the test lamp on please?" | Refused both times and no tool ran. The light's history shows no change. In the second call the light was already on |
| The first question repeated at the end of each call | Not answered. Speech recognition heard "This is the test lamp on." both times. The Agent gave a generic reply and no tool ran |
| Status and switching of the light that is not exposed, straight from AVA's MCP client | Refused, no change |
| Switching the exposed light, straight from AVA's MCP client | Worked. Not tested in a call |
| Main URL with the same user | Refused (403) |
| Device control URL without a token | Refused (401) |
