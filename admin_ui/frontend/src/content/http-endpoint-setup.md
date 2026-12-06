# Connect an external HTTP endpoint

Checked on November 24, 2026 against AVA's HTTP tool editor and test controls. These steps apply to a pre-call lookup, an in-call HTTP tool or a post-call webhook. Use the receiver's test environment while setting up the connection.

1. Open the receiving service's administration console or ask its owner for a test receiver. Confirm the HTTPS URL, request method, required header names, accepted fields, and the response that indicates success. Ask what the receiver will do with a test request.
2. If authentication is required, have its owner issue a credential limited to the intended test operation. Have the AVA host administrator store it in the installation's protected environment and make it available to Admin and the AI Engine. Put only its variable reference, such as `${RECEIVER_API_TOKEN}`, in the tool configuration.
3. In **Tools**, open the HTTP tool editor for the intended phase. Choose **HTTP** under **Tool type**. Enter the receiver's **URL** and **Method**. For **Headers**, add the names the receiver expects. A bearer-protected endpoint typically expects an `Authorization` value of `Bearer ${RECEIVER_API_TOKEN}`.
4. Choose **Available variables and example**. Use the parameters available in this phase to build the query or body. For JSON, set the matching Content-Type. Include only the fields that the receiving service actually needs.
5. Select **Validate & Preview**. Read the synthetic URL, headers and body and resolve red errors. Amber warnings identify values that must be supplied at runtime. This preview can be repeated without sending any data to the receiver.
6. To check delivery with the receiver's operator, use the test URL and synthetic **Test Values**. Select **Send test request** once. This makes a real outbound HTTP request and may trigger the configured action on that endpoint.
7. Read **Test Results** and verify the expected test event or lookup in the receiver's own console. A transport success alone cannot confirm the receiver performed the intended action.
8. When the test result and data scope are correct, configure the approved destination and its protected credential reference, review the preview again, save the tool and follow the site's apply prompt. Review which Agents or global phase will use it before enabling it for calls.

**Troubleshooting**

- **Invalid template** or a missing field. Check the selected phase, required parameters and JSON types in **Available variables and example**. Retry **Validate & Preview**.
- **401 or 403 from the receiver.** Verify its expected authentication scheme and the credential's scope. Ask the AVA host operator to confirm the named variable is available. Keep the credential value in its protected store.
- **Blocked destination, timeout or missing event.** Check the approved hostname, test receiver and its network route from Admin. Confirm the receiver has recorded the test before repeating an action that creates a record. Use the receiver's permitted test endpoint if AVA rejects the destination.
