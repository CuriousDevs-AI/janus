# Customer Chats: end-to-end plan

Date: 2026-11-29. Scope: the customer inbox in CRM & Sales (WhatsApp first, then email). This is
**not** team chat. Every chat is a customer conversation tied to a lead, a CRM workspace and an
owner.

**Inputs**
- A code audit of today's `whatsapp/`, `channels/`, inbox UI and worker.
- Research into WATI, AiSensy, Interakt, Gallabox, DoubleTick, Gupshup, 360dialog, Freshchat,
  respond.io and Meta's Cloud API docs (as of Nov 2026).
- Sources are listed at the end.

---

## 1. Where we are

| Area | Today |
|---|---|
| Meta WhatsApp inbound | **Works.** Signed webhook, queued, deduplicated, creates/merges contact and lead |
| Sending | **Works for Meta.** 24-hour window, opt-in check, idempotency, crash-safe ("unknown", never resent) |
| Status, priority, manual assign, notes, tags | Work; no audit trail on notes and tags |
| Realtime | **None.** Inbox polls every 5 s; filters only cover the current page of 50 |
| Auto-assignment of chats | **None.** `assigned_user_id` is only set by hand |
| CRM workspace | WhatsApp leads always land in the default workspace; visibility ignores workspace access |
| Media | Never downloaded: "[image message received …]" |
| Numbers | One per company |
| Opt-out | No STOP handling; suppression list never checked |
| Collaborators, @mentions, SLA, snooze, quick-reply management | Missing |
| Email channel, call tab in inbox | Toast-only stubs |
| Second pipeline (`channels/`) | **Dead and broken:** never fed, its worker would crash, separate connection table that can point at a different WABA than the inbox |
| Providers | Meta only; no BSP adapters; Embedded Signup not routed |

**Conclusion:** keep what works (signed ingest, idempotent queue, crash-safe sending). Replace the
two parallel models with **one channel-agnostic conversation model** and **one provider interface**.

---

## 2. What changed in the market (decides the design)

1. **Meta account model (live Sept–Oct 2026).**
   - One number can be shared with several partners. Each partner gets its own Messaging account (templates, billing, webhooks).
   - The business picks who answers service chats under "Conversation routing" in Meta Business Suite.
   - **Number migration between providers is no longer supported; you add a partner.**
   - So a customer on AiSensy, WATI or Interakt can **add Janus as a partner on the same number**. We do not need each vendor's private API for the inbox.
   - Until routing points to us, our free-form replies fail with error **131070** and we get no inbound webhooks. Template sends still work.
2. **Coexistence.**
   - The same number keeps working in the WhatsApp Business **phone app** and on the API: history import, and `smb_message_echoes` for messages typed on the phone.
   - Most Indian SMBs are on the Business App today, so this is the easiest onboarding we can offer.
3. **Pricing (from 1 Oct 2026).**
   - Service and in-window utility messages are now charged, with 1,000 free service messages per number per month.
   - Indian accounts must be on INR billing by 31 Dec 2026, or Meta stops delivering their messages from 1 Jan 2027.
   - The inbox should show a **cost hint**.
4. **BSUID.** A WhatsApp user may arrive with a business-scoped user ID and **no phone number** (usernames). Contacts must be keyed on BSUID **or** phone.
5. **Vendor APIs.**

   | Vendor | Two-way inbox through its API? |
   |---|---|
   | 360dialog, Gupshup (v3/passthrough) | Yes. Near-Meta payloads |
   | WATI, DoubleTick | Yes. Own payloads |
   | Interakt, AiSensy | No. Templates out and events in only; no public session-send API |
   | Gallabox | Unverified |

**What sets us apart:** none of the Indian tools publish SLA timers or edit CRM stages from the chat.
A CRM-native inbox (lead, deal, tasks, owner, workspace in one place) with SLA and collaborators is
where we win.

---

## 3. Product: how a chat works

### 3.1 Every conversation has
- **Channel account:** the WhatsApp number or email inbox it came in on.
- **CRM workspace:** set **per channel account**, for example Sales number → "Retail" workspace, Support number → "Service".
- **Lead:**
  - **New chat from an unknown person** → new contact and a new lead in that workspace (source `whatsapp`, with click-to-WhatsApp ad referral and campaign if present).
  - **Known contact with an open lead in that workspace** → the chat links to it.
  - **Known contact whose leads there are won or lost** → a new lead. This is configurable per account: new lead, or reopen the last one.
- **Assignee (always one)**, decided in this order:
  1. **Sticky owner:** the lead's owner, if active and available.
  2. **Rules:** per channel account, for example by keyword or ad campaign → team or person.
  3. **Round-robin** over the workspace's assignment members who are **available**: online, not on leave, under their max open chats.
  4. Nobody available → the **shared queue** (Unassigned view) and the account's fallback owner is notified.
  - **If the assignee has not replied after N minutes** (per account), it is reassigned by the same rules, and the history says so.
- **Collaborators:**
  - Teammates added to a chat. They see it in "Collaborating", get notified of new messages, and can write notes. Replying to the customer needs `chats:reply`.
  - An @mention adds the person as a collaborator.
- **Lifecycle:**
  - Status is **Open, Pending (waiting on customer), Snoozed (until a time), or Closed** (closing reason plus optional note).
  - A new customer message reopens a closed or snoozed chat and wakes it up.
- **SLA (optional per account):**
  - First-response and next-response targets, in business hours (company calendar).
  - Due-by shown in the list, with breach alerts.

### 3.2 In the thread (one timeline)
- **Customer and agent messages:** text, image, video, audio, document, location, contacts, interactive buttons and lists, reactions, and replies quoting a message.
- **Delivery ticks:** sent, delivered, read, failed. A failure shows the reason in words and what to do, for example "Window closed, send a template" (131047).
- **Internal notes:**
  - Yellow, labelled "Only your team sees this", with @mentions.
  - **Never sent.** They are stored as `kind=note`, which can never enter the send queue.
- **System events:** "Assigned to Neha by round-robin", "Rahul added Amit as collaborator", "Closed: deal won", "Lead moved to Qualified", "Reassigned: no reply in 15 min".
- **Messages typed on the phone app** (coexistence echoes) appear in the thread as the business's own messages.

### 3.3 Composer
- **24-hour window:** a countdown chip. When it closes, only templates are offered.
- **Templates:** variables pre-filled from the CRM (name, company, deal value, quote link), with preview, approved-only, and per account.
- **Quick replies:** typed with `/shortcut`, personal or shared, with a management screen.
- **Media:** attachments by drag and drop or paste, uploaded once and reused.
- **Notes:** a Note tab that turns the composer yellow.
- **Cost hint**, for example "Service message, free (612 of 1,000 left)".
- **Opt-out:**
  - Blocks sending with the reason: STOP received, `user_preferences` marketing opt-out, or error 131050.
  - STOP, UNSUBSCRIBE and Hindi equivalents ("band karo") are configurable.
- **Keyboard:** Enter sends, Shift+Enter adds a new line, `Cmd+K` searches, `A` assigns, `E` closes.

### 3.4 Inbox views
- **Views:** Mine, Unassigned, Collaborating, Mentions, Snoozed, Closed, All (by permission).
- **Filters:** workspace, channel account, tag, status, SLA due or breached, unread.
- Counts come from the server. Lists use keyset paging; search is server-side.
- **Right panel:**
  - **Lead:** stage (editable), owner, workspace.
  - **Open deal:** value and stage.
  - **Activities:** next activity and a "create task from this message" action.
  - **Customer details:** consent and opt-in proof, tags, past conversations, and Customer 360.
- **Agent status:** Available, Busy or Away (respected by routing), with a max-open-chats setting.
- **Phone:** a fully responsive layout (list → thread), installable PWA, push notifications through our existing web push.

### 3.5 Permissions (new)
`chats:read_own`, `chats:read_team`, `chats:read_all`, `chats:reply`, `chats:assign`,
`chats:manage_accounts`. Visibility = assignee, collaborator, or lead visibility through the
**same CRM scope** as the rest of CRM, including workspace membership.

---

## 4. Connecting WhatsApp (all providers)

| Way in | For whom | How |
|---|---|---|
| **A. Meta Embedded Signup v4 (Tech Provider)** | New numbers, **Business App users (coexistence)**, and numbers already on AiSensy, WATI, Interakt, Gallabox or DoubleTick (added as partner, then routed to us) | "Connect WhatsApp" button → Meta popup → we get code, WABA/messaging account and phone number id → exchange token, subscribe webhooks, register (or coexist) |
| **B. Meta direct with the business's own app** | Companies with their own Meta app / system-user token (today's flow) | Paste token, app secret and ids (kept, cleaned up) |
| **C. Passthrough BSP** | 360dialog, Gupshup customers who want to stay | API key; webhook in near-Meta format; same parser |
| **D. Proprietary BSP adapters** | WATI and DoubleTick customers (full two-way) | Their API key; their webhook mapped to our events |
| **E. Template-only adapters** | AiSensy, Interakt | Notifications and campaigns only; inbox marked "needs routing to Janus" |

**Recommendation:** build **A** first (it covers almost everyone), keep **B**, then **C**, then **D**
on demand, then **E** last.

**Needs from you:**
- Meta **Business Verification**.
- A Meta app with **advanced access** to `whatsapp_business_management` and `whatsapp_business_messaging` (**App Review**).
- **Tech Provider** onboarding.

This takes weeks, so it should start now, in parallel with the build. Until approved, we can onboard
10 accounts a week; after approval, 200 a week.

---

## 5. Architecture

### 5.1 One model (replaces both pipelines)
```
channel_accounts      one row per WhatsApp number or email inbox:
                      provider, external ids (WAAC, messaging_account_id, phone_number_id,
                      BSUID-ready), encrypted credentials, crm_id, routing rules, SLA,
                      business hours, capabilities, status, quality/limit tier
conversations         tenant, channel_account, contact, lead, crm_id, assignee, status,
                      snoozed_until, window_ends_at, sla_due_at, last_message_*, unread per user
conversation_members  collaborators (+ who added them, when), muted, last_read_message_id
messages              kind: customer | agent | note | system | echo; type: text | image | … ;
                      provider ids, reply_to, reactions, status, error, client_key (idempotent)
message_media         stored file (object storage), mime, size, provider media id, sha256
channel_events        append-only feed per tenant (for realtime replay; cursor = id)
contact_identities    (channel, value): phone, bsuid, email → contact
suppressions          (account, identity, reason, source, at); one list for all channels
```
- The old `whatsapp_*` tables migrate into this model.
- `channel_connections` and the dead `channels` worker are removed.
- Templates move to one `message_templates` table **per messaging account**, synced from the
  provider, with status from the webhook.

### 5.2 Provider interface
```python
class ChannelProvider(Protocol):
    capabilities: set[Capability]     # session_send, templates_api, media, interactive,
                                      # reactions, typing, coexistence, read_receipts
    async def verify_webhook(req) -> bool
    def parse_webhook(body, headers) -> list[InboundEvent]   # message, status, echo,
                                      # template_status, optout, account_alert, history
    async def send(account, OutboundMessage) -> SendResult   # one call, typed result
    async def templates(account) / create_template(...)
    async def upload_media(...) / fetch_media(...)
    async def mark_read(account, provider_msg_id, typing=False)
```
- Adapters: `meta_cloud` (A, B), `dialog360`, `gupshup`, `wati`, `doubletick`, `aisensy`,
  `interakt`, then `email_smtp` / `email_inbound`.
- Everything above the adapter (routing, leads, SLA, UI) is provider-agnostic.
- **Capabilities switch UI features off** for weaker providers instead of failing.

### 5.3 Reliability (the most important part)
- **Inbound:**
  - Verify the signature on the **raw bytes**.
  - Write the raw event (deduplicated on provider message id) and **return 200 within
    milliseconds**. Meta and BSPs retry for up to 7 days and resend to every subscribed app.
  - Processing happens in the worker.
- **Ordering:** per conversation, process in provider timestamp order, using a per-conversation
  advisory lock (as today).
- **Outbound:**
  - An **outbox per channel account**: queued → sending → accepted / failed / unknown.
  - Never auto-resend "unknown". Show it, and let the agent retry with the same idempotency key.
  - **Token-bucket rate limit per number** (80 mps default; 20 mps for coexistence numbers).
  - **Per-recipient pacing** for the pair limit (131056).
  - Back off on 130429 and 4 / 80007.
- **Retries:** exponential with jitter for retryable codes; a **dead-letter** state with a
  "replay" admin action; poison events never block the queue.
- **Media:** downloaded asynchronously right after inbound (provider URLs expire), checksummed,
  stored in object storage (S3-compatible; local volume for self-host), and served through
  short-lived signed URLs.
- **HA:**
  - API and worker are stateless and scale horizontally.
  - The worker splits into **lanes**: inbound, outbound, media, sla/timers. One slow lane
    (media) never delays sending.
  - Every claim uses `FOR UPDATE SKIP LOCKED`, so N workers are safe.

### 5.4 Realtime: no polling
- **Transport:** Server-Sent Events from the API (`/v1/chats/stream`). They work through our
  existing proxy and Caddy, auto-reconnect, and resume with `Last-Event-ID` from `channel_events`,
  so nothing is missed after a drop.
- **Fan-out:**
  - **Phase 1:** Postgres `LISTEN/NOTIFY`. Each API instance listens once and pushes to its
    connected browsers. No new infrastructure, and it works across several API instances.
  - **At scale:** swap in **Redis pub/sub** behind the same interface. Typing indicators and
    agent presence also move to Redis (they are ephemeral).

### 5.5 Redis, RabbitMQ, WebSocket: what we use and why
| Need | Choice | Why |
|---|---|---|
| Job queues (inbound, outbound, media) | **Postgres** (`SKIP LOCKED`, as today) | Transactional with the data (no "sent but not saved"), already HA with the DB, easily thousands of jobs per second; RabbitMQ would add a second source of truth and a failure point |
| Realtime to browsers | **SSE** | One-way server → browser is all an inbox needs; sending goes over normal HTTPS POST (idempotent). Plays well with proxies and mobile networks |
| Cross-instance fan-out | Postgres NOTIFY now, **Redis** later | Add Redis when we run more than ~3 API pods or need presence/typing |
| Presence, typing, rate-limit buckets at scale | **Redis** (phase 3) | Ephemeral, high-frequency, must not hit Postgres |
| WebSocket | Only if we add live typing *from* agents | Not needed for v1 |

### 5.6 Automations and agents
- **Events into the existing automation engine:** `chat.created`, `message.received`,
  `chat.assigned`, `chat.unanswered`, `chat.closed`, `optout`.
- **Actions:** send template, assign, add tag, add collaborator, create task, move lead stage,
  close.
- **AI agent hook (later):**
  - Suggested reply and summary on close (respond.io-style).
  - Bot-first, then handoff to a human with full context. The handoff is a system event.

### 5.7 Email (after WhatsApp)
- **Inbound:** forward your support address to `<account>@in.janus…`, received through an inbound
  webhook (Postmark/SES). Later: Gmail / Microsoft 365 OAuth.
- **Outbound:** an authenticated domain (SPF/DKIM/DMARC).
- **Threading:** `Message-ID`, `In-Reply-To` and `References`, then a token in reply-to, then
  subject and participants.
- **The same conversation model, inbox, routing and SLA.**

### 5.8 Compliance
- **Opt-in proof** per contact: source, time and text, under the DPDP Act (core duties from about
  May 2027).
- **Data:** erasure and export per contact; retention settings per account.
- **Credentials and audit:** credentials encrypted, row-level security on every table, and an audit
  record for every assignment, note, status and send.

---

## 6. Build order

| Phase | What | Done when |
|---|---|---|
| **1. Foundation** | One model and migration from `whatsapp_*`; remove the dead `channels` pipeline; provider interface with the Meta adapter (today's flow ported); workspace per number; new chat → lead in that workspace; **auto-assignment** (sticky → rules → round-robin → queue); collaborators; internal notes and system events in the timeline; Open/Pending/Snoozed/Closed; STOP opt-out and suppression; permissions using the CRM scope; SSE realtime with replay | All current WhatsApp tests pass on the new model, plus tests for each rule; no polling |
| **2. Inbox UI** | Three-pane inbox, views and server counts, composer (window countdown, templates with CRM variables, quick replies with management, notes tab, cost hint), right panel with lead/deal/tasks, agent status, keyboard shortcuts, phone layout and push | Real use end to end in the browser on desktop and phone |
| **3. Rich messages and scale** | Media in and out with object storage, replies, reactions, interactive messages, read receipts and typing, coexistence echoes and history import, SLA timers and auto-reassign on no reply, per-number rate limiting, worker lanes, dead-letter replay, Redis fan-out and presence | Load test: 50 msgs/s inbound per company without lag |
| **4. Connect any WABA** | Embedded Signup v4 (needs Meta approval, §4), multi-number, partner/routing guidance (131070), then 360dialog and Gupshup, WATI and DoubleTick, and AiSensy and Interakt template-only | A number already on WATI or AiSensy chats in Janus |
| **5. Email channel** | Inbound webhook, threading, SMTP/domain sending, then OAuth mailboxes | Email and WhatsApp side by side in one inbox |
| **6. Automations and AI** | Chat triggers and actions, AI suggestions and summaries, bot handoff | — |

Each phase ships with tests under the real database roles and a browser check, as in CRM Phase 2.

---

## 6a. Provider facts used by the adapters (checked Nov 2026)

| Provider | Send | Inbound | Webhook proof | Janus sets the webhook | Not possible |
|---|---|---|---|---|---|
| 360dialog | Cloud API on waba-v2.360dialog.io, `D360-API-KEY` | Meta format | Our secret header | Yes (`/v1/configs/webhook`) | — |
| Gupshup v3 | Cloud API at `/partner/app/{appId}/v3/message`, app token | Meta format + `gs_app_id` | Our secret header | Yes (`/subscription`) | — |
| WATI v3 | Own API on the account's `*.wati.io` host, Bearer | Own format | None offered (secret URL) | No (dashboard) | Read receipts |
| DoubleTick | Own API, our own message id | Own format | Our secret header | Yes (`/v2/webhook/register`) | Read receipts |
| AiSensy Project API | Cloud API shape, project password | Own envelope | HMAC (shared secret) | No (dashboard) | Files out (public links only), read receipts |
| Interakt | Templates only, no template list | Own format | HMAC (our secret) | No (dashboard) | Any send from Janus |

To verify on live accounts: 360dialog phone-level webhook path, Gupshup header name and
mark-read content type, WATI inbound media fields, DoubleTick and Gupshup media link auth,
AiSensy inbound media fields and plan gating.

## 7. Open questions
1. **Meta Tech Provider:** do you want Janus registered as a Tech Provider (needed for Embedded
   Signup and coexistence)? Whose Meta Business account?
2. **Media storage:** S3 (or R2) for hosted deployments; local disk for self-host. Is that OK?
3. **Which BSPs first** after Meta? This should follow your first customers' providers.
4. **Default rule for a known contact with a closed lead:** new lead (recommended for sales) or
   reopen?
5. **Default "no reply" reassign time:** 15 minutes in business hours?

## Sources
- Meta:
  - [account model evolution](https://developers.facebook.com/documentation/business-messaging/whatsapp/account-model-evolution/)
  - [pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing.md)
  - [BSUID](https://developers.facebook.com/documentation/business-messaging/whatsapp/business-scoped-user-ids)
  - [Embedded Signup](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/overview.md)
  - [coexistence](https://developers.facebook.com/documentation/business-messaging/whatsapp/embedded-signup/onboarding-business-app-users.md)
  - [webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview)
  - [throughput](https://developers.facebook.com/documentation/business-messaging/whatsapp/throughput)
  - [messaging limits](https://developers.facebook.com/documentation/business-messaging/whatsapp/messaging-limits)
  - [error codes](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes)
- Vendors:
  - [WATI round robin](https://support.wati.io/en/articles/11463042-automatic-chat-assignment-round-robin)
  - [WATI statuses](https://support.wati.io/en/articles/11463004-understanding-chat-statuses-in-team-inbox)
  - [WATI webhooks](https://docs.wati.io/reference/webhooks)
  - [WATI on WAME](https://support.wati.io/en/articles/18470818-understanding-the-new-whatsapp-business-platform-account-structure-whatsapp-account-model-evolution-wame-2026)
  - [AiSensy live chat](https://aisensy.com/features/live-chat)
  - [AiSensy API](https://aisensy.com/tutorials/api-reference-docs)
  - [Interakt APIs/webhooks](https://www.interakt.shop/resource-center/interakt-apis-and-webhooks-an-overview/)
  - [Gallabox inbox](https://docs.gallabox.com/conversations/team-inbox)
  - [DoubleTick availability](https://learn.doubletick.io/chat-management/understanding-agent-availability-web-and-android)
  - [DoubleTick webhooks](https://docs.doubletick.io/reference/messaging-webhooks-1)
  - [Gupshup SLA](https://console-docs.gupshup.io/docs/chat-management-sla.md)
  - [Gupshup passthrough](https://partner-docs.gupshup.io/docs/whatsapp-passthrough-apis-for-partners)
  - [360dialog webhook](https://docs.360dialog.com/docs/messaging/webhook)
  - [360dialog migrations](https://docs.360dialog.com/docs/hub/migrations/move-a-number-to-360dialog-from-another-provider.md)
  - [Freshchat SLA](https://crmsupport.freshworks.com/support/solutions/articles/50000005388-setting-up-response-sla-in-freshchat)
  - [respond.io inbox](https://respond.io/help/inbox/collaborating-with-your-team-in-inbox.md)
- India:
  - [DPDP Rules 2025](https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf)
