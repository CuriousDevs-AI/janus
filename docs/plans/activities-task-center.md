# Activities & Task Center — findings, gaps and build prompt

Date: 2026-11-29. Stage: CRM & Sales, after Overview, Workspaces, Lead Sources, Chats, Leads, Deals, Customers.

## Part 1 — Verified findings

Each finding was checked in code; the ones marked LIVE were also reproduced on the local stack
(localhost:3011 / :8011, tenant 1, 14 activities, 2 lead follow-ups).

| # | Finding | Proof |
|---|---|---|
| F1 | **Two separate task systems.** Lead follow-ups (`leads.next_follow_up_on`, set via `POST /leads/{id}/notes`) drive the dashboard "Today's calls" and "overdue follow-ups". Activities (`crm_activities.due_at`) drive the Activities page. Neither reads the other. A rep's day is split across two screens. | LIVE: dashboard says "2 overdue follow-ups need attention"; Activities > Overdue says "No overdue tasks". |
| F2 | **Paging is broken.** List is ordered `created_at DESC` but the cursor is `id > after_id`, so page 2 returns page 1 again. | LIVE: `limit=5` then `after_id=22` returned ids 26,25,24,23 — 4 of 5 duplicates. `crm/activities.py:85-89`. |
| F3 | **Page only ever sees the 100 most recently created activities.** API max is 100 (`limit=101` → 422). Today / Upcoming / Overdue / Calendar / Analysis are all filtered in the browser from those 100. An older task due today disappears once 100 newer ones exist. Analysis numbers are computed on the same 100. | LIVE 422; `crm/router.py:50`, `activities/page.tsx:97-125`. |
| F4 | **No access scoping on the list.** Leads use `visible_owners()` (own / team / all). `list_activities` ignores the actor entirely — a rep with `leads:read_own` sees every rep's calls and meetings. | `crm/activities.py:41-91`, compare `crm/service.py:223`. |
| F5 | **Anyone with `leads:write` can complete, edit or delete anyone's activity.** No owner or manager check. Delete is a hard delete and the UI does not ask for confirmation. | `crm/activities.py:184-260`, `activities/page.tsx:213,547`. |
| F6 | **`crm_activities` has no row-level security.** Tenant isolation rests only on the app's `WHERE tenant_id`. Leads, contacts, deals and lead_notes have RLS. 43 other tenant tables are also without it (all enterprise-CRM tables, AI tables, several team-chat tables). | LIVE: `pg_class.relrowsecurity = false`. Separate security task. |
| F7 | **CRM workspace filter not sent and wrong when sent.** The page never passes `crm_id`; the backend filters by `lead.crm_id`, so customer-only activities vanish when filtered. | `activities/page.tsx:97`, `crm/activities.py:75`. |
| F8 | **Complete always sends `outcome: "completed"`.** The call outcomes the schema supports (connected, no_answer, interested…) are never captured from this page. | `activities/page.tsx:202`, `crm/schemas.py:423`. |
| F9 | **Owner is always the creator.** `ActivityIn` has no owner field, so a manager cannot assign a task to a rep. | `crm/schemas.py:435`, `crm/activities.py:131`. |
| F10 | **Date only, no time.** Form uses `<input type="date">`; "call at 3 PM" cannot be set. | `activity-form.tsx:382`. |
| F11 | **Every activity needs a customer.** `contact_id` is required, so internal tasks ("prepare quote", "send samples") cannot be logged. | `crm/schemas.py:442`. |
| F12 | **No edit, open, reopen, reschedule or clear-due-date in the UI.** PATCH exists but no screen uses it; PATCH also cannot clear `dueAt` (None = skip). No reopen endpoint. | page has no edit path. |
| F13 | Owner filter matches by display name, built only from the loaded 100 rows. Week buckets in Analysis use an approximate week formula. | `activities/page.tsx:104,70`. |

## Part 2 — What a real sales rep's Task Center must do

The job: a rep opens Janus at 10 AM and within 5 seconds knows **who to call now, what is overdue,
and what is next** — then works through it without leaving the page.

### 2.1 One source of truth
- Activity is the single work item. A lead follow-up becomes an open activity (kind `call` by
  default) on that lead; `leads.next_follow_up_on` is kept as a derived field (earliest open
  activity date) so existing screens keep working.
- Dashboard "Today's calls", lead detail, customer detail and deal detail read the same API.
- Sequences, automations and (later) AI create activities with a `source`.

### 2.2 Views
1. **My Day (default)** — grouped list: Overdue · Now/This morning · This afternoon · Tomorrow · This week · Later · No date. Counts in the header.
2. **Board** — columns Overdue / Today / Tomorrow / This week / Later. Drag a card to reschedule.
3. **Calendar** — week (time slots) and month. Drag to move. Activities without time sit in an all-day row.
4. **Team** (managers) — per rep: open, overdue, done today, done this week, completion %, calls connected. Click a rep to see their list. Reassign in bulk.
5. **Analysis** — computed on the server over a chosen period, never from a page of rows.

Scope switch: **Mine / My team / Everyone**, shown only as far as the person's permission allows.

### 2.3 The task row / card
Kind icon · subject · customer name and phone · lead or deal chip · due time (red if overdue, with "2d overdue") · priority · owner avatar (team views) · source badge (Sequence, Automation).
Quick actions without opening anything: **Call** (tel:), **WhatsApp** (wa.me / inbox), **Done**, **Snooze**, **Open**.

### 2.4 Completing — the core loop
Clicking Done opens a small popover:
- Outcome, required for calls: Connected · No answer · Busy · Switched off · Wrong number · Call back later · Interested · Not interested.
- Note (optional), call duration (optional).
- **Next step**, prefilled by outcome: No answer → retry in 2 hours; Call back later → pick time; Interested → meeting or quote task in 2 days; Not interested → no next step and offer "Mark lead lost".
- One click saves the outcome, writes to the customer timeline, updates `lead.last_activity_at`, and creates the next activity.

### 2.5 Snooze / reschedule
Presets: 1 hour · This evening 5 PM · Tomorrow 10 AM · Next Monday 10 AM · Pick date & time. Each reschedule is recorded (count + history) so managers can see tasks pushed 5 times.

### 2.6 Create
- **Quick add bar** at the top: type "Call Ramesh tomorrow 3pm", pick customer from suggestions, Enter.
- Full form: kind, subject, customer (optional for kind `task`), lead / deal, date **and time**, all-day toggle, duration, priority, assignee (if permitted), reminder (none / at time / 15 min / 1 hour / 1 day before), description, meeting link / location for meetings.

### 2.7 Detail drawer
All fields editable inline, outcome and notes history, reschedule history, linked customer's recent timeline, Reopen, Delete (with confirm, soft delete).

### 2.8 Reminders
In-app notification and web push at `remind_at` (push module exists). Morning summary at 9:30 AM IST: "You have 12 calls today, 3 overdue".

### 2.9 Bulk and keyboard
Select many → Done, Reassign, Reschedule, Delete. Keys: `j/k` move, `x` select, `e` done, `s` snooze, `o` open, `n` new.

### 2.10 Mobile
Card list, sticky counts, tap-to-call, swipe right = Done (outcome sheet), swipe left = Snooze.

### 2.11 Rules
- See: own / team / all via the same `visible_owners()` the leads use.
- Change, complete, snooze: the owner, or someone who can see the owner's records with `leads:write` and team/all scope (manager).
- Reassign: managers only. Delete: owner or manager; soft delete; audited.
- All times stored UTC, shown and bucketed in **Asia/Kolkata** (later: per-company timezone).

### 2.12 Not in this stage
Google / Outlook calendar sync, AI "best time to call", recurring tasks, auto-dialer. Design the model so they fit later.

## Dependency (added 2026-11-29)

"My team" scope, manager rules and reassignment depend on real reporting lines. Those are built once
in `org` by **Prompt 1 — Revenue foundations** in `docs/plans/forecast.md` (decision D2), together
with the company calendar (D1, for IST / fiscal periods) and deal events (D4). Run that prompt
before or together with this one, and use `reports_under()` instead of inventing a separate team
model here.

## Part 3 — Build prompt

Copy everything below into a fresh session (or give it to the janus-builder agent).

---

You are building the **Activities & Task Center** for Janus (CRM & Sales workspace). Read
`docs/plans/activities-task-center.md` Parts 1 and 2 first — they are the findings and the spec.
Read `AGENTS.md` and the relevant Next.js guide in `node_modules/next/dist/docs/` before writing
frontend code; this Next.js version differs from what you know.

**Context you must respect**
- Stack: Next.js 16 app router (`app/(app)/activities/page.tsx`), FastAPI (`backend/janus_api/crm/`), PostgreSQL with row-level security via `app.tenant_id` (`core/tenancy.py`), Alembic migrations in `backend/migrations/versions/` (next number after the highest existing).
- Every new backend route must be added to the regex allowlist in `app/api/backend/[...path]/route.ts`, or it 404s from the frontend.
- Design system: existing `components/ui` and `components/shared` (PageHeader, MetricCard, EmptyState, SearchInput, Badge, Button, Select, Popover, Sheet). Border radius tokens stay 0 — never change `--radius`. No emojis in code or UI. User-facing word is "Customer", not "Contact".
- Do not remove working features or demo data from other pages. Do not touch unrelated uncommitted changes.
- Reuse `visible_owners()` from `crm/service.py` for scoping. Reuse `audit.service.record()` for every change.

**Backend**
1. Migration: on `crm_activities` add `assigned_to` (user, default owner), `created_by`, `priority` (low/normal/high), `all_day` bool, `remind_at`, `reschedule_count`, `source` (manual/follow_up/sequence/automation/ai), `outcome_note`, `next_activity_id`, `completed_by`, `deleted_at`, `crm_id` (copied from the lead when present), `location`. Make `contact_id` nullable for kind `task`. Add indexes on (tenant_id, assigned_to, completed_at, due_at) and (tenant_id, due_at). Row-level security on `crm_activities` is already in place (migration 0121); keep it, and grant `janus_app` / `janus_worker` on any new table or sequence you add.
2. Data migration: for every lead with `next_follow_up_on` and no open activity on that date, create an open `call` activity (source `follow_up`, all_day, assigned to the lead owner). From now on, setting a follow-up on a lead creates/updates that activity, and `next_follow_up_on` is recomputed from the earliest open activity of the lead.
3. `GET /activities`: params `scope` (mine/team/all, clamped to permission), `bucket` (overdue/today/upcoming/later/no_date/done), `from`, `to`, `assignee_id`, `kind`, `crm_id` (filter on the activity's own crm_id), `contact_id`, `lead_id`, `deal_id`, `q`, `limit`, `cursor`. Keyset pagination on (due_at NULLS LAST, id) — the cursor must match the sort. Buckets computed in Asia/Kolkata on the server. Exclude soft-deleted.
4. `GET /activities/summary`: counts per bucket for the chosen scope, plus done-today. `GET /activities/team`: per-assignee open / overdue / done today / done this week / completion % / calls connected (managers only).
5. `POST /activities/{id}/complete` takes `outcome`, `note`, `durationSeconds`, optional `next` {kind, subject, dueAt, allDay}; creates the next activity in the same transaction and links it.
6. `POST /activities/{id}/reschedule` {dueAt, allDay}, increments `reschedule_count`, audits old and new date. `POST /activities/{id}/reopen`. `PATCH` must allow clearing `dueAt` (use explicit field-set semantics). `POST /activities/bulk` {ids, action: complete|reassign|reschedule|delete, ...}.
7. Permissions on every write: owner/assignee, or a manager whose `visible_owners` includes the assignee and who has `leads:write`. Reassign: managers only. Delete is soft.
8. Tests in `backend/tests/test_activities.py`: scoping for own/team/all, paging returns no duplicates across 3 pages, buckets at IST day boundaries (23:30 and 00:30 IST), complete-with-next, reschedule count, rep cannot edit another rep's task, RLS blocks cross-tenant reads, follow-up migration creates activities. Run only this test file and directly affected ones, not the full suite.

**Frontend**
1. Rebuild `app/(app)/activities/page.tsx` as the Task Center from spec 2.2–2.10: My Day (default), Board, Calendar (week + month), Team (managers), Analysis (server data). Scope switch Mine / My team / Everyone. Header counts from `/activities/summary`.
2. Shared `TaskRow` / `TaskCard` with Call, WhatsApp, Done, Snooze, Open. `CompleteActivityPopover` with outcome + next step presets from spec 2.4. `SnoozeMenu` presets from 2.5. `ActivityDrawer` for detail, edit, history, reopen, delete-with-confirm.
3. Upgrade `components/crm/activity-form.tsx`: date **and time**, all-day, priority, assignee (managers), reminder, customer optional for tasks, location/meeting link. Add a quick-add bar with a simple parser for "tomorrow", "today", weekday names, "3pm", "15:30".
4. Point the dashboard "Today's calls" card, lead detail, customer detail and deal detail activity lists at the same API so every screen agrees.
5. Pass the active CRM workspace (`crm_id`) the same way the Leads page does.
6. Mobile (< 768px): cards, sticky counts, tap-to-call, swipe actions.
7. Empty states must be true: "No overdue tasks" only when the summary says 0.

**Done means**
- Seed one rep and one manager. As the rep: only own tasks visible; cannot complete the manager's task (403). As the manager: team view shows both; can reassign.
- The dashboard and the Activities page show the same overdue and today counts.
- Create 150 activities: Today/Overdue still correct, scroll loads further pages with no duplicates.
- Complete a call as "No answer" → a retry task appears 2 hours later, timeline shows the outcome.
- Verify in the browser at desktop and 375px width, light and dark, and attach screenshots.
- Commit to the current working branch with a clear message; do not push. Every commit uses only
  `git -c user.name="Pankaj Kumar" -c user.email="pankaj200321@gmail.com" commit ...` — no co-author,
  no AI attribution, no change to git config. Commit only your own files.

---
