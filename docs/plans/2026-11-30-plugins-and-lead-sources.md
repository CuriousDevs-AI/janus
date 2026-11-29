# Plugins in Business Management, Lead Sources in CRM

30 Nov 2026 · written as the CEO, CTO and product lead would, after research into the top Indian
lead sources, WhatsApp and email routes, CRMs people move from, and how HubSpot, Zoho, LeadSquared,
Kylas, Freshsales and Pipedrive present this. Sources for every external fact are in the research
notes kept with this plan (section 9).

## 1. The decision

**Connect once, for the company. Switch it on where it is needed.**

| Layer | Where | Who | What happens there |
|---|---|---|---|
| **Plugins** | Business Management → Plugins (new) | Owner, admin | The catalogue of everything Janus connects to. Connect an account (several per plugin: 3 WhatsApp numbers, 2 Meta ad accounts, 2 IndiaMART logins). See its health, last event, errors, token expiry, sync log. Test it. Disconnect it. |
| **Sources** | each workspace; for CRM & Sales: **Lead Sources** | CRM admin, sales manager | Only switches: turn a connected account **on for this CRM**, choose **which CRM pipeline** its leads go to, starting stage, **who gets them** (fixed person, round-robin, by city/product/form), the source label, and field mapping. |
| — | CRM Management → Integrations | — | **Removed.** Its job moves to Plugins. |

A CRM admin who wants a source whose plugin is not connected sees **"IndiaMART is not connected
yet. An admin connects it in Business Management → Plugins"**, with a button for those who may.

Later workspaces use the same plugins: Finance switches on Razorpay or Tally, HR a biometric
device, everyone Google Calendar. The catalogue grows; the shape stays.

## 2. What exists today (inventory)

Janus already has more than its menus show, but split across three places:

- `source_connections` (webhooks, embed forms, REST API keys, CSV, telephony presets for Exotel,
  Knowlarity, MyOperator, Tata Tele, Google Ads lead forms, Zapier, Make) with a solid pipeline:
  receipts, idempotency, raw events, worker, retries, health, test checklist.
- `whatsapp_connections`: **real** multi-number WhatsApp (Meta Cloud direct, Meta Embedded Signup
  with coexistence, 360dialog, Gupshup, WATI, DoubleTick, AiSensy, Interakt) and email inboxes
  (SMTP out, forwarding in), each with its own CRM, routing, SLA and health.
- `channel_connections`: a second, mostly unused table for the same WhatsApp and email accounts;
  template submission to Meta reads it, so it cannot see real numbers.
- Web forms (`crm_web_forms`) bypass the pipeline entirely.

Not built at all: IndiaMART, Meta Lead Ads, Google Sheets, JustDial and the other marketplaces,
Gmail/Outlook sign-in, any CRM migration, OAuth refresh of any kind.

Problems to fix on the way (all found in the code):

1. One source binds to exactly one CRM (`crm_id` column); no "connect once, use in several".
2. The CRM is read when the event is processed, not when it arrived; a retry after a change goes
   to the new CRM.
3. WhatsApp and email sources always show "needs setup" on Lead Sources (their CRM lives elsewhere).
4. Two tables for WhatsApp/email credentials; template approval uses the one real numbers are
   not in.
5. Web forms skip receipts, retries, round-robin and health.
6. Every repeat enquiry from a marketplace creates a new lead.
7. No token expiry or refresh anywhere; one encryption key with no rotation; webhook secrets ride
   in URL query strings, which end up in logs.
8. The same number or inbox cannot be connected in two group companies.
9. `integrations/[id]` is a mock page with invented sync events.

## 3. Data model (CTO)

```
plugin_connections            one connected account, company-wide
  id, tenant_id, plugin (indiamart | meta_lead_ads | whatsapp | email | google_sheets |
     google_ads | exotel | myoperator | tata_tele | justdial | tradeindia | webhook | website_form
     | csv | zoho_crm | hubspot | ...)
  label ("IndiaMART – Delhi branch", "+91 98…"), status (connected | needs_attention | disconnected)
  credentials_encrypted (MultiFernet, rotatable), token_expires_at, refresh_token_encrypted
  config jsonb (non-secret: page ids, sheet id, account id, poll cursor)
  last_event_at, last_error_at, last_error, health_checked_at
  created_by, created_at

plugin_routes                 where one connection's records go, per workspace
  id, tenant_id, connection_id, workspace ("crm_sales"), crm_id (which CRM pipeline)
  enabled, stage, owner_rule (fixed | round_robin | by_field), owner_rules jsonb
  source_label, field_mapping jsonb, filter jsonb (e.g. only these Meta forms / this IndiaMART
  product category), created_by
```

- `source_connections` stays as the **inbound endpoint** (public key, receipts, raw events) and
  gains `plugin_connection_id`; existing rows are migrated into `plugin_connections` + one
  `plugin_routes` row each, so nothing a customer set up breaks.
- `whatsapp_connections` rows become plugin connections (plugin = whatsapp or email); their
  `crm_id` and routing move to `plugin_routes`. `channel_connections` is folded in and dropped;
  template submission reads the real number.
- `raw_events` snapshots the **route** (CRM, stage, owner rule) at arrival.
- Repeat enquiries: a route option "add to the customer's open lead" (default for marketplaces)
  vs "always a new lead".
- Secrets: MultiFernet with key rotation; webhook token in a header, never the query string
  (keep the query form only where a provider allows nothing else, e.g. JustDial, and redact it
  from logs).

## 4. The catalogue (product)

Categories and the first plugins in each, India first. **Plug-and-play** says what the admin
actually does.

| Category | Plugin | How it connects | Plug-and-play |
|---|---|---|---|
| Marketplaces | **IndiaMART** | Push: paste one Janus URL in Lead Manager (OTP). Pull key as backfill and fallback; warn that an unused key expires in 7 days and push stops after 48 h of failures. | Paste once |
|  | **JustDial** | JustDial staff set the push. Janus gives a ready email to the account manager with the URL; a tolerant receiver (GET or POST). | Send one email |
|  | **TradeIndia** | API pull with User ID, Profile ID, key (confirm terms with TradeIndia first). | Paste three values |
|  | ExportersIndia, Sulekha, 99acres, MagicBricks, Housing.com, Shiksha, CollegeDekho | Staff-configured push where offered; otherwise the **email-forwarding plugin** parses their enquiry mails. | Email / forward |
| Ads | **Meta Lead Ads** (Facebook + Instagram forms) | Facebook Login for Business; pick Pages and forms; Janus subscribes webhooks and backfills 90 days. Multiple ad accounts and Pages. | Click and pick |
|  | **Google Ads lead forms** | Webhook URL + key per form (built today); Google Ads API pull later. | Paste per form |
|  | LinkedIn Lead Gen | After LinkedIn grants Lead Sync access. | Later |
| Messaging | **WhatsApp** | Meta Embedded Signup with coexistence (keep the phone app) as the default; existing BSPs (Gupshup, WATI, AiSensy, Interakt, 360dialog, DoubleTick) by API key. Several numbers. | Click (Meta) / paste key (BSP) |
|  | Instagram DMs, Messenger | Same Meta app, after review. | Click |
| Email | **Email inbox** | Forwarding address (works today) + SMTP for sending; Microsoft 365 sign-in next; Gmail sign-in after Google's verification. | Set a forward |
| Forms & sheets | **Website forms** | Janus form or embed (one pipeline with today's web forms). | Copy snippet |
|  | **Google Sheets** | Google sign-in with the narrow "this file" scope + file picker; new rows every few minutes. | Pick a sheet |
|  | Typeform, Google Forms | Typeform sign-in registers its own webhook; Google Forms through its sheet. | Click |
| Telephony | **Exotel, MyOperator, Tata Smartflo**, Knowlarity, Ozonetel | API key + webhook URL; calls from new numbers become leads with the recording. | Paste key + URL |
| Automation tools | **Zapier, Make, Pabbly Connect**, any webhook | Signed webhook; the universal fallback for anything not listed. | Paste URL |
| Bring your data | **Spreadsheet / CSV / Excel** | Guided importer: auto-detect columns (Hindi headers too), saved templates per old CRM, dedupe by phone/email, owner and stage mapping, dry run, undo a whole import. No 1,000-row limit. | Upload |
|  | **Zoho CRM**, **HubSpot**, **LeadSquared** | Sign in or paste keys; leads, contacts, companies, deals, activities, notes; same mapping screen. Zoho's India data centre handled. | Sign in |
|  | Salesforce, Pipedrive, Freshsales, Bitrix24, Kylas, TeleCRM, Meritto | Their export + a saved template in the importer. | Upload |
| Later: Finance | Razorpay, Cashfree, Tally (desktop agent), Zoho Books, bank statements | Partner sign-in, keys, agent. | — |
| Later: Everyone | Google Calendar, Outlook Calendar, Slack, Microsoft Teams | Sign in. | — |
| Later: Commerce | Shopify, WooCommerce, Amazon seller | Sign in / keys. | — |

Every connection shows: **Connected / Needs attention / Disconnected**, last lead received, last
error in plain words, token expiry, a **sync log** (received, created, added to an existing lead,
failed, with retry), and **Send a test lead**.

## 5. Build order

**Phase 0 — foundations (1–2 weeks).** Nothing new for the customer to learn; everything they
connected keeps working.
- `plugin_connections` + `plugin_routes`; migrate today's sources, numbers and inboxes into them.
- Business Management → **Plugins**: catalogue, connections per plugin, health, sync log, test.
- CRM → **Lead Sources** becomes the switchboard: on/off per CRM, pipeline, stage, owner rule,
  label, mapping, filters; the "connect it in Plugins first" warning.
- Remove CRM Management → Integrations and the mock `integrations/[id]`.
- Fix the problems in section 2: route snapshot per event, one WhatsApp/email table, web forms
  through the pipeline, repeat enquiries to the open lead, MultiFernet, header tokens.

**Phase 1 — plug-and-play without anyone's approval (2–3 weeks).**
IndiaMART (push + pull), JustDial guided setup, TradeIndia, Google Ads lead forms (moved),
telephony (Exotel, MyOperator, Tata Smartflo; Knowlarity, Ozonetel by webhook), website forms,
Zapier/Make/Pabbly, email forwarding parser for portals, WhatsApp BSPs (moved), the guided
importer, Zoho CRM import.

**Phase 2 — needs Meta/Google/Microsoft approval (start the paperwork now; build in parallel,
switch on when approved).** Meta Lead Ads, WhatsApp Embedded Signup at volume, Instagram DMs and
Messenger, Google Sheets, Microsoft 365 mail, Gmail.

**Phase 3 — migration and the rest.** HubSpot and LeadSquared importers; LinkedIn; then Finance,
calendar and chat plugins as those workspaces need them.

## 6. Paperwork to start now (lead times are weeks)

| With | What | Why |
|---|---|---|
| Meta | Business Verification → Tech Provider → App Review (leads_retrieval, pages_manage_metadata, pages_show_list, pages_read_engagement, ads_management, whatsapp_business_management, whatsapp_business_messaging, pages_messaging, instagram_manage_messages) → Access Verification | Lead Ads, WhatsApp onboarding beyond 10 new accounts a week, Instagram DMs |
| Google | OAuth brand verification (Sheets with the narrow scope); restricted-scope verification + annual CASA assessment for Gmail (about US$500 a year, several weeks) | Sheets now; Gmail later |
| Microsoft | Partner Center account + publisher verification (free) | Outlook / Microsoft 365 mail |
| IndiaMART | Ask to be listed in their CRM drop-down for Push | One-click instead of paste |
| JustDial, TradeIndia, Sulekha, 99acres, MagicBricks, Housing.com, Shiksha | Business conversations for documented push/pull | Turn "email your manager" into real setup |
| LinkedIn | Lead Sync API application | LinkedIn lead forms |

## 7. Decisions needed from you

1. Register Janus as a **Meta Tech Provider** (needs company documents for Business
   Verification). Recommended: yes, it is the only way "Connect WhatsApp / Facebook leads" is a
   click.
2. **Gmail**: pay for the annual Google security assessment now, or start with forwarding +
   Microsoft 365 and add Gmail later. Recommended: start the assessment now; ship forwarding today.
3. Open business conversations with IndiaMART and JustDial (who on your side).
4. Approve **Phase 0 + Phase 1** to build now.

## 8. Risks

- Meta and Google approvals can be refused or take longer; Phase 2 is built behind a switch so it
  never blocks Phase 0–1.
- Marketplaces without public APIs change formats without notice; receivers are tolerant, every
  failed event is kept and can be retried, and the connection turns "Needs attention".
- Migration touches every customer's existing sources; Phase 0 ships with a migration test over a
  copy of real data and keeps the old tables until it is verified.

## 9. Research notes

The full research (provider by provider, with links to official docs) and the code inventory
were gathered on 30 Nov 2026 and are summarised above; the key official sources:
IndiaMART Push/Pull API (help.indiamart.com), Meta Lead Ads retrieving and Access Verification
(developers.facebook.com), WhatsApp Embedded Signup and coexistence, pricing (Meta business
messaging docs), Google Ads lead form webhooks (developers.google.com/google-ads/webhook),
Sheets/Drive scopes and limits, Google restricted-scope verification and CASA, Microsoft publisher
verification, Zoho CRM Bulk Read, HubSpot usage limits, LeadSquared authentication and limits,
Exotel, MyOperator, Tata Smartflo and Ozonetel developer docs. Facts marked third-party in the
research (JustDial, TradeIndia, property and education portals, Kylas) must be confirmed with
those companies before they are built.
