"""AI agents: list, create, edit, switch on and off, and their run log.

An agent is a workflow whose single step is "AI decides the next step" (`ai_decide`) with an
`agent` block in its config (daily budget, actions per run). It is stored, versioned, started,
run, approved and paused exactly as any workflow (business/engine.py), so there is one runner and
one approvals queue. These routes give the Agents page a form in its own words, and the figures it
lists: status, last run, runs today, approvals waiting and cost.

Setting agents up needs `agents:manage` (as the AI Agents menu). The person who switches an agent
on becomes the person its runs act as, with their permissions and reach, and must be able to do
every action it is allowed, as when publishing a workflow.
"""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.business import automation_routes as flows
from janus_api.business import engine, schemas, service, workflow_ai
from janus_api.business.models import AutomationExecution, AutomationWorkflow
from janus_api.core.deps import Db, request_ip, require
from janus_api.core.errors import ApiError

router = APIRouter(tags=["AI agents"])  # Included under /v1 by business/router.py.
AgentManagers = Annotated[Actor, Depends(require("agents:manage"))]
Mode = Literal["allow", "approval", "off"]


class AgentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    goal: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    trigger: dict[str, Any]
    tools: dict[str, Mode] = Field(default_factory=dict)
    budgetCalls: int = Field(default=50, ge=1, le=1000)
    budgetTokens: int = Field(default=200_000, ge=1000, le=5_000_000)
    maxActions: int = Field(default=3, ge=1, le=5)
    # Switch it on now (publish); otherwise it is saved and stays off.
    on: bool = True


class AgentOut(BaseModel):
    id: str
    name: str
    goal: str
    trigger: dict[str, Any]
    tools: dict[str, str]
    budgetCalls: int
    budgetTokens: int
    maxActions: int
    status: str
    liveVersion: int | None
    draftChanged: bool
    problems: list[str]
    warnings: list[str]
    runAs: dict[str, str] | None
    pausedReason: str | None
    lastRunAt: datetime | None = None
    lastStatus: str | None = None
    runsToday: int = 0
    approvalsWaiting: int = 0
    callsToday: int = 0
    tokensToday: int = 0
    costMonthUsd: str = "0"


def _step(data: AgentIn) -> dict[str, Any]:
    tools = {name: data.tools.get(name, "off") for name in workflow_ai.TOOLS}
    return {
        "id": "agent",
        "action": "ai_decide",
        "module": "business",
        "title": "AI decides the next step",
        "config": {
            "instructions": data.goal,
            "tools": tools,
            "agent": {
                "budgetCalls": data.budgetCalls,
                "budgetTokens": data.budgetTokens,
                "maxActions": data.maxActions,
            },
        },
    }


async def _outs(db: Db, actor: Actor, items: list[AutomationWorkflow]) -> list[AgentOut]:
    shaped = await flows.workflows_out(db, items)
    figures = await workflow_ai.agent_figures(
        db, actor.session.tenant_id, [item.id for item in items]
    )
    out = []
    for item, flow in zip(items, shaped, strict=True):
        config = engine._config((item.actions or [{}])[0])
        budget = workflow_ai.agent_of(config) or dict(workflow_ai.AGENT_DEFAULTS)
        out.append(
            AgentOut(
                id=flow.id,
                name=flow.name,
                goal=str(config.get("instructions") or ""),
                trigger=flow.trigger,
                tools=workflow_ai.modes_of(config),
                budgetCalls=budget["budgetCalls"],
                budgetTokens=budget["budgetTokens"],
                maxActions=budget["maxActions"],
                status=flow.status,
                liveVersion=flow.liveVersion,
                draftChanged=flow.draftChanged,
                problems=flow.problems,
                warnings=flow.warnings,
                runAs=flow.runAs,
                pausedReason=flow.pausedReason,
                **figures.get(item.id, {}),
            )
        )
    return out


async def _agent(db: Db, actor: Actor, agent_id: int, *, lock: bool = False) -> AutomationWorkflow:
    item = await flows._workflow(db, actor, agent_id, lock=lock)
    if not workflow_ai.is_agent(item.actions or []):
        raise ApiError("not_found", "Agent not found.", 404)
    return item


async def _workspace_for(db: Db, actor: Actor, trigger: dict[str, Any]) -> int | None:
    """An agent lives in its trigger's workspace (CRM & Sales for lead and deal triggers)."""
    module = str(engine.TRIGGERS.get(str(trigger.get("type") or ""), {}).get("module") or "")
    if not module:
        return None
    kinds = await flows._workspace_kinds(db, actor.session.tenant_id)
    found = next((wid for wid, kind in kinds.items() if kind == module), None)
    await service.ensure_workspace_access(db, actor.session.tenant_id, actor.user.id, found)
    return found


async def _name_free(db: Db, actor: Actor, name: str, own: int | None = None) -> None:
    query = select(AutomationWorkflow.id).where(
        AutomationWorkflow.tenant_id == actor.session.tenant_id,
        AutomationWorkflow.name == name,
    )
    if own is not None:
        query = query.where(AutomationWorkflow.id != own)
    if await db.scalar(query) is not None:
        raise ApiError(
            "name_taken", "An agent or workflow already has that name. Choose another.", 409
        )


async def _switch_on(db: Db, actor: Actor, item: AutomationWorkflow, ip: str | None) -> None:
    """Publish the agent as it is now; its runs act as the person switching it on."""
    await flows._publish(db, actor, item, "Agent saved and switched on", ip)


@router.get("/business/agents", response_model=list[AgentOut])
async def list_agents(actor: AgentManagers, db: Db) -> list[AgentOut]:
    """The company's own agents (built-in scheduled agents are listed by the page itself)."""
    items = [
        item
        for item in (
            await db.scalars(
                select(AutomationWorkflow)
                .where(
                    AutomationWorkflow.tenant_id == actor.session.tenant_id,
                    await flows._visible(db, actor),
                    AutomationWorkflow.status != "archived",
                )
                .order_by(AutomationWorkflow.id)
            )
        ).all()
        if workflow_ai.is_agent(item.actions or [])
    ]
    return await _outs(db, actor, items)


@router.post("/business/agents", response_model=AgentOut, status_code=201)
async def create_agent(data: AgentIn, actor: AgentManagers, db: Db, request: Request) -> AgentOut:
    await _name_free(db, actor, data.name)
    item = AutomationWorkflow(
        tenant_id=actor.session.tenant_id,
        workspace_id=await _workspace_for(db, actor, data.trigger),
        name=data.name,
        description="AI agent",
        trigger=data.trigger,
        actions=[_step(data)],
        requires_approval=False,
        created_by=actor.user.id,
        owner_id=actor.user.id,
        status="draft",
    )
    db.add(item)
    await db.flush()
    record(
        db,
        "business.agent_created",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id, "on": data.on},
    )
    if data.on:
        await _switch_on(db, actor, item, request_ip(request))
    await db.flush()
    await db.refresh(item)
    return (await _outs(db, actor, [item]))[0]


@router.get("/business/agents/{agent_id}", response_model=AgentOut)
async def agent_detail(agent_id: int, actor: AgentManagers, db: Db) -> AgentOut:
    return (await _outs(db, actor, [await _agent(db, actor, agent_id)]))[0]


@router.put("/business/agents/{agent_id}", response_model=AgentOut)
async def update_agent(
    agent_id: int, data: AgentIn, actor: AgentManagers, db: Db, request: Request
) -> AgentOut:
    """Save the agent; when `on`, publish it as the next version (runs act as you)."""
    item = await _agent(db, actor, agent_id, lock=True)
    await _name_free(db, actor, data.name, item.id)
    item.name = data.name
    item.trigger = data.trigger
    item.actions = [_step(data)]
    item.workspace_id = await _workspace_for(db, actor, data.trigger)
    record(
        db,
        "business.agent_saved",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id, "on": data.on},
    )
    if data.on:
        await _switch_on(db, actor, item, request_ip(request))
    elif item.status == "active":
        item.status = "paused"
        item.paused_reason = None
    await db.flush()
    await db.refresh(item)
    return (await _outs(db, actor, [item]))[0]


@router.post("/business/agents/{agent_id}/off", response_model=AgentOut)
async def switch_agent_off(
    agent_id: int, actor: AgentManagers, db: Db, request: Request
) -> AgentOut:
    """Stop starting new runs; a run already going finishes."""
    item = await _agent(db, actor, agent_id, lock=True)
    item.status, item.paused_reason = "paused", None
    record(
        db,
        "business.automation_switched",
        tenant_id=actor.session.tenant_id,
        user_id=actor.user.id,
        ip=request_ip(request),
        details={"workflow_id": item.id, "status": "paused"},
    )
    await db.flush()
    await db.refresh(item)
    return (await _outs(db, actor, [item]))[0]


@router.post("/business/agents/{agent_id}/on", response_model=AgentOut)
async def switch_agent_on(
    agent_id: int, actor: AgentManagers, db: Db, request: Request
) -> AgentOut:
    item = await _agent(db, actor, agent_id, lock=True)
    await _switch_on(db, actor, item, request_ip(request))
    await db.flush()
    await db.refresh(item)
    return (await _outs(db, actor, [item]))[0]


@router.get("/business/agents/{agent_id}/runs", response_model=list[schemas.ExecutionOut])
async def agent_runs(
    agent_id: int, actor: AgentManagers, db: Db, before: int | None = None
) -> list[schemas.ExecutionOut]:
    """The agent's latest runs, newest first: each tool call, its input, result and approval."""
    item = await _agent(db, actor, agent_id)
    query = select(AutomationExecution).where(
        AutomationExecution.tenant_id == actor.session.tenant_id,
        AutomationExecution.workflow_id == item.id,
        AutomationExecution.status.not_in(flows.NOT_RUNS),
    )
    if before is not None:
        query = query.where(AutomationExecution.id < before)
    rows = (await db.scalars(query.order_by(AutomationExecution.id.desc()).limit(50))).all()
    return [flows.execution_out(row) for row in rows]
