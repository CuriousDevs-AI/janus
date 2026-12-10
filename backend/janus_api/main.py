import asyncio
import hmac
import json
import logging
import pathlib
import re
import subprocess
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from janus_api.ai.router import router as ai_router
from janus_api.audit.router import router as audit_router
from janus_api.auth.notes import router as notes_router
from janus_api.auth.router import router as auth_router
from janus_api.auth.security_router import router as security_router
from janus_api.backup.router import router as backup_router
from janus_api.billing.router import router as billing_router
from janus_api.business.access import on as workspace_on
from janus_api.business.reports import router as reports_router
from janus_api.business.router import router as business_router
from janus_api.calendars.router import pages_router as booking_pages_router
from janus_api.calendars.router import public as booking_public_router
from janus_api.calendars.router import router as calendar_router
from janus_api.callintel.router import public as call_audio_router
from janus_api.callintel.router import router as call_intel_router
from janus_api.calls.router import public as calls_public_router
from janus_api.calls.router import router as calls_router
from janus_api.channels.router import router as channels_router
from janus_api.core import redact
from janus_api.core.config import get_settings
from janus_api.core.db import check_database_role, session_factory
from janus_api.core.errors import install_errors
from janus_api.crm.ai_actions_router import router as crm_ai_actions_router
from janus_api.crm.ai_record_router import router as crm_ai_record_router
from janus_api.crm.analytics_router import router as crm_analytics_router
from janus_api.crm.custom_objects_router import router as crm_custom_objects_router
from janus_api.crm.email_tracking_router import public as email_tracking_public_router
from janus_api.crm.email_tracking_router import router as email_tracking_router
from janus_api.crm.field_security_router import router as field_access_router
from janus_api.crm.notifications import router as notifications_router
from janus_api.crm.notifications import summary_router as notifications_summary_router
from janus_api.crm.price_books_router import public as price_books_public_router
from janus_api.crm.price_books_router import router as price_books_router
from janus_api.crm.quotes_router import public as quotes_public_router
from janus_api.crm.quotes_router import router as quotes_router
from janus_api.crm.report_builder_router import router as crm_report_builder_router
from janus_api.crm.router import router as crm_router
from janus_api.crm.scoring_router import router as crm_lead_scoring_router
from janus_api.crm.sequences_router import router as sequences_router
from janus_api.crm.views import router as crm_views_router
from janus_api.developers.public import app as public_api
from janus_api.developers.router import router as developers_router
from janus_api.finance.bills import router as finance_bills_router
from janus_api.finance.books import router as finance_books_router
from janus_api.finance.funds import router as finance_funds_router
from janus_api.finance.records import router as finance_records_router
from janus_api.finance.router import router as finance_router
from janus_api.hr.router import router as hr_router
from janus_api.imports.router import router as imports_router
from janus_api.it.router import router as it_router
from janus_api.knowledge.router import router as knowledge_router
from janus_api.operations.router import router as operations_router
from janus_api.org.router import router as org_router
from janus_api.plugins.comms_router import router as plugin_comms_router
from janus_api.plugins.marketplaces.router import router as marketplaces_router
from janus_api.plugins.meta_router import router as plugins_meta_router
from janus_api.plugins.providers.router import router as forms_family_router
from janus_api.plugins.router import router as plugins_router
from janus_api.portfolio.router import router as portfolio_router
from janus_api.privacy.router import public_router as privacy_public_router
from janus_api.privacy.router import router as privacy_router
from janus_api.projects.effort import router as effort_router
from janus_api.projects.planning import router as planning_router
from janus_api.projects.router import router as project_records_router
from janus_api.push.router import router as push_router
from janus_api.rules.router import router as rules_router
from janus_api.sources.router import router as sources_router
from janus_api.sso.router import router as sso_router
from janus_api.sso.scim import router as scim_router
from janus_api.state.router import router as state_router
from janus_api.support.router import router as support_router
from janus_api.team.router import router as team_router
from janus_api.timeline.router import router as timeline_router
from janus_api.vault.router import router as vault_router
from janus_api.whatsapp.router import router as whatsapp_router


async def _scheduled_message_loop() -> None:
    from janus_api.team.service import flush_scheduled

    factory = session_factory()
    logger = logging.getLogger("janus")
    while True:
        try:
            await asyncio.sleep(30)
            async with factory() as db:
                count = await flush_scheduled(db)
                if count:
                    await db.commit()
                    logger.info("Sent %d scheduled message(s)", count)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Scheduled message flush failed")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    logger = logging.getLogger("janus")
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.propagate = False
    redact.install()
    await check_database_role()
    from janus_api.portfolio.summary import start_warm_up, stop_warm_up

    start_warm_up()
    scheduler_task = asyncio.create_task(_scheduled_message_loop())
    yield
    scheduler_task.cancel()
    stop_warm_up()


def shows_docs(environment: str) -> bool:
    """The API map (/docs, /redoc, /openapi.json) is for people building Janus: in development and
    tests only. The public API keeps its own docs (developers/public.py)."""
    return environment in ("development", "test")


_DOCS = shows_docs(get_settings().environment)
app = FastAPI(
    title="Janus API",
    version="0.1.0",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS else None,
    redoc_url="/redoc" if _DOCS else None,
    openapi_url="/openapi.json" if _DOCS else None,
)
install_errors(app)
app.include_router(auth_router)
app.include_router(notes_router)
app.include_router(security_router)
app.include_router(ai_router)
app.include_router(business_router)
# Business -> Backups & sandbox (Owner only): backups, restores and the sandbox company.
app.include_router(backup_router)
app.include_router(reports_router)
app.include_router(org_router)
app.include_router(audit_router)
app.include_router(portfolio_router)
app.include_router(billing_router)
app.include_router(sources_router)
app.include_router(field_access_router)
# Before the CRM and quote routers: /quotes/discount-limits must not be read as a quote id.
app.include_router(price_books_router, dependencies=[workspace_on("crm_sales")])
app.include_router(price_books_public_router)
app.include_router(crm_router, dependencies=[workspace_on("crm_sales")])
app.include_router(sequences_router, dependencies=[workspace_on("crm_sales")])
app.include_router(quotes_router, dependencies=[workspace_on("crm_sales")])
app.include_router(quotes_public_router)
app.include_router(email_tracking_router, dependencies=[workspace_on("crm_sales")])
# The pixel and link redirect in customers' emails: no sign-in, a signed token.
app.include_router(email_tracking_public_router)
app.include_router(calendar_router)
app.include_router(booking_pages_router, dependencies=[workspace_on("crm_sales")])
app.include_router(booking_public_router)
app.include_router(privacy_router)
app.include_router(privacy_public_router)
app.include_router(crm_analytics_router, dependencies=[workspace_on("crm_sales")])
app.include_router(crm_report_builder_router, dependencies=[workspace_on("crm_sales")])
app.include_router(crm_ai_actions_router, dependencies=[workspace_on("crm_sales")])
app.include_router(crm_ai_record_router, dependencies=[workspace_on("crm_sales")])
app.include_router(crm_lead_scoring_router, dependencies=[workspace_on("crm_sales")])
# The bell serves every area, so it is not switched off with CRM & Sales.
app.include_router(notifications_router)
app.include_router(notifications_summary_router)
app.include_router(crm_views_router, dependencies=[workspace_on("crm_sales")])
app.include_router(crm_custom_objects_router, dependencies=[workspace_on("crm_sales")])
app.include_router(whatsapp_router)
app.include_router(channels_router)
app.include_router(plugins_router)
app.include_router(marketplaces_router)
app.include_router(forms_family_router)
app.include_router(plugin_comms_router)
app.include_router(imports_router)
app.include_router(plugins_meta_router)
# Calls with customers (CRM & Sales); the customer's side of a call is by its link.
app.include_router(calls_router, dependencies=[workspace_on("crm_sales")])
app.include_router(calls_public_router)
# Call recordings: transcripts, summaries and insights (CRM & Sales); the audio by signed link.
app.include_router(call_intel_router, dependencies=[workspace_on("crm_sales")])
app.include_router(call_audio_router)
app.include_router(push_router)
app.include_router(hr_router, dependencies=[workspace_on("hr_people")])
app.include_router(state_router)
app.include_router(vault_router)
app.include_router(timeline_router)
app.include_router(project_records_router, dependencies=[workspace_on("projects_delivery")])
app.include_router(planning_router, dependencies=[workspace_on("projects_delivery")])
app.include_router(effort_router, dependencies=[workspace_on("projects_delivery")])
app.include_router(finance_router, dependencies=[workspace_on("finance_accounting")])
app.include_router(finance_records_router, dependencies=[workspace_on("finance_accounting")])
app.include_router(finance_bills_router, dependencies=[workspace_on("finance_accounting")])
app.include_router(finance_books_router, dependencies=[workspace_on("finance_accounting")])
app.include_router(finance_funds_router, dependencies=[workspace_on("finance_accounting")])
app.include_router(rules_router)
app.include_router(it_router, dependencies=[workspace_on("it_infrastructure")])
app.include_router(support_router, dependencies=[workspace_on("customer_support")])
app.include_router(operations_router, dependencies=[workspace_on("operations_inventory")])
app.include_router(team_router)
app.include_router(knowledge_router)
app.include_router(sso_router)
app.include_router(scim_router)
# Business → Developers (keys and webhooks), and the public API those keys call, with its own
# OpenAPI document at /public/v1/openapi.json and docs at /public/v1/docs.
app.include_router(developers_router)
app.mount("/public/v1", public_api)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


def _deploy_token(request: Request) -> bool:
    """Whether the request carries the deploy token. Without a configured token the deploy
    endpoints do not exist: they answer 404, as an unknown path does."""
    expected = get_settings().migrate_token.get_secret_value()
    if not expected:
        raise HTTPException(status_code=404)
    given = request.headers.get("X-Janus-Deploy-Token", "")
    return hmac.compare_digest(given.encode(), expected.encode())


def _backend_dir() -> pathlib.Path:
    image = pathlib.Path("/app")
    if (image / "alembic.ini").exists():
        return image
    return pathlib.Path(__file__).resolve().parent.parent


@app.post("/health/migrate")
async def health_migrate(request: Request) -> dict[str, str]:
    # Deploys run migrations themselves (docker/render-start.sh, the compose migrate service);
    # this is a manual fallback for an operator holding JANUS_MIGRATE_TOKEN.
    if not _deploy_token(request):
        raise HTTPException(status_code=403, detail="Wrong deploy token")
    base = _backend_dir()
    info: dict[str, str] = {}
    try:
        result = await asyncio.to_thread(
            subprocess.run,
            [str(base / ".venv/bin/alembic"), "-c", str(base / "alembic.ini"), "upgrade", "head"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(base),
        )
        info["exit_code"] = str(result.returncode)
        info["stdout"] = (result.stdout or "")[-1000:]
        info["stderr"] = (result.stderr or "")[-1000:]
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


TABLES = text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY tablename")


@app.get("/health/db")
async def health_db(request: Request) -> dict[str, object]:
    """Public: only whether the database answers. With the deploy token: the tables, and a
    first migration when there are none."""
    detailed = bool(get_settings().migrate_token.get_secret_value()) and _deploy_token(request)
    info: dict[str, object] = {}
    try:
        async with session_factory()() as db:
            await db.execute(text("SELECT 1"))
            info["ok"] = True
            if not detailed:
                return info
            tables = [r[0] for r in await db.execute(TABLES)]
            if not tables:
                info["auto_migrate"] = (await health_migrate(request)).get("exit_code", "failed")
                tables = [r[0] for r in await db.execute(TABLES)]
            info["tables"] = ",".join(tables)
            info["table_count"] = len(tables)
    except Exception as exc:
        info["ok"] = False
        if detailed:
            info["error"] = f"{type(exc).__name__}: {exc}"
    return info


# A web form's thank-you note shows where the customer's site put the form, which may be a frame.
FRAMEABLE = re.compile(r"/v1/web-forms/[^/]+/submit")


def _protect(path: str, response: Response) -> None:
    """The API answers data and files, never pages to frame or sniff; HTTPS only in production."""
    response.headers["X-Content-Type-Options"] = "nosniff"
    if not FRAMEABLE.fullmatch(path):
        response.headers["X-Frame-Options"] = "DENY"
        policy = response.headers.get("Content-Security-Policy")
        ancestors = "frame-ancestors 'none'"
        response.headers["Content-Security-Policy"] = (
            f"{policy}; {ancestors}" if policy else ancestors
        )
    if get_settings().environment == "production":
        response.headers["Strict-Transport-Security"] = "max-age=63072000; includeSubDomains"


@app.middleware("http")
async def request_metadata(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request.state.request_id = uuid4().hex
    started = monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
    _protect(request.url.path, response)
    if origin := getattr(request.state, "website_origin", None):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
    # Use the route template, never the URL: invitation URLs contain bearer tokens.
    logging.getLogger("janus").info(
        json.dumps(
            {
                "event": "request",
                "request_id": request.state.request_id,
                "method": request.method,
                "route": getattr(request.scope.get("route"), "path", "unmatched"),
                "status": response.status_code,
                "duration_ms": round((monotonic() - started) * 1000, 2),
            }
        )
    )
    return response
