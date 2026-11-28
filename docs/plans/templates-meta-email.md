# Templates, WhatsApp (Meta) and Email — findings, official requirements and build prompt

Date: 2026-11-29. Goal: build everything to the official Meta and email standards now, so that the day
Meta approves Janus (Tech Provider / App Review) and email credentials are added, it is
configuration only, not development.

## 1. Verified state of Janus

LIVE = reproduced on localhost:3011 / :8011.

### Templates (`app/(app)/templates`, `crm/template_service.py`, table `message_templates`)
| # | Finding | Proof |
|---|---|---|
| T1 | **Templates are never sent to Meta.** There is no submit, sync, edit or delete call to the Message Templates API. `provider_template_id` / `provider_status` are always empty. | LIVE: all 5 WhatsApp templates have `providerStatus: null`. |
| T2 | **Status is set by hand.** Anyone with the editor can mark a WhatsApp template `active` / `approved`; Meta is not the source of truth. | LIVE: "Appointment Reminder" and "Payment Receipt" are `active` without ever being submitted. `TemplateUpdateIn.status` accepts any status. |
| T3 | **Two disconnected template worlds.** The inbox (`whatsapp/service.py`) sends only templates fetched live from Meta, and skips any template with named parameters, a media header or buttons. The Templates page designs exactly those (media headers, buttons, `{{contact.first_name}}`). Nothing designed in Janus can be sent. | `whatsapp/meta.py templates()` filters. |
| T4 | **Variables do not fit Meta's format.** The editor inserts `{{contact.first_name}}`. Meta accepts positional `{{1}}` or named parameters; a name with a dot is not a valid named parameter. There is no mapping from a parameter to a CRM field, no example (sample) values (Meta requires samples for every variable), and no fallback when a field is empty. | LIVE: validator accepts `Hi {{contact.first_name}}`. |
| T5 | **The validator passes templates Meta would reject.** It does not check: the name format, an authentication template carrying promotional text, button combinations (copy code, OTP), a URL button variable, the header variable limit, or that a media header has a sample. | LIVE: "Order Update!" + named variable → valid; "Buy now 50% off!" as authentication → valid. |
| T6 | **No language variants.** A Meta template is name + language; Janus has one language per row and no grouping. | model. |
| T7 | **No edit rules.** Meta allows editing an approved template once per 24 hours and 10 times per 30 days, and never its category. Janus edits freely and versions locally only. | Meta template-management docs. |
| T8 | **Two email template tables.** `crm_email_templates` (old, used by `/email-templates`) and `message_templates` with channel email (used by the Templates page). | models. |
| T9 | **Email compliance is missing.** The email validator has no unsubscribe check for marketing, no plain-text part, no sender identity check, and no physical-address footer. | LIVE: promo email with no unsubscribe → valid. |
| T10 | **`POST /templates/validate` has no sign-in check** (no actor dependency). | `crm/router.py:1271`. |
| T11 | **Instagram "templates"**: Instagram messaging has no approved-template concept. These are saved replies and should be modelled as such. | Meta docs. |

### WhatsApp (`backend/janus_api/whatsapp/`)
Already right, and to be kept:
- Webhook verify-token check and `X-Hub-Signature-256` HMAC check.
- A fixed `graph.facebook.com` host.
- Encrypted token and app secret.
- 24-hour reply-window enforcement.
- Opt-in required before any template is sent.
- Sending a positional text template with parameters.

Gaps:
| # | Finding |
|---|---|
| W1 | **Connection is "bring your own Meta app" only.** The customer pastes WABA id, phone number id, access token and app secret. Meta's model for a SaaS is **Tech Provider + Embedded Signup**: one Janus app, business token per customer obtained by code exchange, and one Janus webhook. Not built. |
| W2 | **The webhook only processes `messages`.** Ignored: `message_template_status_update`, `message_template_quality_update`, `template_category_update`, phone number quality and messaging-limit changes, and account updates. |
| W3 | **No media**: no Resumable Upload for template header samples, and no media send. |
| W4 | **No cost awareness.** Since 1 July 2025 Meta bills per delivered template message by category and country. Utility templates inside an open customer-service window are free; service replies are free. Janus neither shows nor records cost. |
| W5 | **No outbound log shared with other modules.** Sequences, automations and broadcasts have no common send pipeline. Sequences have no executor at all. |

### Email (`core/email.py`, `components/settings/channels-section.tsx`)
| # | Finding |
|---|---|
| E1 | **Only a system SMTP sender** from server env (used for sign-in emails). It sends plain text only, with one global sender. There is no per-company sending domain, no provider API, and no user mailbox connection. |
| E2 | **Not built:** SPF/DKIM/DMARC checks, one-click unsubscribe (RFC 8058 `List-Unsubscribe` + `List-Unsubscribe-Post`), suppression list, bounce or complaint handling, open/click tracking, receiving replies. The Settings page says customer email "is not received in Janus yet". |

## 2. Official requirements the build must follow

**WhatsApp Message Templates (Meta)**
- **Components**: header (optional: text, image, video, document, location), body (required), footer (optional, max 60 characters), buttons (optional, up to 10).
- **Parameters**: `parameter_format` is `positional` or `named`. Sample values are required for every variable at creation. A text header supports 1 parameter.
- **Categories**: marketing, utility, authentication.
  - Authentication templates have a fixed structure with an OTP button (copy code / one-tap / zero-tap), an optional code-expiry footer (1–90 minutes), and no promotional content.
  - Meta can re-categorise a template automatically (`template_category_update`).
- **Lifecycle**:
  - Create: `POST /{WABA_ID}/message_templates`. Edit: `POST /{TEMPLATE_ID}`; the whole component set is replaced, and only approved, rejected or paused templates can be edited.
  - Approved templates can be edited once per 24 hours and 10 times per 30 days. Rejected and paused templates can be edited without limit. The category of an approved template cannot change.
  - Statuses come from Meta (APPROVED, PENDING, REJECTED, PAUSED, DISABLED, and others) via webhook, with rejection reason and quality score.
  - Error 80008 means rate-limited: back off and retry.
- **Name**: up to 512 characters. Meta's examples are lowercase with underscores. Enforce `^[a-z0-9_]{1,512}$` and confirm against the current template-management page at build time.
- **Webhooks to subscribe**: `messages`, `message_template_status_update`, `message_template_quality_update`, `template_category_update`, plus phone-number quality / messaging-limit and account updates.
- **Onboarding as a Tech Provider**:
  - Permissions `whatsapp_business_management` (templates, phone numbers, account webhooks) and `whatsapp_business_messaging` (send, message and status webhooks), with advanced access via App Review.
  - Embedded Signup returns a code; the server exchanges it for a **business token**.
  - The customer must have a payment method, or template sends fail.
- **Pricing**: per delivered message, varying by category and recipient country. Utility templates inside an open customer-service window are free. Rates can change on the first day of a quarter.

**Email**
- Bulk senders (Gmail: about 5,000+ messages a day to Gmail):
  - SPF, DKIM and a DMARC record
  - One-click unsubscribe via `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` (RFC 8058), honoured within 2 days
  - Spam complaints below 0.3% (aim for under 0.1%)
  - Transactional mail is exempt from unsubscribe but must authenticate.
- **User mailbox connection (Google)**:
  - `gmail.send` is a sensitive scope: it needs verification but no security assessment.
  - Reading mail (`gmail.readonly` / `gmail.modify`) is restricted: it needs verification plus a yearly CASA security assessment.
  - Plan send-only first.
  - Microsoft Graph `Mail.Send` / `Mail.Read` delegated permissions: confirm on Microsoft's permissions reference at build time.
- **India**: record consent for marketing (DPDP). The contact consent fields from migration 0012 already exist; reuse them for both channels.

## 3. Architecture decisions (so nothing is rebuilt when credentials arrive)

| # | Decision |
|---|---|
| C1 | **Channel connections behind adapters.** One `ChannelProvider` contract per channel: `connect`, `verify`, `submit_template`, `edit_template`, `delete_template`, `sync_templates`, `upload_media`, `send`, `parse_webhook`. Implementations: `meta_cloud` (WhatsApp), `smtp`, `ses` / `sendgrid` (pick one API provider first), `gmail_send`, `microsoft_send`, and a **`sandbox` provider for every channel** that behaves like the real one: it returns ids, sends status webhooks to Janus after a delay, and can be told to reject. All flows are built and tested on sandbox today; going live = add credentials and switch provider. No code change. |
| C2 | **WhatsApp connection modes.** (a) Embedded Signup via Janus's Meta app (business token by code exchange, one Janus webhook URL routed by WABA id); the feature is fully built but stays off until `META_APP_ID` / `META_APP_SECRET` / config id are set and App Review is passed. (b) The existing manual mode stays for companies with their own Meta app. One data model for both. |
| C3 | **One template model.** `message_templates` is the single store. `crm_email_templates` is migrated into it and its routes become thin wrappers. A template *family* groups language variants (Meta name + language). Instagram rows become `saved_reply` kind. |
| C4 | **Variables = mapping, not text.** A template stores `parameter_format` and a parameter list. Each parameter has a position or name (Meta-valid: lowercase, underscore), the CRM field it maps to (`contact.first_name`, …, from one variable catalogue shared with the email editor, sequences, automations and AI), a sample value, and a fallback. The editor shows friendly chips; the stored Meta body is generated. |
| C5 | **Meta is the source of truth for WhatsApp status.** Users cannot set approved / active / paused. Status, rejection reason, quality and category change only from Meta responses and webhooks; all changes are kept in history. Edit limits are enforced before calling Meta, with a clear message. |
| C6 | **One validator per channel, matching the official rules** (section 2), returning errors and warnings with the exact rule. The same validator runs on save, before submit and in the API. |
| C7 | **One outbound pipeline** for every channel and module (inbox, sequences, automations, broadcasts, invoices, AI agents). The `messages_outbound` log holds: tenant, channel, provider, template + version, recipient contact, rendered parameters, category, consent check, window check, estimated cost, provider message id and status timeline (queued, sent, delivered, read, failed, bounced, complained, unsubscribed). Sends are queued through the worker with idempotency and retries. Statuses come back by webhook. The customer timeline and analytics read this log. |
| C8 | **Compliance in the pipeline, not in screens.** Before any send, check in this order: consent (marketing needs opt-in), suppression list (unsubscribed, bounced, complained), WhatsApp 24-hour window (else an approved template), template status = approved and not paused, sending-domain authentication for bulk email. Marketing email automatically gets List-Unsubscribe headers plus a one-click endpoint, a footer with the company address and a plain-text part. |
| C9 | **Cost and quality.** A configurable rate card (category × country, editable when Meta changes rates) gives an estimated cost per send and per broadcast before confirming. Template quality and phone quality are shown, and sends are blocked automatically when Meta pauses a template. |
| C10 | **Permissions**: `templates:manage` (create/edit/submit), `channels:manage` (connect accounts, domains), `messages:send_marketing` (broadcasts/sequences with marketing templates, optionally through approvals), and normal inbox send for agents. |
| C11 | **AI-ready.** The AI can draft a template from a goal ("payment reminder in Hindi and English") and pre-check it against C6. It can never submit or send without a person or an approval. Template analytics feed the AI. |

## 4. Build prompt

```text
You are building the Templates and channel layer for Janus (WhatsApp via Meta Cloud API, and Email) to the official standards, so that going live later is configuration only. Read docs/plans/templates-meta-email.md first (findings, official requirements, decisions C1–C11). Read AGENTS.md, docs/modules.md and the Next.js guide in node_modules/next/dist/docs/ before frontend code. Where a Meta rule is marked "confirm at build time", open the current Meta developer page and follow it; record the link in code comments.

RULES
- Module boundaries: other modules are used only through their overview.py or service.py. tests/test_module_boundaries.py must not get worse.
- Every new tenant table gets forced RLS with the tenant_access policy and grants to janus_app (and janus_worker where the worker touches it). tests/test_rls_coverage.py must pass.
- Migrations take the next free number and have a downgrade and a backfill.
- Every new route goes into the regex allowlist in app/api/backend/[...path]/route.ts.
- Secrets (tokens, app secrets, SMTP and API keys) are encrypted at rest the way whatsapp/service.py does it, never logged and never returned to the browser.
- Outbound HTTP goes only to fixed official hosts per provider.
- Audit every change with audit.service.record().
- Design system: components/ui and components/shared. Radius tokens stay 0. No emojis. User-facing word is "Customer".
- Keep what works today: webhook verification, the signature check, the 24-hour window, opt-in, and the inbox.
- Do not touch other people's uncommitted changes (sequences, activities, web forms are in progress).

BACKEND
1. C1 provider adapters:
   - A ChannelProvider contract with implementations meta_cloud, smtp, one email API provider (choose SES or SendGrid and justify it), gmail_send, microsoft_send and sandbox.
   - The sandbox provider simulates ids, delays, approvals, rejections, delivery/read/bounce statuses and webhooks, so every flow below is testable end to end today.
2. C2 WhatsApp connection:
   - Embedded Signup flow (front-end launcher plus server code exchange for a business token, then storing WABA, phone numbers, token and webhook subscription). Enabled only when META_APP_ID, META_APP_SECRET and META_ES_CONFIG_ID are set.
   - Keep the manual mode.
   - One Janus webhook endpoint routes by WABA id. Keep the per-connection signature check in manual mode, and use the Janus app secret for Embedded Signup.
3. Webhooks: process messages, statuses, message_template_status_update, message_template_quality_update, template_category_update, phone number quality / messaging limit, and account updates. Write them into templates, connections and the outbound log, idempotently.
4. C3 data:
   - Migrate crm_email_templates into message_templates; keep /email-templates as a thin wrapper.
   - Add template families (language variants), parameter definitions (C4), provider ids per variant, status history, and edit counters.
   - Instagram rows become saved replies.
5. C4 variables: one variable catalogue service (CRM fields, deal, owner, company, invoice) used by templates, sequences, automations and AI. Renderer: template + record → provider payload, applying fallbacks, failing clearly when a required value is missing.
6. C5 + C6:
   - Validators per channel following section 2 of the plan.
   - Submit, edit, delete and sync for WhatsApp templates through the provider. Edit limits enforced. Meta statuses only (remove manual status setting for WhatsApp).
   - Media header samples via Meta's Resumable Upload.
   - Authentication templates use their own fixed form (OTP button type, expiry, no free promotional text).
   - Back off on 80008.
7. C7 + C8 outbound pipeline:
   - The messages_outbound log, a worker queue with idempotency and retries.
   - Pre-send checks in the order of C8.
   - Suppression list.
   - One-click unsubscribe endpoint (RFC 8058) and headers for marketing email; plain-text part; company address footer.
   - Sending-domain records: generate the SPF/DKIM/DMARC DNS values and check them.
   - Status webhooks for email (bounce, complaint, delivery) from the chosen provider.
   - The inbox send path moves onto this pipeline without changing its behaviour.
8. C9 rate card table (category × country, effective-from date) with seeded placeholders clearly marked "update from Meta's current rate card". Estimated cost per send and broadcast. Auto-block on paused or disabled templates.
9. C10 permissions: templates:manage, channels:manage and messages:send_marketing, seeded for owner/admin/sales manager and shown in the roles UI. Fix the sign-in requirement on POST /templates/validate.
10. Tests (sandbox provider):
    - template create → submit → approved by webhook → send → delivered/read
    - rejected with reason, then edit and resubmit; edit limits
    - category change webhook; paused blocks sends
    - 24-hour window; opt-in and suppression
    - unsubscribe one-click; email bounce suppresses
    - named and positional rendering with fallbacks
    - Embedded Signup code exchange (mocked HTTP)
    - RLS and permissions
    Run only these and directly affected tests.

FRONTEND
1. Templates page:
   - Status from the provider with rejection reason, quality, category-change notice and edit allowance ("1 edit available today, 7 this month").
   - Submit-to-Meta and Sync buttons.
   - Language variants as tabs.
   - Usage analytics: sent, delivered, read, replied, clicked.
2. WhatsApp editor:
   - Meta-valid name helper (auto-slug from the display name).
   - Category guidance; a separate authentication form.
   - Header types with media sample upload.
   - All button types (quick reply, URL static/dynamic, phone, copy code, OTP).
   - Variable chips mapped to CRM fields with sample values and fallbacks.
   - Live validation with the exact rule.
   - Preview identical to WhatsApp.
   - Estimated cost per message.
3. Email editor: transactional vs marketing type, sender identity from verified domains, subject/preheader, HTML with an auto plain-text part, unsubscribe and footer enforced for marketing, a test send to yourself, spam-risk warnings.
4. Settings > Channels:
   - WhatsApp: "Connect with Facebook" (Embedded Signup, shown as "available after Meta approval" while not configured) and manual connect. Phone number status, quality and messaging limit; webhook health.
   - Email: sending domain setup with DNS records and live checks; provider credentials; connect my mailbox (Gmail / Microsoft, send-only); suppression list viewer.
5. Mobile layouts for all of the above.

DONE MEANS
- With the sandbox provider:
  - A WhatsApp template designed in Janus goes draft → submitted → approved (webhook) → sent from the inbox and from an automation → delivered → read.
  - A rejection shows Meta's reason.
  - A paused template cannot be sent.
  - A marketing email carries one-click unsubscribe, and unsubscribing suppresses the next send.
- Switching the provider to meta_cloud / the real email provider needs only credentials (show the exact env vars and settings in docs/channels-go-live.md, with Meta App Review and Embedded Signup steps and the DNS steps).
- Verified in the browser at http://localhost:3011 (login Pankaj.1) on desktop and 375px, light and dark, with screenshots.
- Committed to the current branch, not pushed. Every commit uses only:
  git -c user.name="Pankaj Kumar" -c user.email="pankaj200321@gmail.com" commit ...
  No co-author, no AI attribution, no git config changes. Commit only your own files.
```

## 5. What to start with Meta now (no code needed)
1. **Create the Janus Meta app** with the WhatsApp use case. Meta gives a free **test number** that can send to up to five verified recipient numbers. Real Meta testing can start before Business Verification.
2. **Business Verification** of CuriousDevs in Meta Business Manager.
3. **Apply as a Tech Provider.** Request advanced access for `whatsapp_business_management` and `whatsapp_business_messaging` in App Review (needs a screencast of the Janus flow, which the sandbox build makes possible).
4. **Configure Embedded Signup** (config id) and the webhook URL. Subscribe to the fields in section 2.

## 6. Sources
- [Meta — Template components](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/components)
- [Meta — Template fundamentals](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/overview)
- [Meta — Template management (edit limits)](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-management/)
- [Meta — Template review](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/template-review/)
- [Meta — Authentication templates](https://developers.facebook.com/documentation/business-messaging/whatsapp/templates/authentication-templates/authentication-templates/)
- [Meta — Webhooks overview](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview)
- [Meta — message_template_status_update](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/message_template_status_update/)
- [Meta — message_template_quality_update](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/message_template_quality_update)
- [Meta — template_category_update](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/reference/template_category_update/)
- [Meta — Pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing)
- [Meta — Permissions](https://developers.facebook.com/documentation/business-messaging/whatsapp/permissions)
- [Meta — Embedded Signup](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/overview/)
- [Meta — Become a Tech Provider](https://developers.facebook.com/documentation/business-messaging/whatsapp/solution-providers/get-started-for-tech-providers)
- [Meta — App Review](https://developers.facebook.com/documentation/business-messaging/whatsapp/solution-providers/app-review)
- [Google — Email sender guidelines FAQ](https://support.google.com/a/answer/14229414)
- [AWS — Gmail / Yahoo bulk sender changes](https://aws.amazon.com/blogs/messaging-and-targeting/an-overview-of-bulk-sender-changes-at-yahoo-gmail/)
- [Google — Restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification)
- [Google — Gmail API scopes](https://developers.google.com/workspace/gmail/api/auth/scopes)
