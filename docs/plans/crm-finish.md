# CRM finish: Sequences, Quotes, Automations, Knowledge, Analytics

Date: 2026-11-29. Goal: a finished, enterprise-grade CRM & Sales for Indian businesses, with no
stubs, fake numbers or "coming soon" buttons in these five areas, built in parallel without
rework.

Specs (one per area, each with a code audit, market research, and P0/P1/P2 scope):
- `docs/research/crm-sequences.md`
- `docs/research/crm-quotes.md`
- `docs/research/crm-automations.md`
- `docs/research/crm-knowledge.md`
- `docs/research/crm-analytics.md`

Each area is built in its own session, git worktree and branch. The coordinating session (the
one that wrote this plan) reviews, merges, links migrations and wires the few cross-area hooks.

## Already done before the builds (base commit 24ffd3a)
- Sidebar: Knowledge and Automations sit under **AI & Automation**. Sequences and Analytics show
  to reps (`leads:write` / `leads:read_own`), Knowledge to everyone with CRM (`leads:read_own`).
  Do not edit `lib/nav-config.ts`.
- Permissions (migration 0137, `org/service.py`): `sequences:manage`, `quotes:approve`,
  `knowledge:manage`; managers have `automations:manage`, `sequences:manage`, `quotes:approve`.
  Do not edit role lists.
- Libraries in `backend/pyproject.toml`: fpdf2, pypdf, python-docx, openpyxl (plus lxml).
  Do not add dependencies; ask the coordinator through your final report if one is truly needed.
- Browser proxy allowlist: add your API paths only in `lib/api/routes/<area>.ts`.

## Shared rules (every area)
1. **Scope:** every P0 in your spec, plus the P1 items named in your prompt. Anything left out is
   written in your final report, never faked in the UI.
2. **No fake UI.** Replace fake, demo or toast-only controls in your area with working ones, or
   remove them if they cannot work. Do not delete other areas' pages. Unused dead files in your
   area may be deleted.
3. **Your files only.** Each prompt lists what you own. Shared files:
   - `lib/api/types.ts`: do not edit; put your types in `lib/api/<area>-types.ts`.
   - `backend/janus_api/crm/router.py`: do not add routes there; create
     `janus_api/crm/<area>_router.py` (or your module's router) and include it in
     `janus_api/main.py` with one line. You may move your area's existing routes out of
     `crm/router.py` (deleting them there).
   - `crm/models.py` / `crm/schemas.py`: prefer new modules for new models and schemas.
   - `janus_api/worker/main.py`: add your jobs as one new lane key in `LANES`, nothing else.
   - `janus_api/business/engine.py` belongs to Automations only.
   - `janus_api/whatsapp/ingest.py` and `whatsapp/service.py`: nobody edits them. Use database
     triggers or read the tables instead.
4. **One migration per area**, `backend/migrations/versions/<number>_<area>.py` with
   `down_revision = "0137"` (the coordinator chains them at merge): Sequences 0138, Quotes 0139,
   Automations 0140, Knowledge 0141, Analytics 0142. RLS forced with the `tenant_id =
   app_tenant()` policy on every new tenant table; grants for `janus_app` and only what the
   worker needs for `janus_worker`; a working downgrade.
5. **Quality bar:** ruff check, ruff format, mypy on changed backend modules; tsc and eslint on
   changed frontend files; tests under the real `janus_app` and `janus_worker` roles on a scratch
   database (see Environment); every screen checked in the browser at desktop and phone width.
   Old failures listed in PR #131 are not yours unless your spec says to fix them.
6. **Design:** the existing design system and tokens, 0 border radius (boxy), light and dark,
   Indian context (₹ with paise maths, IST, GST, WhatsApp first). Empty, loading and error states
   are written for people, not developers.
7. **Commits:** small, one per milestone, as
   `git -c user.name="Pankaj Kumar" -c user.email="pankaj200321@gmail.com" commit`. No
   co-author, AI or bot lines. Never change global git config. Do not push or open PRs.

## Environment (per worktree)
Ports and databases are fixed per area, so the five run side by side:

| Area | Web | API | Dev copy DB | Test DB |
|---|---|---|---|---|
| Sequences | 3021 | 8021 | janus_seq | janus_test_seq |
| Quotes | 3022 | 8022 | janus_quotes | janus_test_quotes |
| Automations | 3023 | 8023 | janus_auto | janus_test_auto |
| Knowledge | 3024 | 8024 | janus_know | janus_test_know |
| Analytics | 3025 | 8025 | janus_analytics | janus_test_analytics |

Never use or change the shared dev database `janus`, or ports 3011, 8011 and 8000.
Postgres runs at 127.0.0.1:5432; user `mac` is the superuser (used only for migrations and
admin checks).

Setup (replace AREA, WEB, API, DB):
```bash
cd <worktree>
ln -s /Users/mac/pnkj/janus/node_modules node_modules
cp /Users/mac/pnkj/janus/.env.local .env.local
sed -i '' -E "s#^JANUS_API_URL=.*#JANUS_API_URL=http://127.0.0.1:API#; s#^JANUS_PUBLIC_API_URL=.*#JANUS_PUBLIC_API_URL=http://127.0.0.1:API#; s#^JANUS_APP_ORIGIN=.*#JANUS_APP_ORIGIN=http://localhost:WEB#" .env.local
cp /Users/mac/pnkj/janus/backend/.env backend/.env
sed -i '' -E "s#/janus\$#/DB#; s#^JANUS_FRONTEND_URL=.*#JANUS_FRONTEND_URL=http://localhost:WEB#; s#^JANUS_PUBLIC_API_URL=.*#JANUS_PUBLIC_API_URL=http://127.0.0.1:API#" backend/.env
cd backend && uv sync && cd ..
createdb -h 127.0.0.1 -U mac DB && pg_dump -h 127.0.0.1 -U mac janus | psql -q -h 127.0.0.1 -U mac DB
(cd backend && source .venv/bin/activate && set -a && source .env && set +a && alembic upgrade head)
```
Run (each in the background; stop them when done):
```bash
(cd backend && .venv/bin/uvicorn janus_api.main:app --port API --reload --env-file .env)
npx next dev -p WEB
# Worker, as the restricted role, when your area has jobs:
(cd backend && set -a && source .env && set +a && \
  JANUS_DATABASE_URL="postgresql+asyncpg://janus_worker:$WORKER_DB_PASSWORD@127.0.0.1:5432/DB" \
  .venv/bin/python -m janus_api.worker.main)
```
Sign in at http://localhost:WEB as `Pankaj.1` / `Pankaj@123` (the dev data is a copy). Create
any test data you need there; it is your copy.

Tests on a scratch database (fresh each run):
```bash
cd backend && source .venv/bin/activate
T=janus_test_AREA
psql -h 127.0.0.1 -U mac -d postgres -qc "DROP DATABASE IF EXISTS $T" -c "CREATE DATABASE $T"
psql -h 127.0.0.1 -U mac -d $T -qc "GRANT CONNECT ON DATABASE $T TO janus_app, janus_worker; GRANT USAGE ON SCHEMA public TO janus_app; ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO janus_app; ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO janus_app;"
export $(grep -E '^[A-Z_]+=' .env | grep -v '^JANUS_\(MIGRATION_\)\?DATABASE_URL' | sed 's/"//g' | grep -v ' ' | xargs)
S=postgresql+asyncpg://mac@127.0.0.1:5432/$T
JANUS_DATABASE_URL=$S JANUS_MIGRATION_DATABASE_URL=$S JANUS_ENVIRONMENT=test alembic upgrade head
JANUS_TEST_WORKER_URL=postgresql+asyncpg://janus_worker@127.0.0.1:5432/$T \
JANUS_DATABASE_URL=postgresql+asyncpg://janus_app@127.0.0.1:5432/$T \
JANUS_MIGRATION_DATABASE_URL=$S JANUS_ENVIRONMENT=test python -m pytest -q -p no:cacheprovider <files>
```
Run your area's tests and the related suites, not the whole suite.

## Cross-area hooks (the coordinator wires these at merge; you only provide your side)
- **Sequences → Automations:** Sequences provides
  `janus_api.crm.sequences.enroll_from_workflow(db, *, tenant_id, user_id, permissions,
  sequence_id, lead_id) -> dict` (with the same checks as manual enrolment, returning
  `{"detail", "output"}` or raising `ApiError`). The coordinator adds the
  `enroll_in_sequence` workflow step.
- **Quotes → Automations:** Quotes calls the existing
  `janus_api.business.engine.enqueue_event(db, tenant_id, event, {"quote_id", "deal_id",
  "lead_id"})` with `quote_sent`, `quote_accepted`, `quote_declined` and `quote_expired`.
  Automations adds those triggers to the editor and gives runs a `{{quote.*}}` record by reading
  the quote tables.
- **Knowledge → chat AI and Janus Intelligence:** Knowledge owns `janus_api/whatsapp/assist.py`
  and grounds it through its own search API.
- **Analytics → chats:** chat response history is recorded by a database trigger in the
  Analytics migration, never by editing the chat code.
- **Sends from Sequences and Quotes:** each writes outbound rows into `whatsapp_messages` itself,
  through a helper in its own module, following `janus_api/whatsapp/automation.py::_send`
  (DND, STOP, opt-in, the 24-hour window, deterministic `client_key`). The existing send worker
  delivers them.

## Merge order
Automations first (engine), then Sequences, Quotes, Knowledge, Analytics. Then: chain the
migrations 0138 to 0142, wire the hooks above, run every touched suite, check every screen in the
browser, and update PR #131.
