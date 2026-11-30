# CRM & Sales and AI & Automation: full audit (29 Nov 2026)

How it was done: four testers worked at the same time on the dev stack (:3011 / :8011) in the QA
kit's company "Malhotra Textiles", each as real people in their own browser or through the API:
Vikram Malhotra (owner), Shalini Rao (admin), Arjun Mehta (sales manager), Priya Nair (sales
executive), plus record ids of a second company (CuriousDevs) for isolation. Figures were checked
against the database. Nothing in the code was changed by the testers. Test records are named
`AUDIT …`.

Already fixed from this audit: the quote PDF button sent signed-in people to the login page
(commit 1eeded5).

Environment note: the dev API connects to Postgres as `mac`, a superuser that bypasses row-level
security, and development skips the role check (`core/db.py`). Production runs as `janus_app`
with forced RLS, so the cross-company finding below cannot leak there; the code still has no
tenant filter of its own, and dev should run as `janus_app` so tests see what production sees.

## 1. Security and data scope (fix first)

| # | Finding | Who | Where |
|---|---|---|---|
| S1 | Lead sources have no company filter: in dev an owner of one company lists another company's sources, webhook URLs, events and CSV rows, and "Import CSV" opens the other company's source. Same pattern in knowledge `_get`. | owner, admin | `sources/service.py` get_connection, list_connections; `knowledge/service.py` _get |
| S2 | A manager can reassign any lead in the company (even ones he cannot see) and so take them over; `/contacts/bulk-assign` too. After assigning outside his team he loses the lead. The Activities "For" list offers people outside his team. | manager | `crm/service.py` assign leads, bulk-assign |
| S3 | Attachments, customer feedback/issues and custom field values ignore record scope: a rep can list, download, upload, overwrite and delete them on another rep's records; entries and values can even be written against another company's ids. | agent, manager | `crm/attachments.py`, `crm/router.py` entries, `crm/custom_fields.py` |
| S4 | A sales executive can change company-wide things: catalogue prices (product price to ₹1, deactivate), custom field definitions, public web forms, the owner's email templates, company tags; tag another rep's leads. | agent | `crm/router.py` products, custom-fields, web-forms, email-templates, tags (Writer only) |
| S5 | Creating a lead with an existing customer's phone joins it to that customer, renames it and exposes the other rep's deals and notes. A CSV repeat enquiry goes to the source's owner, not the customer's rep. | agent | `crm/service.py` capture / _visible_contact |
| S6 | A manager's workflows see every company lead/deal/quote and can test or run "assign owner" on leads outside his team. | manager | `business/automation_routes.py` records, `engine._assign_owner` |
| S7 | Targets: "Set Target" writes the company target; a manager can set or delete targets for anyone (CEO, other teams, a user that does not exist); agents see every rep's quota. | manager, agent | `forecast/page.tsx`, `crm/forecasting.py` set_target, goals delete |
| S8 | A sales executive can hard-delete leads in bulk. | agent | `crm/service.py` bulk delete |
| S9 | HR knowledge is readable by every employee (salary bands found by a sales rep); there is no "HR team only" level and "Internal only" does not limit readers. | everyone | `knowledge/areas.py` |
| S10 | Saving her own lead, an agent gets "no permission" and "Lead updated" together and the owner shows Unassigned: every save also calls assign. For a manager it could reassign silently. | agent, manager | `app/(app)/leads/[id]/page.tsx` |

Checked and correct: lead, deal, activity, contact, quote lists and details by role; out-of-scope
writes refused; quote approvals (never your own, re-approval after a discount change); sequences;
knowledge workspace rules; WhatsApp settings; roles, members, settings; cross-company 404s on
every other record type.

## 2. Broken or misleading flows

| # | Finding | Page |
|---|---|---|
| B1 | Janus Intelligence fails for sales executives and managers ("no access to the Portfolio"), though it is in their menu. | Janus Intelligence |
| B2 | "Settings → AI", where every no-key message points, is a form the server never reads (hard-coded model, thresholds); a company key can only be added in Portfolio. | Settings, all AI |
| B3 | A manager cannot create templates although his role has templates:manage; so he cannot build his sequence's email. Draft templates can be picked in live sequences. | Templates, Sequences |
| B4 | Quotes "Open offers" counts unsent drafts and drafts on won deals (≈₹4.5L too high); other quotes on a won deal stay open; a manager making a quote on a rep's deal becomes its owner; the deal value is silently replaced by the quote's taxable value. | Quotes, Deals |
| B5 | A logged follow-up does not count as contact (Speed to lead "0 of 7 contacted" vs funnel "4 contacted"; "No calls yet"); follow-up tasks stay open after a deal is won or lost; a won deal keeps its next step; next steps land at night. | Overview, Leads, Deals, Activities |
| B6 | Chats says "connect a number in Lead Sources → WhatsApp", but Lead Sources shows WhatsApp as "Coming soon"; IndiaMART, Meta Lead Ads, Google Sheets are "Coming soon". | Chats, Lead Sources |
| B7 | Opening a lead source's detail crashes (500). Lead Sources tiles disagree with its table. | Lead Sources |
| B8 | AI Usage & Cost reads the oldest 100 calls, not the latest, so this month's cost will read low; the monthly AI budgets are not shown. | AI Usage & Cost |
| B9 | "AI Agents" are two scheduled email reports with no model; `/agents/[id]` is a dead page. | AI Agents |
| B10 | AI Dashboard "Accuracy" and "Hallucination rate" are stand-ins, cover only the viewer's own questions, and chat AI is not measured. | AI Dashboard |
| B11 | Forecast cannot show slipped or undated deals, has no commit, ignores the deal's forecast category; Forecast and Analytics disagree on the month's target. | Forecast, Analytics |
| B12 | Workflows do not belong to a workspace: HR lists CRM workflows; CRM offers ticket and finance triggers. A test run claims it would add a lead already in the sequence. | Workflows |
| B13 | Menus and server disagree: Duplicates shown to people the server refuses; Forecast hidden from managers who may use it; agents see "New CRM", "Edit" and "Delete customer" that always fail. | several |
| B14 | Figures disagree across screens for a rep (pipeline ₹2.47L on Overview vs ₹3.5L on Customers: the unassigned pool is counted in one, not the other). | Overview, Customers, Analytics |
| B15 | CRM Workspaces: no stage or probability editor, no member management, duplicate names allowed, rep sees company-wide totals. | CRM Workspaces |
| B16 | On phones, Leads, Customers and Templates stay wide tables with key columns cut off. | Leads, Customers, Templates |

## 3. How AI-native each page is (0 none · 1 bolted on · 2 helps the key task · 3 drives it)

| Page | Score | What it should do for an Indian SMB sales team |
|---|---|---|
| CRM Overview | 1 | "Call these 3 first" with reasons; morning brief in English or Hinglish; why numbers moved |
| CRM Workspaces | 0 | Suggest stages for the business type; learn stage probabilities from history |
| Lead Sources | 0–1 | Auto-map CSV columns (Hindi headers too), clean phones, route repeats to the existing owner, flag junk |
| Chats | 1 | Grounded reply drafts in the customer's language, intent detection, automatic follow-up |
| Leads | 1 | Explained lead score, next-best action, Hinglish follow-up drafts, requirement extraction |
| Deals | 0–1 | Deal health with reasons, price guidance from wins and losses, cover-message drafts |
| Customers | 1 | Reorder prediction, churn and credit risk, cross-sell prompts, receivables shown |
| Activities | 0 | Rank who to call first; suggest next step from the call note; flag reps who keep snoozing |
| Forecast | 0 | Per-deal risk in words; suggested commit and best case; deals pushed out repeatedly |
| Templates | 0 | Draft English/Hindi/Hinglish versions; check Meta category before submitting |
| Sequences | 0 | Draft each step in the lead's language; best send time; why people stopped |
| Quotes | 0 | Discount guidance from win history; HSN/GST suggestion; reminder when viewed but unanswered |
| Analytics | 1 | Explain each change with its cause and an action; weekly coaching note per rep |
| Janus Intelligence | 1 | Record-level answers (stuck deals, top leads) with links, for every rep |
| AI Agents | 0–1 | A real per-rep sales agent: morning call list, nudge drafts, deals going cold |
| Knowledge | 2 | Price lists into chat replies; Devanagari search through transliteration |
| Workflows | 1 | AI steps: qualify a lead, draft a reply, extract quantity and product from an enquiry |
| AI Dashboard | 1 | Real feedback on answers, scored for the whole company and every AI feature |

Overall: the CRM records, scoping and money maths are solid; AI is mostly absent from the daily
work, and where it exists it needs a company key that cannot be added from the place the app
points to.

## 4. Recommended order

1. Security and scope (S1 to S10), with dev switched to the `janus_app` role.
2. Broken flows people hit daily: B1, B2, B3, B4, B5, B6, B7, B13, B14.
3. Truthful AI pages: B8, B9, B10, B12, and Forecast (B11).
4. AI-native work, starting where it pays most: "call these first" on Overview/Activities, reply
   and follow-up drafts in Leads/Chats/Sequences, discount guidance in Quotes, a real sales agent.

## Test records created (all `AUDIT …`)

Leads 48–67 (some deleted), deals 24–34, quotes 2–8, invoice INV-2026-0101, activities 40–47,
products 1–4, sequences 1–6, workflows 2–3, knowledge sources 2–11, lead sources 19–21, templates
22–23, targets/goals for Nov 2026 and 2027-03, CRM workspaces 5–6, team 1 "AUDIT RBAC Sales Team"
(still active: it widens Arjun's scope), tags, custom fields, attachments 3–4, contact entries 3–5,
quick replies 2–4. Workflow 2 and the agent schedule were left off/paused.

## 5. CRM Management section (30 Nov 2026)

Seven pages, tried as the owner (Vikram), an admin (Shalini), a sales manager (Arjun) and a rep
(Priya), through the browser and the API.

| # | Finding | Page | Who it hurts |
|---|---|---|---|
| M1 | Notifications is in everyone's menu but reads the company-wide Portfolio figures; managers and reps get "Your role does not include this company's notifications" (403). Nothing personal is shown: no follow-ups due, no new leads given to them. | Notifications | Every manager and rep |
| M2 | Duplicates can never find anything: phone and email are unique per company, and detection only looks for the same phone or email. Lead duplicates are not looked for at all. Once groups exist, new duplicates are never added. | Duplicates | Owners, admins |
| M3 | Custom fields can be defined but are never filled or shown: no screen uses the values, and the proxy does not even allow the values API. | Custom Fields, Leads, Customers | Everyone |
| M4 | Integrations repeats Lead Sources as four cards whose `?type=` links Lead Sources ignores; "Connected Apps" points to Lead Sources, not WhatsApp & Email; the company AI key is not listed. | Integrations | Owners, admins |
| M5 | "Usage" (billing:manage) is the AI Usage & Cost page again under another name and permission. | Usage | Owners |
| M6 | Approvals reads the Portfolio figures, so only Portfolio roles see it; that matches its menu permission today, but a manager who approves quotes or leave has no list of what waits for them. | Approvals | Managers |

Audit Logs works as intended: company-scoped, refused to managers and reps, areas and paging work.

Status (30 Nov 2026): M1 to M5 fixed. M6 in part: quotes waiting for a manager's approval now show
in their Notifications; leave approvals for managers belong with the HR section's review.
