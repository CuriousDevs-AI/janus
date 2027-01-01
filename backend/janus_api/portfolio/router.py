from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Request, Response, UploadFile

from janus_api.ai import service as ai
from janus_api.auth import reach
from janus_api.billing import service as billing
from janus_api.core.deps import CurrentActor, Db, request_ip
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.finance.service import BillOut, InvoiceOut
from janus_api.portfolio import (
    access,
    activity,
    ai_keys,
    alerts,
    bank,
    cache,
    companies,
    customers,
    digest,
    documents,
    history,
    intelligence,
    intercompany,
    knowledge,
    logos,
    payroll,
    preferences,
    registers,
    schemas,
    summary,
    targets,
    trends,
)
from janus_api.portfolio.access import enter_company, readable_companies
from janus_api.portfolio.compliance import plan as compliance
from janus_api.portfolio.periods import today_ist


async def _portfolio_guard(actor: CurrentActor, db: Db) -> None:
    """Reject callers who lack portfolio:read on any tenant they belong to."""
    allowed = await readable_companies(db, actor.user.id)
    if not allowed:
        raise ApiError("forbidden", "You do not have access to the Portfolio.", 403)


def _includes(key: str) -> Any:
    """A route of a paid Portfolio feature: refused (409 plan_limit) when the plan of the open
    company's account does not include it (billing.plans.ENTITLEMENTS)."""

    async def check(actor: CurrentActor, db: Db) -> None:
        await billing.check_entitled(db, actor.session.tenant_id, key)

    return Depends(check)


_DIGEST_TTL = 300

# The trends every plan's own screens read: the Portfolio Overview's last 30 days and the Business
# Overview's last 7 months. Weeks and longer ranges are Portfolio analytics.
_TRENDS_IN_EVERY_PLAN = {"day": 30, "month": 7}

router = APIRouter(
    prefix="/v1/portfolio",
    tags=["Portfolio"],
    dependencies=[Depends(_portfolio_guard)],
)


@router.get("/summary", response_model=schemas.PortfolioSummary)
async def read_summary(
    actor: CurrentActor,
    db: Db,
    request: Request,
    period: schemas.PeriodKey = "month",
    company: Literal["all", "current"] = "all",
) -> schemas.PortfolioSummary:
    """Every company this person sees, or with company=current only the open one (Business
    Management's overview, profile and Janus Intelligence)."""
    return await summary.summary(
        db,
        actor.user.id,
        actor.session.tenant_id,
        request_ip(request),
        period,
        only_current=company == "current",
    )


@router.post("/companies", response_model=schemas.CompanyOut, status_code=201)
async def create_company(
    data: schemas.CompanyCreate, actor: CurrentActor, db: Db, request: Request
) -> schemas.CompanyOut:
    return await companies.create_company(
        db, actor.user.id, actor.session.tenant_id, data, request_ip(request)
    )


@router.get("/access", response_model=schemas.AccessList)
async def read_access(actor: CurrentActor, db: Db) -> schemas.AccessList:
    return await access.list_access(db, actor.user.id, actor.session.tenant_id)


@router.post(
    "/access", response_model=schemas.AccessResult, dependencies=[_includes("portfolio_roles")]
)
async def grant_access(
    data: schemas.AccessGrant, actor: CurrentActor, db: Db, request: Request
) -> schemas.AccessResult:
    return await access.grant_access(
        db, actor.user.id, actor.session.tenant_id, data, request_ip(request)
    )


@router.post("/access/remove", response_model=schemas.AccessResult)
async def remove_access(
    data: schemas.AccessRemove, actor: CurrentActor, db: Db, request: Request
) -> schemas.AccessResult:
    return await access.remove_access(
        db, actor.user.id, actor.session.tenant_id, data, request_ip(request)
    )


@router.get("/digest", response_model=schemas.DigestOut)
async def digest_setting(actor: CurrentActor, db: Db) -> schemas.DigestOut:
    return await digest.get_setting(db, actor.user.id)


@router.put("/digest", response_model=schemas.DigestOut)
async def set_digest(
    data: schemas.DigestUpdate, actor: CurrentActor, db: Db, request: Request
) -> schemas.DigestOut:
    # Switching it off is always allowed, so a smaller plan can stop what a bigger one started.
    if data.enabled:
        await billing.check_entitled(db, actor.session.tenant_id, "weekly_email")
    return await digest.set_setting(
        db, actor.user.id, actor.session.tenant_id, data.enabled, request_ip(request)
    )


@router.get(
    "/digest/preview",
    response_model=schemas.DigestPreview,
    dependencies=[_includes("weekly_email")],
)
async def digest_preview(actor: CurrentActor, db: Db) -> schemas.DigestPreview:
    # Kept a few minutes, and dropped as soon as any company in it changes. Which companies the
    # session may reach (auth/reach.py) is part of the key, as it is of the summary's.
    shut = sorted(await reach.shut_out(db, actor.user.id))
    key = f"digest:{actor.user.id}:{actor.session.tenant_id}:{shut}"
    cached = cache.get(key, _DIGEST_TTL, schemas.DigestPreview)
    if cached is not None:
        return cached
    since = cache.generation()
    tenants = await readable_companies(db, actor.user.id)
    message = await digest.build(db, actor.user.id, actor.user.name, actor.session.tenant_id, None)
    if message is None:
        raise ApiError("not_found", "There is no company in your Portfolio yet.", 404)
    cache.put(key, actor.user.id, tenants, message, since, _DIGEST_TTL)
    return message


@router.put("/companies/{company_id}/targets", response_model=schemas.Targets)
async def save_targets(
    company_id: str, data: schemas.TargetsUpdate, actor: CurrentActor, db: Db, request: Request
) -> schemas.Targets:
    return await targets.set_targets(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )


@router.put(
    "/companies/{company_id}/compliance",
    response_model=schemas.CompliancePlan,
    dependencies=[_includes("compliance")],
)
async def set_compliance(
    company_id: str, plan: schemas.CompliancePlan, actor: CurrentActor, db: Db, request: Request
) -> schemas.CompliancePlan:
    return await compliance.set_compliance_plan(
        db, actor.user.id, actor.session.tenant_id, company_id, plan, request_ip(request)
    )


@router.put(
    "/companies/{company_id}/filings/{key}", status_code=204, dependencies=[_includes("compliance")]
)
async def mark_filed(
    company_id: str,
    key: str,
    data: schemas.FilingMark,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> None:
    await compliance.mark_filing(
        db,
        actor.user.id,
        actor.session.tenant_id,
        company_id,
        key,
        data.filedOn,
        request_ip(request),
        data.acknowledgement,
        int(data.amount * 100) if data.amount is not None else None,
    )


@router.delete(
    "/companies/{company_id}/filings/{key}", status_code=204, dependencies=[_includes("compliance")]
)
async def unmark_filed(
    company_id: str, key: str, actor: CurrentActor, db: Db, request: Request
) -> None:
    await compliance.mark_filing(
        db, actor.user.id, actor.session.tenant_id, company_id, key, None, request_ip(request)
    )


@router.put(
    "/companies/{company_id}/registration",
    response_model=schemas.Registration,
    dependencies=[_includes("compliance")],
)
async def set_registration(
    company_id: str, data: schemas.RegistrationIn, actor: CurrentActor, db: Db, request: Request
) -> schemas.Registration:
    return await compliance.set_registration(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )


@router.get("/activity", response_model=schemas.ActivityList)
async def read_activity(
    actor: CurrentActor, db: Db, days: int = 30, cursor: str | None = None
) -> schemas.ActivityList:
    """What happened lately in every company the person sees, newest first."""
    return await activity.activity(
        db, actor.user.id, actor.session.tenant_id, max(1, min(days, 90)), cursor
    )


@router.get("/trends", response_model=schemas.Trends)
async def read_trends(
    actor: CurrentActor,
    db: Db,
    unit: trends.Unit = "month",
    count: int | None = None,
    months: int | None = None,
) -> schemas.Trends:
    """Day, week or month figures for every company the person sees, oldest first. `months` is
    the older way of asking for months."""
    # Months: two full years and the one still running, so a year can be set against the one before.
    limits = {"day": (30, 366), "week": (12, 104), "month": (6, 25)}
    default, most = limits[unit]
    wanted = count if count is not None else months if months is not None else default
    wanted = max(2, min(wanted, most))
    if wanted > _TRENDS_IN_EVERY_PLAN.get(unit, 0):
        await billing.check_entitled(db, actor.session.tenant_id, "portfolio_analytics")
    return await trends.trends(db, actor.user.id, actor.session.tenant_id, unit, wanted)


@router.put("/companies/{company_id}/details", response_model=schemas.CompanyDetails)
async def update_details(
    company_id: str, data: schemas.CompanyDetails, actor: CurrentActor, db: Db, request: Request
) -> schemas.CompanyDetails:
    return await companies.update_details(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )


@router.get("/companies/{company_id}/logo")
async def read_logo(company_id: str, actor: CurrentActor, db: Db) -> Response:
    row = await logos.read(db, actor.user.id, actor.session.tenant_id, company_id)
    # No logo is a company's ordinary state, not a missing page.
    if row is None:
        return Response(status_code=204)
    return Response(content=row.data, media_type=row.content_type)


@router.put("/companies/{company_id}/logo", status_code=204)
async def save_logo(
    company_id: str,
    file: Annotated[bytes, File()],
    actor: CurrentActor,
    db: Db,
) -> Response:
    await logos.save(db, actor.user.id, actor.session.tenant_id, company_id, file)
    return Response(status_code=204)


@router.delete("/companies/{company_id}/logo", status_code=204)
async def remove_logo(company_id: str, actor: CurrentActor, db: Db) -> Response:
    await logos.remove(db, actor.user.id, actor.session.tenant_id, company_id)
    return Response(status_code=204)


@router.get("/intelligence/models", response_model=schemas.ModelsOut)
async def intelligence_models(actor: CurrentActor, db: Db) -> schemas.ModelsOut:
    return await intelligence.models(db, actor.user.id, actor.session.tenant_id)


@router.post("/intelligence/ask", response_model=schemas.AskOut)
async def intelligence_ask(
    data: schemas.AskIn, actor: CurrentActor, db: Db, request: Request
) -> schemas.AskOut:
    return await intelligence.ask(
        db, actor.user.id, actor.session.tenant_id, request_ip(request), data
    )


@router.post("/intelligence/report", response_model=schemas.ReportOut)
async def intelligence_report(
    data: schemas.ReportIn, actor: CurrentActor, db: Db
) -> schemas.ReportOut:
    """The report for a question Janus rules answer on the page (top customers, collections by
    month, sales by workspace, the CRM's reports), worked out from the records; nulls when the
    question asks for none."""
    from janus_api.portfolio import reports

    text, report = await reports.report_for(
        db, actor.user.id, actor.session.tenant_id, data.question, data.period, data.companyId
    )
    return schemas.ReportOut(text=text, report=report)


@router.get("/intelligence/history", response_model=list[schemas.AskOut])
async def intelligence_history(actor: CurrentActor, db: Db) -> list[schemas.AskOut]:
    return await intelligence.history(db, actor.user.id, actor.session.tenant_id)


@router.delete("/intelligence/history", status_code=204)
async def intelligence_forget(actor: CurrentActor, db: Db, request: Request) -> Response:
    await intelligence.forget(db, actor.user.id, request_ip(request))
    return Response(status_code=204)


@router.put("/companies/{company_id}/ai/{provider}", response_model=schemas.AiKey)
async def save_ai_key(
    company_id: str,
    provider: schemas.AiProvider,
    data: schemas.AiKeyPut,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.AiKey:
    current = actor.session.tenant_id
    try:
        tenant_id = await enter_company(db, actor.user.id, company_id, "ai:manage")
        saved = await ai.save_key(
            db,
            tenant_id,
            actor.user.id,
            provider,
            data.model_dump(exclude_none=True),
            request_ip(request),
        )
    finally:
        await set_context(db, user_id=actor.user.id, tenant_id=current)
    return schemas.AiKey(
        provider=saved.provider,
        model=saved.model,
        keyLastFour=saved.keyLastFour,
        baseUrl=saved.baseUrl,
        enabled=saved.enabled,
    )


@router.get("/ai-models/{provider}", response_model=list[str])
async def free_models(provider: schemas.AiProvider, actor: CurrentActor) -> list[str]:
    """The provider's free models now, for the setup popup."""
    return await ai.free_models(provider)


@router.put("/ai-keys/{provider}", response_model=list[schemas.PortfolioKeyOut])
async def save_portfolio_key(
    provider: schemas.AiProvider,
    data: schemas.PortfolioKeyPut,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> list[schemas.PortfolioKeyOut]:
    return await ai_keys.save(
        db, actor.user.id, actor.session.tenant_id, provider, data, request_ip(request)
    )


@router.post("/ai-keys/{provider}/test", response_model=schemas.AskOut)
async def test_portfolio_key(
    provider: schemas.AiProvider, actor: CurrentActor, db: Db
) -> schemas.AskOut:
    model, answer = await ai_keys.test(db, actor.user.id, actor.session.tenant_id, provider)
    return schemas.AskOut(
        id="test",
        question="Connection test",
        answer=answer,
        model=model,
        sources=[],
        grounded=False,
        costUsd=None,
        suggested=[],
        createdAt=today_ist().isoformat(),
    )


@router.put("/ai-keys/{provider}/companies", response_model=list[schemas.PortfolioKeyOut])
async def portfolio_key_companies(
    provider: schemas.AiProvider,
    data: schemas.PortfolioKeyCompanies,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> list[schemas.PortfolioKeyOut]:
    return await ai_keys.set_companies(
        db, actor.user.id, actor.session.tenant_id, provider, data, request_ip(request)
    )


@router.post("/ai-keys/{provider}/revoke", response_model=list[schemas.PortfolioKeyOut])
async def revoke_portfolio_key(
    provider: schemas.AiProvider,
    data: schemas.PortfolioKeyRevoke,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> list[schemas.PortfolioKeyOut]:
    return await ai_keys.revoke(
        db,
        actor.user.id,
        actor.session.tenant_id,
        provider,
        data.fromCompanies,
        request_ip(request),
    )


@router.post("/companies/{company_id}/ai/{provider}/move", response_model=schemas.AiKey)
async def move_ai_key(
    company_id: str,
    provider: schemas.AiProvider,
    data: schemas.AiKeyMove,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.AiKey:
    """The key leaves one company and is kept, encrypted, by the other, which is then billed for
    it. Both companies need the person to manage AI. The key itself is never sent back."""
    if data.to == company_id:
        raise ApiError("same_company", "Choose another company.", 422)
    current, ip = actor.session.tenant_id, request_ip(request)
    try:
        target = await enter_company(db, actor.user.id, data.to, "ai:manage")
        taken = await ai.has_credential(db, provider)
        if taken and not data.replace:
            raise ApiError(
                "key_exists", "That company already has a key for this provider. Replace it?", 409
            )
        source = await enter_company(db, actor.user.id, company_id, "ai:manage")
        model, key, base_url = await ai.credential_to_move(db, provider)
        await ai.delete_credential(db, source, actor.user.id, provider, ip)
        await set_context(db, user_id=actor.user.id, tenant_id=target)
        saved = await ai.save_key(
            db,
            target,
            actor.user.id,
            provider,
            {"model": model, "apiKey": key, **({"baseUrl": base_url} if base_url else {})},
            ip,
        )
    finally:
        await set_context(db, user_id=actor.user.id, tenant_id=current)
    return schemas.AiKey(
        provider=saved.provider,
        model=saved.model,
        keyLastFour=saved.keyLastFour,
        baseUrl=saved.baseUrl,
        enabled=saved.enabled,
    )


@router.delete("/companies/{company_id}/ai/{provider}", status_code=204)
async def remove_ai_key(
    company_id: str,
    provider: schemas.AiProvider,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> Response:
    current = actor.session.tenant_id
    try:
        tenant_id = await enter_company(db, actor.user.id, company_id, "ai:manage")
        await ai.delete_credential(db, tenant_id, actor.user.id, provider, request_ip(request))
    finally:
        await set_context(db, user_id=actor.user.id, tenant_id=current)
    return Response(status_code=204)


@router.post("/companies/{company_id}/ai/{provider}/test", response_model=schemas.AskOut)
async def test_ai_key(
    company_id: str, provider: schemas.AiProvider, actor: CurrentActor, db: Db
) -> schemas.AskOut:
    current = actor.session.tenant_id
    try:
        await enter_company(db, actor.user.id, company_id, "ai:manage")
        result = await ai.test_connection(db, provider)
    finally:
        await set_context(db, user_id=actor.user.id, tenant_id=current)
    return schemas.AskOut(
        id="test",
        question="Connection test",
        answer=result.text,
        model=f"{result.usage.model} ({result.usage.provider})",
        sources=[],
        grounded=False,
        costUsd=str(result.usage.costUsd) if result.usage.costUsd is not None else None,
        suggested=[],
        createdAt=result.usage.date.isoformat(),
    )


@router.get("/knowledge", response_model=list[schemas.KnowledgeItem])
async def read_knowledge(actor: CurrentActor, db: Db) -> list[schemas.KnowledgeItem]:
    return await knowledge.list_knowledge(db, actor.user.id, actor.session.tenant_id)


@router.post("/knowledge", response_model=list[schemas.KnowledgeItem], status_code=201)
async def add_knowledge(
    data: schemas.KnowledgeAdd, actor: CurrentActor, db: Db, request: Request
) -> list[schemas.KnowledgeItem]:
    return await knowledge.add(
        db, actor.user.id, actor.session.tenant_id, data, request_ip(request)
    )


@router.put("/companies/{company_id}/knowledge/{item_id}/approve", status_code=204)
async def approve_knowledge(
    company_id: str, item_id: str, actor: CurrentActor, db: Db, request: Request
) -> Response:
    await knowledge.decide(
        db, actor.user.id, actor.session.tenant_id, company_id, item_id, True, request_ip(request)
    )
    return Response(status_code=204)


@router.delete("/companies/{company_id}/knowledge/{item_id}", status_code=204)
async def remove_knowledge(
    company_id: str, item_id: str, actor: CurrentActor, db: Db, request: Request
) -> Response:
    await knowledge.decide(
        db, actor.user.id, actor.session.tenant_id, company_id, item_id, False, request_ip(request)
    )
    return Response(status_code=204)


@router.get("/preferences", response_model=schemas.Preferences)
async def read_preferences(actor: CurrentActor, db: Db) -> schemas.Preferences:
    return await preferences.read(db, actor.user.id)


@router.put("/preferences", response_model=schemas.Preferences)
async def save_preferences(
    data: schemas.Preferences, actor: CurrentActor, db: Db, request: Request
) -> schemas.Preferences:
    return await preferences.save(db, actor.user.id, data, request_ip(request))


@router.get(
    "/compliance/register",
    response_model=list[schemas.RegisterRow],
    dependencies=[_includes("compliance")],
)
async def filing_register(actor: CurrentActor, db: Db) -> list[schemas.RegisterRow]:
    return await compliance.register_all(db, actor.user.id, actor.session.tenant_id)


@router.get("/alerts", response_model=schemas.AlertsSetting)
async def alerts_setting(actor: CurrentActor, db: Db) -> schemas.AlertsSetting:
    return schemas.AlertsSetting(enabled=await alerts.get_setting(db, actor.user.id))


@router.put("/alerts", response_model=schemas.AlertsSetting)
async def set_alerts(
    data: schemas.AlertsSetting, actor: CurrentActor, db: Db, request: Request
) -> schemas.AlertsSetting:
    if data.enabled:
        await billing.check_entitled(db, actor.session.tenant_id, "red_alerts")
    enabled = await alerts.set_setting(db, actor.user.id, data.enabled, request_ip(request))
    return schemas.AlertsSetting(enabled=enabled)


@router.post(
    "/companies/{company_id}/documents",
    response_model=schemas.CompanyDocumentOut,
    status_code=201,
    dependencies=[_includes("compliance")],
)
async def add_document(
    company_id: str,
    data: schemas.CompanyDocumentIn,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.CompanyDocumentOut:
    return await documents.save(
        db,
        actor.user.id,
        actor.session.tenant_id,
        company_id,
        None,
        data,
        request_ip(request),
        today_ist(),
    )


@router.put(
    "/companies/{company_id}/documents/{document_id}",
    response_model=schemas.CompanyDocumentOut,
    dependencies=[_includes("compliance")],
)
async def update_document(
    company_id: str,
    document_id: str,
    data: schemas.CompanyDocumentIn,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.CompanyDocumentOut:
    return await documents.save(
        db,
        actor.user.id,
        actor.session.tenant_id,
        company_id,
        document_id,
        data,
        request_ip(request),
        today_ist(),
    )


@router.delete(
    "/companies/{company_id}/documents/{document_id}",
    status_code=204,
    dependencies=[_includes("compliance")],
)
async def remove_document(
    company_id: str, document_id: str, actor: CurrentActor, db: Db, request: Request
) -> Response:
    await documents.remove(
        db, actor.user.id, actor.session.tenant_id, company_id, document_id, request_ip(request)
    )
    return Response(status_code=204)


@router.put(
    "/companies/{company_id}/documents/{document_id}/file",
    response_model=schemas.CompanyDocumentOut,
    dependencies=[_includes("compliance")],
)
async def attach_document_file(
    company_id: str,
    document_id: str,
    file: Annotated[UploadFile, File()],
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.CompanyDocumentOut:
    data = await file.read(documents.MAX_FILE + 1)
    return await documents.attach_file(
        db,
        actor.user.id,
        actor.session.tenant_id,
        company_id,
        document_id,
        file.filename,
        data,
        request_ip(request),
        today_ist(),
    )


@router.get("/companies/{company_id}/documents/{document_id}/file")
async def download_document_file(
    company_id: str, document_id: str, actor: CurrentActor, db: Db
) -> Response:
    found = await documents.read_file(
        db, actor.user.id, actor.session.tenant_id, company_id, document_id
    )
    # Images and PDFs open in the browser; nothing is sniffed into another type.
    return Response(
        content=found.data,
        media_type=found.content_type,
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(found.filename)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete(
    "/companies/{company_id}/documents/{document_id}/file",
    status_code=204,
    dependencies=[_includes("compliance")],
)
async def remove_document_file(
    company_id: str, document_id: str, actor: CurrentActor, db: Db, request: Request
) -> Response:
    await documents.remove_file(
        db, actor.user.id, actor.session.tenant_id, company_id, document_id, request_ip(request)
    )
    return Response(status_code=204)


@router.get(
    "/intercompany",
    response_model=list[schemas.IntercompanyLink],
    dependencies=[_includes("group_finance")],
)
async def intercompany_links(actor: CurrentActor, db: Db) -> list[schemas.IntercompanyLink]:
    return await intercompany.links(db, actor.user.id, actor.session.tenant_id)


@router.post(
    "/intercompany/bills",
    response_model=schemas.IntercompanyLink,
    status_code=201,
    dependencies=[_includes("group_finance")],
)
async def intercompany_bill(
    data: schemas.IntercompanyRecord, actor: CurrentActor, db: Db, request: Request
) -> schemas.IntercompanyLink:
    return await intercompany.record_bill(
        db, actor.user.id, actor.user.name, actor.session.tenant_id, data, request_ip(request)
    )


@router.post(
    "/companies/{company_id}/payroll", status_code=201, dependencies=[_includes("group_finance")]
)
async def post_payroll(
    company_id: str, data: schemas.PayrollPost, actor: CurrentActor, db: Db, request: Request
) -> dict[str, bool]:
    posted = await payroll.post(
        db,
        actor.user.id,
        actor.user.name,
        actor.session.tenant_id,
        company_id,
        data.month,
        request_ip(request),
    )
    return {"posted": posted}


@router.get(
    "/companies/{company_id}/payroll/{month}",
    response_model=schemas.PayrollRunOut,
    dependencies=[_includes("group_finance")],
)
async def payroll_run(
    company_id: str, month: schemas.MonthKey, actor: CurrentActor, db: Db
) -> schemas.PayrollRunOut:
    return await payroll.preview(db, actor.user.id, actor.session.tenant_id, company_id, month)


RegisterLimit = Annotated[int, Query(ge=1, le=200)]
AfterId = Annotated[int, Query(ge=0, le=2**63 - 1)]


@router.get("/companies/{company_id}/invoices", response_model=list[InvoiceOut])
async def company_invoices(
    company_id: str, actor: CurrentActor, db: Db, limit: RegisterLimit = 50, after_id: AfterId = 0
) -> list[InvoiceOut]:
    return await registers.invoices(
        db, actor.user.id, actor.session.tenant_id, company_id, limit, after_id
    )


@router.get("/companies/{company_id}/bills", response_model=list[BillOut])
async def company_bills(
    company_id: str, actor: CurrentActor, db: Db, limit: RegisterLimit = 50, after_id: AfterId = 0
) -> list[BillOut]:
    return await registers.bills(
        db, actor.user.id, actor.session.tenant_id, company_id, limit, after_id
    )


@router.post(
    "/companies/{company_id}/bank-statement",
    response_model=schemas.BankImported,
    status_code=201,
    dependencies=[_includes("group_finance")],
)
async def import_bank_statement(
    company_id: str,
    data: schemas.BankStatementIn,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.BankImported:
    return await bank.import_statement(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )


@router.post(
    "/companies/{company_id}/history",
    status_code=201,
    dependencies=[_includes("portfolio_analytics")],
)
async def import_history(
    company_id: str, data: schemas.HistoryIn, actor: CurrentActor, db: Db, request: Request
) -> dict[str, int]:
    months = await history.import_months(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )
    return {"months": months}


@router.get("/customers", response_model=schemas.CustomerRetentionList)
async def customer_retention(actor: CurrentActor, db: Db) -> schemas.CustomerRetentionList:
    return await customers.retention(db, actor.user.id, actor.session.tenant_id)


@router.post(
    "/companies/{company_id}/history/customers",
    status_code=201,
    dependencies=[_includes("portfolio_analytics")],
)
async def import_customer_history(
    company_id: str,
    data: schemas.CustomerHistoryIn,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> dict[str, int]:
    rows = await history.import_customers(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )
    return {"rows": rows}


@router.post(
    "/companies/{company_id}/opening-balances",
    response_model=schemas.OpeningOut,
    status_code=201,
    dependencies=[_includes("group_finance")],
)
async def record_opening_balances(
    company_id: str, data: schemas.OpeningIn, actor: CurrentActor, db: Db, request: Request
) -> schemas.OpeningOut:
    return await history.record_openings(
        db,
        actor.user.id,
        actor.user.name,
        actor.session.tenant_id,
        company_id,
        data,
        request_ip(request),
    )


@router.get(
    "/companies/{company_id}/opening-balances",
    response_model=list[schemas.OpeningBalanceOut],
    dependencies=[_includes("group_finance")],
)
async def opening_balances(
    company_id: str, actor: CurrentActor, db: Db
) -> list[schemas.OpeningBalanceOut]:
    return await history.list_openings(db, actor.user.id, actor.session.tenant_id, company_id)


@router.patch(
    "/companies/{company_id}/opening-balances/{key}",
    response_model=schemas.OpeningBalanceOut,
    dependencies=[_includes("group_finance")],
)
async def change_opening_balance(
    company_id: str,
    key: str,
    data: schemas.OpeningChangeIn,
    actor: CurrentActor,
    db: Db,
    request: Request,
) -> schemas.OpeningBalanceOut:
    return await history.change_opening(
        db, actor.user.id, actor.session.tenant_id, company_id, key, data, request_ip(request)
    )


@router.delete(
    "/companies/{company_id}/opening-balances/{key}",
    status_code=204,
    dependencies=[_includes("group_finance")],
)
async def remove_opening_balance(
    company_id: str, key: str, actor: CurrentActor, db: Db, request: Request
) -> None:
    await history.remove_opening(
        db, actor.user.id, actor.session.tenant_id, company_id, key, request_ip(request)
    )


@router.post(
    "/companies/{company_id}/customers/merges",
    response_model=schemas.CustomerMergeOut,
    status_code=201,
    dependencies=[_includes("portfolio_analytics")],
)
async def merge_customers(
    company_id: str, data: schemas.CustomerMergeIn, actor: CurrentActor, db: Db, request: Request
) -> schemas.CustomerMergeOut:
    return await customers.merge(
        db, actor.user.id, actor.session.tenant_id, company_id, data, request_ip(request)
    )


@router.delete(
    "/companies/{company_id}/customers/merges/{merge_id}",
    status_code=204,
    dependencies=[_includes("portfolio_analytics")],
)
async def unmerge_customers(
    company_id: str, merge_id: int, actor: CurrentActor, db: Db, request: Request
) -> None:
    await customers.unmerge(
        db, actor.user.id, actor.session.tenant_id, company_id, merge_id, request_ip(request)
    )
