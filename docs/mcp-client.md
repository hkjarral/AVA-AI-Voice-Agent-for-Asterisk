# Connect a read-only MCP client

Checked on November 24, 2026 against AVA's protocol, the official MCP Python client and Postman's published desktop controls. The example checks the connection without opening a call or transcript. Use an approved desktop client that supports Streamable HTTP and protocol version `2025-11-25`. Keep the Admin service on your existing trusted network.

1. In AVA, sign in as an administrator. Open **Users & Roles → API tokens**, turn on **Enable MCP server**, and select **Copy MCP URL**. Check the hostname belongs to your installation and that the path ends in `/api/v1/mcp`. Use HTTPS for a remote installation.
2. Select **Create token**. Give it a name that identifies the client, choose **Connect through MCP** and **Read configuration**, and set the expiry you need. Select **Issue token**. These scopes are enough for the check below.
3. Copy **New API token** into your approved secret store while it is visible. In Postman desktop, open **Vault → Local Vault**. Add a secret named `ava-mcp`, paste the token into **Value** and set **Allowed domains** to your AVA hostname. Return to AVA and select **Dismiss token**. The token can be revoked from its row.
4. In your private Postman workspace, add an **MCP** request. Choose **HTTP** for Streamable HTTP. Paste the copied AVA endpoint as the server URL. Use the desktop app to send the request from a machine that can reach AVA.
5. Open the request's **Authorization** tab. Choose **Bearer Token** and enter the vault reference `{{vault:ava-mcp}}` in the token field. The reference keeps the token out of the saved request. For another MCP client, use its protected bearer-token input.
6. Select **Load Capabilities** or **Connect**, then open **Tools**. Look for `get_agent`. If the client asks for a protocol version, select `2025-11-25`.
7. Select `get_agent`. In **slug**, enter an unused Agent slug, such as `mcp-connection-check-unused`, and select **Run**. A result containing `found: false` confirms the tool ran with the configuration read grant. The test requires no AI model.
8. Disconnect the request. If the token was only for this check, return to **Users & Roles → API tokens**, select **Revoke** for the named token and remove it from your client vault.

**Troubleshooting**

- **404 or 405.** Copy the full URL again, confirm the switch is enabled, and use the desktop client's MCP HTTP transport. Opening the URL in a browser address bar sends a GET request.
- **401, 403 or missing tool.** Check the token row for expiry, suspension and revocation. Verify the token belongs to this installation and has both selected scopes. Use a desktop transport; AVA refuses requests with a browser Origin header. For a lost or incorrectly scoped token, revoke it and issue a replacement.
- **Unsupported protocol version.** Check the client's protocol settings for `2025-11-25`. Use a compatible client if your version cannot select or negotiate it. AVA's interoperability test uses the [pinned official Python MCP SDK](https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/admin_ui/backend/tests/requirements-mcp.txt).

[Create a Postman MCP request](https://learning.postman.com/docs/use/send-requests/protocols/mcp-requests/create) · [Run an MCP tool in Postman](https://learning.postman.com/docs/use/send-requests/protocols/mcp-requests/interact) · [Postman Local Vault](https://learning.postman.com/latest-v-12/docs/use/postman-vault/manage-vault-secrets)
