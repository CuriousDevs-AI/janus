import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request
from starlette.middleware.base import RequestResponseEndpoint
from starlette.responses import Response

from janus_api.ai.router import router as ai_router
from janus_api.audit.router import router as audit_router
from janus_api.auth.notes import router as notes_router
from janus_api.auth.router import router as auth_router
from janus_api.auth.security_router import router as security_router
from janus_api.billing.router import router as billing_router
from janus_api.business.access import on as workspace_on
from janus_api.business.reports import router as reports_router
from janus_api.business.router import router as business_router
from janus_api.calls.router import public as calls_public_router
from janus_api.calls.router import router as calls_router
from janus_api.channels.router import router as channels_router
from janus_api.core import redact
from janus_api.core.db import check_database_role
from janus_api.core.errors import install_errors
from janus_api.crm.analytics_router import router as crm_analytics_router
from janus_api.crm.quotes_router import public as quotes_public_router
from janus_api.crm.quotes_router import router as quotes_router
from janus_api.crm.router import router as crm_router
from janus_api.crm.sequences_router import router as sequences_router
from janus_api.finance.bills import router as finance_bills_router
from janus_api.finance.books import router as finance_books_router
from janus_api.finance.funds import router as finance_funds_router
from janus_api.finance.records import router as finance_records_router
from janus_api.finance.router import router as finance_router
from janus_api.goals.router import router as goals_router
from janus_api.hr.router import router as hr_router
from janus_api.it.router import router as it_router
from janus_api.knowledge.router import router as knowledge_router
from janus_api.operations.router import router as operations_router
from janus_api.org.router import router as org_router
from janus_api.plugins.comms_router import router as plugin_comms_router
from janus_api.plugins.marketplaces.router import router as marketplaces_router
from janus_api.plugins.providers.router import router as forms_family_router
from janus_api.plugins.router import router as plugins_router
from janus_api.portfolio.router import router as portfolio_router
from janus_api.projects.effort import router as effort_router
from janus_api.projects.planning import router as planning_router
from janus_api.projects.router import router as project_records_router
from janus_api.push.router import router as push_router
from janus_api.rules.router import router as rules_router
from janus_api.sources.router import router as sources_router
from janus_api.state.router import router as state_router
from janus_api.support.router import router as support_router
from janus_api.team.router import router as team_router
from janus_api.timeline.router import router as timeline_router
from janus_api.vault.router import router as vault_router
from janus_api.whatsapp.router import router as whatsapp_router


async def _scheduled_message_loop() -> None:
    from janus_api.core.db import session_factory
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


app = FastAPI(title="Janus API", version="0.1.0", lifespan=lifespan)
install_errors(app)
app.include_router(auth_router)
app.include_router(notes_router)
app.include_router(security_router)
app.include_router(ai_router)
app.include_router(business_router)
app.include_router(reports_router)
app.include_router(org_router)
app.include_router(audit_router)
app.include_router(portfolio_router)
app.include_router(billing_router)
app.include_router(sources_router)
app.include_router(crm_router, dependencies=[workspace_on("crm_sales")])
app.include_router(sequences_router, dependencies=[workspace_on("crm_sales")])
app.include_router(quotes_router, dependencies=[workspace_on("crm_sales")])
app.include_router(quotes_public_router)
app.include_router(crm_analytics_router, dependencies=[workspace_on("crm_sales")])
app.include_router(goals_router, dependencies=[workspace_on("crm_sales")])
app.include_router(whatsapp_router)
app.include_router(channels_router)
app.include_router(plugins_router)
app.include_router(marketplaces_router)
app.include_router(forms_family_router)
app.include_router(plugin_comms_router)
app.include_router(calls_router)
app.include_router(calls_public_router)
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


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/health/migrate")
async def health_migrate() -> dict[str, str]:
    import pathlib
    import subprocess
    info: dict[str, str] = {}
    try:
        base = pathlib.Path("/app") if pathlib.Path("/app/alembic.ini").exists() else pathlib.Path(__file__).resolve().parent.parent
        result = subprocess.run(
            [str(base / ".venv" / "bin" / "alembic"), "-c", str(base / "alembic.ini"), "upgrade", "head"],
            capture_output=True, text=True, timeout=120, cwd=str(base),
        )
        info["exit_code"] = str(result.returncode)
        info["stdout"] = result.stdout[-1000:] if result.stdout else ""
        info["stderr"] = result.stderr[-1000:] if result.stderr else ""
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
    return info


@app.get("/health/db")
async def health_db() -> dict[str, str]:
    import os
    import traceback

    from sqlalchemy import text as sa_text

    from janus_api.core.db import session_factory
    info: dict[str, str] = {}
    info["DATABASE_URL"] = "set" if os.environ.get("DATABASE_URL") else "missing"
    info["JANUS_DATABASE_URL"] = "set" if os.environ.get("JANUS_DATABASE_URL") else "missing"
    try:
        factory = session_factory()
        async with factory() as db:
            row = await db.execute(sa_text("SELECT 1"))
            info["db"] = "connected" if row else "no result"
            tables = await db.execute(sa_text(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename LIMIT 100"
            ))
            tbl_list = [r[0] for r in tables]
            info["tables"] = ",".join(tbl_list)
            info["table_count"] = str(len(tbl_list))
            if not tbl_list:
                info["auto_migrate"] = "starting"
                try:
                    from alembic import command as alembic_cmd
                    from alembic.config import Config as AlembicConfig
                    cfg = AlembicConfig("/app/alembic.ini")
                    cfg.set_main_option("script_location", "/app/migrations")
                    alembic_cmd.upgrade(cfg, "head")
                    tables2 = await db.execute(sa_text(
                        "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename LIMIT 100"
                    ))
                    tbl_list2 = [r[0] for r in tables2]
                    info["auto_migrate"] = f"done, {len(tbl_list2)} tables"
                    info["tables"] = ",".join(tbl_list2)
                    info["table_count"] = str(len(tbl_list2))
                except Exception as mig_exc:
                    info["auto_migrate"] = f"failed: {type(mig_exc).__name__}: {mig_exc}"
                    info["migrate_trace"] = traceback.format_exc()[-800:]
    except Exception as exc:
        info["db"] = f"error: {type(exc).__name__}: {exc}"
        info["trace"] = traceback.format_exc()[-500:]
    return info


@app.middleware("http")
async def request_metadata(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request.state.request_id = uuid4().hex
    started = monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    response.headers["Cache-Control"] = "no-store"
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
