# Revenue & Forecast — architecture, findings and build prompts

Date: 2026-11-29 (v2, replaces the page-only plan). Stage: CRM & Sales.

## 0. Why this is bigger than the Forecast page

A forecast is only as good as the facts under it: when a deal was won, who owns it, who reports to
whom, what the company's financial year is, what the target is, and what happened to the money
after the deal closed. In Janus today every one of those facts is either missing or defined in
several places. Fixing only `forecasting.py` would give a better page with numbers that still
disagree with the dashboard, the Portfolio, Business Reports and Finance, and it would have to be
rebuilt when HR incentives, cash forecasting or the AI brief arrive.

So this plan builds a **shared revenue layer** once, owned by the right modules and exposed through
their `overview.py` / `service.py` (see `docs/modules.md`), and then builds Forecast on top of it.

## 1. Research — what enterprise forecasting actually requires

Sources: Salesforce Collaborative Forecasts and the ForecastingAdjustment API, HubSpot's forecast
tool, Zoho CRM territory forecasts, Clari's forecast-call and waterfall material, and pipeline
benchmark write-ups (Outreach, Forecastio, Fullcast, Belkins). Vendor accuracy numbers are marketing
claims; the patterns below appear across all of them.

| Pattern | What the leaders do | What it means for Janus |
|---|---|---|
| Forecast categories | Pipeline, Best Case, Commit, Closed, Omitted (renamable); rolled up per category or cumulatively | Category on every deal, defaulted from stage, overridable by owner |
| Hierarchy roll-up | Roll-up follows the role / reporting / territory hierarchy; managers are "forecast managers" | Janus needs real reporting lines; today teams are flat and the manager only lives inside HR JSON |
| Submissions and adjustments | Reps submit a call; managers adjust a subordinate's number as a separate record; the original is never overwritten; only people above can see adjustments | `forecast_submissions` + `forecast_adjustments`, both audited |
| Targets | Top-down (split from company target) or bottom-up (sum of reps); per hierarchy node; per period | One goals model for every level, with allocation |
| Coverage | Open pipeline ÷ gap to goal; 3x is a rule of thumb that assumes ~33% win rate; enterprise 3–5x, SMB 2–3x | Coverage benchmarked against the company's own win rate, not a fixed 3x |
| Snapshots / waterfall | History of every deal field; "what changed between two dates"; slipped = close date moved out of the period | Deal history table + periodic snapshots |
| Product / revenue schedules | Forecast by product family; revenue mapped to the months it is earned, not the close date; renewals separate from new business | Line items with billing terms, revenue schedule rows, deal type |
| Cadence | Weekly forecast call: closed, closing soon, slipped, coverage | Weekly snapshot + call workflow + Monday brief |
| Incentives (India) | Variable pay tied to attainment, tiered accelerators, clawback on cancellation; taxed as salary with TDS | Credited bookings and attainment must be exact and auditable, exposed to HR payroll |

India specifics:
- Financial year April–March. Tenants already store `fiscal_year_start` and `timezone`, but every period helper hard-codes 1 April and IST.
- Bookings are measured before GST: tax is not revenue.
- Lakh / crore formatting.
- Multi-company owners need a consolidated view.

## 2. Verified state of Janus (code and live, 2026-11-29)

### Forecast page and API
1. The weighted pipeline ignores the period. LIVE: ₹11,43,250 for Oct 2026, Nov 2026, Dec 2026 and Jun 2027 alike.
2. "Won" is dated by `updated_at`. LIVE: 2 deals expected in December counted as won in November.
3. Rep attainment builds the date "YYYY-MM-31", which Postgres rejects for any 30-day month or February.
4. The page reads `target / won / pipeline / attainmentPercent`, but the API sends `targetAmount / wonAmount / weightedPipeline / attainmentPct`, so the rep table would show ₹0.
5. Weights are shown 100x too small (LIVE: "0.2%"). The page says "On Track" when no target is set (LIVE).
6. Stage probabilities exist in three hard-coded copies, none of them the workspace pipeline config.
7. Targets:
   - Only team targets can be set from the UI.
   - Team and rep targets are summed together, so totals are double-counted.
   - The unique key has no `crm_id`, so workspaces overwrite each other's targets.
   - Any `leads:write` user can set targets.

### Across modules (the reason for the shared layer)
1. **"Won" is wrong at the source.** `crm/overview.py` (dashboard, Portfolio and Business Reports read it) also dates won by `updated_at`. One fix there corrects every module.
2. **Two target systems.** `crm_sales_targets` (rep/team, monthly) and `portfolio_targets` (company, monthly, leads / value won / collected) do not know about each other.
3. **No reporting lines.**
   - `teams` has no manager and no parent; `team_members` is flat.
   - Managers exist only inside HR employee JSON (`hr_records.data.managerId`).
   - CRM team scoping, approvals and a forecast roll-up have nothing to roll up on.
4. **Periods ignore company settings.** `tenants.fiscal_year_start` / `timezone` exist, but `portfolio/periods.py` hard-codes April / IST, and `forecasting.py` uses UTC.
5. **Deals lack:**
   - owner (attributed via the lead owner)
   - won_at / closed_at
   - deal type (new / upsell / renewal)
   - forecast category
   - stage history
   - splits
6. **Line items lack tax and billing terms.** `crm_deal_items` has no tax rate and no billing terms; quote items have tax but deal items do not.
7. **CRM is not linked to Finance.**
   - `finance_invoices` stores `customer` as free text and `deal_ref` as a string; there is no foreign link to the contact or deal.
   - Won → invoiced → collected cannot be traced.
   - Money units differ: Finance uses paise integers, CRM uses rupee Numeric(14,2).
8. **No revenue events.** The automation and audit layer has `deal.created` / `deal.updated` only: no `deal.stage_changed`, `deal.won`, `deal.lost` or `deal.close_date_changed`. Workflows and AI cannot react to them.
9. **Permissions are coarse.** There is no `targets:manage` and no `forecast:*`.

## 3. Architecture decisions (made now so modules are not reworked later)

| # | Decision | Owner module | Consumers |
|---|---|---|---|
| D1 | **Company calendar service**: `core/calendar.py` reads the tenant's `fiscal_year_start` and `timezone`. One API serves months, quarters, FY, "period containing date", period keys (`2026-11`, `FY2027-Q3`, `FY2027`), and timezone-correct boundaries. Every module uses it; `portfolio/periods.py` delegates to it. | core | CRM, Finance, Portfolio, HR, Reports |
| D2 | **Reporting lines in `org`**: `memberships.manager_id` (membership), `teams.parent_id`, `teams.lead_id`. One function returns everyone under a person. HR employee `managerId` reads and writes through it (single source). `visible_owners()` uses it. | org | CRM scoping, Forecast roll-up, Approvals, HR, Activities |
| D3 | **Deal lifecycle facts**: `deals.owner_id`, `won_at`, `lost_at`, `closed_at`, `deal_type` (new/upsell/cross_sell/renewal), `forecast_category`, `forecast_category_locked`, `next_step`. A `crm_deal_history` table records every change of stage, amount, close date, category and owner (from/to, by, at). Won/lost dates are set in one service function every stage change goes through. | crm | Forecast, Overview, Portfolio, Reports, AI, Automations |
| D4 | **Revenue events**: `deal.stage_changed`, `deal.won`, `deal.lost`, `deal.reopened`, `deal.close_date_changed`, `deal.amount_changed`, `forecast.submitted`, `goal.at_risk`, emitted through the existing audit/automation path. | crm / business | Automations, AI agents, Notifications, Timeline |
| D5 | **One goals model** in a shared module (`goals`). Metric (`bookings`, `deals_won`, `new_leads`, `collections`, `activities`, extensible). Subject: company, workspace, team or person. Period key from D1. Amount, set_by, allocation method (top-down split / bottom-up sum). Replaces `crm_sales_targets` and `portfolio_targets` (migrate data, keep old reads working through the new service). | goals | Forecast, Portfolio, Dashboard, HR incentives, Activities targets |
| D6 | **Bookings are pre-GST.** Deal amount = taxable value. Line items carry quantity, rate, discount, tax rate / HSN-SAC (for quotes and invoices, not for bookings), and billing (`one_time`, `monthly`, `quarterly`, `annual`) with term months and start date. A deal's amount is derived from its items when it has items. | crm | Quotes, Finance invoices, Forecast |
| D7 | **Revenue schedules**: recurring items generate `crm_revenue_schedule` rows (deal, item, month, amount). The forecast offers two types: **Bookings** (by close date) and **Revenue** (by schedule month). Renewals are forecast as their own deal type. | crm | Forecast, Finance planning |
| D8 | **Credit and splits**: `crm_deal_splits` (deal, member, percent, kind `revenue` (sums to 100%) or `overlay`). Without splits, the owner gets 100%. Quota attainment and incentives use credited amounts. | crm | Forecast, HR incentives |
| D9 | **Forecast submissions and adjustments**: `crm_forecast_submissions` (period, forecast type, submitter, commit, best case, note, at) and `crm_forecast_adjustments` (period, target person/team, adjusted by, category, amount, reason). A manager's number = sum of their team's latest submissions plus their own adjustments. Nothing overwrites a rep's call. Only people above in D2 can see or make adjustments. | crm | Forecast, Portfolio |
| D10 | **Snapshots**: weekly (Monday 06:00 company time, worker), at period close, and on demand. They store per-deal state (category, stage, amount, close date, owner) and per-person totals. Waterfall, slippage, accuracy (call vs actual) and "what changed" are computed from them. | crm (worker) | Forecast, AI brief, Portfolio digest |
| D11 | **CRM ↔ Finance link**: invoices get `contact_id`, `deal_id`, `quote_id` through Finance's service (not model imports). Converting a won deal or an accepted quote to an invoice is one action. Forecast shows the **Won → Invoiced → Collected** funnel. Finance exposes expected collections (open invoices by due date) and CRM exposes won-not-invoiced, for a cash view. | finance + crm | Forecast, Portfolio, Cash flow |
| D12 | **Money**: the API sends money as decimal strings; the server never uses floats. Paise (Finance) and rupees (CRM) convert only through `core/money.py`. Display uses lakh/crore everywhere. Currency comes from the tenant (multi-currency later, with the field reserved now). | core | All |
| D13 | **Permissions**: `goals:manage` (set targets), `forecast:submit` (own call), `forecast:adjust` (managers, below them only), `forecast:read_all`. Visibility of numbers follows D2. Field changes on deals (amount, close date, category) are audited with a reason when inside the current period. | org | All |
| D14 | **Multi-company**: Portfolio's consolidated forecast calls each company's forecast overview inside that company's context (as `portfolio/summary.py` already does) and adds them up. Intercompany deals are flagged and excluded. | portfolio | Owner view |
| D15 | **Deal health (AI-ready, rule-based first)**: a score with reasons, stored on the deal and recomputed on events. Signals: no activity in N days, no next step, close date pushed 2+ times, days in stage above the company median, single contact, amount changed late, close date in the past. Later models replace the rules without changing the API. | crm | Forecast, Activities, AI agents, Monday brief |
| D16 | **AI access**: read-only functions `forecast_summary(scope, period)`, `deals_at_risk(scope, period)`, `forecast_changes(since)` are registered for agents (with the caller's permissions) and used by the Monday brief. Any change an agent proposes goes through approvals. | ai | Agents, Janus Intelligence, Digest |

## 4. Forecast product spec (built on section 3)

**Who:**
- Rep: sees their own number and deals, submits their call.
- Sales manager: sees the team roll-up, rep calls, adjusts, sets team goals.
- Sales head / owner: sees the company; across companies in Portfolio.
- Finance: sees won → invoiced → collected.

**Periods:** month, quarter and FY from the company calendar, with prev/next and "current".

**Forecast types:** Bookings (default), Revenue (schedules).

**Views:**
1. **Overview**
   - Goal, Closed, Commit, Best case, Pipeline, Weighted, Projected (cumulative: Closed + Commit, + Best case toggle), Gap, Coverage against the company's own win rate, days left.
   - One stacked bar with a goal marker.
   - FY trend: goal vs closed vs projected by month.
   - Won → Invoiced → Collected.
2. **Deals**
   - The deals that decide the period, by category.
   - Each row: owner, stage, amount, close date, days in stage, last and next activity, health.
   - Inline category / close date / amount / next-step edits (audited).
   - Filters: slipped, no close date, at risk, large, closing this week.
3. **Team**
   - The hierarchy tree.
   - Per node: goal, closed, commit, best case, pipeline, projected, rep call, manager adjustment, attainment, coverage, slipped count.
   - Drill to any person.
4. **Changes (waterfall)**: start → added, pulled in, pushed out (slipped), increased, decreased, won, lost → end, between any two snapshots.
5. **Goals**
   - People × months grid for the FY at every hierarchy level.
   - Top-down split and bottom-up sum.
   - Copy last period.
   - Only for `goals:manage`.
6. **Accuracy**: past periods' calls vs actuals per person, and the company win rate and slip rate used for coverage.

**Workflow (weekly cadence):**
1. Monday snapshot.
2. Reps review their deals and submit their call by a configurable day.
3. A reminder goes to reps who have not submitted.
4. Managers review, adjust with a reason, and submit theirs.
5. The owner sees the roll-up and the Monday brief.
6. At period close, a final snapshot is taken and the period locks: calls can no longer change, and late changes to closed deals need a reason.

**Empty and edge states:**
- No goal: "No goal set" with a Set goal action, never "On Track".
- No close date and slipped deals are always listed, never silently included or dropped.

## 5. Build order

Three prompts, run in order, each a reviewable change. Prompt 1 also unblocks the Activities Task
Center's team scope, so run it **before or together with** Activities.

---

### Prompt 1 — Revenue foundations (shared layer)

```text
You are building the shared revenue foundations for Janus, an AI-native multi-company business operating system. Read docs/plans/forecast.md sections 0–3 first. Your scope is decisions D1, D2, D3, D4, D5, D12 and D13. Forecast screens are NOT in this prompt. Also read AGENTS.md, docs/modules.md (module boundaries) and the Next.js guide in node_modules/next/dist/docs/ before any frontend change.

RULES
- Module boundaries: another module is used only through its overview.py or service.py. Never import another module's models. tests/test_module_boundaries.py must not get worse.
- Every new tenant table gets forced row-level security with the tenant_access policy, plus grants to janus_app (and janus_worker if the worker touches it). tests/test_rls_coverage.py must pass.
- New Alembic migrations take the next free numbers. Write a working downgrade for each. Backfill existing data.
- Every new route goes into the regex allowlist in app/api/backend/[...path]/route.ts.
- Money is a decimal string in the API and never a float on the server. Convert paise and rupees only through core/money.py.
- Audit every change with audit.service.record().
- Do not break any existing screen: Portfolio, Dashboard, Business Reports, HR and CRM must show the same or more-correct numbers.

BUILD
1. D1 core/calendar.py:
   - Periods (month, quarter, FY) from the tenant's fiscal_year_start and timezone.
   - Period keys: 2026-11, FY2027-Q3, FY2027.
   - Boundaries in company time, using real date maths (no "-31" strings).
   - "Current period", "previous" and "next".
   Make portfolio/periods.py and crm/overview.py use it. Tests: Feb, 30-day months, the FY boundary on 1 April, a non-April FY, and a midnight-IST boundary.
2. D2 reporting lines in org:
   - memberships.manager_id, teams.parent_id, teams.lead_id.
   - Service functions: reports_under(member, direct_only=False), manager_chain(member), team_tree().
   - Backfill manager_id from HR employee managerId. HR employee managerId must read and write through this so there is one source of truth.
   - visible_owners() in crm/service.py uses it: leads:read_team means "everyone under me", plus team membership.
   - A People & Access UI to set a person's manager and a team's parent and lead, in the existing settings design.
3. D3 deal facts:
   - deals.owner_id (backfill from the lead owner), won_at, lost_at, closed_at, deal_type, forecast_category, forecast_category_locked, next_step.
   - Table crm_deal_history (deal, field, from, to, by, at).
   - One function change_deal_stage() that every stage change in the code goes through. It sets and clears won_at/lost_at/closed_at, writes history and emits events.
   - Backfill won_at/lost_at from audit details where present, else updated_at; record which method was used.
   - crm/overview.py, Portfolio and Business Reports use won_at, not updated_at.
4. D4 events: deal.stage_changed, deal.won, deal.lost, deal.reopened, deal.close_date_changed, deal.amount_changed, available as automation triggers in business/engine.py and on the customer timeline.
5. D5 goals module (backend/janus_api/goals/ + migration):
   - Fields: metric, subject_kind (company/workspace/team/person), subject_id, period_key, amount, allocation, set_by.
   - Migrate crm_sales_targets and portfolio_targets into it.
   - Keep the old endpoints working as thin wrappers.
   - Service: goal_for(subject, metric, period) with roll-up rules: an explicit goal wins, otherwise the sum of children. Never double-count.
6. D13 permissions:
   - Add goals:manage, forecast:submit, forecast:adjust and forecast:read_all to the permission catalogue.
   - Seed them sensibly for owner, admin and sales manager roles, and show them in the roles UI.
7. Tests for each step, in their own test files. Run only those and the directly affected existing tests (portfolio, crm overview, hr access, permissions, module boundaries, rls coverage). Do not run the full suite.

DONE MEANS
- The dashboard, Portfolio and Business Reports "won this month" all agree and use won_at. Editing an old won deal does not move it.
- A manager with leads:read_team sees exactly the people under them in the reporting line.
- Old CRM and Portfolio targets still show the same values, now coming from goals.
- Verified in the browser at http://localhost:3011 (login Pankaj.1) on desktop and 375px.
- Committed to the current branch, not pushed. Every commit uses only:
  git -c user.name="Pankaj Kumar" -c user.email="pankaj200321@gmail.com" commit ...
  No co-author, no AI attribution, no git config changes. Commit only your own files.
```

### Prompt 2 — Forecast (the product)

```text
You are building Sales Forecast for Janus on top of the shared revenue foundations (calendar, reporting lines, deal facts, events, goals and permissions must already exist; check them first and stop and report if any are missing). Read docs/plans/forecast.md sections 1–4. Your scope is decisions D6, D7, D8, D9, D10 and D15, and the product spec in section 4. Read AGENTS.md, docs/modules.md and the Next.js guide in node_modules/next/dist/docs/ first.

Same RULES as Prompt 1 (module boundaries, RLS plus grants on new tables, migrations with downgrade and backfill, proxy allowlist, money as strings, audit everything, no regressions). Also:
- Use the design system in components/ui and components/shared, and recharts with the existing chart theme.
- Radius tokens stay 0. No emojis. User-facing word is "Customer".
- Money shown in lakh/crore.
- Remove all three hard-coded stage probability copies. Probability comes from the workspace pipeline config.

BACKEND
1. D6 line items:
   - Add tax rate / HSN-SAC and billing (one_time/monthly/quarterly/annual), term_months and start_date to crm_deal_items.
   - Deal amount is derived from its items when it has items, and is pre-GST.
   - Quotes and items stay consistent with this.
2. D7 crm_revenue_schedule, generated and regenerated from items on every change.
3. D8 crm_deal_splits (revenue splits sum to 100%, overlay splits allowed); credited_amount(deal, person).
4. D9 crm_forecast_submissions and crm_forecast_adjustments with the visibility rules in D9. Lock a period at close.
5. D10 snapshots:
   - A worker job every Monday 06:00 company time, plus at period close and on demand.
   - Claim tenants through a SECURITY DEFINER function, then set_context per tenant.
   - Store per-deal state and per-person totals.
6. D15 deal health: rule-based score with reasons, recomputed on deal and activity events.
7. Forecast service (crm/forecasting.py rewrite). For a scope (person / team / company / workspace), a period and a type (bookings/revenue):
   - closed, commit, best case, pipeline, weighted, projected (cumulative)
   - goal, gap, coverage against the company's trailing win rate, days left
   - slipped, no_close_date, at_risk
   Use one set-based query per view, not one per person.
8. Endpoints:
   - GET /forecast (headline)
   - GET /forecast/deals (category, filters, keyset paging)
   - GET /forecast/team (hierarchy tree with calls and adjustments)
   - GET /forecast/trend (FY by month)
   - GET /forecast/changes?from=&to= (waterfall)
   - GET /forecast/accuracy
   - POST /forecast/submissions
   - POST /forecast/adjustments
   - PATCH /deals/{id}/forecast (category, close date, amount, next step; owner or a manager above; reason required inside the current period)
   - GET/PUT /goals grid with split and copy.
9. Tests (backend/tests/test_forecast.py and friends):
   - period filtering of open deals; won_at not moved by edits
   - 30-day months and February; fiscal year not starting in April
   - no double-counted goals; workspace isolation
   - rep vs manager visibility; adjustments never overwrite submissions; locked period
   - splits credit correctly; revenue schedule months
   - waterfall from two snapshots; health reasons
   Run only these and directly affected tests.

FRONTEND
1. Rebuild app/(app)/forecast/page.tsx with tabs Overview / Deals / Team / Changes / Goals / Accuracy (spec section 4):
   - period picker (month/quarter/FY)
   - type switch (Bookings/Revenue)
   - scope (Mine / My team / Everyone, as permitted)
   - workspace (crm_id) passed like the Leads page
2. lib/api/types.ts must match the API field-for-field.
3. Submission dialog for reps and managers. Adjustment dialog with reason for managers. Rep call shown next to the system projection.
4. Deal rows open the existing deal detail; inline edits are audited.
5. Mobile (<768px): cards, sticky headline, no wide tables.

DONE MEANS
- Each month shows only its own deals; June 2027 shows ₹0 pipeline.
- Attainment works in November and February.
- A manager sees the team tree and can adjust only below them; the rep's call is unchanged after an adjustment.
- The waterfall explains the difference between two Mondays.
- Weights match the workspace pipeline settings, in pipeline order.
- Verified in the browser at http://localhost:3011 (login Pankaj.1) on desktop and 375px, light and dark, with screenshots.
- Committed with the same identity rule as Prompt 1, not pushed.
```

### Prompt 3 — Connect Forecast to Finance, Portfolio, HR and AI

```text
You are connecting Janus's revenue layer to the rest of the business. Revenue foundations and Forecast must already exist; check them first and stop and report if they do not. Read docs/plans/forecast.md sections 3 and 4. Your scope is decisions D11, D14 and D16, plus the attainment hand-off to HR. Same RULES as Prompts 1 and 2.

BUILD
1. D11 CRM ↔ Finance:
   - finance_invoices gets contact_id, deal_id and quote_id, set through Finance's service. Backfill by matching deal_ref and customer where unambiguous; list the rest for review, never guess.
   - A "Create invoice" action on a won deal and on an accepted quote. It pre-fills GST from the line items (CGST/SGST vs IGST by state) and uses the existing finance invoice flow.
   - Finance overview exposes invoiced and collected amounts per deal and expected collections by due date.
   - Forecast Overview shows Won → Invoiced → Collected for the period, and a cash view: expected collections, plus won-not-invoiced.
2. D14 Portfolio:
   - A consolidated forecast across the owner's companies, through each company's forecast overview in its own context.
   - Intercompany deals excluded.
   - Shown on the Portfolio page in its existing design.
   - The company-level goal comes from the goals module.
3. HR hand-off:
   - goals/forecast overview exposes credited_bookings(person, period) and attainment(person, period), using splits.
   - HR shows the number on the employee's page (read only).
   - No commission engine yet, but the data must be the exact basis a payroll variable-pay calculation will use.
4. D16 AI:
   - Register read-only agent tools forecast_summary, deals_at_risk and forecast_changes, honouring the caller's permissions.
   - Add the forecast and at-risk deals to the Monday brief (portfolio digest) and to Janus Intelligence answers.
   - Any deal change an agent proposes goes through approvals.
5. Automations: starter workflows on the new events, e.g. "deal won → create invoice draft and a handover task", "close date pushed twice → notify manager", "rep has not submitted by Wednesday → remind".
6. Tests for each connection, including permission checks across modules. Run only these and directly affected tests.

DONE MEANS
- A won deal can be invoiced in one click.
- Forecast shows invoiced and collected for the same deals.
- Portfolio shows the consolidated forecast.
- HR shows attainment that matches Forecast to the rupee.
- The Monday brief lists at-risk deals.
- Verified in the browser at http://localhost:3011 (login Pankaj.1), with screenshots.
- Committed with the same identity rule, not pushed.
```

## 6. Out of scope now (the model is ready for it)

- Commission/incentive engine (D8 and goals give it exact inputs)
- ML-based win probability (D15 keeps the same API)
- Multi-currency (the currency field is reserved)
- Territory management (D2 can add a territory dimension the same way as teams)
- Product-family forecast views (schedules and items already carry the product)

## 7. Sources

- [Salesforce — ForecastingAdjustment object](https://developer.salesforce.com/docs/atlas.en-us.248.0.object_reference.meta/object_reference/sforce_api_objects_forecastingadjustment.htm)
- [Salesforce Trailhead — Configure sales forecasting](https://trailhead.salesforce.com/content/learn/modules/sales-forecasting/configure-sales-forecasting-in-salesforce)
- [Salesforce — Forecasts implementation guide (PDF)](https://resources.docs.salesforce.com/latest/latest/en-us/sfdc/pdf/forecasts.pdf)
- [HubSpot — Use the forecast tool](https://knowledge.hubspot.com/forecast/use-the-forecast-tool)
- [Zoho CRM — Forecasts based on territory hierarchy](https://help.zoho.com/portal/en/kb/crm/security-control/territory-management/articles/nextgen-forecasts-territory)
- [Zoho CRM — Setting up forecast configuration](https://help.zoho.com/portal/en/kb/crm-nextgen/sales-force-automation/forecasts/articles/setting-up-forecast-configuration-and-creating-forecasts)
- [Clari — The forecast call (PDF)](https://www.clari.com/globalassets/downloads-page/the-forecast-call.pdf)
- [Clari — Revenue cadence playbook (PDF)](https://pages.clari.com/rs/866-BBG-005/images/Clari-Revenue-Cadence-Playbook.pdf)
- [Outreach — Pipeline coverage ratio](https://outreach.io/resources/blog/sales-pipeline-coverage-ratio)
- [Forecastio — Pipeline coverage](https://forecastio.ai/blog/pipeline-coverage)
- [Fullcast — Forecast accuracy benchmarks](https://www.fullcast.com/content/forecast-accuracy-benchmarks/)
- [Pega — Product revenue schedules](https://docs.pega.com/pega-sales-automation-release-notes/87/product-revenue-schedules)
- [Mynd — Payroll for sales teams with variable commissions in India](https://www.myndsolution.com/best-practices/managing-payroll-for-sales-teams-with-variable-commissions-in-india/)
