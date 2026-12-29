# Channels Go-Live Checklist

Going live means switching from the sandbox provider to real Meta Cloud API and
email (SES or SMTP) delivery.  Every step below is configuration only — no code
changes are needed.

---

For Facebook, Instagram, WhatsApp's "Connect with Facebook" button and every other plugin, follow
[integrations-go-live.md](integrations-go-live.md). The steps here are for a company that brings its
own Meta app and System User token.

## WhatsApp via Meta Cloud API

### Prerequisites

| Item | Where |
|---|---|
| Meta Business Account verified | business.facebook.com |
| WhatsApp Business App created | developers.facebook.com |
| System User token with `whatsapp_business_messaging`, `whatsapp_business_management` | Business Settings > System Users |
| App Secret | developers.facebook.com > App > Settings > Basic |
| Phone number registered | WhatsApp > Phone Numbers |

### Environment variables

```env
JANUS_META_APP_ID=<your-app-id>
JANUS_META_APP_SECRET=<your-app-secret>
JANUS_META_GRAPH_VERSION=v27.0
# Optional — only needed for Embedded Signup flow
JANUS_META_ES_CONFIG_ID=<embedded-signup-config-id>
```

### Steps

1. Set the environment variables above and restart the API.
2. In Janus Settings > Channels, create a WhatsApp connection.  Provide the
   System User token, phone number ID, WABA ID, and app secret.
3. Copy the callback URL shown in the connection card.
4. In the Meta App dashboard, go to WhatsApp > Configuration.  Set the callback
   URL and choose a verify token (you chose this when creating the connection).
5. Subscribe to `messages` and `message_template_status_update` webhook fields.
6. Test by sending a WhatsApp message to the connected number — it should appear
   in Janus > Inbox.
7. Submit a WhatsApp template from the Templates page, and confirm the status
   webhook updates it to `approved` or `rejected`.

### Embedded Signup (optional)

For self-service onboarding where customers connect their own WhatsApp number:

1. Create an Embedded Signup configuration in Meta Business Settings.
2. Set `JANUS_META_ES_CONFIG_ID` to the configuration ID.
3. The "Connect WhatsApp" button in Settings will launch the Meta Embedded
   Signup flow, exchanging the OAuth code for a token automatically.

---

## Email via Amazon SES

### Prerequisites

| Item | Where |
|---|---|
| AWS account | aws.amazon.com |
| SES out of sandbox | AWS Support (request production access) |
| IAM user with `ses:SendEmail`, `ses:SendRawEmail` | IAM console |
| Domain verified in SES | SES > Verified Identities |
| SNS topic for bounces/complaints | SNS + SES Notifications |

### Environment variables

```env
# The connection stores credentials encrypted at rest.  These are set once
# when creating the email channel connection in Janus.
#
# No global env vars needed — SES credentials are per-connection and encrypted
# in the channel_connections table.
```

### Steps

1. In Janus Settings > Channels, create an Email connection.
2. Provider: `ses`.  Provide:
   - AWS region (e.g. `ap-south-1`)
   - Access Key ID
   - Secret Access Key
   - Sender email (must be under a verified SES domain)
3. Janus will verify the sending domain by checking DNS.  Add the SPF, DKIM and
   DMARC records shown in the DNS verification panel to your domain's DNS.
4. Wait for DNS propagation (can take up to 48 hours).  Click "Check DNS" to
   re-verify.
5. Send a test email from the Templates page (email template > "Send Test").
6. Confirm delivery and check the SES console for bounces.

### Bounce and complaint handling

Configure SES to send bounce and complaint notifications to an SNS topic.
Subscribe a webhook URL to the topic:

```
POST https://<your-janus-api>/v1/channels/ses-webhook
```

Janus will automatically add bounced addresses to the suppression list.

---

## Email via SMTP (alternative)

If using an SMTP relay (Mailgun, Postmark, your own server):

1. Create an Email connection with provider `smtp`.
2. Provide: host, port, username, password, TLS mode.
3. Add SPF/DKIM/DMARC records as directed by your provider.

---

## Permissions

The migration seeds three permissions into every existing role:

| Permission | Roles that get it |
|---|---|
| `templates:manage` | owner, admin, manager |
| `channels:manage` | owner, admin |
| `messages:send_marketing` | owner, admin, manager |

Adjust as needed in Settings > Roles.

---

## Switching from Sandbox to Production

The sandbox provider (`sandbox`) is used when no real provider credentials are
configured.  To switch:

1. Create a real connection (WhatsApp or Email) with valid credentials.
2. The registry automatically uses the real provider for that channel.
3. Remove or deactivate the sandbox connection if one was created for testing.

No code changes, feature flags, or redeployment beyond setting credentials.
