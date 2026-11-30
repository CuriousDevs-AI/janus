# CRM Sequences: audit, market research, and a build plan

Date: 2026-11-29. Branch audited: `qa/20261127-2214` (HEAD 04524b9). No code was changed.

**In one line:** Sequences today are just a list of templates and delays plus an "enrolled" flag. Nothing ever runs them. No worker job reads the enrollments, nothing sends a message, and nothing stops on a reply. The web page cannot even create a sequence (the server rejects the form with a 422 error). The good news is that most of what a real sequence needs already exists elsewhere in Janus: the chat sending queue and worker, STOP handling, consent fields, business hours, activities with `source='sequence'` and `source_key`, and the workflow engine's step framework. The work is mostly wiring those parts together, not building new infrastructure.

---

## 1. Code audit

### 1.1 What exists

| Layer | File | What it does |
|---|---|---|
| Tables | `backend/migrations/versions/0101_crm_enterprise_wave2.py` (`crm_email_sequences`, `crm_email_templates`), `0119_sequence_enrollments.py` (`crm_sequence_enrollments`, `crm_sequence_step_executions`) | `steps` is a JSON list of `{templateId, delayDays, delayHours}`. An enrollment has a `current_step`, a `status` and `next_step_at`. Each step execution is unique on `(enrollment_id, step_index)`. |
| RLS | `0121_rls_for_newer_tenant_tables.py:44-54` | All four tables have the `tenant_id = app_tenant()` policy and are granted to `janus_app`. **`janus_worker` gets nothing on them** (`WORKER_TABLES` at line 79 lists only activities and tags). |
| Models | `backend/janus_api/crm/models.py:623-670` | `EmailSequence`, `SequenceEnrollment`, `SequenceStepExecution`. |
| Schemas | `backend/janus_api/crm/schemas.py:1290-1355` | `SequenceStepIn` only has `templateId`, `delayDays` and `delayHours`. `SequenceIn` uses `extra="forbid"` and has no `active` field. |
| Service | `backend/janus_api/crm/sequences.py` (294 lines) | Create, read, update and soft-delete sequences; enroll, list, stats and unenroll. **It does not execute anything.** |
| Router | `backend/janus_api/crm/router.py:1508-1601` | 8 endpoints. Reading needs `leads:read_own` and writing needs `leads:write` (lines 49-50). |
| Proxy | `app/api/backend/[...path]/route.ts:19` | `sequences(\/\d+(\/(enroll|enrollments(\/\d+)?|stats))?)?` |
| UI | `app/(app)/sequences/page.tsx` (680 lines) | Card and list views, a builder dialog (email template plus days/hours), an enroll dialog and an enrollments panel. |
| Nav | `lib/nav-config.ts:79` | "Sequences", gated on `settings:manage`. |
| Types | `lib/api/types.ts:778-784, 1012-1032` | |
| Audit labels | `backend/janus_api/audit/events.py:66-68` | Only created, enrolled and unenrolled. |
| Tests | none | `grep -rl sequence backend/tests` returns nothing. There are no e2e tests either. |

### 1.2 What actually happens, request by request

1. **`POST /v1/sequences` from the page fails.** `page.tsx:101` sends `{name, description: null, steps, active}`. `SequenceIn` (`schemas.py:1300-1304`) has `extra="forbid"` and `description: str`, so `active` is an unknown field and `null` is not a string. The server answers 422. **Nobody can create a sequence from the UI.** "Duplicate" fails the same way (`page.tsx:141-144` sends `active:false`). The API only works when called by hand with exactly `{name, description:"", steps}`.
2. **New sequences are active straight away.** The model default is `active=True`, but the draft in the UI starts with `active:false` (`page.tsx:34`), so the UI's intent and the server's behaviour disagree.
3. **Paused sequences vanish.** `list_sequences` filters `active IS TRUE` (`sequences.py:36`). Pausing from the UI (`page.tsx:128-136`) makes the card disappear on reload. As a result:
   - the "Paused" filter and the "Activate" button can never show anything (`page.tsx:277-292, 357-359`);
   - "Delete" (`sequences.py:101-117`) does the same as pause (it sets `active=False`), so a paused sequence and a deleted one look identical;
   - there is no way to un-pause.
4. **Deleting has no confirmation dialog** (`page.tsx:369`), no audit record, and does not stop the sequence's active enrollments.
5. **`templateId` is never checked.** `SequenceStepIn.templateId: str` (`schemas.py:1295`) can be any string, including an ID from another company. Nothing validates it on create or update. If the template is deleted later, the UI shows "Unknown template" (`page.tsx:347`).
6. **Steps reference the old `crm_email_templates` table, not the unified `message_templates` library** (`crm/template_models.py:23`, `/templates`, which covers email, WhatsApp and Instagram with approval status) and not Meta-approved WhatsApp templates. A step can only ever be an email.
7. **Enrolling** (`sequences.py:140-216`):
   - `int(lid)` on a non-numeric ID raises `ValueError`, which becomes a 500 (`sequences.py:158`).
   - There is no owner or CRM-workspace scope. An `agent` with `leads:write` can enroll any lead in the company, including other reps' leads and leads in CRM workspaces they cannot see. The rest of the CRM scopes through `service.visible_owners` (`service.py:275`) and `crm_access.visible_crm_ids` (`crm_access.py:14`).
   - Nothing checks `do_not_contact`, `email_opt_in` or `whatsapp_opt_in` on the contact (`models.py:106-111`), whether the lead is won or lost, whether the contact has an email address or phone, or whether the sequence has zero steps.
   - `contact_id=lead.contact_id if hasattr(...)` (`sequences.py:196`): `hasattr` is always true here, so the check is pointless.
   - Re-enrolling an enrollment that is `completed` or `cancelled` silently restarts it at step 0 (`sequences.py:183-190`), which would resend every message.
   - `next_step_at` stays `NULL`, so even a worker would never pick the enrollment up.
8. **`GET …/enrollments` and `…/stats`** have no owner scope: a `read_own` rep sees every enrollment. There is no pagination and no lead name in the response, so the UI joins against `/leads`.
9. **`/leads` returns at most 100 rows** (`router.py:84-96`, `Limit le=100`). The enroll dialog (`page.tsx:77, 224-228`) loads one page and searches it in the browser, so leads beyond the first 100 can never be enrolled. The enrollments panel shows `Lead #id` for anyone outside that page (`page.tsx:653`).
10. **Stats** count `active`, `completed` and `failed`. Cancelled enrollments (`sequences.py:281`) are included in `total` but in no other bucket. The schema has no `paused`, `replied`, `bounced` or `unsubscribed` status.
11. **Updating a sequence** while people are enrolled rewrites `steps` in place with no versioning, so `current_step` can end up pointing at a different step or past the end of the list. Updates are not audited (`sequences.py:73-98`).
12. **Permissions do not match across layers.** The nav and the UI's `canWrite` use `settings:manage` (`nav-config.ts:79`, `page.tsx:62`). The backend uses `leads:write`. Reps (the role `agent` = `leads:read_own, leads:write`, `org/service.py:96`) cannot see the page but can call every write endpoint.

### 1.3 Execution: nothing runs
- `worker/main.py:35-52` has no sequence job in any lane. Nothing anywhere reads `crm_sequence_enrollments.next_step_at` or writes `crm_sequence_step_executions`. The `ix_enrollment_worker` index (`models.py:653`) exists but nothing uses it.
- **No message is ever sent.** There is no email, no WhatsApp message and no call task.
- **Stop-on-reply does not exist.** Inbound chat and email handling (`whatsapp/ingest.py:511-517`) fires workflow events but never touches enrollments.
- **No timezone, business-hours, quiet-hours or weekend logic** exists in sequences. Business settings already store `timezone`, `businessHoursStart` and `businessHoursEnd` (`business/schemas.py:20-41`), and the engine has `_in_hours` (`business/engine.py:241-248`, IST, Monday to Saturday).
- **No idempotency.** The step-execution unique key is the right base, but nothing uses it.

### 1.4 Dead or duplicated code next to Sequences
- **`channels/outbound.py` `queue_send` is never called anywhere.** Nothing drains `messages_outbound` either (its docstring claims "one send path for every channel", but the only real path is the `whatsapp.models.Message` queue drained by `whatsapp/worker.py:33` through `claim_whatsapp_message()`). `channels/provider.py:3` also claims sequences use it. **Don't build sequences on `messages_outbound`.** Either merge it into the Message pipeline or delete it (see §3.4).
- **The one-click unsubscribe is broken.** `channels/unsubscribe.py:51` saves the suppression with `recipient = str(contact_id)`, but `queue_send` looks suppression up by the actual email address or phone (`outbound.py:61-66`). They never match, and nothing generates unsubscribe tokens (`generate_unsubscribe_token` has no callers).
- **There are two template stores:** `crm_email_templates` (`/email-templates`) and `message_templates` (`/templates`, with versions, approval status, channel and language). On top of that, the WhatsApp send path uses live provider templates by name (`whatsapp/service.py:712-720`).
- The proxy allows `automations/\d+/enrollment-preview`, but no backend route serves it.
- The page has fake or misleading copy:
  - `page.tsx:270` hard-codes "3-5 steps and 2-3 day delays … best open rates" with no data behind it;
  - `page.tsx:251` labels the **sum of every sequence's delays** "Longest cadence";
  - the title "Email Sequences" will be wrong once steps include WhatsApp and calls.

### 1.5 Parts Sequences must reuse, not copy
- **System send:** `whatsapp/automation.py:_send` (lines 259-423) already sends from a workflow, as the company, for both WhatsApp (approved template, or session text inside the 24-hour window) and email (SMTP or Postmark mailbox, threaded subject). It already checks DND, STOP (`thread.opted_out_at`), `whatsapp_opt_in`, the provider's capabilities and the template's parameter count. Its weakness is `client_key=f"wf:{run.id}:{random}"` (line 405), which is not idempotent. Sequences need a deterministic key.
- **Finding the thread:** `whatsapp/service.get_or_create_conversation` (`service.py:219`) finds or creates the chat for a connection and contact.
- **STOP:** `whatsapp/ingest.py:446-460` already sets `whatsapp_opt_in=False` on the contact and records the consent source. Ingest also flags auto-replies, out-of-office replies and bounces (`ingest.py:363`, the `automatic` flag), which lets stop-on-reply ignore out-of-office replies.
- **Activities:** `crm_activities` already allows `source='sequence'` and has `source_key` "so a retry adds nothing" (`crm/models.py:271, 294-296`). Reminders (`crm/reminders.py`) and the morning summary already pick activities up. That covers call and task steps.
- **Workflow engine:** `business/engine.py` `carry_out` steps, `enqueue_event`, the `claim_*()` SECURITY DEFINER claim pattern (`0047_workflow_runner.py:40-48`), and grants added in a migration (`0136_chat_automation_grants.py`).
- **Variables:** `channels/variables.py` (shared renderer) and `engine._fill`.

### 1.6 Security and tenancy gaps (summary)
1. No owner or CRM-workspace scope on enroll, list or stats (§1.2 items 7 and 8).
2. `templateId` from another company or an arbitrary string is accepted (§1.2 item 5). RLS stops it from being read, but it still corrupts the data.
3. The worker would fail with permission errors on the sequence tables (no `janus_worker` grants).
4. A non-numeric `leadIds` entry causes a 500.
5. Only create, enroll and unenroll are audited. Update, pause and delete are not.

---

## 2. Market research

| Tool | Step types | Stop rules | Timing | Notes |
|---|---|---|---|---|
| HubSpot Sequences | auto email, manual email, call task, LinkedIn task, general task | Unenroll on reply (out-of-office replies ignored) and on a meeting booked through the sequence's link; each can be switched on or off | Business days only by default (delays count business days), a send window in the rep's timezone, best-time optimisation from past opens | Sends from the rep's own connected inbox; per-mailbox limits. [create/edit](https://knowledge.hubspot.com/sequences/create-and-edit-sequences), [unenroll](https://knowledge.hubspot.com/sequences/unenroll-from-sequence) |
| Salesforce Sales Engagement (Cadence Builder 2.0) | call, email, LinkedIn, custom, screen flow | Main, positive and negative tracks; call outcomes (connected, voicemail, not interested, call back) and email events (open, reply, click) route the target; exit rules | Day and step based | Email A/B variants per step. [Trailhead: build](https://trailhead.salesforce.com/content/learn/modules/standard-cadences-for-sales-engagement/build-a-standard-cadence), [advanced](https://trailhead.salesforce.com/content/learn/modules/standard-cadences-for-sales-engagement/improve-cadence-strategy-with-advanced-options) |
| Zoho CRM Cadences | email, task, scheduled call, **WhatsApp message** | Automatic unenrollment, an end date, or custom criteria (field values or activity); re-enroll choice of resume or restart | Follow-ups run on days with conditions on earlier steps (opened, not replied) | Custom-view enrollment: records stay enrolled after leaving the view unless a criterion removes them. [FAQ](https://help.zoho.com/portal/en/kb/crm/faqs/automation/cadences/articles/faqs-cadences), [API](https://www.zoho.com/crm/developer/docs/api/v8/create-cadences.html), [resume/restart and criteria](https://help.zoho.com/portal/en/community/topic/new-in-cadences-option-to-resume-or-restart-follow-ups-when-re-enrolling-records-into-a-cadence-and-specify-custom-un-enrollment-criteria?page=75) |
| Freshsales Sequences | email, task, (classic/smart) conditional steps; max 25 steps | Defaults: all steps done, unsubscribed, replied, bounced; up to 8 custom exit conditions (AND/OR) | — | A contact who exits cannot be re-added. [entry/exit](https://crmsupport.freshworks.com/support/solutions/articles/50000002618-when-will-a-contact-enter-or-exit-a-sales-sequence-), [configure](https://crmsupport.freshworks.com/support/solutions/articles/50000002163-how-to-configure-a-sales-sequence-) |
| Apollo / Outreach | auto email, manual email, call, LinkedIn, action-item tasks | Reply, bounce, meeting booked, rulesets | Send schedules per sequence; per-mailbox hourly and daily caps (Apollo recommends ≤50 a day per mailbox) with backlog carry-over; manual tasks are created even outside the send window | [Apollo limits](https://knowledge.apollo.io/hc/en-us/articles/4409233349005-Email-Sending-Limits-Overview), [schedules](https://knowledge.apollo.io/hc/en-us/articles/4409477927309-Configure-a-Sequence-Sending-Schedule), [rulesets](https://knowledge.apollo.io/hc/en-us/articles/4409396858509-Create-Sequence-Rulesets) |
| Kylas | WhatsApp campaigns (up to 4 activities) on a Smartlist; drips mostly through partners (QuickReply, AiSensy, WATI) | Status-based | — | [Kylas WhatsApp campaign](https://support.kylas.io/portal/en/kb/articles/how-to-create-a-whatsapp-campaign-in-kylas-crm), [WATI x Kylas](https://support.wati.io/en/articles/11660678-how-to-integrate-wati-with-kylas-crm) |
| WATI / interakt-style tools | Drip of approved templates with delays; WATI keeps "Drip Campaigns" (an audience, with reports) separate from "Sequences" (automation-triggered) | Reply or stage change | — | [WATI drip](https://support.wati.io/en/articles/14734248-how-to-create-drip-campaigns-in-wati). Drips need the WhatsApp Business API, not the Business app ([respond.io](https://respond.io/blog/whatsapp-drip-campaign)) |
| LeadSquared | Drip and automation across email and WhatsApp templates; WhatsApp routing to reps | Trigger and stage based | — | [WhatsApp automation](https://www.leadsquared.com/learn/sales/whatsapp-automation/) |

**What applies specifically in India:**
- **WhatsApp outside the 24-hour window can only be an approved template.** Meta moved to per-message pricing on 1 July 2025 ([Meta pricing](https://developers.facebook.com/docs/whatsapp/pricing)). The Indian marketing rate is quoted inconsistently by secondary sources, so a sequence should estimate cost from Janus's own `whatsapp_rate_cards`.
- **Meta caps marketing templates per user for +91 numbers, across all businesses.** A capped message is not delivered and not billed, and the API returns an error code ([Freshworks explainer](https://crmsupport.freshworks.com/support/solutions/articles/50000009847-everything-you-need-to-know-about-meta-s-frequency-capping-for-whatsapp-business), [CleverTap](https://clevertap.com/blog/navigating-whatsapps-new-marketing-message-limits-a-comprehensive-guide/)). A sequence must treat that error code (Meta 131049) as "retry tomorrow, then skip", not as a failure. It should also prefer **utility** templates for genuine follow-ups.
- **Calls:** TRAI's TCCCPR amendment of 12 February 2025 puts promotional calls on the 140 series and service or transactional calls on the 1600 series, honours the DND registry, and bans ordinary 10-digit numbers for telemarketing ([TRAI PR 11/2025](https://cms.trai.gov.in/sites/default/files/2025-02/PR_No.11of2025.pdf), [JSA note](https://www.jsalaw.com/wp-content/uploads/2025/02/JSA-Prism-Telecommunications_February-2025_TCCCPR-amendments.Final_.pdf)). Janus should keep call steps as **tasks a rep carries out**, never as automatic dialling, and should show a warning when the contact is `do_not_contact`. I could not confirm a statutory calling-hours window from these sources, so the default business hours (09:30 to 18:30 IST) is a product default, not a legal rule.
- **DPDP Rules 2025** (notified 13/14 November 2025): withdrawing consent must be as easy as giving it, and the notice must link to a withdrawal. Most obligations apply from 13 May 2027 ([PIB](https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf), [JSA](https://www.jsalaw.com/wp-content/uploads/2025/11/JSA-Prism-InfoTech-November-2025-DPDP-Rules.Final_.pdf)). For sequences this means every email step carries a working unsubscribe link, WhatsApp honours STOP (which Janus already does), and the consent source is recorded.
- **Gmail and Yahoo bulk-sender rules:** RFC 8058 one-click unsubscribe on marketing mail, honoured within 2 days; SPF, DKIM and DMARC; spam rate below 0.1% and never 0.3% ([Google](https://support.google.com/a/answer/14229414), [Twilio FAQ](https://www.twilio.com/en-us/blog/insights/gmail-yahoo-updates-faq)). Per-mailbox daily caps protect small Indian teams who send from their own Google Workspace mailbox.

**What an Indian sales team actually needs:** WhatsApp-first steps using an approved template with variables. Calls as tasks in the rep's day, with outcomes that can branch. Email from the rep's or the shared mailbox. Steps counted in business days, in IST, between 09:30 and 18:30 and not on Sundays. Stop on reply on any channel, on STOP, on deal won or lost, and on a meeting booked. A "today" queue of tasks for each rep. Respect for DND and opt-in. Steps in Hindi or Hinglish (template language). Bulk enrollment from a filtered lead list or from a workflow ("new IndiaMART lead → start the 7-day sequence").

---

## 3. Proposal

The design rule: **one sequence engine, three step kinds, and reuse of the chat send queue, activities and the workflow engine.** Sequences are a CRM feature, not a parallel messaging stack.

### 3.0 Data model (one migration, `0137_sequences_v2`)

**`crm_email_sequences` is renamed to `crm_sequences`** (keep a view alias only if needed; nothing outside `crm/sequences.py` uses the table). New columns:
- `status` (`draft|active|paused|archived`), replacing the overloaded `active`. Migrate `active=true` → `active` and `false` → `archived`, because today a delete and a pause both store `false`.
- `owner_id`, `visibility` (`private|team|company`), `crm_id`.
- `settings` JSONB: `{businessDaysOnly: true, window: {start:"09:30", end:"18:30"}, days:[0-5], timezone:"Asia/Kolkata", stopOn:{reply:true, meeting:true, dealWon:true, dealLost:true, stageIn:[...]}, sendAs:"owner|enroller|fixed:<user>", dailyCap:{email:50, whatsapp:200}, reenroll:"never|restart|resume"}`.
- `version int`.

**New table `crm_sequence_steps`**, replacing the JSON list so that steps can be versioned and have per-step stats:
- `id`, `tenant_id`, `sequence_id`, `version`, `position`
- `kind` (`email|whatsapp|call|task`)
- `delay_minutes` (counted in business time when `businessDaysOnly`)
- `template_id` (FK `message_templates`, for email and WhatsApp; WhatsApp must be `status='approved'`)
- `config` JSONB: email `subject` override and `threaded` (reply in the same thread); WhatsApp `parameters` mapping (`["{{contact.first_name}}","{{lead.company}}"]`), `language`; call/task `subject`, `instructions`, `priority`, `dueInMinutes`
- `skip_if` JSONB (P1)
- `archived_at`

**`crm_sequence_enrollments`** gains:
- `sequence_version`, `contact_id NOT NULL`, `owner_id` (who the sends go out as), `crm_id`
- `status` (`active|paused|completed|stopped|failed`)
- `stop_reason` (`replied|meeting|deal_won|deal_lost|stage|unsubscribed|opted_out|dnd|bounced|manual|sequence_archived|no_channel`)
- `paused_until`, `last_step_at`
- `source` (`manual|bulk|workflow|api`)
- a unique index on `(tenant_id, sequence_id, contact_id) WHERE status IN ('active','paused')`, replacing the lead-based unique index so that history is kept
- an index on `(status, next_step_at)` without `tenant_id`, for the cross-company claim

**`crm_sequence_step_executions`** gains:
- `step_id`, `kind`, `status` (`scheduled|sent|delivered|read|replied|failed|skipped|task_created|task_done`)
- `message_id` (FK `messages`), `activity_id` (FK `crm_activities`)
- `scheduled_for`, `error_code`, `error`
- keeps the unique key `(enrollment_id, step_index)`, which is what makes execution idempotent

**Grants:** `janus_worker` gets `SELECT, UPDATE` on sequences, steps and enrollments and `SELECT, INSERT, UPDATE` on executions, plus sequence usage. Add the SECURITY DEFINER function `public.claim_sequence_enrollment()`, which returns `(id, tenant_id)` for the oldest due enrollment `WHERE status='active' AND next_step_at <= now() FOR UPDATE SKIP LOCKED`, using the same pattern as `claim_automation_execution` in `0047`.

**Data migration:** each old JSON step becomes an `email` step whose `template_id` maps from `crm_email_templates` to a newly created `message_templates` row with `channel='email'`. Steps whose template cannot be found are dropped and reported in the migration log.

### 3.1 P0 (all required before Sequences can be called done)

#### P0-1 Fix the broken basics
- **User story:** As a sales manager, I create, pause, resume and archive a sequence, and the list shows all of them.
- **Fix:**
  - the 422 on create (send only allowed fields; the schema accepts `status`);
  - archive and pause are separate actions; the list shows `draft`, `active` and `paused`, and archived only behind a filter;
  - archiving asks for confirmation ("12 people are in this sequence. Archiving stops them.") and stops their enrollments with `stop_reason=sequence_archived`;
  - every change is audited (`crm.sequence.updated|paused|resumed|archived`).
- **Delete:** the fake tip at `page.tsx:270` and the "Longest cadence" tile. Rename the page to "Sequences".
- **Permissions:** add `sequences:manage` (owner, admin, manager) to create and edit company or team sequences. Reps (`leads:write`) can create **private** sequences and enroll **their own visible leads** in any sequence they can see. The nav shows the page to `leads:read_own`, and the page itself hides controls the user cannot use. Fix `lib/nav-config.ts:79` and `page.tsx:62`.
- **Tests:** `test_sequences.py::test_create_from_ui_payload`, `test_pause_resume_listed`, `test_archive_stops_enrollments`, `test_rep_cannot_edit_company_sequence`.
- **Acceptance (browser):** as the owner, click "New sequence", fill it in and save; the card appears as Draft. Activate, then Pause; the card stays and shows Paused; Resume works. Archive asks for confirmation, then disappears from the default view and shows under the "Archived" filter.

#### P0-2 Multi-channel step builder
- **User story:** As a manager, I build "Day 0 WhatsApp template → Day 1 call task → Day 3 email → Day 5 WhatsApp template", with delays counted in business days in IST.
- **UI:** a full-page editor at `/sequences/[id]` instead of the modal, because the modal does not fit four step types on a phone.
  - **Left:** a vertical timeline of step cards (icon for the kind, "Day 3 · 10:00–18:30", template name and status chip, then a **Preview** of the rendered text using a sample lead).
  - **Right (or a sheet on phone):** the step editor.
    - **WhatsApp:** only `approved` templates from `/templates?channel=whatsapp`, a language picker, and one variable picker per `{{n}}` (`contact.first_name`, `lead.company`, `owner.name`, … from `channels/variables.py`). Shows a "Marketing" or "Utility" category chip and the estimated ₹ per message from `whatsapp_rate_cards`. A greyed-out template shows "Pending Meta approval".
    - **Email:** a template from `/templates?channel=email`, a subject override, and "Reply in the same thread" (default on for steps after the first).
    - **Call or task:** subject, instructions or script, priority, and "due within N hours".
  - **Settings tab:** business days only, send window, days of the week, timezone (defaulting from business settings `timezone` and `businessHours*`), stop rules (checkboxes), send-as, re-enroll policy.
  - **States:** empty ("Add the first step"), a template that is no longer approved (red chip on the card, and the sequence cannot be activated), an unsaved-changes guard, version notice ("Editing creates version 3; the 14 people already enrolled continue on version 2" in P0; P1 adds "move them to the new version").
  - **Phone:** a single column, step cards full width, the editor in a bottom sheet, primary actions in a sticky footer.
- **API:**
  - `GET /v1/sequences?status=&q=&owner=&after_id=&limit=` (paginated, with summary counts per sequence)
  - `POST /v1/sequences`
  - `GET /v1/sequences/{id}` (with its steps)
  - `PATCH /v1/sequences/{id}`
  - `PUT /v1/sequences/{id}/steps` (replaces the whole step list and bumps `version` if anyone is enrolled)
  - `POST /v1/sequences/{id}/activate`, which validates: at least one step; every template exists, belongs to this company and is approved; a WhatsApp number is connected if there is a WhatsApp step; a mailbox is connected if there is an email step. Errors come back as `{code, stepIndex}`.
  - `POST /v1/sequences/{id}/pause|resume|archive`
  - `POST /v1/sequences/{id}/duplicate`
  - `POST /v1/sequences/{id}/preview` with `{leadId, stepId}`, returning the rendered text.
  - Update the proxy regex in `app/api/backend/[...path]/route.ts`.
- **Tests:**
  - activation is refused for a pending template, a template from another company, a missing connection, or zero steps;
  - the version is bumped when steps change while people are enrolled;
  - the preview renders variables;
  - the business-day delay calculation (Friday 17:00 + 1 business day → Monday window start when Sunday is off; Saturday counts as a working day by default, matching `engine._in_hours`).
- **Acceptance:** build the four-step example and click Activate. If the WhatsApp template is pending, activation shows "Step 1: template is waiting for Meta approval". With an approved template it activates. Preview shows "Hi Ravi, …" for a seeded lead. The layout works at 375px.

#### P0-3 Enrollment with real checks
- **User story:** As a rep, I select leads in the Leads list and click "Add to sequence". Janus tells me who was added and who was skipped, and why.
- **UI:**
  - **Bulk action in the Leads list** (the existing selection bar): "Add to sequence" opens a picker. This uses the server-side filtered lead list and replaces the 100-row in-browser search.
  - **The lead or contact page** has a "Sequences" card: current sequence, step, next step time, and Pause, Resume and Remove.
  - **The sequence page** has an "Enroll" dialog with server-side search (`/leads?q=`).
  - **The result dialog:** "18 added · 3 skipped: 2 do-not-contact, 1 no WhatsApp opt-in (the sequence has a WhatsApp step) · 1 already in another sequence."
- **API:**
  - `POST /v1/sequences/{id}/enrollments` with `{leadIds|contactIds (≤500), startAt?, ownerId?}`, returning `{added:[…], skipped:[{id, reason}]}`.
  - The service:
    - scopes by `visible_owners` and `visible_crm_ids`;
    - validates numeric IDs (422, not 500);
    - skips when: `do_not_contact`; a WhatsApp step exists and (`whatsapp_opt_in` is false, or there is no `phone_e164`, or the thread has opted out); an email step exists and there is no email or it is on the suppression list; the lead is won or lost; the contact is already active in this sequence; or (P1) the contact is active in any sequence when the company setting `oneSequenceAtATime` is on;
    - sets `next_step_at` = first step time per the send window;
    - audits with counts.
  - Also: `GET /v1/sequences/{id}/enrollments?status=&after_id=&limit=` (paginated, returns lead name, company, owner, current step, next step time and stop reason), plus `POST /v1/enrollments/{id}/pause|resume|stop` and `GET /v1/leads/{id}/sequences`.
  - **Delete** the old `POST /sequences/{id}/enroll` and `DELETE …/enrollments/{eid}`, since the single UI caller moves in the same PR.
- **Workflow hook:** a new engine action `enroll_in_sequence` (`SUPPORTED["enroll_in_sequence"] = {"crm_sales"}` in `business/engine.py:34`) that calls the same service function as the workflow's `who` and returns skipped or added. This gives "IndiaMART lead created → start sequence" with no new trigger code.
- **Tests:** enrolling another rep's lead is refused for an `agent`; every skip reason; a non-numeric ID → 422; re-enroll is refused while active; the workflow step enrolls and is idempotent per run (key `wf:{run}:{step}`).
- **Acceptance:** select 5 leads in Leads, one of them marked Do not contact, and add them to the sequence. The dialog shows "4 added · 1 skipped (do not contact)". The lead page shows "Step 1 at Mon 10:00".

#### P0-4 Execution worker (sends really go out)
- **Job:** `crm/sequence_runner.py:run_once`, registered in a new `"sequences"` lane, or under `"timers"` in `worker/main.py:39`. Steps:
  1. `claim_sequence_enrollment()` → `set_context(tenant)` → load the enrollment, sequence and step for `sequence_version` and `current_step`.
  2. Re-check stop conditions **at send time**: DND, opt-in, STOP, suppression, deal won or lost, archived or paused sequence. If any applies, stop with the matching reason.
  3. Outside the send window, set `next_step_at` to the next window start and return.
  4. Insert the `SequenceStepExecution` with `ON CONFLICT (enrollment_id, step_index) DO NOTHING`. If it already exists, skip to step 6; this is what makes a crash and retry safe.
  5. Carry out the step:
     - **WhatsApp or email:** extract `whatsapp/automation._send` into a shared `whatsapp/outbound.py:send_system_message(db, thread, contact, account, spec, sender_id, client_key, marks)`. The workflow engine and sequences both call it. Use `client_key = f"seq:{enrollment_id}:{step_index}"` (deterministic) and `payload` marks `{sequence_id, enrollment_id, step_index}`. Find the thread with `get_or_create_conversation` on the sequence's chosen number or mailbox (setting `channelConnectionId` per kind). The existing `whatsapp/worker.run_once` then sends it. No new sender is needed.
     - **Call or task:** create an `Activity(kind='call'|'task', source='sequence', source_key=f"seq:{enrollment_id}:{step_index}", assigned_to=enrollment.owner_id, due_at=now+dueIn, lead_id, contact_id, crm_id)`. Reminders and the morning summary pick it up automatically. Whether the sequence waits for the task to be done (`waitForCompletion`, default true for calls) is P0: the next step is scheduled **when the activity is completed** (a hook in `crm/activities.complete_activity`, `activities.py:785`), or after `delay` if it is not set to wait.
  6. Advance `current_step` and compute `next_step_at` with the business-time calculation. After the last step, set `status=completed`.
- **Errors:**
  - provider errors on the Message (picked up through the existing status webhook) update the execution;
  - `template_unavailable`, `whatsapp_opt_in_required` or no connection → the execution is `failed`, the enrollment pauses with a reason, and the owner gets a notification;
  - Meta 131049 (marketing frequency cap) → retry the next business day, up to 2 times, then mark the step `skipped`;
  - per-mailbox `dailyCap` reached → move to the next window.
- **Grants:** see §3.0. Also `SELECT` on the tables `send_system_message` reads (contacts, conversations, source_connections, whatsapp_connections; these already exist for workflow chat steps under 0136) and `INSERT` on `crm_activities` (already in `0121 WORKER_TABLES`).
- **Tests (`test_sequence_runner.py`, sandbox provider):**
  - a due WhatsApp step queues exactly one `Message` even when `run_once` is called twice or crashes after the insert;
  - an email step queues a `kind='email'` Message with a threaded subject on step 2 or later;
  - a call step creates one Activity, the next step waits until it is completed, and completing it schedules the next step;
  - a send at 22:00 IST is moved to 09:30 the next working day;
  - DND set between enrollment and send → stopped with `dnd`;
  - the worker role can run the job (run under the `janus_worker` role, the same way `test_workflow_runner.py` does);
  - RLS: the worker never touches another company's rows after `set_context`.
- **Acceptance:** with the sandbox WhatsApp provider, enroll a seeded lead with a Day-0 WhatsApp step during business hours. Within a minute the chat in `/inbox` shows the template message marked "Sequence: Welcome drip". The enrollment shows step 2 with the correct next time. For a lead enrolled at 21:00 IST, the next time shows 09:30 the next working day.

#### P0-5 Stop rules
- **Reply:** in `whatsapp/ingest.py`, right after `automation.fire(... "chat_message")` (line 515) and only when `not automatic` (out-of-office replies and bounces are already flagged), call `sequences.on_inbound(db, contact_id, channel)`. That stops every active enrollment for the contact whose sequence has `stopOn.reply`, with `stop_reason=replied`. It also marks the latest execution `replied` and notifies the owner ("Ravi replied on WhatsApp, Welcome drip stopped"). A reply on **any** channel stops the sequence (HubSpot's behaviour).
- **STOP / opt-out:** the same hook on the `chat_opted_out` path → `opted_out`.
- **Unsubscribe:** fix `channels/unsubscribe.py`. The token covers `{tenant}:{contact}:email`; on POST, set `contact.email_opt_in=False`, add the contact's **email address** to the suppression list, and stop enrollments with `unsubscribed`. Email steps in sequences marked marketing get the `List-Unsubscribe` and `List-Unsubscribe-Post` headers and a footer link (reusing `build_email_headers` and `build_email_footer`), which the SMTP and Postmark sender must pass through. Add a public page `app/unsubscribe/[token]/page.tsx` with a confirm button that POSTs.
- **Bounce:** an email bounce flagged at ingest (`ingest.py:363`) → `bounced`, and suppress the address.
- **Deal won or lost, or stage:** hook `crm/deals.py:391-397` (where `enqueue_event` already fires) and the lead stage update into `sequences.on_lead_change`.
- **Meeting:** completing or creating an Activity with `kind='meeting'` for the contact → `meeting`.
- **Tests:** one per reason; an out-of-office auto-reply does **not** stop; a reply on email stops a WhatsApp sequence; the unsubscribe link suppresses the email address and a later email step is refused.
- **Acceptance:** with the sandbox, send an inbound "Yes interested" from the lead. The enrollment shows "Stopped · Replied" and the owner gets a notification. Open the unsubscribe link in a private window and confirm; the enrollment shows "Stopped · Unsubscribed" and the contact's consent shows email opt-out.

#### P0-6 Rep's "Today" queue and sequence reporting
- **Today:** the existing activities page gets a "From sequences" filter, which is just `source='sequence'`, with no new queue. Each call task shows the script, "Call" (the existing `calls/` browser call, which already blocks DND at `calls/service.py:120`), and outcome buttons (connected, no answer, call back, not interested). "Not interested" stops the enrollment with `manual`.
- **Sequence detail page tabs:** Steps | People | Report.
  - **People:** a paginated table (name, step, status chip, next time, stop reason, owner) with bulk pause, resume and stop. On phone it becomes a stacked list.
  - **Report:** per step, the number scheduled, sent, delivered, read, replied, failed and skipped, plus tasks created and done, all from executions joined to `messages.status`. Per sequence: enrolled, active, completed, the reply rate (replied ÷ enrolled) and stop reasons as a bar chart. Empty state: "No one has been through this sequence yet."
- **API:** `GET /v1/sequences/{id}/report?from=&to=` (IST days).
- **Tests:** the report counts match the seeded executions; a `read_own` rep sees only their enrollments in People and the report.
- **Acceptance:** after the P0-4 and P0-5 scenarios, the Report tab shows step 1 Sent 1 · Read 1 · Replied 1, and People shows the stop reason.

### 3.2 P1
1. **Branching on call outcome or email engagement** (Salesforce's positive and negative tracks, simplified): a step gets `skip_if`/`only_if` on `{prevStepOutcome in [...]}`, `{replied:false}`, `{opened:false}` (email opens need a tracking pixel: P1, off by default and disclosed). UI: an "Only if…" chip on the step card.
2. **Versioning: "move enrolled people to the new version"**, mapping by position.
3. **One sequence at a time** (a company setting) and **re-enroll policy** (never, restart or resume, as in Zoho).
4. **Personal mailbox sending:** send as the owner from their connected Gmail or Microsoft account (the `channel_connections` provider list already includes Gmail and Microsoft), with per-mailbox daily caps and backlog carry-over (Apollo).
5. **Manual-email step:** the draft is created as a task, and the rep edits and sends from the inbox composer.
6. **AI step writer:** "Write a 4-step WhatsApp + email follow-up for a solar EPC lead in Hinglish", generating drafts into `message_templates` (still submitted to Meta for approval). This reuses `whatsapp/assist.py`.
7. **Holiday calendar:** skip company holidays (`org.overview.company_calendar`, already imported in `crm/router.py:45`).
8. **Enroll from a saved lead view or a workflow trigger** "lead entered view", with Zoho's custom-view caveat (people leave when they no longer match, if set).
9. **Template health:** a webhook for a template paused or rejected → pause the affected sequences and notify the owner.

### 3.3 P2
1. A/B test the template variant in a step, with significance shown in the Report.
2. Best-time sending from past read times for each contact.
3. Sequence templates library (Indian playbooks: IndiaMART enquiry, demo no-show, quote follow-up, payment reminder; the last links to finance invoices).
4. A team leaderboard of reply rate by sequence and rep, linked to `dashboard/reps`.
5. SMS steps (DLT-registered templates) once an SMS channel exists. The `channel_connections` check constraint would need `sms`.
6. LinkedIn task steps (manual).

### 3.4 Delete or merge
- **Delete:** `crm_email_templates` and `crm/email_templates.py` and `/email-templates` after the 0137 migration moves rows into `message_templates`. Find any other caller with `grep email-templates` first; the sequences page is the only frontend caller found.
- **Merge or delete:** `channels/outbound.py` (`queue_send`) and the `messages_outbound` table are not used. Either fold the consent, suppression and window checks into the new `whatsapp/outbound.send_system_message` and drop `messages_outbound`, or keep the table only as a log. Do not keep two "central" send paths. `channels/provider.py:3` says otherwise and should be corrected.
- **Remove** the stale proxy entry `automations/\d+/enrollment-preview` (no backend route) unless something plans to use it.
- **Delete** the old JSON `steps` column, the old `/enroll` and `DELETE …/enrollments/{id}` endpoints, the `active` column, and `EnrollmentStatsOut` (replaced by the report).

### 3.5 Test list (P0)
- `backend/tests/test_sequences.py`:
  - create, read, update, archive and permissions;
  - activation validation;
  - enrollment skip reasons and scoping;
  - unsubscribe token round trip.
- `backend/tests/test_sequence_runner.py`:
  - idempotency;
  - send window and business days in IST;
  - WhatsApp, email and call steps on the sandbox provider;
  - frequency-cap retry;
  - the worker role and RLS.
- `backend/tests/test_sequence_stops.py`:
  - reply on each channel;
  - out-of-office ignored;
  - STOP;
  - bounce;
  - deal won or lost;
  - meeting;
  - archive.
- Extend `test_rls_coverage.py` to cover the new `crm_sequence_steps` table.
- Extend `test_workflow_runner.py` for the `enroll_in_sequence` action.
- UI smoke tests in the QA kit (`janus-test` area "Sequences") using the acceptance scripts above, on desktop and at 375px.

---

## Summary
1. Sequences never run. No worker job exists, so nothing is sent (email, WhatsApp or task) and nothing stops on a reply (`worker/main.py:35-52`; `crm/sequences.py` only stores data).
2. Creating a sequence in the UI always fails with a 422: the page sends `active` and `description:null` to a schema with `extra="forbid"` (`page.tsx:101` vs `schemas.py:1300`). Duplicate fails the same way.
3. Pause and delete both set `active=false`, and the list hides inactive sequences (`sequences.py:36,115`), so a paused sequence disappears and can never be resumed.
4. Enrollment ignores owner and CRM-workspace scope, DND and opt-in; a non-numeric ID gives a 500; `next_step_at` is never set; the enroll picker only sees the first 100 leads.
5. Steps can only be emails from the legacy `crm_email_templates`, `templateId` is never checked, and steps are unversioned JSON.
6. Neighbouring code is dead or broken: `channels/outbound.queue_send` has no callers, and the unsubscribe suppression is saved under the contact ID instead of the email address, so it never matches. The working pieces to reuse are the Message queue and `whatsapp/automation._send`, STOP handling, `Activity.source_key`, the business-hours settings and the `claim_*()` pattern.
7. The P0 list:
   - P0-1 fix the basics (create, pause, archive, permissions);
   - P0-2 builder with WhatsApp, email and call steps on approved `message_templates`, in IST business time;
   - P0-3 enrollment with consent checks, scoping, bulk add from Leads and a workflow `enroll_in_sequence` step;
   - P0-4 worker `claim_sequence_enrollment` with idempotent sends through the shared `send_system_message` and call tasks as Activities;
   - P0-5 stop rules (reply on any channel, STOP, unsubscribe fix, bounce, deal won or lost, meeting);
   - P0-6 sequence tasks in the activities page, plus the People and Report tabs.
