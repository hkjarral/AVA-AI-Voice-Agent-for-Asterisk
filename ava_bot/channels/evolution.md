# WhatsApp through Evolution API

This adapter targets Evolution API 2.3.8 and uses a dedicated instance-scoped API key. For a user-managed server, configure an HTTPS origin, instance name, integration mode and sending identity. The linked-device mode identifies the dedicated WhatsApp number. Official Cloud API mode identifies the configured Meta phone-number ID. A change of installation requires a new authorization. Instance names and DM senders alone cannot identify an installation.

The channel accepts direct text messages and uses numbered replies for contact choices. A selection applies to the current card in the same direct conversation for up to ten minutes. A quoted selection must reference that card. When a new card replaces an outstanding choice, reply directly to the new card with the number. Native buttons are disabled. A verified installation can deliver a report to its linked direct conversation after Core rechecks the subscription and its audience.

## Groups and your own number (linked device only)

Linked-device mode reads `@g.us` group messages. The sender is the message's participant, preferring its phone-number form. Messages this number sends in a group are never input. Every reply in a group starts with the bot name and a colon, for example `AVA: `, so members can tell the assistant's messages apart. The bot reports to Core when the number is added to or removed from a group. A report names the person who added it when Evolution includes one, otherwise none, and Core keeps that group pending. After each verified connection the bot sends Core the number's current group list from Evolution, so a removal missed while offline is caught up; when the listing fails nothing is removed. The bot name and the group list come from Core and take effect without re-pairing.

With **self mode** the number is the owner's own phone. The bot first verifies the paired number from the instance metadata. It then reads, and sends to, only the owner's chat with themselves and the groups Core lists as picked. It ignores every other chat silently. Those messages still pass through the Evolution service on this server. Every reply starts with the bot name. The bot drops its own echoes by the message IDs it sent in the last ten minutes, and by the name prefix as a second check. Group additions never activate a group in self mode; the owner picks groups in AVA. A self chat that Evolution reports only by its linked ID is not recognised, because Evolution 2.3.8 does not expose the account's own linked ID.

Both linked-device modes pace sends to ten a minute per chat and thirty a minute in total, queueing the rest, and show typing for one second before each message. WhatsApp does not officially support linked-device automation and may restrict the number, even at low volume. Official Cloud API mode stays direct-only and unchanged.

## Linked device

Show this notice before pairing and while the channel remains selected. **Linked-device mode uses an unofficial WhatsApp integration. WhatsApp can ban the number. Use a dedicated number.** The Channels page should show the current QR only to the administrator performing setup. The adapter replaces or clears the in-memory QR on refresh, expiry, verified connection or shutdown. An authenticated open connection must match the configured number.

## Official Cloud API

Official Cloud API mode is built to Meta’s and Evolution’s documentation and has not been exercised against a live Meta account by the AVA project. Configure the official webhook on the Evolution server. The adapter initially reports the selected mode as connecting and confirms readiness after receiving a current inbound direct message on the authenticated installation. AVA connects out to the Evolution namespace and does not expose a public webhook.

Outside the customer’s 24-hour window, the scheduler sends only the configured approved notification template in its configured language, with no parameters or customer content. If no template is available or the provider explicitly rejects it, the report is held for the next inbound customer message. If acceptance cannot be determined, the delivery is marked uncertain and the scheduler does not resend it automatically.

## Host a linked-device instance with the optional profile

Select **Local Compose profile** on the WhatsApp card when the deployment operator will host Evolution alongside AVA. The profile supplies Evolution API 2.3.8, PostgreSQL 15.20 and Redis 7.4.12. It uses the deployment’s existing Compose project name. PostgreSQL and Redis share a private data network. The bot reaches Evolution through an internal network separate from its signed connection to Core. Evolution reaches WhatsApp using its own egress network. These services have no published host ports. Use an existing HTTPS Evolution server for official Cloud mode, including the operator’s Meta webhook.

AVA can start this profile itself from the WhatsApp setup in AVA Bot. It then uses the project's `data/whatsapp` directory, created with mode 0700 and owned by the Admin user so Admin can read the instance key. That is the only directory inside the project the script accepts; it refuses symbolic links. To run the steps by hand, use that directory or a dedicated private state directory outside all project and bind-mounted paths. Use a separate directory for each installation. For example:

```sh
state_dir="$HOME/.ava-whatsapp"
python3 scripts/optional-whatsapp.py --state-dir "$state_dir" init
python3 scripts/optional-whatsapp.py --state-dir "$state_dir" start
python3 scripts/optional-whatsapp.py --state-dir "$state_dir" create-instance frontdesk
```

The first command creates mode-0600 database and Evolution credentials in the mode-0700 directory. Repeating it preserves the credentials. The second starts the three optional services. The third creates or verifies the dedicated linked-device instance and stores its scoped key in `frontdesk.key`. Select the local profile in **AVA Bot → Channels → WhatsApp**, enter the instance name and dedicated number, and paste the contents of that instance key into **Evolution API key**. Acknowledge the linked-device risk, enable WhatsApp, and open the current pairing image. Back up the private directory and Docker volumes together. A restore needs the directory's `*.env` and `*.key` files; they are confidential. Recreate or update the optional bot with the shipped bot installer if upgrading an older installation, so the bot joins the private client network.

To stop local WhatsApp hosting while preserving the instance and database:

```sh
python3 scripts/optional-whatsapp.py --state-dir "$state_dir" stop
```

The pinned versions and their configuration are based on the published [Evolution 2.3.8 release](https://github.com/evolution-foundation/evolution-api/releases/tag/2.3.8), [Evolution environment reference](https://github.com/evolution-foundation/evolution-api/blob/2.3.8/.env.example), [official PostgreSQL image](https://hub.docker.com/_/postgres) and [official Redis image](https://hub.docker.com/_/redis).
