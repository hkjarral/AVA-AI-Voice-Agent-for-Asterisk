# WhatsApp through Evolution API

This adapter targets Evolution API 2.3.8 and uses a dedicated instance-scoped API key. For a user-managed server, configure an HTTPS origin, instance name, integration mode and sending identity. The linked-device mode identifies the dedicated WhatsApp number. Official Cloud API mode identifies the configured Meta phone-number ID. A change of installation requires a new authorization. Instance names and DM senders alone cannot identify an installation.

The channel accepts direct text messages and uses numbered replies for contact choices. A selection applies to the current card in the same direct conversation for up to ten minutes. A quoted selection must reference that card. When a new card replaces an outstanding choice, reply directly to the new card with the number. Groups and native buttons are disabled. A verified installation can deliver a report to its linked direct conversation after Core rechecks the subscription and its audience.

## Linked device

Show this notice before pairing and while the channel remains selected. **Linked-device mode uses an unofficial WhatsApp integration. WhatsApp can ban the number. Use a dedicated number.** The Channels page should show the current QR only to the administrator performing setup. The adapter replaces or clears the in-memory QR on refresh, expiry, verified connection or shutdown. An authenticated open connection must match the configured number.

## Official Cloud API

Official Cloud API mode is built to Meta’s and Evolution’s documentation and has not been exercised against a live Meta account by the AVA project. Configure the official webhook on the Evolution server. The adapter initially reports the selected mode as connecting and confirms readiness after receiving a current inbound direct message on the authenticated installation. AVA connects out to the Evolution namespace and does not expose a public webhook.

Outside the customer’s 24-hour window, the scheduler sends only the configured approved notification template in its configured language, with no parameters or customer content. If no template is available or the provider explicitly rejects it, the report is held for the next inbound customer message. If acceptance cannot be determined, the delivery is marked uncertain and the scheduler does not resend it automatically.
