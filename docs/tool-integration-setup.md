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

## Connect Google Calendar

1. Choose the Google Cloud project that will own AVA's calendar integration. In **APIs & Services → Library**, search for **Google Calendar API** and enable it for this project.
2. In **IAM & Admin → Service Accounts** create a dedicated service account and note its email address. Open that account's **Keys** tab and choose **Add key → Create new key → JSON** if permitted by your organization. Keep the downloaded file in protected storage. [Google Workspace service account setup](https://developers.google.com/workspace/guides/create-credentials)
3. In Google Calendar, the calendar owner opens **Settings and sharing** for the intended booking calendar. Under the sharing controls add the service account email and grant **Make changes to events** for booking. Copy the exact **Calendar ID** from **Integrate calendar**. For a person's primary calendar use the actual calendar email address. [Google calendar sharing instructions](https://support.google.com/calendar/answer/37082)
4. In **Tools → Google Calendar**, enable the tool, select **Add Calendar**, name the row, and use **Upload JSON** for that calendar. Check the discovered calendar or enter its exact ID. Select the correct timezone.
5. Select **Verify access** and check the reported identity and calendar. If discovery finds no shared calendar, recheck the service account email and sharing permission in Google Calendar. If verification reports a disabled API, check that the JSON file belongs to the project where you enabled the API.
6. Save and apply the tool. In **Agents → Tools** enable Google Calendar and select the permitted calendars. A successful access check is sufficient to verify visibility. To verify booking, use a dedicated test calendar and confirm the test event there before assigning a live calendar.

## Connect Microsoft Calendar

1. Use the Microsoft Entra tenant for the intended Microsoft 365 scheduling mailbox. In **App registrations → New registration**, name the app for AVA and select accounts in this organizational directory only. Copy its **Application (client) ID** and **Directory (tenant) ID** from **Overview**. [Register an application in Microsoft Entra](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app)
2. Open the app's **Authentication** settings, enable **Allow public client flows** and save. AVA uses device-code sign-in with the scheduling user's Microsoft 365 work or school account. [Microsoft public-client settings](https://learn.microsoft.com/en-us/entra/identity-platform/scenario-desktop-app-registration)
3. In **API permissions → Add a permission → Microsoft Graph → Delegated permissions**, configure `User.Read` and `Calendars.ReadWrite`. Ask the tenant administrator to grant consent if required. [Microsoft Graph permission reference](https://learn.microsoft.com/en-us/graph/permissions-reference)
4. In **Tools → Microsoft Calendar**, enable the tool and enter the tenant ID and client ID. Choose **Connect**, open the Microsoft sign-in URL displayed by AVA and enter the temporary code. Confirm the intended app and sign in as the scheduling user.
5. Select the named calendar and its timezone. Choose **Verify** to confirm the signed-in account can see that calendar. Verification creates no event. For a tenant or consent error recheck the copied IDs, public client setting and delegated permissions. For a missing or read-only calendar check the scheduling user's mailbox and calendar permissions.
6. Configure booking hours and invitation options, then save and apply. Assign the Microsoft Calendar tool and permitted calendar accounts under **Agents → Tools**. For a delivery test, use a dedicated test mailbox, create one approved test booking and check the calendar and recipient separately.

## Connect Calendly

1. Sign in as the intended Calendly scheduling user. Create or select a one-on-one event type and confirm its duration, host, availability and location. Connect the external calendar and choose the conflict and destination calendars in Calendly.
2. Open **Integrations → API & Webhooks → Personal access tokens**. Choose the option to generate a token and name it for AVA. [Calendly personal access tokens](https://developer.calendly.com/docs/authentication/how-to-authenticate-with-personal-access-tokens)
3. Authorize `users:read`, `event_types:read`, `availability:read` and `scheduled_events:write` for the scheduling workflow. Copy the new token into your password manager. Confirm this user has access to Calendly's direct booking API. [Calendly authorization scopes](https://developer.calendly.com/docs/authentication/scopes)
4. In **Tools → Calendly adapter** enter the **Personal access token**, select **Verify connection** and check the returned identity. Select **Save connection**. Scheduling starts paused. For an authentication failure check the token's owner, scopes and revocation status.
5. Select **Refresh from Calendly** and choose supported event types. If an event type is unavailable, check its host, one-on-one format and location. Save and apply the selection, then assign the tool and permitted appointment types in **Agents → Tools**.
6. Preview setup test times. To test booking, use a test event type and a mailbox you control. Approve the exact details before enabling booking and submitting the setup test. Submission can create a real appointment and send an invitation.
7. Check the actual destination calendar and the recipient mailbox. Use **Verify tracking readback** to check the booking reference, then remove the test booking through Calendly. A valid token alone does not establish availability, invitation delivery or booking entitlement.
