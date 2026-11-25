# Set up external notification and scheduling services

Checked on November 24, 2026 against the AVA tool forms and the linked service documentation.

## Set up Pushover notifications

1. Sign in to the Pushover account that owns the integration. Register an application for this AVA installation, name it, and copy its **API Token/Key** into your password manager. [Pushover application registration](https://pushover.net/apps/build)
2. Have the intended recipient sign in to the Pushover dashboard and confirm a receiving device is registered. For an individual, obtain their **User Key** through a private channel. For a group, the group owner opens its delivery group, checks the members and supplies its **Group Key**. [Pushover applications, users and groups](https://pushover.net/api)
3. In **Tools** select the call phase, choose **Add Tool → Pushover** and name the tool. Put the application's key in **Application token**. Add a recipient row, enter a recognizable name and paste its key in **User/group key**. Enable that row.
4. Fill in the notification title and message. Choose **Validate & Preview** to see how synthetic call values render. Choose **Validate** on the intended recipient row to check its credentials with Pushover.
5. To confirm delivery with the recipient, select **Send test to** on that one row. Ask them to check the device. For a rejection check the application token and recipient key separately. If Pushover accepts the request but nothing appears, confirm the registered device, group membership and notification settings.
6. Choose **Update tool** and **Save & Apply**. When the tool is scoped to selected agents, assign it to the intended agent in that phase. A test alone does not publish the tool.

## Set up SMTP email

1. Ask the mail administrator for the outgoing relay hostname, port, TLS mode, approved sender address and any required SMTP login. Confirm that the engine host may submit mail through this relay.
2. In AVA **Environment** configure `SMTP_HOST`, `SMTP_PORT` and `SMTP_TLS_MODE` for the supplied relay. AVA defaults to port 587 for `starttls` and 465 for `smtps`. When login is required, set `SMTP_USERNAME` and `SMTP_PASSWORD` using the relay credential. Keep certificate verification enabled.
3. Save those settings and apply the prompted engine change during a safe window. In the email tool select **SMTP** under **Email Provider** and enter the approved **From Email**.
4. For a summary set **Admin Email (Recipient)** to the intended mailbox. Review the transcript and copy-recipient settings. For a requested transcript, agree on the test mailbox with the caller. Save and apply the tool.
5. Use **Preview** in the template editor to check formatting. To verify delivery, use a synthetic test call and an inbox you control, then check the inbox and relay's delivery record. For login or TLS errors verify the port, TLS mode and account with the relay administrator. For an accepted but missing message check quarantine and the recipient address.

## Set up Resend email

1. Sign in to Resend using the team that owns AVA's sender domain. Open **Domains**, add the sending domain or subdomain and copy the DNS records shown for that exact domain. [Resend verified domains](https://resend.com/docs/dashboard/domains/introduction)
2. Have the domain's DNS administrator publish the required records, including the displayed SPF and DKIM records. Return to **Domains**, verify them and wait for the sender domain to show **Verified**.
3. Under **API Keys** create a named key with **Sending access** limited to that domain. Copy the key into your password manager while it is visible. [Resend API key permissions](https://resend.com/docs/dashboard/api-keys/introduction)
4. In AVA **Environment** store the key as `RESEND_API_KEY`, save and apply the engine change. In the tool choose **Resend** under **Email Provider** and enter a **From Email** on the verified domain. For a summary set **Admin Email (Recipient)**. Review the transcript and copy-recipient settings, then save and apply.
5. Preview the template. To verify sending, use a synthetic call and an inbox you control, then check the message in Resend's email activity and the inbox. For a rejection check the key's sending scope and exact sender domain. For an accepted but missing email check the recipient, provider delivery status and spam folder.
