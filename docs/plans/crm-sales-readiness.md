# CRM & Sales — readiness audit

Date: 2026-11-29. Scope: CRM Overview, CRM Workspaces, Lead Sources, Chats, Leads, Deals, Customers,
Activities, Forecast.

**Method**
- Four parallel code-and-API audits, read-only, each judging from four views: engineer, product, Indian SMB business, end user.
- A browser pass of all 9 pages, desktop and 375px.
- Every blocker below was re-checked by hand (marked ✔).

## Verdict

| Page | Verdict | Why, in one line |
|---|---|---|
| CRM Overview | Not ready | Reps see company-wide numbers; "Recent leads" shows the oldest ✔; won/conversion are all-time; UTC dates |
| CRM Workspaces | Not ready | Workspace membership is never enforced ✔; archive cannot be undone and hides nothing |
| Lead Sources | Not ready (Web Forms) / minor fixes (Sources) | Web form embed posts to a URL that doesn't exist ✔; Test/Retry buttons blocked by the proxy |
| Chats | Not ready | Email and Call tabs are fake (toast only); new outbound pipeline not connected; two WhatsApp connection tables |
| Leads | Not ready | Next page repeats page 1 ✔; stage change on detail page always fails ✔; stage changes reset requirement status; `/leads/{id}/detail` 500 ✔ |
| Deals | Not ready | Line items bypass visibility and rewrite won amounts without history; stages not validated; quotes have GST 0 |
| Customers | Not ready | Customer 360 returns 500 ✔; paging reaches 8 of 23 customers ✔; header cards wrong (pipeline includes won) ✔ |
| Activities | Not ready | Every picked time is shifted 5:30 h ✔; managers cannot reassign; automation tasks invisible; reminders do nothing |
| Forecast | Not ready | Page is still the old one: rep table field names wrong, targets double-counted across two stores, any rep can set the company target |

Nothing in CRM & Sales should be called "done" yet. The good news: most problems are **the same
seven mistakes repeated on many pages**. Fixed once, centrally, they disappear everywhere and stay fixed.

## Part A — Systemic problems (fix once, for every page)

| # | Problem | Where it shows up | One correct fix |
|---|---|---|---|
| S1 | **Paging cursor does not match the sort order** (`id > after_id` with a newest-first sort) | Leads ✔, Customers ✔ (Activities already fixed) | One shared keyset-paging helper in `core` (sort columns + id, opaque cursor, returns `nextCursor`), used by every list endpoint; a test that walks 3 pages with no repeats |
| S2 | **Stats, filters and sorts computed in the browser from one page of rows** | Customers cards ✔, Leads filters/sorts/due count, Dashboard (`useAllRows` up to 5,000 rows), Chats counts, Activities Analysis, Deals KPIs | Server endpoints for counts and aggregates (`/summary`) that use the same filters as the list; the browser never totals a page |
| S3 | **Access rules applied in some routes and not others** | Dashboard, Forecast, deal items, quotes, lead events/score, `/contacts`, `/duplicates`, chat assignment, filter-options | One scoping function (`visible_owners` + reporting lines + workspace membership) applied in a shared query helper, plus a test per endpoint that a rep cannot read or write another rep's record |
| S4 | **Workspace (`crm_id`) membership never enforced** | `crm_access.py` is called by no one ✔; every list accepts any `crm_id` | Enforce `visible_crm_ids` inside the same scoping helper (S3); 404 for workspaces the user cannot see |
| S5 | **Time zone handled ad hoc** (UTC "today", local-time parsing minus 5:30) | Activities form and snooze ✔ (all times wrong), reports.py, sources "today", forecast months, follow-up sync | All date logic through `core/calendar.py` (company timezone); the browser sends ISO with offset from one shared date helper; tests at 23:30 and 00:30 IST |
| S6 | **More than one source of truth** | Stages (lead vs deal stages, hard-coded probabilities, `janus.pipeline.v1` blob vs workspace config); targets (legacy table + goals); WhatsApp connection (two tables); "won" date (`updated_at` vs `won_at`); deal owner (lead vs deal) | One owner each: workspace pipeline config (stages + probabilities, validated); goals only; `channel_connections` only; `won_at` everywhere; `deals.owner_id` written on every reassignment |
| S7 | **Updates replace instead of patch** (missing fields fall back to defaults) | Lead stage change → 422 ✔; requirement status reset on every stage move; customer fields cannot be cleared | PATCH schemas where every field is optional and "not sent" differs from "set to null" (`model_fields_set`); one update helper |
| S8 | **Buttons that do nothing or call missing routes** | Chats Email/Call tabs, web form embed ✔, source Test/Retry, "Open in chat" (ChatPanel not mounted), `/leads/{id}/tags` 405 ✔, customer AI/memory panels, quotes "accepted" | A rule: no button without a working endpoint; a check that compares every `api()` path in the frontend with the proxy allowlist and the backend routes |
| S9 | **No tests for the new work** (activities, goals, channels) and a regression already slipped through (`/contacts/{id}/detail` and `/leads/{id}/detail` 500 after the activities refactor ✔) | All new modules | Tests ship with each change; the affected-test run is part of "done" |

## Part B — Page by page (blockers and majors; minors are in the audit transcripts)

### CRM Overview
- **Blocker:**
  - Every `/dashboard/*` route needs only `leads:read_own`, with no owner scoping (S3).
  - "Recent leads" reverses a newest-first list, so it shows the oldest leads ✔.
- **Major:**
  - The funnel has no `converted` stage, so 11 of 24 leads vanish.
  - Funnel counts (last 30 days, by lead) are mixed with values (all time, by deal).
  - "Open" means two different things on one screen.
  - "Won this period" and conversion are all-time.
  - Lead-quality "won" is always 0.
  - The growth chart is mislabelled.
  - UTC dates (S5).
  - The revenue trend skips months (28-day steps).
  - The workspace picker is ignored.
  - 5,000-row client loads, refreshed every 60 s (S2).
  - Won is dated by `updated_at` (S6).
- **Missing:**
  - A period picker (month/quarter/Indian FY)
  - "My numbers" for reps
  - Target vs achieved (from goals)
  - Invoiced/collected from Finance
  - Chat response time
  - Drill-down from every number to its list

### CRM Workspaces
- **Blocker:** membership is never enforced (S4). The detail page promises access control that does not exist.
- **Major:**
  - Archive has no restore route and hides nothing; sources keep sending leads to archived workspaces.
  - "Open Leads" ignores `?crm=`.
  - Pipeline stages are not validated; removing a stage orphans records; 2 deals are already in an undefined stage.
  - Slug clash can 500; member add can 500 on bad input.
- **Missing:**
  - Move leads between workspaces
  - Per-workspace assignment rules, sources, templates and goals
  - An archived list with restore

### Lead Sources
- **Blocker:** the web-form embed posts to `/api/v1/web-forms/{slug}/submit`, which does not exist ✔. It is also form-encoded while the API wants JSON. `redirectUrl` and `notifyEmail` are never used.
- **Major:**
  - Test/Retry buttons are blocked by the proxy (S8).
  - Deactivated forms vanish for good.
  - Public submit has no rate limit, origin check or required-field check (the Sources embed path has them, so there are two form systems).
  - Same-second submissions are merged by a weak idempotency key.
  - Permissions differ from the page.
  - "Need attention" ignores failing sources.
- **Missing:**
  - IndiaMART, JustDial, TradeIndia and Meta Lead Ads presets
  - Round-robin / territory assignment
  - UTM/campaign and cost per lead
  - A consent checkbox (DPDP)

### Chats
- **Blocker:**
  - The Email and Call tabs only show a toast; drafts and notes are lost.
  - The new outbound pipeline has no callers, so the inbox skips the suppression list.
  - There are two WhatsApp connection tables (S6).
  - "Open in chat" does nothing (`ChatPanel` is never mounted).
- **Major:**
  - An assigned chat is hidden from its assignee (visibility follows the lead owner).
  - The assignee is not checked against the tenant.
  - A customer without a lead gets a 500.
  - The list is ordered by id, not last message.
  - Unread is not cleared while a chat is open.
  - Counts and search cover the loaded 50 only.
  - Assign, tags and notes are hidden on phones and tablets.
  - Inbound STOP is ignored.
  - Messages attach to lost or converted leads.
- **Missing:**
  - Media
  - Janus-designed templates (known)
  - Auto-assign
  - An unread badge
  - First-response SLA
  - Create follow-up or deal from a chat
  - Broadcasts

### Leads
- **Blocker:**
  - Paging repeats ✔ (S1).
  - Stage change on the detail page always 422 ✔ (S7).
  - Every stage move resets requirement status (S7).
  - Dragging to "Converted" locks the lead with no deal.
  - Workspace access is not enforced (S4).
  - `/leads/{id}/detail` 500 ✔ (S9).
- **Major:**
  - Lead events, score and duplicates have no visibility check (S3).
  - Agents can run company-wide merge and score-all.
  - Unassigned leads are invisible to reps, and there is no claim queue.
  - Filters and sorts cover 25 rows only (S2).
  - "Overdue" includes tomorrow.
  - Follow-up tasks pile up and don't move on reassignment.
  - Bulk actions go one request per lead; bulk lost has no reason, so it 422s.
  - The owner list comes from `/members`, which managers can't read (403).
  - Scores are stale and wrongly weighted.
  - The duplicate finder can never match (unique indexes already prevent exact duplicates).
  - CSV import is naive: comma split, one request per row, `skipDuplicateCheck`.
  - `/leads/{id}/tags` returns 405 ✔.
- **Missing:**
  - IndiaMART/JustDial pullers
  - Assignment rules
  - Aging alerts
  - Server bulk actions with undo
  - WhatsApp template from the lead
  - Convert from the detail page
  - Log call/email

### Deals
- **Blocker:**
  - Line-item endpoints check the tenant only, so any rep can change another rep's deal amount.
  - Recalculating items rewrites the amount with no version, history or proper audit, including on won deals.
- **Major:**
  - Stages are not validated against the pipeline (S6).
  - Probabilities differ between the UI and the API (S6).
  - Nothing writes `deals.owner_id` (S6).
  - Automation-created deals skip lifecycle fields.
  - `deal_type`, `next_step` and `forecast_category` cannot be set or seen.
  - Quotes: GST hard-coded to 0, revisions reuse old items, any status change is allowed, acceptance does nothing to the deal, no visibility check, numbers race to a 500.
  - Deal page activities use `scope=mine`.
- **Missing:**
  - Quote → invoice with GST split
  - Quote PDF/send
  - Contact roles and multiple contacts
  - Owner change and splits
  - Renewal/upsell type
  - Next step on cards

### Customers
- **Blocker:**
  - Customer 360 returns 500 ✔ (S9).
  - Paging reaches 8 of 23 ✔ (S1).
- **Major:**
  - The "won" filter is always empty, and "active" includes won and lost.
  - Deal stage is a max() of strings.
  - The list and the 360 disagree on value.
  - The 360 leaks other reps' leads and deals; `/contacts` lists every phone number (S3).
  - Finance figures are matched by company name, so contacts sharing a company share dues.
  - Fields cannot be cleared (S7).
  - No GSTIN check.
  - No consent UI.
  - Header cards are wrong ✔ (S2).
- **Missing:**
  - Company/account with multiple contacts
  - Finance linked by `contact_id` with outstanding amount on the list
  - Dedupe on the 360
  - GST state
  - Consent with source
  - Renewal view

### Activities
- **Blocker:**
  - Times are shifted 5:30 h ✔ (S5).
  - The lead follow-up date drifts a day, and duplicate open follow-ups pile up.
- **Major:**
  - The manager role cannot reassign (needs `read_all`).
  - The assignee is not checked against the tenant.
  - Automation-created tasks are invisible (no assignee) and duplicate on retry.
  - Logged past calls and notes stay open forever (12 of 17 open items).
  - Analysis numbers are client-side and wrong.
  - Soft-deleted rows are counted in dashboard stats and scoring.
  - There is no edit in the UI.
  - Reminders do nothing.
  - On Sunday, "This Week" is empty and tomorrow lands in "Later".
- **Spec items missing:**
  - Quick add, keyboard shortcuts and the bulk UI
  - Drag to reschedule
  - Week time slots
  - A drawer with edit and history
  - Assignee, reminder and location fields
  - Swipe actions
  - Reminders, push and the 9:30 summary
  - Tests

### Forecast
- **Blocker:**
  - The rep table reads the wrong field names.
  - Targets are split across two stores and double-counted; goals edits are ignored.
  - Any rep can set the company target.
- **Major:**
  - The pipeline ignores the period.
  - "On Track" shows with no goal.
  - Weights are shown as 0.6%.
  - Probabilities are hard-coded.
  - Months use UTC.
  - No visibility or workspace rules.
  - Attribution comes from the lead owner.
  - Duplicate company goals are possible.
- **Still to build (Prompt 2 in `forecast.md`):**
  - Periods and the Bookings/Revenue switch
  - Categories, commit/best case and projection
  - Coverage
  - Submissions and adjustments
  - Snapshots and waterfall
  - Splits, schedules and health
  - The goals grid

## Part C — Order of work (so nothing is redone)

**Phase 0 — Regressions (today, small)**
- Customer 360 and lead detail 500s (update the two `list_activities` callers).
- Lead stage change 422 and the requirement-status reset (PATCH semantics on `LeadUpdate`).
- The 5:30 h time shift in the activity form and snooze.
- "Recent leads" order.
- `/leads/{id}/tags` 405.

**Phase 1 — The foundations from Part A (one change set, with tests)**
- S1: one paging helper on every list.
- S3 + S4: one scoping helper (owner, reporting line, workspace) on every read and write, plus rep-vs-rep tests.
- S5: every date through `core/calendar`, and one frontend date helper.
- S6: stages and probabilities from the workspace pipeline, validated; goals as the only targets; one WhatsApp connection table; `won_at` and `deals.owner_id` everywhere.
- S7: PATCH semantics everywhere.
- S2: server-side summary endpoints for every page header and filter count.
- S8: frontend-route vs proxy vs backend check in CI.

**Phase 2 — Page completeness, in this order**
1. **Leads and Customers:** assignment rules and claim queue, server bulk actions, real CSV import via `/sources/imports`, the account/company entity, consent UI, Finance link by `contact_id`.
2. **Deals and Quotes:** owner and splits, GST on quotes, quote → invoice.
3. **Activities:** edit drawer, reminders, quick add, manager reassign, automation tasks.
4. **Chats:** connect the outbound pipeline, a real email channel, STOP handling, mobile panel.
5. **Overview:** period picker, rep view, drill-downs.
6. **Lead Sources:** one form system, IndiaMART/JustDial.
7. **Forecast:** Prompt 2 on top of Phase 1.

**Rule for every change from now on:** the work is done only when it has tests, passes the rep-vs-rep access check, uses `core/calendar` for dates, uses the one source of truth for its data, and has been seen working in the browser at desktop and phone width.

## Status — 2026-11-29

**Phase 0: done.**
- Customer 360 and lead detail no longer return 500.
- Changing only a lead's stage keeps every other field.
- Times are saved as the India time the user picked, whatever the browser's time zone.
- A new follow-up replaces the open one; the lead's date is the India day.
- "Recent leads" shows the newest first.
- `GET /leads/{id}/tags` works.
- Close dates show as dates.
- Tests: `tests/test_crm_phase0_regressions.py`.

**Phase 1: done, except the WhatsApp connection merge (see "Carried over").**
- **S1 paging:** `core/paging.py`. `after_id` means "after this row" in the list's own sort. Used by Leads (all four sorts), Customers and Chats (now newest message first).
- **S3/S4 access:** `crm_access.crm_scope()` combines owners, reporting reach and workspace membership. It is used by:
  - the Dashboard reports, Forecast, and the Leads, Customers, Deals and Activities lists;
  - the single-lead lookup;
  - deal items, quotes, lead events and score, `/contacts`;
  - duplicates (company-wide reach only);
  - chat and task assignment (assignee must be an active member, and within the assigner's reach).

  An unknown or forbidden workspace returns 404.
- **S5 dates:** `org.overview.company_calendar`. Reports, the sources "today" count and quiet leads use the company day. In the frontend, `lib/today.ts` has `istToIso`, and `isOverdue` is now separate from `isDue`.
- **S6 single sources:**
  - `won_at` everywhere: reports, Forecast, Team Today.
  - Stages and probabilities come from the workspace pipeline: validated, a stage still holding deals cannot be removed, and deals cannot leave the pipeline. The Deals page reads and saves the workspace pipeline.
  - Goals are the only targets (no double counting; `goals:manage` to set; concurrent saves serialised).
  - A deal and its open follow-ups follow the lead on reassignment.
- **S7 partial updates:** customers (GSTIN, terms and credit limit can be cleared) and leads. GSTIN format is checked.
- **S2 server counts:** `/leads/summary` and `/customers/summary` drive both page headers.
- **S8 route check:** `npm run check:api` (`scripts/check-api-routes.mjs`). In CRM it unblocked source Test/Retry. Outside CRM it currently lists 51 calls, mostly Team Chat, Agents and Portfolio.
- **Tests:** `tests/test_crm_phase1_foundations.py` covers rep-vs-rep isolation, paging, workspace 404, won_at, goals, pipeline validation and assignment. The wider affected suite shows no regressions against the last commit.

**Carried over**

| Item | Where it is handled |
|---|---|
| Single WhatsApp connection table (`whatsapp_connections` vs `channel_connections`) | Phase 2 Chats, together with connecting the outbound pipeline (template ops and sandbox depend on `channel_connections`) |
| 2 existing deals in stage `contacted`, which is not in the pipeline | Need a one-time move: choose the right stage, or add `contacted` to the pipeline |
| Dead frontend components never rendered (`pipeline-strip`, `ai-ops-panel`, `customer-ai-panel`, `customer-memory-panel`) | Delete, or build their routes |
| Lead "converted on board drag" lock; lead-detail owner list from `/members` (403 for managers) | Phase 2 Leads |
