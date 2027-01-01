"""The Portfolio itself: every company a person may see, each read on its own under its own context.

Portfolio owns no business records. It asks each module for its figures through that module's
`overview` functions and puts them side by side; it never reads another module's tables.
"""

import asyncio
import time
from datetime import date, timedelta
from decimal import Decimal
from typing import NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth import reach
from janus_api.business import overview as business
from janus_api.core.db import side_session_factory
from janus_api.core.names import party_key
from janus_api.core.tenancy import set_context
from janus_api.crm import overview as crm
from janus_api.finance import overview as finance
from janus_api.hr import overview as hr
from janus_api.it import overview as it
from janus_api.operations import overview as operations
from janus_api.org import overview as org
from janus_api.org import service as org_service
from janus_api.portfolio import attention, cache, customers, documents, preferences, schemas
from janus_api.portfolio.access import readable_companies
from janus_api.portfolio.compliance import plan as compliance_plan
from janus_api.portfolio.compliance.plan import compliance_view
from janus_api.portfolio.periods import months_in, period_for, rupees, today_ist
from janus_api.portfolio.targets import targets_view
from janus_api.projects import overview as projects
from janus_api.support import overview as support
from janus_api.vault import overview as vault


class Trade(NamedTuple):
    """A company's sales by customer and bills by vendor, in the period and the same days before,
    kept while the summary is built so sales between the companies can be taken out."""

    sales_now: dict[str, int]
    bills_now: dict[str, int]
    sales_before: dict[str, int]
    bills_before: dict[str, int]


HR = "/workspace/hr-people"
FINANCE = "/workspace/finance-accounting"
# Each kind of approval: its name for many and for one, and where it is decided.
APPROVALS: dict[str, tuple[str, str, str]] = {
    # The leave list's open requests, with who waits on whom: HR's Approvals view is the
    # signed-in person's own queue, empty for anyone who is not the approver.
    "leave": (
        "Leave requests",
        "Leave request",
        f"{HR}?view=leave&workspace=hr-people&status=open",
    ),
    "claims": ("Expense claims", "Expense claim", f"{HR}?view=expenses&workspace=hr-people"),
    "funds": (
        "Fund requests",
        "Fund request",
        f"{FINANCE}?view=funds&workspace=finance-accounting",
    ),
    "credit_notes": (
        "Credit notes",
        "Credit note",
        f"{FINANCE}?view=credit-notes&workspace=finance-accounting",
    ),
    "vendor_banks": (
        "Supplier bank details",
        "Supplier bank detail",
        f"{FINANCE}?view=approvals&workspace=finance-accounting",
    ),
    "stock_adjustments": (
        "Stock adjustments",
        "Stock adjustment",
        "/workspace/operations-inventory?view=inventory&workspace=operations-inventory",
    ),
    "requisitions": (
        "Purchase requisitions",
        "Purchase requisition",
        "/workspace/operations-inventory?view=procurement&workspace=operations-inventory",
    ),
    "project_changes": (
        "Project changes",
        "Project change",
        "/workspace/projects-delivery?view=changes&workspace=projects-delivery",
    ),
    "it_changes": (
        "IT changes",
        "IT change",
        "/workspace/it-infrastructure?view=changes&workspace=it-infrastructure",
    ),
    # The Workflows page lists each waiting run with Approve and Turn down (#approvals).
    "workflow_runs": (
        "Workflow runs",
        "Workflow run",
        "/automations?workspace=business#approvals",
    ),
}


# The workspace whose approvers decide each kind (business overview decided_by). Leave and claims
# are not here: HR decides them request by request (hr overview pending_approvals).
DECIDED_IN: dict[str, str] = {
    "funds": "finance_accounting",
    "credit_notes": "finance_accounting",
    "vendor_banks": "finance_accounting",
    "stock_adjustments": "operations_inventory",
    "requisitions": "operations_inventory",
    "project_changes": "projects_delivery",
    "it_changes": "it_infrastructure",
    "workflow_runs": business.BUSINESS,
}


async def period_figures(
    db: AsyncSession, tenant_id: int, start: date, end: date, *, money: bool
) -> schemas.PeriodFigures:
    """What happened between two days, both included, in India time."""
    sales = await crm.activity(db, tenant_id, start, end)
    flow = await finance.flow(db, tenant_id, start, end) if money else None
    return schemas.PeriodFigures(
        leads=sales.leads,
        wonDeals=sales.won_deals,
        wonValue=rupees(sales.won_value),
        invoiced=rupees(flow.invoiced, paise=True) if flow else None,
        collected=rupees(flow.collected, paise=True) if flow else None,
        invoices=flow.invoices if flow else None,
    )


async def money_summary(db: AsyncSession, tenant_id: int, today: date) -> schemas.MoneySummary:
    owed = await finance.money(db, tenant_id, today)
    return schemas.MoneySummary(
        receivable=rupees(owed.receivable, paise=True),
        overdue=rupees(owed.overdue, paise=True),
        overdueInvoices=owed.overdue_invoices,
        ageing=schemas.Ageing(
            days0to30=rupees(owed.late_0_30, paise=True),
            days31to60=rupees(owed.late_31_60, paise=True),
            over60=rupees(owed.late_over_60, paise=True),
        ),
        payable=rupees(owed.payable, paise=True),
        payableLate=rupees(owed.payable_late, paise=True),
        payableDueThisWeek=rupees(owed.payable_due_this_week, paise=True),
        unpaidOver9Months=rupees(owed.unpaid_9_months, paise=True),
        unpaidOver9MonthsInvoices=owed.unpaid_9_months_invoices,
        unpaidOldestMonths=owed.unpaid_oldest_months,
    )


async def approvals(db: AsyncSession, tenant_id: int, reader: int) -> list[schemas.Approval]:
    """What in the company waits on the reader's decision, by kind, with where to decide it: only
    the kinds their permissions decide, less what they asked for themselves. Credit notes they
    raised, which they may not decide, are a line of their own that says who decides them."""
    decides = await business.decided_by(db, tenant_id, reader)
    mine = {kind for kind, where in DECIDED_IN.items() if where in decides}
    # HR decides leave and claims request by request; switched off, it decides none.
    off = "hr_people" in await business.switched_off(db, tenant_id)
    people = {} if off else await hr.pending_approvals(db, tenant_id, reader)
    money = await finance.pending_approvals(db, tenant_id, reader)
    raised = money["credit_notes_raised"] if "credit_notes" in mine else 0
    counts = {
        **people,
        "funds": money["funds"],
        "credit_notes": money["credit_notes"] - raised,
        "vendor_banks": await vault.pending_bank_details(db, tenant_id, reader),
        **await operations.pending_approvals(db, tenant_id, reader),
        "project_changes": await projects.pending_changes(db, tenant_id, reader),
        "it_changes": await it.pending_changes(db, tenant_id, reader),
        "workflow_runs": await business.pending_workflow_runs(db, tenant_id, reader)
        if "workflow_runs" in mine
        else 0,
    }
    found = [
        schemas.Approval(kind=kind, label=label, one=one, count=counts[kind], to=to)
        for kind, (label, one, to) in APPROVALS.items()
        if (kind in mine or kind in people) and counts[kind]
    ]
    if raised:
        # The reader raised them, so every other Finance approver may decide them.
        deciders = await org.holders(db, tenant_id, "billing:manage")
        others = [name for user_id, name in deciders.items() if user_id != reader]
        label, one, to = APPROVALS["credit_notes"]
        found.append(
            schemas.Approval(
                kind="credit_notes_elsewhere",
                label=label,
                one=one,
                count=raised,
                to=to,
                waitingFor=", ".join(others) or "someone else in Finance",
            )
        )
    return found


def sales_ratios(item: crm.Closed) -> schemas.SalesRatios:
    """Win rate, average won deal and days to win, from the deals closed in a period."""
    closed = item.won + item.lost
    return schemas.SalesRatios(
        won=item.won,
        lost=item.lost,
        winRate=round(item.won / closed * 100) if closed else None,
        wonValue=rupees(item.won_value),
        avgDealSize=rupees(item.won_value / item.won) if item.won else None,
        cycleDays=round(item.cycle_days) if item.cycle_days is not None else None,
    )


async def company_summary(
    db: AsyncSession,
    company: org.Company,
    current: bool,
    today: date,
    period: schemas.Period,
    *,
    user_id: int,
    money: bool,
    detail: bool = True,
    trade: dict[int, Trade] | None = None,
    limits: schemas.Thresholds | None = None,
    own: frozenset[str] = frozenset(),
) -> schemas.CompanySummary:
    """One company's headline numbers, and with ``detail`` its operating view.

    Each company already runs on its own session (via ``_read_company``), so queries here
    are sequential on that session.  Cross-company parallelism plus the TTL cache on
    ``summary()`` handle concurrency.
    """
    tenant_id = company.id
    start_now = date.fromisoformat(period.start)
    end_now = date.fromisoformat(period.end)
    start_before = date.fromisoformat(period.previousStart)
    end_before = date.fromisoformat(period.previousEnd)

    # ── Headline: CRM, finance, counts ──
    sales = await crm.pipeline(db, tenant_id)
    quiet_count, quiet_list = await crm.quiet_leads(db, tenant_id, today)
    due_today, overdue, due_list = await crm.follow_ups(db, tenant_id, today)
    lost = await crm.lost_reasons(db, tenant_id, today - timedelta(days=89), today)
    member_count = await org.active_member_count(db, tenant_id)
    open_ticket_count = await support.open_count(db, tenant_id)
    money_sum = await money_summary(db, tenant_id, today) if money else None
    pf_current = await period_figures(db, tenant_id, start_now, end_now, money=money)
    pf_previous = await period_figures(db, tenant_id, start_before, end_before, money=money)
    if not detail:
        staff, goods, work, tickets_data = None, None, None, None
    else:
        staff = await hr.people(db, tenant_id, today)
        goods = await operations.stock(db, tenant_id, today)
        work = await projects.delivery(db, tenant_id, today)
        tickets_data = await support.tickets(db, tenant_id, today)

    out = schemas.CompanySummary(
        id=str(tenant_id),
        name=company.name,
        industry=company.industry,
        companySize=company.company_size,
        businessModel=company.business_model,
        createdAt=company.created_on.isoformat(),
        current=current,
        members=member_count,
        openTickets=open_ticket_count,
        crm=schemas.CrmSummary(
            leads=sales.leads,
            openDeals=sales.open_deals,
            wonDeals=sales.won_deals,
            lostDeals=sales.lost_deals,
            pipelineValue=str(sales.pipeline_value),
            wonValue=str(sales.won_value),
            quietLeads=quiet_count,
            quietList=[
                schemas.QuietLead(
                    id=str(item.id),
                    name=item.name,
                    company=item.company,
                    stage=item.stage,
                    days=item.days,
                )
                for item in quiet_list
            ],
            followUpsToday=due_today,
            followUpsOverdue=overdue,
            followUpList=[
                schemas.DueFollowUp(id=str(item.id), name=item.name, on=item.on.isoformat())
                for item in due_list
            ],
            lostReasons=[
                schemas.LostReasonCount(
                    category=item.category,
                    label=item.label,
                    count=item.count,
                    value=str(item.value),
                )
                for item in lost
            ],
        ),
        money=money_sum,
        period=schemas.PeriodCompare(current=pf_current, previous=pf_previous),
    )
    if not detail:
        return out

    assert staff is not None
    assert goods is not None
    assert work is not None
    assert tickets_data is not None

    out.people = schemas.People(
        headcount=staff.headcount,
        onLeaveToday=staff.on_leave_today,
        pendingLeave=staff.pending_leave,
        pendingClaims=staff.pending_claims,
        joining=staff.joining,
        lateJoinerTasks=staff.late_joiner_tasks,
        monthlyPayroll=rupees(staff.monthly_payroll) if money else None,
        claimsValue=rupees(staff.claims_value) if money else None,
    )
    out.stock = schemas.Stock(
        items=goods.items,
        belowReorder=goods.below_reorder,
        expiringBatches=goods.expiring_batches,
        dispatchesInTransit=goods.dispatches_in_transit,
        stockValue=rupees(goods.stock_value, paise=True) if money else None,
    )
    out.delivery = schemas.Delivery(
        activeProjects=work.active_projects,
        lateProjects=work.late_projects,
        overdueMilestones=work.overdue_milestones,
        overdueTasks=work.overdue_tasks,
        awaitingAcceptance=work.awaiting_acceptance,
        awaitingAcceptanceValue=rupees(work.awaiting_acceptance_value),
    )
    out.support = schemas.Support(
        open=tickets_data.open,
        urgent=tickets_data.urgent,
        escalated=tickets_data.escalated,
        olderThanWeek=tickets_data.older_than_week,
    )

    # ── Detail analytics ──
    appr_list = await approvals(db, tenant_id, user_id)
    comp_plan_obj, comp_data = await compliance_view(db, tenant_id, today)
    reg = await compliance_plan.registration(db, tenant_id)
    tgts = await targets_view(db, tenant_id, money=money)
    everything, since = await compliance_plan.register(db, tenant_id, today)
    docs = await documents.for_company(db, tenant_id, today)

    ch_now = await crm.leads_by_source(db, tenant_id, start_now, end_now)
    ch_before = await crm.leads_by_source(db, tenant_id, start_before, end_before)
    cl_now = await crm.closed(db, tenant_id, start_now, end_now)
    cl_before = await crm.closed(db, tenant_id, start_before, end_before)
    reps_data = await crm.reps(db, tenant_id, start_now, end_now)
    fn_now = await crm.funnel(db, tenant_id, start_now, end_now)
    fn_before = await crm.funnel(db, tenant_id, start_before, end_before)
    won_deals_list = await crm.won_deals(db, tenant_id, start_now, end_now) if money else []

    fema_owed = None
    if not money:
        if company.business_model == "import_export":
            fema_owed = await finance.money(db, tenant_id, today)
        billed = None
        bk_now = None
        bk_before = None
        cash_pos = None
        posted: dict[date, int] = {}
        s_now: dict[str, int] = {}
        s_before: dict[str, int] = {}
        c_now: dict[str, int] = {}
        c_before: dict[str, int] = {}
        cust_fig = None
    else:
        billed = await finance.invoiced_deals(db, tenant_id)
        bk_now = await books_for(db, tenant_id, start_now, end_now)
        bk_before = await books_for(db, tenant_id, start_before, end_before)
        cash_pos = await cash_position(db, tenant_id)
        last_end = today.replace(day=1) - timedelta(days=1)
        last_month = last_end.replace(day=1)
        posted = await finance.payroll_posted(db, tenant_id, last_month, last_end)
        s_now = await finance.sales_by_customer(db, tenant_id, start_now, end_now)
        s_before = await finance.sales_by_customer(db, tenant_id, start_before, end_before)
        c_now = await finance.costs_by_vendor(db, tenant_id, start_now, end_now)
        c_before = await finance.costs_by_vendor(db, tenant_id, start_before, end_before)
        cust_fig = await customers.figures(db, tenant_id, today, own)

    out.approvals = appr_list
    out.compliancePlan, out.compliance = comp_plan_obj, comp_data
    out.registration = reg
    out.complianceGaps = compliance_plan.gaps(
        comp_plan_obj, reg, staff.headcount, staff.monthly_payroll > 0
    )
    out.targets = tgts
    out.attention = attention.attention(
        out.money,
        out.approvals,
        out.delivery,
        out.support,
        out.stock,
        out.compliance,
        limits,
        company.business_model,
    )
    if not money and company.business_model == "import_export" and fema_owed:
        late, oldest = fema_owed.unpaid_9_months_invoices, fema_owed.unpaid_oldest_months
        if late:
            age = (
                f"unpaid {oldest} months"
                if late == 1
                else f"unpaid over 9 months, the oldest {oldest} months"
            )
            out.attention = attention.with_line(
                out.attention,
                "high",
                f"{late} export invoice{'' if late == 1 else 's'} {age}, past FEMA's 9-month limit",
                f"/portfolio?view=compliance&company={tenant_id}",
            )
    out.complianceSetUp = compliance_plan.set_up(comp_plan_obj, reg)
    out.unfiledCount = sum(due.status == "overdue" for due in everything)
    out.unfiledSince = since.isoformat()
    if money:
        # GST charged on invoices is owed whether or not the returns are set up in Compliance. A
        # company with no filing set up that charged none (input credit alone is not claimable
        # without registering) has no position to show.
        gst = await gst_position(db, tenant_id, today, comp_plan_obj.gstin)
        if comp_plan_obj.gstFiling != "none" or any(
            Decimal(month.output) for month in (gst.lastMonth, gst.thisMonth)
        ):
            out.gst = gst
    if money and comp_plan_obj.tds:
        out.tds = await tds_month(db, tenant_id, today, everything)
    if not out.complianceSetUp and (staff.headcount or sales.leads or out.money):
        out.attention = attention.with_line(
            out.attention,
            "high" if staff.headcount else "medium",
            "Compliance not set up: no filings are tracked"
            + (
                f" for {staff.headcount} {'person' if staff.headcount == 1 else 'people'}"
                " on the payroll"
                if staff.headcount
                else ""
            ),
            "/portfolio?view=compliance",
        )
    if overdue:
        # Follow-ups as CRM counts them (calls, meetings and tasks past their day, and leads past
        # their date with no task), opening CRM's own list of them.
        out.attention = attention.with_line(
            out.attention,
            "high" if overdue >= 3 else "medium",
            f"{overdue} follow-up{'s are' if overdue != 1 else ' is'} overdue",
            crm.OVERDUE_FOLLOW_UPS,
        )
    if quiet_count >= 3:
        out.attention = attention.with_line(
            out.attention,
            "medium",
            f"{quiet_count} open leads have had no call or message for 3 days or more",
            crm.QUIET_LEADS,
        )
    if staff.late_joiner_tasks:
        late_tasks = staff.late_joiner_tasks
        out.attention = attention.with_line(
            out.attention,
            "medium",
            f"{late_tasks} task{'' if late_tasks == 1 else 's'} for new joiners"
            f" {'is' if late_tasks == 1 else 'are'} past the date",
            f"{HR}?view=onboarding&workspace=hr-people",
        )
    out.documents = docs
    for severity, text in documents.attention_lines(docs):
        out.attention = attention.with_line(
            out.attention, severity, text, f"/portfolio?view=companies&company={tenant_id}"
        )
    out.health = attention.health(out.attention)
    out.leadSources = sorted(
        (
            schemas.SourceMove(
                source=source,
                current=ch_now.get(source, 0),
                previous=ch_before.get(source, 0),
            )
            for source in ch_now.keys() | ch_before.keys()
        ),
        key=lambda item: (-max(item.current, item.previous), item.source),
    )
    if money and billed is not None:
        unbilled = [deal for deal in won_deals_list if str(deal[0]) not in billed]
        out.wonNotInvoiced = len(unbilled)
        out.wonNotInvoicedValue = rupees(sum((deal[2] for deal in unbilled), Decimal(0)))
    if cl_now.won or cl_now.lost or cl_before.won or cl_before.lost:
        out.sales = schemas.SalesRatiosCompare(
            current=sales_ratios(cl_now), previous=sales_ratios(cl_before)
        )
    if money and cust_fig is not None:
        out.customerFigures = cust_fig
    if fn_now.leads or fn_before.leads:
        out.funnel = schemas.FunnelCompare(
            current=schemas.FunnelStep(**vars(fn_now)),
            previous=schemas.FunnelStep(**vars(fn_before)),
        )
    out.reps = [
        schemas.RepLine(
            name=rep.name,
            assigned=rep.owner_id is not None,
            leads=rep.leads,
            won=rep.won,
            wonValue=rupees(rep.won_value),
            openLeads=rep.open_leads,
        )
        for rep in reps_data
    ]
    if money and bk_now is not None:
        out.books = schemas.BooksCompare(current=bk_now, previous=bk_before)
        now_books = bk_now
        if now_books.salariesComplete:
            after = Decimal(now_books.profitBeforePayroll) - Decimal(now_books.salariesPosted)
            if after < 0:
                out.attention = attention.with_loss(out.attention, after, estimate=False)
                out.health = attention.health(out.attention)
        elif staff.headcount and staff.monthly_payroll > 0:
            salaries = staff.monthly_payroll * months_in(start_now, end_now)
            after = Decimal(now_books.profitBeforePayroll) - salaries
            if after < 0:
                out.attention = attention.with_loss(out.attention, after)
                out.health = attention.health(out.attention)
        out.cash = cash_pos
        if cash_pos and cash_pos.runwayMonths is not None and cash_pos.runwayMonths < 6:
            months = cash_pos.runwayMonths
            out.attention = attention.with_line(
                out.attention,
                "high" if months < 3 else "medium",
                f"Cash in the bank lasts about {months:.1f} months at the last 90 days' spending",
                f"/portfolio?view=finance&company={tenant_id}",
            )
            out.health = attention.health(out.attention)
        last_end = today.replace(day=1) - timedelta(days=1)
        last_month = last_end.replace(day=1)
        out.payroll = schemas.PayrollMonth(
            month=f"{last_month:%Y-%m}",
            label=f"{last_month:%b %Y}",
            posted=rupees(posted[last_month], paise=True) if last_month in posted else None,
            fromHr=rupees(staff.monthly_payroll),
        )
        ranked = sorted(
            s_now.keys() | s_before.keys(),
            key=lambda name: (-s_now.get(name, 0), -s_before.get(name, 0), name),
        )
        buying = [name for name in ranked if s_now.get(name, 0) > 0][:8]
        stopped = [name for name in ranked if s_now.get(name, 0) <= 0][:4]
        out.customers = [
            schemas.CustomerMove(
                name=name,
                current=rupees(s_now.get(name, 0), paise=True),
                previous=rupees(s_before.get(name, 0), paise=True),
            )
            for name in buying + stopped
        ]
        if trade is not None:
            trade[tenant_id] = Trade(s_now, c_now, s_before, c_before)
    return out


async def cash_position(db: AsyncSession, tenant_id: int) -> schemas.CashPosition | None:
    held = await finance.cash(db, tenant_id)
    if held is None:
        return None
    known = [account.balance for account in held.accounts if account.balance is not None]
    total = sum(known) if len(known) == len(held.accounts) else None
    burn = held.monthly_burn if held.monthly_burn > 0 else None
    return schemas.CashPosition(
        total=rupees(total, paise=True) if total is not None else None,
        asOf=max(account.as_of for account in held.accounts).isoformat(),
        accounts=[
            schemas.CashAccount(
                account=account.account,
                balance=rupees(account.balance, paise=True)
                if account.balance is not None
                else None,
                asOf=account.as_of.isoformat(),
            )
            for account in held.accounts
        ],
        monthlyBurn=rupees(burn, paise=True) if burn else None,
        runwayMonths=round(total / burn, 1) if total is not None and burn else None,
    )


async def tds_month(
    db: AsyncSession, tenant_id: int, today: date, dues: list[schemas.ComplianceDue]
) -> schemas.TdsMonth:
    """Last month's TDS: deducted on bills and salaries, against its TDS payment (due on the 7th,
    or 30 April for March), where the payment was recorded with its challan amount."""
    last_end = today.replace(day=1) - timedelta(days=1)
    first = last_end.replace(day=1)
    figures = await finance.tds(db, tenant_id, first, last_end)
    posted = await finance.payroll_posted(db, tenant_id, first, last_end)
    deducted = figures.on_bills + figures.on_salaries
    payment = next((due for due in dues if due.key == f"tds_{first:%Y-%m}"), None)
    deposited = (
        int(Decimal(payment.amount) * 100) if payment is not None and payment.amount else None
    )
    return schemas.TdsMonth(
        month=f"{first:%Y-%m}",
        label=f"{first:%b %Y}",
        onBills=rupees(figures.on_bills, paise=True),
        onSalaries=rupees(figures.on_salaries, paise=True),
        bySection={k: rupees(v, paise=True) for k, v in figures.by_section.items()},
        deducted=rupees(deducted, paise=True),
        deposited=rupees(deposited, paise=True) if deposited is not None else None,
        toDeposit=rupees(max(0, deducted - (deposited or 0)), paise=True),
        dueOn=payment.dueOn
        if payment
        else (date(today.year, 4, 30) if first.month == 3 else today.replace(day=7)).isoformat(),
        salariesPosted=first in posted,
    )


def gst_month(first: date, figures: finance.Gst, carried: int) -> schemas.GstMonth:
    return schemas.GstMonth(
        month=f"{first:%Y-%m}",
        label=f"{first:%b %Y}",
        output=rupees(figures.output, paise=True),
        creditNotes=rupees(figures.credit_notes, paise=True),
        input=rupees(figures.input, paise=True),
        blocked=rupees(figures.blocked, paise=True),
        carriedIn=rupees(carried, paise=True),
        payable=rupees(figures.net - carried, paise=True),
        billsWithoutGst=figures.bills_without_gst,
    )


async def gst_position(
    db: AsyncSession, tenant_id: int, today: date, gstin: str | None
) -> schemas.GstPosition:
    """GST for last month (what GSTR-3B pays on the 20th) and this month so far, per GSTIN; a
    company has one GSTIN in Janus."""
    this_start = today.replace(day=1)
    last_start = (this_start - timedelta(days=1)).replace(day=1)
    carried_in, last_figures, this_figures = await finance.gst_recent(db, tenant_id, today)
    last = gst_month(last_start, last_figures, carried_in)
    carried = max(0, -int(Decimal(last.payable) * 100))
    return schemas.GstPosition(
        gstin=gstin, lastMonth=last, thisMonth=gst_month(this_start, this_figures, carried)
    )


async def books_for(db: AsyncSession, tenant_id: int, start: date, end: date) -> schemas.Books:
    kept = await finance.books(db, tenant_id, start, end)
    flow = await finance.flow(db, tenant_id, start, end)
    posted = await finance.payroll_posted(db, tenant_id, start, end)
    touched = {
        date(year, month, 1)
        for year in range(start.year, end.year + 1)
        for month in range(1, 13)
        if start.replace(day=1) <= date(year, month, 1) <= end
    }
    return schemas.Books(
        salariesPosted=rupees(sum(posted.values()), paise=True),
        salariesMonths=sorted(f"{month:%Y-%m}" for month in posted),
        salariesComplete=bool(touched) and touched <= set(posted),
        netSales=rupees(kept.net_sales, paise=True),
        costs=rupees(kept.costs, paise=True),
        profitBeforePayroll=rupees(kept.net_sales - kept.costs, paise=True),
        moneyIn=rupees(flow.collected, paise=True),
        moneyOut=rupees(kept.paid_out, paise=True),
        paidToSuppliers=rupees(kept.paid_suppliers, paise=True),
    )


def intercompany(companies: list[schemas.CompanySummary], trade: dict[int, Trade]) -> None:
    """Marks each company's sales to, and bills from, the other companies shown together, in the
    period and in the same days before, by matching the name on the invoice or bill to a company's
    name as `party_key` matches it. Only companies whose money the person sees take part, so no
    total reveals a company they cannot see. Both periods are matched the same way, so a group
    growth rate compares like with like."""
    names = {party_key(item.name): item for item in companies if int(item.id) in trade}
    for item in companies:
        if int(item.id) not in trade:
            continue
        own = party_key(item.name)

        def ours(amounts: dict[str, int], own: str = own) -> dict[str, int]:
            return {
                name: amount
                for name, amount in amounts.items()
                if party_key(name) in names and party_key(name) != own
            }

        books = trade[int(item.id)]
        sold, bought = ours(books.sales_now), ours(books.bills_now)
        item.intercompany = schemas.Intercompany(
            sales=rupees(sum(sold.values()), paise=True),
            purchases=rupees(sum(bought.values()), paise=True),
            salesBefore=rupees(sum(ours(books.sales_before).values()), paise=True),
            purchasesBefore=rupees(sum(ours(books.bills_before).values()), paise=True),
            partners=sorted({names[party_key(name)].name for name in [*sold, *bought]}),
        )


async def _read_company(
    user_id: int,
    tenant_id: int,
    company: org.Company,
    is_current: bool,
    as_of: date,
    period: schemas.Period,
    *,
    money: bool,
    detail: bool,
    limits: schemas.Thresholds | None,
    own: frozenset[str],
) -> tuple[schemas.CompanySummary, int, Trade | None]:
    """Read one company on its own connection so companies run in parallel.

    Audit records are NOT written here: the caller writes them after all reads finish,
    so the parallel sessions stay read-only and cannot deadlock via FK-check ShareLock waits.
    """
    local_trade: dict[int, Trade] = {}
    async with side_session_factory()() as conn:
        await set_context(conn, user_id=user_id, tenant_id=tenant_id)
        result = await company_summary(
            conn,
            company,
            is_current,
            as_of,
            period,
            user_id=user_id,
            money=money,
            detail=detail,
            trade=local_trade,
            limits=limits,
            own=own,
        )
        hidden = await crm.hidden_for(conn, tenant_id, user_id)
        if "amount" in hidden:
            result = without_deal_value(result)
        if hidden:
            result = with_names_as_read(result, hidden)
    return result, tenant_id, local_trade.get(tenant_id)


def without_deal_value(company: schemas.CompanySummary) -> schemas.CompanySummary:
    """The company with every CRM deal-value figure removed, for a person whose CRM role hides deal
    value there (field-level security). Counts stay; the page says "Hidden for your role".
    Removed before the summary is kept, and the cache is per person, so it never reaches another."""
    out = company.model_copy(deep=True)
    out.dealValueHidden = True
    out.crm.pipelineValue = None
    out.crm.wonValue = None
    for reason in out.crm.lostReasons:
        reason.value = None
    out.period.current.wonValue = None
    out.period.previous.wonValue = None
    if out.sales is not None:
        for ratios in (out.sales.current, out.sales.previous):
            ratios.wonValue = None
            ratios.avgDealSize = None
    for rep in out.reps:
        rep.wonValue = None
    out.wonNotInvoicedValue = None
    return out


def with_names_as_read(
    company: schemas.CompanySummary, hidden: frozenset[str]
) -> schemas.CompanySummary:
    """The company with the names of its CRM lists (quiet leads, follow-ups due) as the CRM shows
    them to this person: a phone or email their role hides, typed into a lead's name or a task's
    subject, reads as hidden. Like `without_deal_value`, before the summary is kept per person."""
    out = company.model_copy(deep=True)
    for lead in out.crm.quietList:
        lead.name = crm.record_text(lead.name, hidden)
        lead.company = lead.company and crm.record_text(lead.company, hidden)
    for item in out.crm.followUpList:
        item.name = crm.record_text(item.name, hidden)
    return out


_summary_locks: dict[str, asyncio.Lock] = {}
_SUMMARY_TTL = 15


def invalidate_summary(user_id: int) -> None:
    """Drop every cached summary for this user so the next read is fresh.

    A committed change to a company already drops every summary that reads it (see cache), so
    this is only for a change that is not audited."""
    cache.drop(users=[user_id])


# Each recently active person, when they last asked, which company they had open and how that
# session signed in, so the warm-up refreshes the summary they will read next (the open company
# is marked in it) with the companies that session reaches.
_warm_users: dict[int, tuple[float, int | None, reach.SignedIn | None]] = {}


def _cache_key(
    user_id: int,
    current_tenant: int | None,
    period_key: str,
    detail: bool,
    only_current: bool,
    shut: frozenset[int],
) -> str:
    # The open company is part of the answer (it is marked current), and so are the companies the
    # session may not reach (auth/reach.py), so both are part of the key.
    left_out = ",".join(str(tenant_id) for tenant_id in sorted(shut))
    return f"summary:{user_id}:{current_tenant}:{period_key}:{detail}:{only_current}:{left_out}"


def _keep(cache_key: str, user_id: int, result: schemas.PortfolioSummary, since: int) -> None:
    tenants = [int(company.id) for company in result.companies]
    cache.put(cache_key, user_id, tenants, result, since, _SUMMARY_TTL)


_WARM_INTERVAL = 60
_WARM_USER_TTL = 300


async def summary(
    db: AsyncSession,
    user_id: int,
    current_tenant: int | None,
    ip: str | None,
    period_key: str = "month",
    today: date | None = None,
    *,
    detail: bool = True,
    as_of: date | None = None,
    only_current: bool = False,
) -> schemas.PortfolioSummary:
    """Every company whose Portfolio this person may see: those they own, and those an Owner shared.

    Each is read on its own connection, in parallel, never across companies. Money is included
    only where the person's role there holds portfolio:finance.

    Results are kept for 15 seconds per person, open company and period so concurrent requests
    coalesce, and dropped as soon as any company in them changes (see cache). A summary for
    another day (`today` or `as_of`, as reports use) is never kept.
    With only_current, only the open company is read: Business Management shows one company and
    should not pay for every other one the person can see.
    """
    if today is not None or as_of is not None:
        return await _summary_uncached(
            db,
            user_id,
            current_tenant,
            ip,
            period_key,
            today,
            detail=detail,
            as_of=as_of,
            only_current=only_current,
        )
    shut = await reach.shut_out(db, user_id)
    if not only_current:
        _warm_users[user_id] = (time.monotonic(), current_tenant, reach.current())
    cache_key = _cache_key(user_id, current_tenant, period_key, detail, only_current, shut)
    cached = cache.get(cache_key, _SUMMARY_TTL, schemas.PortfolioSummary)
    if cached is not None:
        return cached
    lock = _summary_locks.setdefault(cache_key, asyncio.Lock())
    async with lock:
        cached = cache.get(cache_key, _SUMMARY_TTL, schemas.PortfolioSummary)
        if cached is not None:
            return cached
        since = cache.generation()
        result = await _summary_uncached(
            db,
            user_id,
            current_tenant,
            ip,
            period_key,
            today,
            detail=detail,
            as_of=as_of,
            only_current=only_current,
        )
        _keep(cache_key, user_id, result, since)
    if not lock.locked():
        _summary_locks.pop(cache_key, None)
    return result


async def _summary_uncached(
    db: AsyncSession | None,
    user_id: int,
    current_tenant: int | None,
    ip: str | None,
    period_key: str = "month",
    today: date | None = None,
    *,
    detail: bool = True,
    as_of: date | None = None,
    only_current: bool = False,
) -> schemas.PortfolioSummary:
    trade: dict[int, Trade] = {}
    # The period ends on `today` (the digest's week ends on Sunday); what is owed, late or due is
    # as of `as_of`, the day it is read, so the email and the page say the same.
    today = today or today_ist()
    period = period_for(period_key, today)
    as_of = as_of or today_ist()
    # Collect each company's name and the person's role there on a separate session that is
    # closed before the parallel reads, so it cannot hold a transaction lock they wait on.
    resolved: list[tuple[int, org.Company, list[str]]] = []  # (tenant_id, company, permissions)
    names: set[str] = set()
    async with side_session_factory()() as setup:
        await set_context(setup, user_id=user_id, tenant_id=current_tenant)
        limits = (await preferences.read(setup, user_id)).thresholds
        # Business Management inside a sandbox reads that sandbox; the Portfolio never does.
        keep = current_tenant if only_current else None
        readable = await readable_companies(setup, user_id, keep)
        for tenant_id in readable:
            await set_context(setup, user_id=user_id, tenant_id=tenant_id)
            _, role = await org_service.membership(setup, user_id, tenant_id)
            company = await org.company(setup, tenant_id)
            if company is None or "portfolio:read" not in role.permissions:
                continue
            # Every company's name still counts, so trade between them is still recognised.
            names.add(company.name.strip().casefold())
            if not only_current or tenant_id == current_tenant:
                resolved.append((tenant_id, company, list(role.permissions)))
    own = frozenset(names)
    # Read every company's figures in parallel, each on its own DB connection.
    # The parallel sessions are read-only: audit records are written afterwards on a single
    # session to avoid FK-check ShareLock waits that would deadlock against other connections.
    results = await asyncio.gather(
        *(
            _read_company(
                user_id,
                tenant_id,
                company,
                tenant_id == current_tenant,
                as_of,
                period,
                money="portfolio:finance" in perms,
                detail=detail,
                limits=limits,
                own=own,
            )
            for tenant_id, company, perms in resolved
        )
    )
    companies = []
    for (item, tid, trade_item), (_, _, perms) in zip(results, resolved, strict=True):
        # Opening balances become Finance invoices and bills, so only a role that records bills
        # there is offered them (portfolio/history.py).
        item.recordsBills = "billing:manage" in perms
        companies.append(item)
        if trade_item is not None:
            trade[tid] = trade_item
    # Write audit rows on the handler's own session (shared with authenticate()) so the
    # INSERT's FK check on users.id doesn't need a ShareLock on a separate transaction.
    if db is not None and resolved:
        for tid, _, _ in resolved:
            await set_context(db, user_id=user_id, tenant_id=tid)
            record(db, "portfolio.company_read", user_id=user_id, tenant_id=tid, ip=ip)
        await set_context(db, user_id=user_id, tenant_id=current_tenant)
    intercompany(companies, trade)
    return schemas.PortfolioSummary(period=period, companies=companies)


_warm_task: asyncio.Task[None] | None = None


async def _warm_loop() -> None:
    """Periodically re-compute the portfolio summary for recently active users so the next
    request hits the warm cache instead of waiting for 40+ sequential queries."""
    import logging

    log = logging.getLogger("janus")
    while True:
        await asyncio.sleep(_WARM_INTERVAL)
        now = time.monotonic()
        stale = [uid for uid, (ts, _, _) in _warm_users.items() if now - ts > _WARM_USER_TTL]
        for uid in stale:
            _warm_users.pop(uid, None)
        for user_id, (_, tenant, signed) in list(_warm_users.items()):
            shut = frozenset(signed.refused or {}) if signed else frozenset[int]()
            for period_key in ("month",):
                cache_key = _cache_key(user_id, tenant, period_key, True, False, shut)
                if cache.get(cache_key, _SUMMARY_TTL, schemas.PortfolioSummary) is not None:
                    continue
                try:
                    since = cache.generation()
                    with reach.use(signed):
                        result = await _summary_uncached(None, user_id, tenant, None, period_key)
                    _keep(cache_key, user_id, result, since)
                except Exception:
                    log.debug("portfolio warm-up failed for user %s", user_id, exc_info=True)


def start_warm_up() -> None:
    """Start the background warm-up loop. Called once from the app lifespan."""
    global _warm_task
    if _warm_task is None or _warm_task.done():
        _warm_task = asyncio.get_running_loop().create_task(_warm_loop())


def stop_warm_up() -> None:
    """Cancel the background warm-up loop."""
    global _warm_task
    if _warm_task is not None and not _warm_task.done():
        _warm_task.cancel()
        _warm_task = None
