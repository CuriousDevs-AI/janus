# CRM & Sales: Automations / Workflows: audit, market research, scope to finish

Date: 2026-11-29 · Branch audited: `qa/20261127-2214` (HEAD 04524b9) · No code changed.

Files audited: `app/(app)/automations/page.tsx`, `app/(app)/automations/[id]/page.tsx`, `components/business/step-config-form.tsx`, `components/business/workflow-starters.tsx`, `backend/janus_api/business/{engine,router,models,service}.py`, `backend/janus_api/whatsapp/automation.py`, `backend/janus_api/worker/main.py`, migrations `0047`, `0121`, `0132`, `0136`, `lib/nav-config.ts`, `components/layout/sidebar.tsx`, `backend/janus_api/org/service.py`, tests `test_workflow_runner.py`, `test_workflow_triggers.py`, `test_chat_automation.py`.

---

## 1. Code audit

### 1.1 What the engine runs and what it refuses

The engine is a **linear list of steps** run one after another, in one DB transaction per run, by the worker (`business` lane, `worker/main.py:46`). Steps run in order. Each step gets a savepoint (`engine.py:984`).

**Steps that run** (`engine.SUPPORTED`, `engine.py:34-50`). Each counts as supported only under the module listed:

| Step | Module | Handler | Real? | Notes |
|---|---|---|---|---|
| `approval` | business/logic/"" | inline in `carry_out` | yes | Pauses as `pending_approval`. After approval the **runner switches to the approver** for every later step (`engine.py:449`). |
| `send_notification` | communication/team_chat | `_send_notification` | yes | Idempotent key `workflow-run-{id}-{i}`. |
| `create_task` | projects_delivery | `_create_task` | yes | Project task only. CRM `create_task` is refused on purpose (`UNSUPPORTED_REASONS`, `engine.py:62`). |
| `update_lead_stage` | crm_sales | `_update_lead_stage` (`:576`) | partly | **No stage validation**: `lead.stage = stage` (`:601`) takes any string. The editor offers `proposal/negotiation/won` (`step-config-form.tsx`, `update_lead_stage` branch), which are deal stages. Real lead stages are `new/contacted/qualified/converted/lost` (`crm/reports.py:22`). A workflow can therefore put leads into stages that reports never count. Not idempotent. No `enqueue_event`, so other workflows do not chain. |
| `assign_owner` | crm_sales | `_assign_owner` | **likely crashes in the worker** | `db.get(User, owner_id)` (`engine.py:648`) selects every `users` column. The worker only has `GRANT SELECT (id, name) ON users` (`0132:252`), so Postgres raises permission denied and the step lands as `step_crashed`. Found by reading the grants; not run, because no test DB was up. No test covers it. |
| `create_activity` | crm_sales | `_create_activity` | yes | Idempotent via `source_key`. Worker grant `crm_activities` comes from `0121:80`. |
| `add_tag` | crm_sales | `_add_tag` | yes | Grants `crm_tags`, `crm_lead_tags` (`0121:80`). |
| `create_deal` | crm_sales | `_create_deal` (`:798`) | **crashes in the worker** | The worker has only `SELECT` on `deals` (`0049` READ list), with no INSERT and no sequence USAGE, so `Deal(...)` (`:834`) fails. It also skips `crm_workspace.check_deal_stage`, `_apply_stage_change` (forecast category) and `owner_id` (compare `crm/deals.py:187-199`), and writes no deal history. Not in the editor palette, but offered in the catalog. |
| `send_chat_message`, `assign_chat`, `add_chat_note`, `tag_chat`, `close_chat`, `summarize_chat` | crm_sales | `_chat()` → `whatsapp/automation.run_step` | yes (tested in `test_chat_automation.py`) | Every chat step needs `leads:write` (`automation.py:~142`). `add_chat_note` and `tag_chat` have no per-run idempotency key. A crash and re-claim cannot double-post, though, because the run is a single transaction. |

**Refused or fake steps:**
- **`condition`** is listed in `CORE_ACTIONS` (`router.py:344`, module `logic`) but is **not in `SUPPORTED`**, so the catalog marks it `supported:false` and `ActionPicker` filters it out (`[id]/page.tsx:356`). When the catalog fails to load, the fallback lists (`coreNodeActions` `:327`, `fallbackStepActions` `:345`) still offer `condition`, `create_task@crm_sales`, `update_record` and `workspace_data`. All of these are refused at run time. **Branching is not real.** `StepCard` draws "Yes branch / None matched" boxes when `step.type === "if"` (`:322`), but nothing ever creates such a step and the engine has no branch model.
- **Delays/waits:** none exist. There is no delay step, no `run_at`/`wake_at` column and no scheduler. `claim_automation_execution()` (`0047`) only claims `queued|approved` rows.
- In the step Setup panel the **Module dropdown** lets a user move a supported action to another module, for example `send_notification` under `crm_sales`. The step then becomes "unsupported" with a confusing message (`SetupPanel`, `[id]/page.tsx:~372`).

### 1.2 Triggers

`EVENT_TRIGGERS` (`engine.py:69`) = lead_created, ticket_created, spend_requested, credit_note_raised, **deal_won, deal_lost, deal_stage_changed, deal_reopened**, plus the 5 chat triggers.

- Callers: lead_created (`crm/service.py:199`), deal_* (`crm/deals.py:391-397`, only on deal **update**; there is no `deal_created`), ticket, spend, credit note, chat (`whatsapp/automation.fire`, called from `ingest.py:513-517`, `whatsapp/worker.py:304` for overdue, `whatsapp/service.py:1219` for closed).
- **Deal triggers are half-built.** They are enqueued, but `TRIGGER_RECORD` (`engine.py:153`) has no `deal`, `_context()` never loads `deal_id`, and `router.TRIGGERS` (`router.py:360`) does not list them, so the editor cannot pick them. A deal workflow made through the API would run with no `{{deal.*}}` fields, and every lead step would fail with "This run is not about a lead". Nothing in `tests/` covers them.
- Missing CRM triggers: deal created, quote sent/accepted/expired (quotes have a status machine at `crm/quotes.py:297`), activity overdue (reminders exist in `crm/reminders.py`), lead stage changed, lead unassigned/not contacted for N minutes, field changed, date-based triggers (expected close date, quote valid-until), and incoming webhook.
- `matches()` (`engine.py:243`) filters on keyword, number, hours and reason, but only for **chat** events. Lead and deal triggers have **no conditions at all**: every new lead runs every `lead_created` workflow. There is no "only WhatsApp/IndiaMART leads" and no "only deals > ₹5L".
- **Re-enrollment / "enroll existing"**: the editor sends `reEnrollment:false, enrollExisting:false` (`page.tsx:155`, `[id]/page.tsx:53`), but the engine ignores both. A lead that comes back simply creates a fresh run, because each event creates one. There is no dedupe per record per workflow.
- **Manual trigger with record steps:** `run_automation` (`router.py:855`) creates an event with no record, so any lead or chat step fails at run time. There is no record picker, and `problems()` (`engine.py:172`) only catches **tokens** that do not fit the trigger. It does not catch lead steps on a manual, ticket or spend trigger, so such a workflow can be published and then fails on every run.

### 1.3 Test runs: fake

`POST /automations/{id}/test` (`router.py:768-806`) runs nothing. It inserts an `AutomationExecution(status="dry_run")` with a canned message, "Dry run completed without sending or changing business records.", plus the refusal list. It ignores `stepId`, does not resolve tokens, does not check the runner's permissions and does not touch a sample record. The editor's "Test workflow" button, the per-step "Test this step" (`TestPanel`) and the toast "Dry run completed" (`[id]/page.tsx:172`) all present it as a real test. Dry-run rows also land in run history and **inflate `automation-analytics` totals** (`router.py:387-417`). That endpoint also counts a non-existent `"pending"` status and ignores `pending_approval`, `refused` and `dry_run`.

### 1.4 Run history

- Real: `GET /automations/{id}/runs` (last 100) and `GET /automations/executions` (last 100 across the business). The list page computes "Runs (7d)/Errors/Waiting" from those 100 rows on the client (`page.tsx:81-82`, `workflow-starters.runStats`), so busy tenants undercount.
- `execution_out.recordRef` covers only `lead_id`/`ticket_id` (`service.py:350`). A chat run shows as "Lead N" or "Started by hand", and spend, credit-note and deal runs show as "Started by hand" in the runs tab (`runSubject`).
- Fake UI in the run row (`[id]/page.tsx:405`): disabled **"Retry failed step"** ("Run retry endpoint is not connected"), disabled **"Cancel run"** ("Run cancel endpoint is not connected"), and **"v—"** for a version that does not exist. The CSV export has a `version` column that is always blank (`:480`).
- The Runs tab copy is stale: "Today Janus posts Team Chat messages and adds project tasks" (`:405`). The list footer is stale too (`page.tsx:223`) and does not mention CRM or chat steps.
- There is no filter by status, record or date, no link to the lead, deal or chat, and no run detail page.

### 1.5 Versioning / publish / "enrollment preview": fake

- The model has no version table, and `workflow_out` never returns `liveVersion`/`draftVersion`/`goal`/`settings`. The header therefore always shows "Unpublished draft", even for a live workflow (`[id]/page.tsx:247`).
- **"Save draft" edits the live workflow.** `save_workflow_draft` (`router.py:690-730`) writes `trigger`/`actions` straight onto the row. The editor **autosaves every 900 ms** (`[id]/page.tsx:145-152`). So:
  - The publish dialog's promise, "Existing enrollments keep running the current version until you publish" (`:255`), is false.
  - Adding a half-configured step to a **live** workflow autosaves, `problems()` becomes non-empty, and the server silently sets `status="draft"` (`router.py:717-718`). **The live automation switches itself off mid-edit**, and new leads and chats stop being handled. The amber banner warns about this, but only in passing.
  - Runs already queued pick up the edited steps, because `carry_out` reads `workflow.actions` when it runs, not when the run was enqueued.
- `publish` only sets `status="active"` and puts `change_note` in the audit log (`router.py:760`). "Publish version" has no version.
- Fake text in the publish dialog: **"Enrollment preview is unavailable until the preview endpoint is connected."** (`:255`), plus a "No goal or exit condition is configured" warning that always shows, because `goal` is never stored.
- `saveDraft` fallback (`[id]/page.tsx:118-143`): the **first error of any kind**, a 422 included, flips `draftEndpointRef` to false for the whole session. Every later save then goes to legacy `PATCH /automations/{id}` and shows "Saved · legacy workflow endpoint". That path *raises* `not_ready` on an active workflow instead of switching it off, so the two paths behave differently. `toggle()` falls back the same way (`:184-186`) and calls the server twice.
- `requiresApproval` is recomputed on every save as `hasApproval(next)` (`:478`). That checks the checkbox or the action names `send_whatsapp|send_email|bulk_message|refund|delete_record`, none of which exist. The real outbound action, `send_chat_message`, is not checked.
- `hasOutboundMessage` (`page.tsx:245`, `[id]/page.tsx:477`) has two problems. The list version checks whether `actions` holds **strings** (they are objects), and both versions look for names that do not exist. So the "This workflow can send customer messages. Turn it on?" confirmation **never shows**, including for workflows that do WhatsApp customers.

### 1.6 Approval

- Real: a workflow-level `requires_approval` gives a run that starts as `pending_approval`, and a mid-flow `approval` step pauses there (`engine.py:~960`). `POST /executions/{id}/approve` requires `approvals:manage` (`router.py:896`).
- Missing: **reject/cancel** (no endpoint, so waiting runs sit forever), approver choice, notification to approvers (the only surface is the amber box on `/automations`, from `RunsWaiting`), expiry, a "self-approval not allowed" rule, and integration with the CRM `/approvals` page, which does not show automation runs.
- Risk: the list page's "Use template" (`page.tsx:163`) creates with `requiresApproval: true`. An event workflow made that way, for example the chat welcome, waits for approval on **every** event until someone opens the editor, where autosave sets it to false. `StarterSetup` uses `false` (`workflow-starters.tsx:98`). The two template paths behave differently.

### 1.7 Error handling / retries / alerts

- A step failure stops the run as `failed` with the step error. **Earlier steps stay committed**: there is no rollback or compensation, which is fine but should be stated in the UI.
- Unexpected exceptions become `step_crashed` (`engine.py:~1000`). The log line carries only the exception type, which makes `assign_owner`/`create_deal` permission errors hard to diagnose.
- **No retries** (automatic or manual), **no failure alert** (owner, notification or email), and no "pause workflow after N consecutive failures". Failed runs show only as a red count on the list.
- `run_once` claims runs FIFO across tenants, one per loop. A tenant with a flood of chat messages can delay other tenants' runs. There is no per-tenant fairness or rate limit, and no throttle on outbound WhatsApp per workflow beyond `oncePerDay`.

### 1.8 Permissions, who the run acts as, tenancy

- Writes (create/edit/publish/on/off/run/test/folders) need `automations:manage`. In `org/service.py`, `SYSTEM_ROLES` gives that only to **owner, admin and company_admin**. The **`manager` role (sales manager) does not have it** (`org/service.py:82-95`), and it is not in the per-member workspace-access extras list. Sales managers cannot see "Automations" in the CRM sidebar.
- Reads (list, detail, runs, executions, catalog, templates, analytics) need only `CurrentActor`. **Any agent can read every workflow and run result through the API**, including chat message text and lead names in step details. Workspace scoping applies (`accessible_workspace_ids`), but CRM workflows usually have `workspace_id=NULL`.
- Run identity is `approved_by` → `event.requested_by` → `created_by` (`engine.py:449`). **Event runs act as whoever created the workflow**, not whoever published it, and it cannot be changed. If the creator is demoted or leaves, every run fails with `runner_not_allowed`/`forbidden`, and nobody is alerted. After an approval, later steps act as the approver.
- Tenancy: `run_once` does `set_context(tenant)` and then `set_context(tenant, user)` before the steps. RLS applies. That part is sound. **The worker grants are incomplete** for the CRM steps: no INSERT on `deals` or `crm_deal_history`, and no full SELECT on `users`. A single grant migration (see P0) fixes this. Per project memory, a full pytest run was not done.

### 1.9 The failing test: `tests/test_workflow_runner.py::test_unsupported_steps_are_refused_without_running_anything`

**Cause:** `KeyError` at `tests/test_workflow_runner.py:193`, on `assert supported[("create_task", "crm_sales")] is False`.

The test builds `supported` from `GET /automation-catalog` actions. That catalog used to contain `{"type":"create_task","label":"Create CRM follow-up task","module":"crm_sales"}`, which was added in e4c2c92 "Give businesses workflows that actually run". Commit **3c2ef3f** (2026-11-27, "Business management: real APIs…") replaced it in `CORE_ACTIONS` with `update_lead_stage/assign_owner/create_activity/add_tag/create_deal` (`router.py:343-358`), and no template uses `create_task@crm_sales`. The pair is gone from the catalog and the dict lookup raises. The engine still refuses it correctly (`UNSUPPORTED_REASONS`). Only the test's assumption is stale.

Fix: assert `("create_task","crm_sales") not in supported`, plus a direct check on `engine.is_supported("create_task","crm_sales") is False` and the `UNSUPPORTED_REASONS` message. I could not run it: the local test DB at `127.0.0.1:55433` was not up and `qa-kit/bin/testdb.sh` got "connection refused". This is a static diagnosis, but it is certain from the diff.

### 1.10 Other UI fakes and broken parts

| Where | What | Action |
|---|---|---|
| `[id]/page.tsx:247` & `:255` | "Copy to workspace" → `WorkspaceCopyDialog` toasts "**copied … as a draft**" and does nothing | Remove, or make it call `POST /automations` (duplicate) |
| `page.tsx:228` (end) | Same dialog on the list: "the workspace copy endpoint is not connected yet" | Remove |
| `[id]/page.tsx:248` | Disabled "Delete after archive" | Remove |
| `[id]/page.tsx:248` | "Export JSON" copies the client draft (includes `steps`, `goal`, `settings` that the server does not store) | Keep but export the server shape |
| `[id]/page.tsx:247` | Breadcrumb "Business Management / Workflows / {folderId number}" while inside CRM | Folder name; CRM breadcrumb |
| `page.tsx:226` | Create dialog: "Business workflows can trigger and act across connected modules. Workspace selection is not used." | Rewrite |
| `page.tsx:187` | Title/description talks tickets, spend requests and credit notes, even inside CRM | Filter by workspace (P0) |
| palette `[id]/page.tsx:290-305` | Lead steps offered on any trigger; `create_deal` missing from the palette | Gate by trigger |
| `step-config-form.tsx` (update_lead_stage) | Hard-coded wrong stage list | Load from CRM workspace / `LeadStage` |
| `step-config-form.tsx` recordFields | No `{{lead.owner}}`, `{{lead.phone}}`, `{{lead.email}}`; no deal fields | Extend |
| `components/analytics/automation-section.tsx` + `lib/crm-stats.ts:43` | Hard-coded "Runs 132, 95.4%" (imported in analytics, not rendered) and `aiOpsStats.automationSuccessRate: 97.2` (rendered in the AI section) | Delete, or feed from `/business/automation-analytics` |
| `[id]/page.tsx:44` | `PageTab` includes "versions" but no tab renders it | Delete until versions are real |
| zoom control, drag-drop canvas | OK, but the canvas is a vertical list at ≥1280 px with a 3-column grid. On a phone the palette, canvas (`min-h-[620px]`) and panel stack, and the list table is `min-w-[680px]` with horizontal scroll | Phone layout in P1 |

### 1.11 Sidebar placement today

`lib/nav-config.ts:65-86`: "Automations" (`/automations`, `requiredPermission: "automations:manage"`) is item 13 of 15 in the single "CRM & Sales" section, between Quotes and Knowledge. Its href has **no `?workspace=crm-sales`**, so the page shows every module's workflows, and the CRM sidebar context depends on the previous page. Other workspaces use `/automations?workspace=<id>` in their own "Automation"/AI sections (`nav-config.ts:136-139, 169, 187, …`). Sequences and Templates, the other automation surfaces, sit elsewhere in the same long list. `lib/workspace-config.ts` holds no nav items. It defines workspaces, and `sidebar.tsx:98-122` renders `getNavSectionsForWorkspace` with per-user hide, collapse and order preferences.

---

## 2. Market research (patterns worth copying)

| Product | Pattern | Source |
|---|---|---|
| HubSpot Workflows | Enroll once by default. **Re-enrollment** is an explicit opt-in on chosen properties (OR logic), and the record must still meet the entry criteria. **Goals** un-enroll a record when met. **If/then branches** up to 20, first match wins. **Delays**: fixed time, until date, until date property, until event, day of week, time of day. Shortening a delay does not shorten existing waits. | [Re-enrollment](https://knowledge.hubspot.com/workflows/add-re-enrollment-triggers-to-a-workflow), [If/then branches](https://knowledge.hubspot.com/workflows/use-if-then-branches-in-workflows), [Advanced examples PDF](https://www.hubspot.com/hubfs/HubSpot%20_%C2%A0Advanced%20Workflow%20Examples%20and%20Best%20Practices%20(EN).pdf), [Common mistakes](https://blog.hubspot.com/customers/5-biggest-workflow-mistakes-how-to-avoid-them) |
| Zoho CRM | Workflow rule = record event + criteria + instant actions + **time-based actions** relative to a date field (Created, Modified, Last Activity). Timing is not minute-exact. Scheduled actions are **deleted when the record stops matching** or the lead converts. Fixed execution order: Assignment → Review → Scoring → Workflow → Approval → Blueprint → CommandCenter. Blueprint = stage-gated process with required fields per transition. | [Configuring workflow rules](https://zoho.com/crm/help/automation/workflow-rules.html), [Implementation checklist](https://www.zoho.com/crm/help/automation/workflow-implementation-checklist.html) |
| Salesforce Flow | Record-triggered flows with **scheduled paths** (relative to a record date). **Fault paths** per element. Debug panel runs against a chosen real record and covers scheduled paths. | [Fault paths (Trailhead)](https://trailhead.salesforce.com/content/learn/modules/flow-implementation-2/handle-flow-errors-with-fault-paths), [Debug panel Winter '26](https://www.salesforceben.com/salesforce-winter-26-release-the-new-debug-panel-in-flow-builder/), [Debugging flows](https://www.salesforceben.com/your-guide-to-debugging-salesforce-flows/) |
| Freshsales | Event or **date/time** workflows. Per-record frequency ("once for each record" vs every time). Nested condition groups (A OR B) AND (C OR D). Max 5 actions. **Trigger webhook** action with a 6 s timeout and no signing, where the workaround is a secret header. | [Configure a workflow](https://crmsupport.freshworks.com/support/solutions/articles/50000002143-how-to-configure-a-workflow-), [Webhooks](https://crmsupport.freshworks.com/support/solutions/articles/50000002418-how-to-use-workflows-with-webhooks-), [Workflows 3.0 templates](https://www.freshworks.com/explore-crm/crm-workflows-templates-advanced-automation-capabilities/) |
| Pipedrive | Event and **date triggers** (for example 3 days before the expected close). **Delay** steps (≤10, ≤90 days total, and a delay that would end on a weekend ends on the next Monday instead). **Wait for condition** continues early or stops at timeout. If/else branching. Imports do not fire triggers. | [Delay feature](https://support.pipedrive.com/en/article/workflow-automations-delay-feature), [Conditions](https://support.pipedrive.com/en/article/workflow-automation-conditions), [Date triggers](https://support.pipedrive.com/en/article/automations-date-triggers), [Delay vs wait-for-condition](https://intercom.help/pipedrive/en/articles/12096061-how-do-delay-and-wait-for-condition-steps-work-in-pipedrive-automations-and-how-can-they-be-effectively-used) |
| LeadSquared (India) | **Lead distribution** card: one user, groups, round-robin, by user property, with **quotas**. Distribution weighs availability, workload, skill and location. Instant WhatsApp on capture is a headline India use case (NBFC, auto dealers, edtech). | [Sales CRM](https://www.leadsquared.com/sales/), [Lead distribution help](https://help.leadsquared.com/leadsquared-help-home/page/20/), [Automat case study](https://www.leadsquared.com/case-studies/automat-industries-improves-lead-management/) |
| Zapier / Make | Zapier **Autoreplay** retries a failed step up to 5 times, sends one error email after the final failure, and a run is "Stopped/Errored" only after all retries. Make keeps **incomplete executions** in a queue to retry from the failed module, auto-retries rate-limit and connection errors, and supports per-module error routes. | [Zapier error settings](https://help.zapier.com/hc/en-us/articles/14167175792909-Decide-how-your-Zap-handles-errors-with-advanced-settings), [Make incomplete executions](https://help.make.com/manage-incomplete-executions), [Make auto-retry](https://help.make.com/automatic-retry-of-incomplete-executions) |

**What Indian sales teams automate most.** These are vendor claims, not independent surveys, so treat the numbers as directional:
1. **Instant acknowledgement + routing of new leads** (IndiaMART, JustDial, Meta lead ads, website, WhatsApp click-to-chat), round-robin by city or product, with a reminder if the lead is not contacted in 15–30 minutes ([TeleCRM SMB automation](https://telecrm.in/blog/crm-automation-for-smbs/), [Groweon on lead leakage](https://www.groweon.com/blog/indian-smbs-lose-leads-without-whatsapp-crm/)).
2. **WhatsApp follow-up nudges.** A free-form message within the 24 h window, then approved templates; 3–5 touches over 7 days for non-responders (TeleCRM).
3. **Follow-up tasks/calls** created on lead capture and after stage changes, with overdue escalation to the manager.
4. **Deal stage hygiene**: required fields per stage (Blueprint-like), stale-deal alerts (no activity in N days), close-date-passed alerts.
5. **Quote follow-up**: N days after a quote is sent with no response, a WhatsApp/email nudge and a task. Then expiry warnings and "accepted → hand to finance".
6. **SLA alerts** on chats and leads (Janus already has chat SLA).
7. **Owner/manager digests** (Janus already has the morning summary).

---

## 3. Proposal: finish Automations for CRM without rework

Design rules, so later phases do not undo earlier ones:
- **(a)** Keep `automation_workflows.actions` as the editable **draft**, and add an immutable **version** table that runs bind to.
- **(b)** Make steps a **graph inside one JSON document**: each step has `id`, and `next` / `branches[]`. A linear list stays valid (implicit `next` = following item), so existing rows need no migration.
- **(c)** Run delays by putting the run back to sleep: `status='waiting'`, `wake_at`, `next_step_id`. Use the same claim function, which needs no new worker loop.
- **(d)** Every trigger declares its record type, and every step declares which record types it needs. The editor and `problems()` both read that one registry from the catalog.

### P0: make what exists honest and correct (about 1 sprint)

**P0-1 Real draft vs published versions (stop live workflows switching off mid-edit)**
- *Story:* As a sales manager editing a live "New IndiaMART lead → assign + WhatsApp" automation, new leads keep being handled by the published version until I press Publish.
- *Data:* new table `automation_workflow_versions(id, tenant_id, workflow_id, version int, trigger jsonb, actions jsonb, requires_approval, published_by, published_at, change_note)`, with UNIQUE(workflow_id, version) and RLS. Add `automation_workflows.live_version int NULL` and `automation_executions.version int NULL`. Grant the worker SELECT on the versions table.
- *Engine:* `enqueue_event` and `run_automation` stamp `version=live_version`. `carry_out` loads steps from the version row (falling back to `workflow.actions` for old runs). `enqueue_event` selects workflows with `live_version IS NOT NULL` and `status='active'`.
- *API:* `PATCH /draft` only edits the draft and **never changes status**. Remove `router.py:717-718`. `POST /publish` validates the draft with `problems()` and `_refuse_not_ready`, inserts a version, sets `live_version`, sets `status=active`, and returns `{version}`. `GET /automations/{id}/versions` lists them. `POST /versions/{v}/restore` copies a version into the draft. `workflow_out` adds `liveVersion`, `draftChanged: bool` (draft ≠ live) and `problems`.
- *UI:* Header shows "v3 live · draft has unsaved-to-live changes". The banner reads "Changes are saved as a draft. The live version (v3) keeps running until you publish." Show a real **Versions** tab (list, diff summary, restore). Delete the `draftEndpointRef` legacy fallback (`[id]/page.tsx:118-143`) and the `/off` PATCH fallback (`:184-186`). Delete the "Enrollment preview…" line and the goal warning.
- *Tests:* editing a live workflow keeps it active and new events run v1; publishing v2 makes later runs carry `version=2`; a queued run keeps the version it was enqueued with.
- *Acceptance (browser):* Open an active workflow, add an empty step, wait 2 s, reload `/automations`: it still shows **On**. Create a lead: the run shows "v1". Publish, create another lead: the run shows "v2".

**P0-2 Fix the CRM steps that cannot run in the worker**
- Migration `0137_workflow_crm_grants`: `GRANT SELECT, INSERT, UPDATE ON deals, crm_deal_history TO janus_worker` plus sequences. Do not widen `users`. Change `_assign_owner` to `select(User.id, User.name)` (`engine.py:648`).
- `_create_deal`: reuse `crm/deals.py` creation logic, meaning `check_deal_stage`, `_apply_stage_change`, `owner_id=lead.owner_id` and history, through a shared service function, and fire `deal_created`.
- `_update_lead_stage`: validate against `LeadStage` (`new/contacted/qualified/lost`; refuse `converted`, because only create_deal converts) and reuse the lead service's stage-change path for audit and side effects. The editor loads lead stages from the CRM workspace or schema, not a hard-coded list.
- *Tests:* one worker-role test per CRM step (`update_lead_stage`, `assign_owner`, `create_activity`, `add_tag`, `create_deal`), as `test_workflow_runner.py` does for Team Chat. Today there are none.
- *Acceptance:* the template "New lead → assign to Priya → create deal" runs and shows the deal under `/deals` with the owner set and the forecast category set.

**P0-3 Trigger ↔ step compatibility as one server registry**
- `engine.TRIGGERS = {type: {label, record, gives:{lead, chat, deal…}, module}}` and `engine.STEPS = {action: {label, module, needs:"lead"|"chat"|"deal"|None, required fields}}`. The catalog returns both. `CORE_ACTIONS`, `TRIGGERS` in the router, and the client `paletteNodes`, `coreNodeActions`, `fallback*` and `triggerWords` lists **are deleted** and replaced by catalog data.
- `problems()` adds: "Step 2 changes a lead, but this workflow starts by hand / from a ticket."
- Remove the per-step **Module** dropdown. The module is implied by the action.
- Add deal triggers to the catalog with `record: deal`. Add a `deal` block to `_context` (name, amount in INR, stage, owner, expected close, lead name and phone), so `{{deal.amount}}` works and lead steps work through `deal.lead_id`.
- *Acceptance:* with the trigger "When a deal is won", the palette greys out chat steps with the hint "needs a chat trigger". A Team Chat post with `{{deal.name}} {{deal.amount}}` arrives formatted as "₹2,50,000".

**P0-4 Real test run (replace the fake dry run)**
- `POST /automations/{id}/test {recordType, recordId}` evaluates the **draft** against a chosen real record, entirely in a transaction that is **rolled back**. It returns per step `{status: would_do|would_fail|skipped, detail: "Would assign to Priya", error}` with tokens resolved, and checks permissions as the runner. Outbound steps (`send_chat_message`, webhooks) are never called. They report "Would send: <rendered text> to +91…" and whether the 24 h window or a template applies.
- Store nothing in `automation_executions`, or store it with `status='test'` and exclude it from analytics and runs by default.
- *UI:* a "Test with…" record picker in the panel's Test tab (search leads, deals, chats), with per-step results inline on the canvas cards (green tick or red message). Remove the "Dry run completed" toast.
- *Acceptance:* pick lead "Ramesh Traders" and test. The card shows "Would move lead from New to Contacted". Afterwards the lead's stage is unchanged.

**P0-5 Run history and failures that people can act on**
- *API:* `POST /executions/{id}/retry` (failed only; restarts from the failed step on the same version, and earlier steps' idempotency keys prevent duplicates), `POST /executions/{id}/cancel` (pending_approval, queued or waiting), `POST /executions/{id}/reject` (`approvals:manage`, with a reason). Add filters to `GET /runs?status=&from=&to=&record=`, with real pagination via a cursor. Add `GET /automations/stats?days=7` computed in SQL (per workflow: runs, failed, waiting, last run, last error). This replaces the client-side 100-row stats.
- `execution_out.recordRef` covers lead, deal, chat (`conversation_id`), ticket, spend and credit note, with display names and deep links.
- *Failure alerts:* on `failed` or `step_crashed`, create an in-app notification (existing Notifications module) for the workflow owner (new `owner_id` column, defaulting to the creator), at most one per workflow per hour. After 5 consecutive failures, auto-pause with the reason "Paused after 5 failed runs: <error>", and show a red banner on the workflow.
- *UI:* the runs tab with filters; each run row shows record link · version · acted-as · duration, and has working **Retry** and **Cancel** buttons. Remove the disabled stubs. Fix `automation-analytics` (count `pending_approval`, `refused`, `waiting`; exclude tests).
- *Acceptance:* revoke the runner's `leads:assign` and create a lead. The run fails with "cannot assign leads", the owner gets a notification, and Retry after restoring the permission succeeds and makes one assignment.

**P0-6 Who the run acts as, and who may build**
- Add `automation_workflows.run_as_user_id`, set at publish to the publisher. Show it on the workflow ("Runs as Anita (Admin)"). The publisher must hold every permission the steps need, checked at publish with a clear 422. Approved runs keep acting as the approver for later steps, as today, and the run detail shows this.
- Give `automations:manage` to the **manager** role through a migration that updates the system role, and add it to the workspace-access extras list. Reads (`/automations*`, `/executions`) require `automations:manage` or `approvals:manage` (approvers see the waiting runs).
- *Tests:* an agent gets 403 on `GET /business/automations/executions`; a manager can create and publish a CRM workflow; publishing a workflow with `assign_owner` without `leads:assign` gets a 422.

**P0-7 Sidebar placement + CRM scoping** (exact proposal)
- In `crmNavSections` (`lib/nav-config.ts`), add a new section **between "CRM & Sales" and "AI"**:
  ```ts
  {
    title: "Automation",
    items: [
      { label: "Workflows", href: "/automations?workspace=crm-sales", icon: Workflow, requiredPermission: "automations:manage" },
      { label: "Sequences", href: "/sequences", icon: Mail, requiredPermission: "settings:manage" },
      { label: "Message templates", href: "/templates", icon: FileText, requiredPermission: "settings:manage" },
    ],
  },
  ```
  Remove `Automations`, `Sequences` and `Templates` from the "CRM & Sales" section, which shrinks from 15 to 12 items. The label is "Workflows", to match every other workspace's sidebar. The URL stays `/automations`.
- When `workspace=crm-sales`, the page lists only workflows whose trigger module is `crm_sales` or that contain a CRM step (server-side filter `GET /business/automations?module=crm_sales`). It is titled "CRM workflows" with copy about leads, deals, chats and quotes. Breadcrumb "CRM & Sales / Workflows / <folder name>". The catalog shows CRM triggers first. Business Management keeps the all-modules view.
- *Acceptance:* As a manager in CRM, the sidebar shows an "Automation" section with Workflows/Sequences/Message templates. Clicking Workflows highlights it, keeps the CRM sidebar, and lists only CRM workflows. An agent does not see the section.

**P0-8 Remove fake UI and fix small bugs**
- Remove: "Copy to workspace" on both pages, "Delete after archive", the "versions" PageTab stub until P0-1 ships it, the disabled Retry/Cancel until P0-5 makes them real, "Enrollment preview is unavailable…", the goal warning, the "if" branch decoration until P1-1, `components/analytics/automation-section.tsx`, and `automationStats`/`aiOpsStats.automationSuccessRate` in `lib/crm-stats.ts`. Per the no-gutting rule, ask the owner before deleting the Analytics AI card; the alternative is to feed it real numbers.
- Fix: `hasOutboundMessage` checks `send_chat_message` (and later `send_email`/`webhook`) on step objects, so the turn-on confirmation actually appears. `requiresApproval` comes only from the checkbox. "Use template" on the list uses the same `StarterSetup` path (`requiresApproval:false`). Stale copy at `page.tsx:187,223,226` and `[id]/page.tsx:405`. Stage list in the form. Fix the failing test (§1.9).
- *Acceptance:* grep for `not connected`, `endpoint is connected`, `unavailable until` in `app/(app)/automations` and `components/business` returns nothing.

### P1: real automation power for sales (about 2 sprints)

**P1-1 Conditions and branches (if/else)**
- *Story:* "If the lead came from IndiaMART and the city is Pune, give it to the Pune team, otherwise round-robin."
- *Data (inside the actions JSON):* the step `{"id":"c1","action":"condition","branches":[{"id":"b1","label":"IndiaMART Pune","when":{"all":[{"field":"lead.source","op":"eq","value":"indiamart"},{"field":"lead.city","op":"eq","value":"Pune"}]},"next":"s3"}],"else":"s5"}`. Every step may carry `next`, and a missing `next` means the following array item. Operators: eq, neq, in, contains, gt, gte, lt, lte, is_empty, not_empty, changed_to (for stage events). At most 10 branches, and at most 2 levels of AND/OR groups, as in Freshsales.
- Also add **trigger conditions** (entry filters) on all triggers, using the same `when` shape on `trigger.when`. `enqueue_event` evaluates them with the record loaded, which means a `_context` call per candidate workflow, done once per event.
- *Engine:* `carry_out` walks by `next_step_id` instead of index (`result.next_index` becomes `result.next_step`, keeping index compatibility). The condition step records `{"status":"done","detail":"Matched: IndiaMART Pune"}`. Add loop protection: at most 50 steps executed per run.
- *UI:* the canvas renders branches as side-by-side columns (stacked accordions on a phone). The condition editor is a field picker from the trigger's record fields, then operator, then value (stage and source selects come from the server). `problems()` covers empty branches and unknown fields.
- *Acceptance:* two test leads (IndiaMART/Pune and website/Delhi) take different branches in test mode and in live runs, visible in the run step list.

**P1-2 Delays and "wait until" through the worker**
- Step `delay`: `{amount, unit: minutes|hours|days, businessHours: bool}` or `{until: "deal.expected_close", offsetDays:-3, at:"10:00"}`. With business hours on (India time, Mon–Sat 09:30–18:30 from CRM settings), a delay that would end outside working hours is pushed to the next opening, like Pipedrive's weekend rule.
- Step `wait_for`: `{when:<condition>, timeoutHours, onTimeout:"continue"|"stop"}`, where the condition is, for example, "lead stage is no longer New" or "chat has an agent reply". It is re-checked at wake-up and on relevant events.
- *Data:* `automation_executions` gets `wake_at timestamptz`, `next_step text` and a new status `waiting`. Index `(wake_at) WHERE status='waiting'`. `claim_automation_execution()` claims `queued|approved` OR `waiting AND wake_at <= now()`. Limits: total delay ≤ 90 days and ≤ 10 delay steps.
- **Exit rules:** workflow-level `exit_when` (for example deal won/lost or lead converted). On any record event, cancel waiting runs of that record whose exit condition is now true (status `exited`, reason). This is the HubSpot "goal" and the Zoho "scheduled actions deleted when criteria no longer match".
- **Re-enrollment:** workflow setting `enroll: once_per_record | every_time | once_per_record_per_<N>_days`. Enforce it with a unique partial index `(workflow_id, record_type, record_id) WHERE status IN ('queued','waiting','pending_approval')`, plus a history check for "once".
- *UI:* delay card "Wait 2 days (working hours)". Runs tab status "Waiting until 2 Dec, 10:00". A "Waiting" count on the list. Cancel works.
- *Acceptance:* the template "Quote sent → wait 3 days → if quote not accepted, WhatsApp template + task". Set the delay to 2 minutes in test, send a quote, wait 2 minutes: the task appears and the run shows each step with timestamps. Accepting the quote before the wake cancels the run with "exited: quote accepted".

**P1-3 CRM triggers sales teams need**
- Add `deal_created`, `lead_stage_changed` (with from/to filter), `lead_assigned`, `lead_not_contacted` (timer: no activity or outbound chat N minutes after capture, within working hours; computed by the existing `timers` lane; at most once per lead), `activity_overdue` (hook into `crm/reminders.py`), `quote_sent`, `quote_accepted`, `quote_rejected`, `quote_expiring` (N days before `valid_until`), `deal_stale` (no activity N days, daily scan), `deal_close_date_passed`.
- Each emits through `enqueue_event` in the same transaction as the business write, as it does today (outbox semantics).
- Do not fire on imports or bulk edits unless opted in, matching Pipedrive. Pass `source='import'` and skip.
- *Tests:* one trigger test each in `test_workflow_triggers.py`.

**P1-4 CRM steps sales teams need**
- `create_follow_up` (a CRM activity of kind task/call with `assigned_to` = lead owner | deal owner | specific user | round-robin, and due in N hours within business hours). This replaces the refused `create_task@crm_sales` with a clear name.
- `assign_lead_round_robin` (reuse `crm/service.py:79` workspace round-robin, optionally restricted to a team or city).
- `update_deal` (stage via `deals.update` service, close date, forecast category).
- `send_email` (through the existing email channel and templates).
- `send_whatsapp_template` to the lead or deal contact even with no open chat. This enforces the 24 h window and opt-out, and uses an approved template with variables mapped from fields.
- `notify_user` (in-app plus push or email to the owner or manager), `add_note` (lead/deal), `update_field` (custom fields, validated by type), `enroll_in_sequence` (existing sequences).
- Each step has a server form schema in the catalog, so the editor renders forms from `fields[]` instead of a growing switch in `step-config-form.tsx`.

**P1-5 Templates gallery for Indian sales teams**
- Server templates, each runnable after picking 1–2 things:
  - IndiaMART/JustDial lead → round-robin + WhatsApp hello template + call task in 15 min
  - Not contacted in 30 min → alert the manager + reassign
  - Quote sent → 3-day nudge → 7-day task
  - Quote expiring in 2 days → owner alert
  - Deal stale 7 days → owner task, 14 days → manager alert
  - Deal won → Team Chat celebration + handover task to Projects + chat close as deal_won
  - Deal lost → 90-day re-engage task
  - After-hours chat reply (exists)
  - Overdue chat reassign (exists)
  - STOP → tag + note (exists via trigger)
- Gallery UI: filter by goal (Respond faster / Follow up / Keep pipeline clean / Customer chats), a "What it does" step list in words, needs, and "Try with a test lead".

**P1-6 Phone layout**
- List: card rows (name, on/off switch, trigger in words, last-7-day runs and errors) instead of the `min-w-[680px]` table. Folders become a select.
- Editor: on narrow widths, a single column with the canvas as a vertical list. Tapping a step opens a bottom sheet with Setup/Configure/Test. The palette becomes a "+ Add step" sheet.
- Runs: list with filters in a sheet.
- *Acceptance:* at 375×812, no horizontal scroll on `/automations`, `/automations/{id}` or the runs tab. A step can be added, configured, tested and published entirely by touch.

### P2: integrations and scale

- **P2-1 Outgoing webhooks step** `call_webhook`: method POST, URL (https only, private IP ranges blocked), JSON body from fields, headers including a secret, and an **HMAC-SHA256 signature header**, which Freshsales does not have. 10 s timeout, 3 retries with backoff, response status stored on the step. Runs in the outbound lane, not inside the run transaction: the step enqueues a delivery and a `wait_for` on its result.
- **P2-2 Incoming webhook trigger** with a per-workflow secret URL, mapping JSON to a lead (upsert by phone).
- **P2-3 Automatic retries** for transient errors (provider 5xx/429, lock timeouts): 3 tries over 15 minutes, then failed with an alert, as in Zapier Autoreplay. Also a bulk "Retry all failed since…".
- **P2-4 Approvals in `/approvals`**: automation runs appear with approve/reject. Approver = role or user set on the approval step. Expiry after N days. A WhatsApp/email approve link for the owner.
- **P2-5 AI steps**: `classify_lead` (intent and budget from the requirement text, writing a tag or field), `draft_reply` (to a note, never auto-sent unless enabled), and "describe a workflow in words" that generates a draft. Uses the existing AI key and usage accounting (`0136`).
- **P2-6 Per-tenant fairness and limits**: claim round-robin by tenant, a cap on runs per minute per workflow, and a cap on outbound WhatsApp per contact per day across workflows.
- **P2-7 Stage rules (Blueprint-lite)**: required fields or checks before a deal can enter a stage. This lives in the CRM workspace pipeline settings, not in workflows, and is linked from the Workflows page.

### Test plan summary

- Unit tests for the engine graph walker, condition evaluator, delay computation (business hours, IST), exit and re-enrollment.
- Worker-role integration tests for every step, because grants are the recurring failure mode. Add a test that asserts **every handler in `HANDLERS` has a worker-role test**, so new steps cannot ship untested.
- Trigger tests for every `EVENT_TRIGGERS` entry, asserting that the catalog `TRIGGERS` equals the engine registry, so they cannot drift again.
- Playwright e2e: build "new lead → condition → assign → delay 1 min → follow-up task", publish, create two leads, check the branches and the task after the wake. Also edit-while-live keeps it on, plus test mode, retry and cancel.

---

## 4. Top findings (10 lines)

1. Workflows are a straight list of steps. "Condition" exists only in the catalog and the engine refuses it; there are no delays, waits, goals or re-enrollment.
2. "Save draft" and autosave edit the **live** workflow. A half-configured step silently switches a live automation off (`router.py:717`). Versions, "Publish version" and "enrollment preview" are fake.
3. "Test workflow" is fake: it stores a canned `dry_run` row and inflates analytics.
4. `create_deal` cannot insert in the worker (no `deals` grant), and `assign_owner` reads all of `users` while the worker has only `(id,name)`. None of the 5 CRM lead steps has a test.
5. `update_lead_stage` accepts any string, and the editor offers deal stages (won/proposal/negotiation) for leads.
6. Deal triggers fire but cannot be chosen in the editor and give steps no deal record. There are no quote, activity or not-contacted triggers, and no entry filters on lead triggers.
7. Event runs act as the workflow's creator, with no failure alerts, retries, reject or cancel. The Retry and Cancel buttons are disabled stubs, and agents can read all run results through the API.
8. The "customer messages" turn-on confirmation never shows (it checks the wrong action names), and "Copy to workspace" pretends to succeed.
9. The failing test breaks because 3c2ef3f removed `create_task@crm_sales` from the catalog, so `supported[...]` raises KeyError at `test_workflow_runner.py:193`. The engine behaviour is correct.
10. In the sidebar, Automations is item 13 of 15 under "CRM & Sales", unscoped (`/automations` lists every module), and hidden from sales managers, who lack `automations:manage`.

**P0 list:**
- **P0-1** Draft vs published versions; runs bind to a version; no more auto-switch-off.
- **P0-2** Worker grants and fixes for create_deal, assign_owner and update_lead_stage, with worker-role tests.
- **P0-3** One trigger and step registry with compatibility checks, plus deal triggers and the deal record.
- **P0-4** Real test run against a chosen record, rolled back.
- **P0-5** Run history filters, retry, cancel, reject, failure notifications, auto-pause and SQL stats.
- **P0-6** Run-as the publisher with a permission check at publish; managers get `automations:manage`; reads are gated.
- **P0-7** A new CRM sidebar section "Automation" (Workflows `/automations?workspace=crm-sales`, Sequences, Message templates) and a CRM-scoped list.
- **P0-8** Remove the fake UI listed in §1.10, fix the outbound confirmation, stale copy, stage list and the failing test.
