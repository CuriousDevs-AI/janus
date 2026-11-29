# CRM & Sales Analytics: audit, market research, and no-rework scope

Date: 2026-11-29 · Branch audited: `qa/20261127-2214` @ 04524b9 · No code changed.

Scope covered:

- **Pages:** `/analytics` opened from CRM & Sales, `/dashboard` (the "CRM Overview"), and `/forecast`.
- **Backend:**
  - `crm/reports.py`, `crm/overview.py`, `crm/forecasting.py`, `crm/activities.py` (`analysis`, `team_stats`).
  - The `/dashboard/*` routes in `crm/router.py`.
  - `business/reports.py`, `business/report_figures.py`, `business/report_mail.py`, and the `portfolio/summary.py` path that feeds them.
- **Not built yet:** chat (WhatsApp and email) analytics.

---

## 0. Verdict in one paragraph

Janus has two CRM analytics stacks that disagree with each other, and neither is what a sales manager can use.

**Stack A** is the `crm/reports.py` + `/dashboard/*` endpoints.
- It is scoped correctly per person through `crm_scope` and uses the company's own clock.
- But it is drawn only on the CRM Overview (`/dashboard`). That page also downloads every lead and deal into the browser and recomputes half its cards there, using lead stages that no longer exist.

**Stack B** is `crm/overview.py` → `portfolio.summary` → `report_figures`, which is what `/analytics` shows in CRM & Sales.
- It is company-wide and ignores owner and workspace visibility.
- It is gated by `reports:read` + `portfolio:read`. The `manager` and `agent` roles have neither, so sales managers and reps never see the Analytics menu item, and the page would be empty for them anyway.
- It still uses the lead-stage model from before 24 Nov (`demo`, `proposal`, `won` as lead stages). Since commit 7b61db0 a lead that becomes a deal is `converted`, and its progress lives on the deal. So the Conversion funnel reports 0 qualified, 0 proposal and 0 won for every company. That is exactly why `tests/test_business_reports.py` fails.

**What is entirely missing:**
- Chat analytics: response time, SLA, missed chats, per-agent figures.
- Speed to lead.
- Filters by period, owner, source or channel.
- Drill-down from a figure to its records.
- Comparison to the previous period on the dashboard.
- Win/loss on deals: deal losses are invisible to the lost-reasons card.

**Fake numbers** still ship in `lib/crm-stats.ts` (unrendered for now), and as a "21x" marketing claim and an "AI operating insights" label on the live Overview.

The fix is one analytics engine in SQL, scoped by `crm_scope`, behind one `/v1/crm/analytics/*` family. One Sales Analytics page uses it for everyone with CRM read access, with a single filter bar and drill-down everywhere. Business Reports and the scheduled emails become thin views of that same engine.

---

## 1. Code audit

### 1.1 What `/analytics` actually renders in CRM & Sales

`app/(app)/analytics/page.tsx`:

- **L56:** for any workspace other than `business`, the page returns `<BusinessReports home={workspaceId} startOn="Sales" />`.
  - So in CRM & Sales it shows the Business Reports library: text cards and a figure table, with no charts.
  - The imports at L12–18 (`AcquisitionSection`, `SalesSection`, `AiSection`, `SupportSection`, `CustomerSection`, `AutomationSection`, `PipelineReports`) are never rendered.
  - The `tab` state at L45 and `companyWide` at L43 are dead.
- **L46:** the `reports:read` gate applies only when `workspaceId === "business"`. In CRM the page renders for anyone who reaches the URL.
- **Nav:** `lib/nav-config.ts:81` shows "Analytics" in CRM only with `requiredPermission: "reports:read"`.
  - `org/service.py:76-92`: the `manager` role and the `agent` role do not hold `reports:read` or `portfolio:read`.
  - **Result:** sales managers and reps have no Analytics entry. If they type the URL, `/business/reports/figures` returns `readable:false` (`business/reports.py:141-146` → `report_mail.current` L58 → `readable_companies` = `portfolio:read`), and `/business/reports/summary` returns 403 (`business/router.py:105`). Every card says "Your role does not include them."
- **L71:** `usePortfolioApi('/business/reports/figures?period=…')`. Each call builds the whole Portfolio company summary (`portfolio/summary.py:161-420`): HR, compliance, documents, finance, cash, GST, TDS, approvals and about eight CRM queries, roughly 30–40 queries. All that work is done to show five sales numbers.
  - It has a 15 s per-user cache (`summary.py:~673-676`) and a warm-up loop. It is not scoped by CRM workspace.
- **L119:** "Most used" is just the first four Sales catalogue entries, hard-coded.
- **L177-185:** CSV export is the figures table only, not records.
- **Drill-down:** none. `href` links on rows all go to `/leads?workspace=crm-sales` unfiltered (`report_figures.py:91,201`).
- **Period choices:** month, quarter or FY only (`page.tsx:195`). There are no owner, source, workspace or channel filters.

### 1.2 Stack B: `crm/overview.py` (feeds Business Reports, scheduled emails, Portfolio, Advisor)

Every function takes `tenant_id` and an optional `crm_id`. None takes `CrmScope`, so owners are never filtered. RLS limits rows to the tenant only.

| Function (file:line) | Used for | Problems |
|---|---|---|
| `pipeline` L50-75 | Pipeline report, Portfolio CRM card | All-time; "won value" is all-time. OK as labelled ("Won, all time"). |
| `activity` L78-97 | Sales summary "Leads in / Deals won / Won value" | `coalesce(won_at, updated_at)` (L45-47): an old deal edited today counts as won today. `_ist_day(col).between()` cannot use an index (see 1.6). |
| `leads_by_source` L100-114 | Lead sources report | Counts only. No conversion or value per source. Label built by string munging (`report_figures.py:315`), not `_SOURCE_LABELS`. |
| `quiet_leads` L179-217 | Portfolio attention, Advisor | **Bug:** `Lead.stage.not_in(("won","lost"))` (L194). `converted` leads count as "quiet", so every converted lead with an old `last_activity_at` is flagged. |
| `funnel` L236-257 | **Conversion funnel report** | **Bug (P0):** `QUALIFIED_ON=("qualified","demo","proposal","negotiation","approval","won")`, `PROPOSAL_ON=(…)` (L221-222). Lead stages are now `new/contacted/qualified/converted/lost` (`crm/schemas.py:222-228`; commit 7b61db0 of 24 Nov; migration `0106_lead_converted_stage.py` moved all leads with a deal to `converted`). So "Proposal or further" is always 0 and "Won" is always 0. "Qualified or further" counts only leads still sitting in `qualified`. |
| `reps` L272-331 | Rep performance report | **Bug:** open now = `not_in(("won","lost"))` (L291), so converted leads count as open. Credits wins to `Lead.owner_id`, not `coalesce(Deal.owner_id, Lead.owner_id)` as Stack A does (`reports.py:43-45`), so the two stacks disagree whenever a deal owner was changed. Ignores `crm_deal_splits`. |
| `follow_ups` L341-379 | Portfolio "due/overdue follow-ups" | **Bug:** `not_in(("won","lost"))` (L350); converted leads with a stale `next_follow_up_on` count as overdue. |
| `lost_reasons` L418-452 | `/lost-reasons` → `LostReasonsCard` on Overview; Portfolio | **Bug (P0):** counts only `Lead.stage == "lost"`. A deal lost after conversion leaves its lead `converted`, and `deals` has its own `lost_category`/`lost_at` (with a CHECK constraint, `models.py:204-207`) that is never read. So every lost deal is missing from "Why we lose". The value column is almost always ₹0 because lost leads have no deal. |
| `closed` L466-501 | Portfolio sales ratios (win rate, cycle) | Uses deal won/lost correctly. Cycle = `won_at − lead.created_at`, the same definition as Stack A. |
| `won_deals` L382-394 | Portfolio customer list | Fine. |

The `/lost-reasons` route (`crm/router.py:487-500`) is gated by `Assigner` (`leads:assign`) but is **tenant-wide**: a team manager sees the whole company's losses. It uses `datetime.now(IST)` while `reports.py` uses the company clock.

### 1.3 Stack A: `crm/reports.py` + `/dashboard/*` (crm/router.py:950-1040)

The good part:
- `_report_scope` (router L950-958) applies `crm_scope` and `company_calendar` to every figure. A rep sees own plus unassigned, a manager sees the team, an owner sees all.
- Workspaces are honoured via `crm_id`. `won_at` is used, not `updated_at`.

| Endpoint → function | Definition today | Problems |
|---|---|---|
| `/dashboard/stats` → `dashboard_stats` L48-109 | totalLeads (all-time), newToday, newWeek (Mon start), openDeals, pipelineValue (open, unweighted), won this calendar month, lostDeals (all-time), conversionRate, avgCycleDays | `conversionRate = won_all_time_deals / all_time_leads` (L88-89) mixes cohorts and is meaningless for a period. `avgCycleDays` is all-time. "Lost" is all-time while "won" is this month: the KPI row mixes periods without saying so. |
| `/dashboard/funnel` → `funnel_data` L112-138 | Leads created in the last N days, by current lead stage, plus deal value | Window is `>= today − days`, so `days=30` returns **31 days** (L116; same in reps, sources, daily, activity_stats). Not a funnel (current-stage distribution, not "reached stage"). Stops at `converted`; deal stages are invisible. |
| `/dashboard/reps` → `rep_performance` L141-202 | Per owner: leads created in window, won deals in window, open leads now, conversion = won/leads | Conversion uses different cohorts (wins in window ÷ leads created in window) and can exceed 100%. For a rep the scope includes the **unassigned pool**, so a rep sees an "Unassigned" row and pool counts. Splits ignored. |
| `/dashboard/sources` → `source_breakdown` L205-237 | Leads created in window by source; won deals among them | Cohort conversion (OK if labelled). One deal per lead (`UNIQUE(tenant_id, lead_id)`, models L198), so the outer join does not double count. **Not used by any page**: the Overview recomputes sources in the browser instead (1.4). |
| `/dashboard/daily` → `daily_trend` L240-274 | Per day: leads, won count and value | **Days with nothing are left out** (L266-274). Charts connect sparse points, so a 10-day gap draws as a slope. |
| `/dashboard/revenue-trend` L277-306 | Won value per month and cumulative | Correct and zero-filled. The query scans all won deals with no lower bound (L288). |
| `/dashboard/cycle-trend` L309-331 | Avg (won_at − lead.created_at) per won month | Mean only, so one 400-day deal swamps it. No median. |
| `/dashboard/activity-stats` L334-351 | Activities created in window by kind; count with completed_at | "Completed" counts activities created in the window that were completed at any time. It differs from `/activities/analysis`, which is due-based. |

`/activities/analysis` (`activities.py:419-520`) is the best-defined metric in the codebase:
- It counts due in period, done on time (by the end of the due day in IST), done late, missed, connect %, and average reschedules.
- Problems:
  - It hard-codes IST, not the company clock.
  - "Connected" = outcome in (`connected`, `interested`, `follow_up`, `completed`).
  - `team_stats` (L523-590) defines `calls_connected` as `outcome == "connected"` only, and all-time, with `completionPct` all-time and `User` joined directly. Two definitions of "connected" exist on two screens.

### 1.4 The CRM Overview page (`app/(app)/dashboard/page.tsx`): computed in the browser

**Loading:**
- **L40-41:** `useAllRows('/leads')` and `useAllRows('/deals')` pull every lead and deal, 100 per request and up to 50 sequential requests each (`lib/api/use-all-rows.ts:5-7`).
- **L117-118:** this repeats **every 60 s** together with eight other endpoints.
- At 3,000 leads that is about 30 requests per minute per open tab. Above 5,000 leads the lists are silently capped: `capped` is never read on this page, so the browser-computed cards undercount.
- The page passes no `crm_id`. Unlike `/leads` and `/deals` (`useCrmContext`), the Overview always mixes every CRM workspace the person can see.

| Card (line) | Source | Correctness |
|---|---|---|
| KPI row L145-155 | `/dashboard/stats` | See 1.3. **L148:** when stats fail, "Won this period" falls back to `connectedSources.length`, a count of connected sources shown as a won figure. |
| Recent leads / Pipeline snapshot L157-235 | browser lists | Fine as lists, but they need the full download. |
| **Growth snapshot** L237-262 | `/dashboard/daily?days=180`, mapped at L64 | **Mislabelled.** The text says "Leads that came in each month, and the value of the deals opened, over the last six months", and the tooltip says "Deals opened". The data is **daily won value** keyed `MM-DD`, not zero-filled. When the request fails it falls back to `sixMonths()` (L538-552), which computes from deal *creation* in the browser. So the same card means two different things. |
| **"AI operating insights"** L263-282 | browser heuristics | No AI is involved: biggest open deal, first `new` lead with `lastActivityAt === createdAt`, follow-ups due. The label misleads. Uses `!["won","lost"].includes(lead.stage)` (L271), so converted leads count as due. |
| Pipeline funnel L284-310 | `/dashboard/funnel` | A current-stage histogram (see 1.3), 31 days. |
| Rep leaderboard L312-336 | `/dashboard/reps` | See 1.3. |
| Revenue / Sales cycle trend L338-375 | `/dashboard/revenue-trend`, `/cycle-trend` | OK. Y axis `₹{v/1e5}L` rounds ₹40,000 to "₹0L". |
| Activity breakdown L377-396 | `/dashboard/activity-stats` | See 1.3. |
| **Lead quality by source** L398-438 | **browser**, all-time | **Broken:** `lead.stage === "won"` (L411) never matches, so the Won segment is always 0. "Qualified" counts converted leads. It duplicates the unused `/dashboard/sources`. |
| **Follow-up effectiveness** L440-488 | **browser** | "No first reply" = `lastActivityAt === createdAt`, a string equality of two timestamps and not a real first response. "Active" uses `won`/`lost`, so converted leads count as active. **L479 hard-coded claim:** "First response within 5 minutes increases conversion by 21x" (an uncited third-party statistic). |
| Source distribution pie L490-527 | **browser**, all-time | Duplicates the source card above with a different period. |
| TeamToday / LostReasonsCard L529-532 | browser lists / `/lost-reasons` | TeamToday is correct on stages (`converted`) but computed client-side. LostReasons misses deal losses (1.2). |

### 1.5 Forecast (`/forecast`, `crm/forecasting.py`)

The good part:
- Scope-aware. Goals come from `goals` (metric `bookings`).
- Company or workspace goal, else the sum of person goals, never both (L94-112).
- Probabilities come from the deal's workspace pipeline. Month boundaries are tz-aware and inclusive (`core/calendar.py:50-56`).

Problems:
- `Deal.forecast_category` and `forecast_category_locked` exist (models L223-224) but are never used. There is no Commit / Best case view, only stage-weighted.
- Open deals with **no `expected_close_at`, or a close date already in the past**, vanish from every forecast (L83-84). These "slipped" deals are the ones a manager most needs to see.
- Splits are ignored (`_owner()` L40-42).
- `forecast_reps` sorts by attainment, so people with no goal sit at the bottom with 0.0%.
- `list_targets` (L262-292) is **not scoped**: a rep can list every person's target.
- `SalesTarget` (`models.py:529-547`, unique on `tenant, owner, period` without `crm_id`) is a legacy table and is no longer written. Drop it after confirming.
- **Frontend fake fallback:** `forecast/page.tsx:21-24` `STAGE_WEIGHTS` holds the old lead stages (`demo`, `proposal`, `negotiation`, `approval`). When `/forecast` has no data, L192 fabricates a stage table from them with invented weights.
  - `currentPeriod()` uses browser local time, and `periodLabel` uses `en-US`.

### 1.6 Performance and indexes

- **Every period filter is non-sargable:** `cast(timezone(tz, created_at) AS date) >= :d` (`reports.py:26-28`, `overview.py:35-42`). Postgres cannot use an index on `created_at` or `won_at` through that expression, so each call scans all of the tenant's leads or deals.
  - `ix_deals_won_at (tenant_id, won_at)` exists (migration 0123) but is never usable by these queries.
  - There is no `(tenant_id, created_at)` index on `leads`, and none on `crm_activities (tenant_id, completed_at)`.
  - Fix: compute `[start_ts, end_ts)` in Python from the company clock and compare raw timestamptz columns.
- **Scope subquery:** `scope.deals()` for a rep uses `Deal.lead_id IN (SELECT id FROM leads WHERE owner_id IN …)` (`crm_access.py:83-95`). That is fine with `ix_leads_owner_id`, but it needs `(tenant_id, owner_id)`.
- **Repeated full lists:** `/dashboard/stats` plus nine endpoints plus two full lists every 60 s per tab. Stack B builds the whole Portfolio summary for one report.
- **Chats:** `whatsapp_conversations` has no index for analytics (only `tenant_id`). `whatsapp_messages` has `conversation_id` and the outbox partial index (`whatsapp/models.py:197`).

### 1.7 Correctness rules that hold, and those that do not

- **IST/company clock:**
  - Stack A uses `company_calendar` (good).
  - Stack B and `activities.analysis` and `/lost-reasons` hard-code `Asia/Kolkata`. That is equal for Indian companies, but there are two code paths.
  - Window off-by-one: `days=30` covers 31 days in Stack A, while `analysis` uses `days-1` (correct).
- **Deleted or archived records:**
  - Leads and deals have no soft delete (bulk delete is hard), so no filter is needed.
  - Activities: `scope.activities()` filters `deleted_at` (good). `team_stats` filters it itself.
  - Contacts have `archived_at`. Leads of archived contacts are still counted everywhere. Decide this explicitly; the proposal below keeps them in history but drops them from "open now".
- **Currency:**
  - CRM amounts are `Numeric(14,2)` **rupees**. Deal amount is the **taxable (pre-GST)** value when items or quotes exist (`deal_items.py:21-24,82`; `quotes.py:336`).
  - Finance figures in the same report are paise converted by `rupees(paise=True)`.
  - No paise/rupee bug was found in the CRM paths. Manual deal amounts are ambiguous (GST in or out); the deal form should state "before GST".
- **Double counting:** one deal per lead (unique), so the lead↔deal joins are safe. Splits are never summed, so there is no double counting, but credit is also wrong for split deals.
- **Visibility:**
  - Stack A is correct, but with the shared unassigned pool included in a rep's own numbers.
  - Stack B and `/lost-reasons` are company-wide.
  - Deal visibility follows the **lead** owner while credit follows the **deal** owner. A rep given a deal on someone else's lead is credited in the company view but cannot see it on their own dashboard (`crm_access.py:83-95` vs `reports.py:43-45`).

### 1.8 Fake, demo or hard-coded values to remove

1. `lib/crm-stats.ts` contains:
   - `revenueTrend` (May–Oct ₹4.1L–₹8.2L, L5-12).
   - `salesCycleDays` (24→15, L14-21).
   - `supportMetrics` (FRT 11 min, CSAT 4.4…, L23-30).
   - `ticketVolumeTrend` (L32).
   - `aiOpsStats` (842 AI handled, 8 s avg first response…, L34-41).
   - `automationStats` (132 runs, 95.4 %, L43-48).
   - `wonThisMonth` against hard-coded `"2026-10-01"` (L64).
   - The stage row `"Won"` on leads (L3).

   Consumed by `lib/use-crm-stats.ts` → `components/analytics/{ai,automation,support,customer,acquisition,sales}-section.tsx`, which are currently unrendered (imported only by `analytics/page.tsx`). **Delete the file and the sections.** Per the "never gut working pages" rule this is dead code, not a working page, but confirm with the owner first.
2. `components/dashboard/{ai-ops-panel,attention-center,pipeline-strip}.tsx`: orphans, never imported. `components/crm/pipeline-reports.tsx` and `lib/use-analytics.ts`: imported, never rendered.
3. `dashboard/page.tsx:479`: the "21x" claim. Remove it, or replace it with the company's own figure (P0-3).
4. `dashboard/page.tsx:264`: the "AI operating insights" title on rules. Rename it "Next actions", or make it real AI later.
5. `dashboard/page.tsx:148`: the fallback to `connectedSources.length`.
6. `dashboard/page.tsx:64, 538-552`: the Growth snapshot mislabel and its silent browser fallback.
7. `forecast/page.tsx:21-24, 192`: the fabricated stage table.
8. `analytics/page.tsx:119`: the hard-coded "Most used".

### 1.9 Tests

- `/dashboard/*` is covered by 5 references in 3 files:
  - `test_crm_phase1_foundations.py`: a rep sees own records; won dated by `won_at`; targets are not double counted.
  - `test_deals.py`.
  - `test_crm_activities_phase2.py`.
- There are no tests for funnel, sources, daily, cycle trend, the revenue-trend figures, the 31-day window, IST midnight boundaries, rep conversion, or lost reasons on deals.
- **Known failing test:** `tests/test_business_reports.py::test_the_funnel_and_rep_reports_count_leads_by_how_far_they_got_and_who_owns_them` (L164-221).
  - Root cause: the test was written on 15 Nov (commit e0997fa), when a lead's stage followed its deal (`won`).
  - Since 7b61db0 (24 Nov), `create deal` sets `lead.stage = "converted"` (`crm/deals.py:202`), and `overview.funnel`/`overview.reps` were never updated.
  - Actual output: Qualified `0 · 0%`, Proposal `0 · 0%`, Won `0 · 0%`, Lost `1 · 33%`. The rep row reads "1 open now" instead of "0 open now", because the converted lead counts as open (`overview.py:291`).
  - **Fix the code, not the test.** Funnel stages must come from lead stage plus the deal (see P0-1). The test's expectations are already the right business answer. I could not run the test: it needs `JANUS_ENVIRONMENT=test` with an isolated DB (`conftest.py:42`), so the failure was derived statically from the code.
- The same stale `("won","lost")` lead filter also appears in:
  - `crm/service.py:950, 1114, 1116, 1122, 1371`, where `Lead.stage == "won"` can never match.
  - `crm/scoring.py:155`.
  - `overview.py:194, 291, 350`.

  Fix all of them in one change.

---

## 2. Market research: what managers use and how leaders define it

The full vendor matrix with a URL per claim was gathered for this report. These are the essentials.

### 2.1 Standard reports by vendor

- **HubSpot**
  - The Sales analytics suite has pre-built reports: lead response time (time from assignment to the owner's first engagement), deal funnel (conversion and time in stage, skipped stages), deal loss reasons, deal pipeline waterfall (created, pushed, pulled, increased, decreased, won, lost between periods), deal push rate, deal velocity, sales velocity, quota attainment, weighted pipeline forecast, and forecast category. https://knowledge.hubspot.com/reports/create-sales-reports-in-the-sales-analytics-suite
  - Deal velocity = average days to close for deals whose close date is in the range (same URL). Sales velocity = opportunities × average deal value × win rate ÷ cycle length. https://blog.hubspot.com/sales/sales-velocity
  - Forecast: each stage maps to Pipeline / Best case / Commit / Closed won, the rep can override it, the amount is weighted (Amount × probability), the period is monthly or quarterly, and a "hasn't submitted in N days" indicator exists. https://knowledge.hubspot.com/forecast/set-up-the-forecast-tool
  - Dashboard emails are daily, weekly or monthly, sent with the permissions of the person who set them up. https://knowledge.hubspot.com/dashboard/email-or-export-reports-and-dashboards
  - Dashboard access is private, everyone, or chosen users and teams, and it does not override record permissions. https://knowledge.hubspot.com/dashboards/manage-your-dashboards
- **Salesforce**
  - A dashboard component drills to its source report, a filtered report, or the record (Packt, *Salesforce Reporting and Dashboards*, ch. 7).
  - The "Show me" filter offers My / My team's / All opportunities (Trailblazer community).
  - Forecast categories: Pipeline, Best Case, Commit, Closed, Omitted. Cumulative rollups: Commit = Commit + Closed, Open pipeline = Pipeline + Best case + Commit. https://www.salesforceben.com/forecast-categories-in-salesforce-everything-you-need-to-know/
  - Subscriptions are daily, weekly or monthly, with conditions (send only if a metric crosses a threshold) and an Excel/CSV attachment. https://help-people.sage.com/Content/SP_Analytics/ReportsDashboards/SP_ANL_RD_ReportSubscriptions.htm
- **Zoho CRM**
  - Standard reports include Pipeline by Stage, Pipeline by Probability, and Sales by Lead Source. https://www.zoho.com/crm/help/reports/
  - Dashboard components: Comparator (users, periods, picklists), Target Meter, Anomaly Detector (expected trend from history, daily, weekly or monthly, in the org's time zone), Funnel, Cohort and Stage components, with drill-down from charts and KPIs to records. https://help.zoho.com/portal/en/kb/crm/articles/analytical-dashboards · https://help.zoho.com/portal/en/kb/crm/analytics-and-dashboards/analytics-dashboards/articles/creating-anomaly-detector
  - Scheduled reports go by email or Cliq as XLS. https://help.zoho.com/portal/en/kb/crm/analytics-and-dashboards/reports/articles/schedule-reports
  - GST is not in CRM; it is in Books.
- **Freshsales**
  - Curated dashboards: Sales (owner-wise sales, forecast, 90-day trend, sales cycle, lost reasons), Team Activity, Sales Forecast (quota vs achievement), and Products (revenue, quantity and pipeline by product). https://crmsupport.freshworks.com/support/solutions/articles/50000003037
  - Scheduled reports as PDF or CSV. https://crmsupport.freshworks.com/support/solutions/articles/50000003038
- **Pipedrive Insights**
  - Deal conversion is the share of deals that *reached* each stage; a won deal counts as having passed every stage. https://support.pipedrive.com/en/article/insights-reports-deal-conversion
  - Lead conversion = converted ÷ total leads. https://support.pipedrive.com/en/article/insights-reports-lead-conversion
  - Deal duration = average time in each stage, and sales cycle = the sum. https://support.pipedrive.com/en/article/insights-reports-deal-duration
  - Revenue forecast places open deals by expected close and won deals by won date, with weighting optional. https://support.pipedrive.com/en/article/insights-reports-revenue-forecast
  - Goals can be on deals added, progressed or won, or on activities completed, per user, team or company. https://support.pipedrive.com/en/article/insights-goals
  - Every chart opens its deal list. No native scheduled email.
- **LeadSquared (India)**
  - Lead Source report (https://help.leadsquared.com/?p=3491).
  - Lead Follow-up Analysis by User, which shows leads owned, leads touched and **leads not contacted** (https://help.leadsquared.com/lead-follow-up-analysis-by-user-report/).
  - Field force check-ins, distance and the My Team mobile view (https://help.leadsquared.com/?p=27481).
- **Kylas (India SMB)**
  - Pre-built Sales, Team, Revenue Forecast and Leads dashboards, plus a Goal vs Achievement report by week, month or quarter. https://kylas.io/features/reports · https://support.kylas.io/portal/en/kb/articles/how-to-create-a-goal-vs-achievement-report
- **WhatsApp-first tools**
  - **Wati** Operator Performance: Average First Response Time from *assignment* to the operator's first reply; resolution time excluding Pending; Missed Chats (expired with no reply); tickets expire 24 h after the customer's last message; CSV export. https://support.wati.io/en/articles/11463147-understanding-the-operator-performance-report
  - **Interakt** reports the **median** wait for the first agent response from the customer's first message, average wait for all replies per conversation, % responded, closed without response, and per-agent first response time. Campaign and automated messages are excluded. https://www.interakt.shop/resource-center/whatsapp-crm-shared-team-inbox-conversation-analytics/
  - **Gallabox** reports average first response and turnaround time, with a **business-hours toggle**. https://docs.gallabox.com/reports-and-analytics/conversation-analytics.md
  - **Kommo** has live widgets: unanswered conversations, median reply time, longest awaiting reply. https://support.kommo.com/docs/track-your-sales-performance.md

### 2.2 What Indian sales managers and founders actually look at

This is inferred from what the India-first vendors build first.

1. **Every enquiry touched, and how fast** (daily): leads not contacted, speed to lead, WhatsApp first response and missed chats. For WhatsApp-led sales this is the top metric.
2. **Rep leaderboard**: activity against outcome (calls connected, meetings and follow-ups done on time beside deals won).
3. **Target vs achievement** for the month and quarter, with the gap and the forecast.
4. **Source → conversion → revenue**, to know which source is worth paying for (IndiaMART, Meta ads, JustDial, website, WhatsApp).
5. **Pipeline by stage, stuck deals, slipped close dates.**
6. **Why we lose**, with value.
7. **Revenue by product or category, before GST and with GST**: no CRM does this well. It is a Janus differentiator, because quotes already carry HSN and CGST/SGST/IGST.

**Gaps no vendor fills well** (Janus can win here):
- Chat SLA and pipeline outcome in one view.
- GST-aware revenue in CRM.
- A free choice of comparison period (Zoho KPIs are fixed to last week; HubSpot has none).
- Scheduled email in Pipedrive.

---

## 3. Proposal: one engine, one page, P0/P1/P2

### 3.0 Foundations that every item uses (build once in P0, never rework)

**F1. One analytics module, `backend/janus_api/crm/analytics/`**, with `filters.py`, `sales.py`, `activity.py`, `chats.py`, `drill.py`.

Every function signature:

```python
async def metric(db, scope: CrmScope, clock: CompanyCalendar, f: Filters) -> Out
@dataclass(frozen=True)
class Filters:
    start: date; end: date            # inclusive company-clock days
    compare: Literal["previous", "last_year", "none"] = "previous"
    owner_ids: list[int] | None = None # ∩ scope.owners
    sources: list[str] | None = None
    channels: list[str] | None = None  # whatsapp | email (chats)
    connection_ids: list[int] | None = None  # numbers / mailboxes
```

- **Boundaries:** `start_ts = combine(start, 00:00, tz)` and `end_ts = combine(end + 1 day, 00:00, tz)`. Always compare `col >= start_ts AND col < end_ts`. Never `cast(timezone())` in a WHERE clause; that expression is allowed only in GROUP BY for bucketing.
- **Previous period:** the same number of days ending the day before `start`. "Last year" is the same dates one year back.
- **Presets:** today, yesterday, this week (Mon–Sun), last 7 days, this month, last month, this quarter, **this FY (1 Apr–31 Mar)**, last FY, custom. The UI resolves presets to dates, so URLs are stable and shareable.
- **Visibility:**
  - `scope` comes from `crm_scope` exactly as today.
  - **Owner filter:** a person-level figure never shows the unassigned pool as the rep's own work. It appears as its own "Unassigned" row only for people who hold `leads:assign` or company-wide access.
  - **Deal visibility** changes to the lead owner OR the deal owner OR a split member (fix in `crm_access.deals()`), so credit and visibility agree.
- **Credit:** a deal's value is credited by `crm_deal_splits` when present (amount × share_pct / 100), else to `coalesce(deal.owner_id, lead.owner_id)`. The company total is always the deal amount, never the sum of splits.
- **Workspace:** `crm_id` from `useCrmContext` (the Overview passes it too). "All my workspaces" is the default for multi-CRM owners.

**F2. Indexes** (one migration):

```sql
CREATE INDEX ix_leads_tenant_created ON leads (tenant_id, created_at);
CREATE INDEX ix_leads_tenant_owner ON leads (tenant_id, owner_id);
CREATE INDEX ix_deals_tenant_lost_at ON deals (tenant_id, lost_at) WHERE stage = 'lost';
CREATE INDEX ix_deals_tenant_open_close ON deals (tenant_id, expected_close_at) WHERE stage NOT IN ('won','lost');
CREATE INDEX ix_crm_activities_tenant_completed ON crm_activities (tenant_id, completed_at) WHERE deleted_at IS NULL;
CREATE INDEX ix_deal_history_tenant_field_at ON crm_deal_history (tenant_id, field, changed_at);
CREATE INDEX ix_wa_conv_tenant_assigned ON whatsapp_conversations (tenant_id, assigned_user_id);
CREATE INDEX ix_chat_waits_tenant_started ON chat_waits (tenant_id, started_at);  -- F3
```

`ix_deals_won_at` already exists and becomes usable once the queries are sargable.

**F3. History tables needed for honest time metrics.** These are the only schema additions.

- **`chat_waits`**: one row per customer wait. The current columns `awaiting_since`, `first_replied_at` and `sla_due_at` are overwritten on every reply and on every thread reopen; the conversation is unique per (connection, contact) for ever, so `first_replied_at` is set once for the thread's whole life. No historical response time can be computed from them.
  - Columns: `id, tenant_id, conversation_id, connection_id, channel, crm_id, lead_id, kind ('first'|'next'), started_at, sla_due_at, assigned_user_id_at_start, answered_at, answered_by (user id, NULL = automation/AI), answered_via ('human'|'automation'|'ai'), breached bool GENERATED (answered_at > sla_due_at OR (answered_at IS NULL AND now() > sla_due_at)), closed_unanswered_at`.
  - Write path:
    - Insert where `ingest.py:364-366` sets `awaiting_since`.
    - Update in `routing.answered()` (`routing.py:266-270`).
    - Set `closed_unanswered_at` when a conversation is closed while waiting.
  - Backfill from `whatsapp_messages` with a window query: an inbound message after the last outbound or at thread start opens a wait; the next outbound with `sender_id IS NOT NULL` answers it.
- **`leads.first_touched_at` + `first_touch_kind` + `first_touched_by`**: speed to lead.
  - Set once, at the first of:
    - a human outbound chat message on the lead's conversation;
    - a completed call, meeting or email activity on the lead;
    - an outbound email from Janus.
  - Backfill as `min()` over those sources.
  - Automated acknowledgements do **not** count; this is the same rule Interakt uses.
- **Deal stage history**: `crm_deal_history` already records `stage`, `amount` and `close_date` changes (`deals.py:331-339`). Verify that creation writes an initial stage row (`deals.py:478`). If not, backfill one row per deal at `created_at` with its first known stage.
- **Lead stage history** lives only in `audit_log` JSON (`service.py:584-615`), which is not fit for analytics. Add a `crm_lead_stage_history(tenant_id, lead_id, from_stage, to_stage, changed_at, changed_by)` table, written in `service.update_lead_stage`, `bulk_stage` and `deals.create`, and backfill from `audit_log`.

**F4. One page, one filter bar, one drill-down contract.**

- **Route:** `/analytics?workspace=crm-sales` becomes **Sales Analytics** (tabs below).
  - Business Reports stays under the Business workspace only, and its sales cards read from the F1 engine.
  - Nav: show "Analytics" in CRM to anyone with `leads:read_own` and above (`lib/nav-config.ts:81`). Figures follow scope.
- **Filter bar** (sticky, `FilterChips` and selects from `components/shared/stat-tile`):
  - Period preset plus custom range, Compare (Previous / Last year / Off), Workspace (multi-CRM only), Owner (hidden for a rep; a manager sees the team; the owner sees everyone, with team grouping), Source, Channel (Chats tab).
  - The state lives in the URL query (`?from=2026-11-01&to=2026-11-30&cmp=previous&owner=12,15&source=indiamart`) so links and scheduled emails reproduce it exactly.
- **Every number is a link:**
  - `GET /v1/crm/analytics/drill?metric=<id>&<same filters>&bucket=<stage|source|owner|day|reason>&after_id=` returns the record IDs, as keyset-paged rows (lead, deal, activity or conversation).
  - The UI opens a right-side sheet with the list and an "Open in Leads/Deals" button that carries the same filter (`/leads?ids=` or equivalent filters).
  - The drill query **is** the metric query with `SELECT id` in place of `COUNT`, the same function with the same filters, so a number and its list can never disagree.
- **Each KPI tile shows:** the value, the previous value and Δ% (up or down, coloured by whether the metric is "good up" or "good down"), a sparkline of 7–12 buckets, and an info tooltip with the exact definition from this document.
- **States:**
  - Skeleton per tile.
  - "No records in this period" with the period named and a "Try last 90 days" chip.
  - Error with Retry per card, not one for the whole page.
  - Stale data shown at 60 % opacity while refetching (the pattern already used in `ReportView`).
- **Phone:** filter bar collapses to a "Filters (3)" button that opens a sheet. KPI tiles in two columns. Charts full width with a horizontal-scroll legend. Tables become stacked cards. 16 px gutters, no horizontal scroll.
- **Design system:** Recharts with `components/analytics/chart-theme.ts`, `MetricCard`/`StatTile`, `SectionCard`, 0 px radius (`--radius` tokens stay zero).
  - Chart types: bars for categorical and period comparisons; line for trends; a horizontal-bar "reached" funnel (not a pie); a stacked bar for source → outcome; a table for leaderboards. No pies for more than 4 slices.
- **Export:** CSV of the visible table and CSV of any drill list (server-side streamed, `text/csv`, IST timestamps, amounts in rupees with 2 decimals). Print/PDF via print CSS (as `ReportView` does now).
- **Caching:** none at first. With F2 indexes each metric query is about 1 index range scan per tenant.
  - Add a 60 s per-(user, filters) in-process cache only if p95 exceeds 300 ms on 50k leads.
  - Measure with a seeded 50k/10k/200k-activity tenant (see Tests).
  - The Overview stops polling full lists. It refreshes KPI endpoints every 120 s only while visible.

### 3.1 P0: the numbers must be right and the right people must see them

**P0-1. Fix the stale lead-stage model everywhere, and the failing test.**
- Replace `("won","lost")` lead filters with `("converted","lost")` in:
  - `overview.py:194, 291, 350`;
  - `service.py:950, 1114, 1116 (bool_or(stage == 'won') → a deal won exists), 1122, 1371`;
  - `scoring.py:155`;
  - `dashboard/page.tsx:271, 446-449, 411`;
  - `lib/crm-stats.ts` (deleted, see P0-6).
- **Lead → deal funnel** (`analytics.sales.funnel`):
  - Cohort = leads with `created_at ∈ [start_ts, end_ts)` in scope.
  - Steps, each counted as "reached", so a step is ≥ the next one:
    1. **Leads in**: all of the cohort.
    2. **Contacted**: `first_touched_at IS NOT NULL` or stage ∈ {contacted, qualified, converted}, or a lost lead whose history shows contacted.
    3. **Qualified**: stage ∈ {qualified, converted}, or ever qualified per lead stage history.
    4. **Deal created**: a deal exists.
    5. **Proposal or further**: the deal reached a stage at or past the workspace's `proposal` key. Workspace stages are ordered JSON in `crm_workspaces.pipeline_stages`; "reached" means the current index ≥ the proposal index OR `crm_deal_history` has that stage OR `crm_quotes.sent_at` exists.
    6. **Won**: `deal.stage = win_stage`.
    7. **Lost**: lead lost OR deal lost.
  - Each step shows count, % of Leads in, and step-to-step %.
  - Note under the chart: "Counts this period's leads by how far each has got by today."
- The Business Reports `conversion-funnel` reads this function (via F1, company scope for the owner).
- The failing test then passes **unchanged**: 3 in, 1 qualified-or-further (converted counts as qualified), 1 proposal-or-further (the test's deal is created and won, and won implies every stage passed, as Pipedrive does), 1 won, 1 lost. The rep line reads "0 open now".

**P0-2. One engine, scoped, on one page for everyone with CRM access.**
- Build F1, F2 and the `/v1/crm/analytics/*` routes:

| Route | Returns |
|---|---|
| `GET /crm/analytics/summary` | the KPI row below, current and previous |
| `GET /crm/analytics/funnel` | P0-1 |
| `GET /crm/analytics/pipeline` | open pipeline by stage |
| `GET /crm/analytics/sources` | P0-4 |
| `GET /crm/analytics/reps` | P0-5 |
| `GET /crm/analytics/trend?metric=&bucket=day\|week\|month` | zero-filled series |
| `GET /crm/analytics/drill` | ids for any of the above |

- Permissions: `Reader` (`leads:read_own`). The scope does the rest.
  - A rep sees their own, with the pool excluded from "my" figures.
  - A manager sees the team (`visible_owners`).
  - Owner and admin see all.
  - The Owner filter is validated against `scope.owners`. An out-of-scope owner id returns 403, not zeros (as `test_an_unknown_workspace_is_not_found_not_zero` does for workspaces).
- **KPI row (Overview tab), with exact definitions:**
  - *New leads* = count(leads, `created_at ∈ period`).
  - *Contacted within 1 h* % = leads in period with `first_touched_at − created_at ≤ 60 min` ÷ leads in period. The threshold can be set per company later; the default is 60 min.
  - *Deals won* = count(deals, `won_at ∈ period`). *Won value* = Σ amount (pre-GST).
  - *Win rate* = won ÷ (won + lost), both by close date in period. Lost uses `deal.lost_at`, plus leads lost (`lead.lost_at`) shown separately as "Leads dropped".
  - *Open pipeline* (as of now, no comparison) = Σ amount of open deals. *Weighted* = Σ amount × stage probability.
  - *Avg deal size* = won value ÷ won.
  - *Sales cycle* = **median** days(`won_at − lead.created_at`) for deals won in period, with the mean in the tooltip.
  - *Overdue follow-ups* (now) = open activities with `due_at < start of today` plus open leads with `next_follow_up_on < today`, shown as two numbers and never summed.
- **Replace Stack B's sales parts:** `overview.activity / funnel / reps / leads_by_source / lost_reasons` become thin adapters that call the F1 functions with a company-wide scope (`CrmScope(owners=None, crm_ids=None)`), so Portfolio, Advisor and emails agree with the page.
  - The `rep-performance` and `conversion-funnel` emails are then computed per recipient with *their* `crm_scope`. This keeps the "never says more than the page" rule (`business/reports.py:1-6`) true for sales managers too.
- **Overview page:**
  - Delete the browser-computed cards (Lead quality by source, Follow-up effectiveness, Source distribution, Growth snapshot fallback) and the `useAllRows` full downloads for leads and deals.
  - Recent leads and Pipeline snapshot use `?limit=6&sort=created_desc`.
  - Overview keeps: the KPI row (from `/crm/analytics/summary`, this month vs the same days last month), Today's work, Funnel, Leaderboard (top 5), and a link "Open Sales Analytics".
  - Pass `crm_id` from `useCrmContext`.

**P0-3. Speed to lead and chat response, the #1 Indian metric.**
- Build F3 (`chat_waits`, `leads.first_touched_at`).
- `GET /crm/analytics/response`, with the period and filters above plus channel, number/mailbox, and agent:
  - *Speed to lead* = **median** and p90 of (`first_touched_at − created_at`) over leads created in period that were touched. Also *Not yet contacted* = leads in period with `first_touched_at IS NULL` and stage not lost, which drills to the list.
  - *First response time (chats)* = median and p90 of (`answered_at − started_at`) over `chat_waits.kind='first'` with `started_at ∈ period` and `answered_via='human'`.
  - *Reply time* (all waits) = the same over all kinds.
  - *SLA met %* = waits answered by `sla_due_at` ÷ waits with an `sla_due_at` that is now past or answered.
  - *Missed chats* = waits with `closed_unanswered_at` set, or unanswered for more than 24 h. 24 h is the WhatsApp customer-service window, the same as Wati's expiry.
  - *Waiting now* (live, no period) = open waits, oldest first, which drills to the inbox.
  - Answered by automation or AI is shown as its own count and excluded from human response time (the Interakt rule).
- **Business hours:** P1 toggle, once the company has working hours (see P1-6). Until then, clock time is labelled "clock time".
- **UI:** "Response" tab with:
  - KPI tiles: Speed to lead median, Not contacted, Chat FRT median, SLA met %, Missed, Waiting now.
  - A per-agent table: waits, median FRT, SLA %, missed, assigned now, open now.
  - A heat-map table (hour-of-day × weekday) of median FRT in IST.
- **Overview "Follow-up effectiveness" card:** replaced by a "Response" mini card with Speed to lead median, Not contacted, and Chat SLA met %. Remove the "21x" text.

**P0-4. Source → outcome → revenue.**
- `GET /crm/analytics/sources`. Rows are `lead.source`, labelled by `schemas._SOURCE_LABELS`.
- Columns: Leads in (period), Contacted ≤ 1 h %, Qualified %, Deals created, Won (count and value; cohort = those leads, won any time up to today), Win % = won ÷ leads in, Avg won value, and Lost (leads + deals).
- A second view, "Revenue by source (closed in period)", attributes Σ won value with `won_at ∈ period` to the source of the lead. This is what a founder uses to compare against ad spend.
- UI: a sortable table plus a stacked horizontal bar per source (won / open / lost / not contacted). Every cell drills.

**P0-5. Rep leaderboard: activity against outcome.**
- `GET /crm/analytics/reps`. One row per person in scope.
- Columns:
  - Leads assigned (created in period, owner = rep).
  - Speed-to-lead median.
  - Not contacted now.
  - Calls logged.
  - Connected % (**one definition**: outcome ∈ {connected, interested, follow_up, completed}; `team_stats` is changed to match).
  - Tasks due, with on-time % (from `activities.analysis`, moved into F1).
  - Deals won (count, value, split-credited).
  - Win rate (won ÷ closed by close date).
  - Open pipeline (now).
  - Target and attainment % (from goals, when set).
- An "Unassigned" row appears only for people with assignment rights.
- Sort by any column; default sort is won value.
- A rep sees only their own row, plus the team median for each column, with no names.

**P0-6. Remove fake and misleading numbers** (§1.8, items 1–8).
- Delete `lib/crm-stats.ts`, `lib/use-crm-stats.ts`, `components/analytics/{ai,automation,support,customer,acquisition,sales}-section.tsx`, `components/dashboard/{ai-ops-panel,attention-center,pipeline-strip}.tsx`, `components/crm/pipeline-reports.tsx` and `lib/use-analytics.ts` (after confirming with the owner that none is wanted).
- Remove the `STAGE_WEIGHTS` fallback, and render the forecast's empty state instead.
- Fix `dashboard/page.tsx:148` to show "—" on error.
- Rename "AI operating insights" to "Next actions".

**P0-7. Win/loss on deals.**
- `GET /crm/analytics/losses`:
  - Rows = `lost_category` over **deals** with `lost_at ∈ period` **plus** leads with `lost_at ∈ period` that never had a deal.
  - Columns: count, value (deal amount; 0 for leads), % of lost, and the stage at loss (from `crm_deal_history`, the stage before the change to lost).
  - Drill-down shows `lost_reason` notes.
- Scoped by `crm_scope` (fixing the tenant-wide `/lost-reasons`).
- `LostReasonsCard` reads this.

**P0 tests** (`backend/tests/test_crm_analytics.py`; one seeded tenant fixture, every number asserted exactly):

- **Seed:**
  - 2 workspaces.
  - Owner, manager (team: rep A, rep B), rep A, rep B, rep C (other team).
  - 12 leads across 4 sources with `created_at` spanning IST midnight: one at 23:59:59 IST on the 31st, which is 18:29:59 UTC, and one at 00:00:00 IST on the 1st.
  - 6 deals: 2 won (one with a 60/40 split between A and B), 2 lost with categories, 2 open (one with `expected_close_at` last month, i.e. slipped).
  - Activities: on time, late and missed.
  - 3 chat waits: answered in 4 min by a human, answered by automation, unanswered and closed.
- **Assertions:**
  - (a) Each KPI for owner, manager and rep A is exact, including the pool exclusion.
  - (b) The IST boundary lead falls in the right month.
  - (c) `days` windows contain exactly N days.
  - (d) The funnel is monotonic, and the converted lead counts as qualified.
  - (e) Split credit: A gets 60 % and B 40 %, and the company total equals the deal amount.
  - (f) Deal losses appear in the losses report.
  - (g) An out-of-scope owner filter returns 403.
  - (h) The drill IDs' count equals the metric for every endpoint (one parametrised test).
  - (i) The Business Reports email for a manager shows only their team.
  - (j) `test_business_reports.py` passes unchanged.
  - (k) `EXPLAIN` uses `ix_leads_tenant_created` and `ix_deals_won_at` (assert on the plan text) on the 50k-lead fixture marked `slow`.

**P0 browser acceptance** (QA kit on :3011/:8011):

1. Sign in as manager. "Analytics" shows in the CRM nav. The figures cover only that manager's team; switching Owner to rep A changes them; rep C cannot be picked.
2. Sign in as rep A: there is no Owner filter, the "Unassigned" row is absent, and the leaderboard shows only A plus anonymous team medians.
3. Click "Won value": the sheet lists exactly the deals whose amounts sum to the tile. Do the same for Funnel "Qualified", Source "IndiaMART Won", and "Not contacted".
4. Set period = Last month. The lead created at 23:59 IST on the last day appears in last month, not this month.
5. Compare = Previous: each tile shows the previous value and Δ%, and the drill on the previous value opens the previous period's records.
6. The Conversion funnel in Business Reports shows a non-zero Qualified, Proposal and Won for the seeded company.
7. The Response tab shows median FRT = 4 min for the seeded human reply, the automation reply counted separately, and Missed = 1.
8. On a 375 px phone width: filters open in a sheet, there is no horizontal scroll, and tables become cards.
9. No "21x", no "AI operating insights", and no numbers on the page that the API did not return. Grep the built JS for `842` and `410000`: no hits.
10. The Overview network tab shows no `/leads?…after_id=` paging loops.

### 3.2 P1: what managers use weekly

**P1-1. Forecast vs target, done properly.**
- **Forecast categories:** use `deal.forecast_category` (pipeline / best_case / commit / closed / omitted), which already exists and can be locked.
  - Rollups follow Salesforce: Commit = closed won + commit; Best case = Commit + best_case; Pipeline = all open; weighted = Σ amount × probability.
  - Show target, closed, commit, best case, gap, and **required run rate** = gap ÷ selling days left (Mon–Sat by default).
- **Slipped deals** (open, `expected_close_at < start of period`) and **No close date** (open, null) are shown as their own rows, not dropped (fixes `forecasting.py:83-84`).
- **Quarter and FY views** sum the monthly goals.
- `list_targets` becomes scoped: a rep sees their own target and the team total.
- Drop the unused `crm_sales_targets` table.
- **UI:** `/forecast` moves under Sales Analytics → "Forecast" tab, with a bullet-style bar per rep (target line, closed, commit, best case).

**P1-2. Pipeline health.**
- **Waterfall between two dates**, from `crm_deal_history`, with these definitions:
  - open at start;
  - + created;
  - + amount increased;
  − amount decreased;
  − won;
  − lost;
  ± close date pushed out of / pulled into the period;
  = open at end.
- **Time in stage:** median days per stage from stage history. Deals open longer than 2× the stage median are flagged "stuck" and drill to the list.
- **Deal push rate** = deals whose `close_date` moved later at least once in the period ÷ deals expected to close in the period.

**P1-3. Revenue by product and GST** (the differentiator).
- From `crm_deal_items` on deals won in the period, plus accepted `crm_quotes` (taxable, cgst, sgst, igst).
- Rows = product / category / HSN. Columns: qty, taxable ₹, GST ₹ (CGST, SGST, IGST split), total with GST, number of deals.
- An **intra-state vs inter-state** split from `same_state`.
- Label it "Booked in CRM (quotes accepted), not invoiced". The Finance GST summary stays the legal figure. Never invent seller GST details.
- CSV export with HSN.

**P1-4. Activity vs outcome trend.**
- Weekly series per rep: calls connected, meetings done, tasks on time %, set beside deals won and won value, as a dual-axis line.
- Scatter (calls connected vs won value) per rep for the period.

**P1-5. Scheduled emails and saved views for Sales Analytics.**
- Reuse `business_report_schedules` with a new `report = "crm-analytics"` and a `filters jsonb` column holding the F1 filter (period *preset*, not dates).
- Frequencies stay daily (09:00 IST), weekly (Mon) and monthly (1st). Recipients are members only; each recipient's figures are computed under their own scope (the existing rule). Add a **condition** option, "send only if Not contacted > N or SLA met % < X" (the Salesforce subscription conditions).
- The email body holds 6 KPI lines with Δ, the top 3 "needs a look" items, and a deep link with the same query.
- Saved views: `saved_reports` gains `filters jsonb`.

**P1-6. Business hours for response metrics.**
- Company working hours and holidays: reuse HR's calendar if present, else Settings → Business hours, Mon–Sat 10:00–19:00 IST by default.
- `chat_waits` gains `business_seconds`, computed at answer time, plus the toggle (the Gallabox pattern).

**P1-7. Automations outcome.**
- From automation runs: runs, success %, failed, and leads touched by automation that were later won.
- Replaces the deleted fake `automationStats`.

### 3.3 P2: once the above is trusted

- **P2-1. Anomaly alerts** (Zoho-style):
  - A daily worker compares each KPI to its trailing 8-week same-weekday median ± 3 MAD.
  - It posts to Notifications and the morning email, e.g. "IndiaMART leads 60% below normal today".
  - Admin opt-in per metric.
- **P2-2. Custom report builder:**
  - Pick an object (leads / deals / activities / chats), a measure (count, Σ amount, median duration), group by (owner, source, stage, workspace, product, week), and filters (F1).
  - It compiles to the same SQL builder.
  - Only after P0/P1 are in use, so that the builder exposes proven measures.
- **P2-3. Cohort view:** leads by created month × % won by month N.
- **P2-4. Ask Janus over analytics:**
  - The AI answers from the F1 endpoints only, with the numbers cited and linked to their drill.
  - It never computes from raw rows. The existing "Ask Janus" button on reports gets this context.
- **P2-5. Field sales:** check-ins and distance (LeadSquared parity). This waits on mobile GPS; it is not analytics-first.
- **P2-6. Dashboard sharing to a team** (HubSpot view/edit per team) and pinning KPI tiles to the CRM Overview per person.

### 3.4 Sales Analytics layout

**Header:** Sales Analytics, then the filter bar: Period · Compare · Workspace · Owner · Source.

**Tabs:**

1. **Overview**
   - A KPI row of 8 tiles: New leads, Contacted ≤1h %, Deals won, Won value, Win rate, Open pipeline (weighted), Avg deal size, Sales cycle (median).
   - Leads in vs won value, as a zero-filled line by day, week or month, with the previous period dashed.
   - A "reached" funnel (horizontal bars).
   - Leaderboard (top 5) and Losses (top 5 reasons).
2. **Response**: speed to lead, chat FRT/SLA, missed chats, waiting now, per-agent table, hour × weekday table.
3. **Sources**: table plus stacked bars, and revenue by source.
4. **Team**: the full leaderboard, activity vs outcome (P1-4).
5. **Pipeline**: by stage (count, value, weighted), stuck deals, waterfall (P1), push rate (P1).
6. **Forecast** (P1-1).
7. **Products & GST** (P1-3).
8. **Scheduled & saved** (P1-5).

The CRM Overview (`/dashboard`) keeps: Today's work, the first 4 KPI tiles, Response mini card, Funnel, top-5 Leaderboard, and recent leads and deals. Every tile links to the matching Sales Analytics tab with the same filter.

### 3.5 Order of work (no rework)

1. F2 indexes, then F1 filters/boundaries/scope/credit, then the drill contract.
2. P0-1 stage fixes (this makes the failing test pass).
3. P0-2 engine, routes and page skeleton, with Overview slimmed.
4. P0-7 losses and P0-4 sources.
5. F3 history tables and backfill, then P0-3 Response.
6. P0-5 leaderboard, then P0-6 deletions.
7. Point Business Reports and Portfolio adapters at F1 (deletes Stack B's queries).
8. P1 in the order 1, 5, 3, 2, 6, 4, 7.

Each step ships behind the same routes, so no screen is rebuilt twice.
