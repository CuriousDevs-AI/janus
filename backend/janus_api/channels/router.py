"""Channel management and template lifecycle API routes."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.auth.service import Actor
from janus_api.channels import template_ops
from janus_api.channels.models import (
    ChannelConnection,
    OutboundMessage,
    SuppressionEntry,
    TemplateParameter,
    TemplateStatusHistory,
    WhatsAppRateCard,
)
from janus_api.channels.outbound import add_suppression, remove_suppression
from janus_api.channels.schemas import (
    ChannelConnectionIn,
    ChannelConnectionOut,
    OutboundMessageOut,
    ParameterIn,
    SuppressionEntryOut,
    SyncResult,
    TemplateAnalytics,
    UnsubscribeIn,
)
from janus_api.channels.unsubscribe import process_unsubscribe
from janus_api.channels.validators import validate_template
from janus_api.channels.variables import VARIABLE_CATALOGUE
from janus_api.core.deps import Db, require
from janus_api.core.errors import ApiError
from janus_api.core.security import cipher, now
from janus_api.crm.template_models import MessageTemplate
from janus_api.org.service import lock_workspace

Admin = Annotated[Actor, Depends(require("channels:manage"))]
Writer = Annotated[Actor, Depends(require("templates:manage"))]
Sender = Annotated[Actor, Depends(require("messages:send_marketing"))]
Reader = Annotated[Actor, Depends(require("leads:read_own"))]

router = APIRouter(prefix="/v1", tags=["channels"])


@router.get("/channels/connections")
async def list_connections(actor: Reader, db: Db) -> list[ChannelConnectionOut]:
    rows = (
        await db.execute(
            select(ChannelConnection).where(
                ChannelConnection.tenant_id == actor.session.tenant_id
            )
        )
    ).scalars().all()
    return [_conn_out(c) for c in rows]


@router.post("/channels/connections", status_code=201)
async def create_connection(
    data: ChannelConnectionIn, actor: Admin, db: Db
) -> ChannelConnectionOut:
    tenant_id = actor.session.tenant_id
    await lock_workspace(db, tenant_id, actor.user.id, "channels:manage")

    conn = ChannelConnection(
        tenant_id=tenant_id,
        channel=data.channel,
        provider=data.provider,
        name=data.name,
        status="active" if data.provider == "sandbox" else "pending",
        waba_id=data.wabaId,
        phone_number_id=data.phoneNumberId,
        display_phone=data.displayPhone,
        verified_name=data.verifiedName,
        connection_mode=data.connectionMode,
        sending_domain=data.sendingDomain,
        sender_email=data.senderEmail,
        sender_name=data.senderName,
        created_by=actor.user.id,
    )

    if data.accessToken:
        conn.business_token_encrypted = cipher().encrypt(
            data.accessToken.encode()
        ).decode()
    if data.appSecret:
        conn.app_secret_encrypted = cipher().encrypt(data.appSecret.encode()).decode()
    if data.smtpConfig:
        import json
        conn.smtp_config_encrypted = cipher().encrypt(
            json.dumps(data.smtpConfig).encode()
        ).decode()

    db.add(conn)
    await db.flush()
    return _conn_out(conn)


@router.post("/channels/templates/{template_id}/submit")
async def submit_template(template_id: int, actor: Writer, db: Db) -> dict:
    t = await template_ops.submit_to_provider(
        db, actor.session.tenant_id, actor.user.id, template_id
    )
    return {"status": t.status, "providerTemplateId": t.provider_template_id}


@router.post("/channels/templates/{template_id}/edit-on-provider")
async def edit_template_on_provider(template_id: int, actor: Writer, db: Db) -> dict:
    t = await template_ops.edit_on_provider(
        db, actor.session.tenant_id, actor.user.id, template_id
    )
    return {"status": t.status}


@router.delete("/channels/templates/{template_id}/provider")
async def delete_template_on_provider(
    template_id: int, actor: Writer, db: Db
) -> dict:
    await template_ops.delete_on_provider(
        db, actor.session.tenant_id, actor.user.id, template_id
    )
    return {"status": "deleted"}


@router.post("/channels/templates/sync")
async def sync_templates(actor: Writer, db: Db) -> SyncResult:
    count = await template_ops.sync_from_provider(
        db, actor.session.tenant_id, actor.user.id
    )
    return SyncResult(updated=count)


@router.get("/channels/templates/{template_id}/parameters")
async def get_parameters(template_id: int, actor: Reader, db: Db) -> list[dict]:
    rows = (
        await db.execute(
            select(TemplateParameter).where(
                TemplateParameter.template_id == template_id,
                TemplateParameter.tenant_id == actor.session.tenant_id,
            ).order_by(TemplateParameter.position)
        )
    ).scalars().all()
    return [
        {
            "id": str(p.id),
            "position": p.position,
            "paramName": p.param_name,
            "crmField": p.crm_field,
            "sampleValue": p.sample_value,
            "fallbackValue": p.fallback_value,
        }
        for p in rows
    ]


@router.put("/channels/templates/{template_id}/parameters")
async def set_parameters(
    template_id: int,
    params: list[ParameterIn],
    actor: Writer,
    db: Db,
) -> list[dict]:
    tenant_id = actor.session.tenant_id
    t = await db.scalar(
        select(MessageTemplate).where(
            MessageTemplate.id == template_id,
            MessageTemplate.tenant_id == tenant_id,
            MessageTemplate.active.is_(True),
        )
    )
    if not t:
        raise ApiError("template_not_found", "Template not found.", 404)

    await db.execute(
        delete(TemplateParameter).where(
            TemplateParameter.template_id == template_id,
            TemplateParameter.tenant_id == tenant_id,
        )
    )
    rows = []
    for p in params:
        row = TemplateParameter(
            template_id=template_id,
            tenant_id=tenant_id,
            position=p.position,
            param_name=p.paramName,
            crm_field=p.crmField,
            sample_value=p.sampleValue,
            fallback_value=p.fallbackValue,
        )
        db.add(row)
        rows.append(row)
    await db.flush()
    return [
        {
            "id": str(r.id),
            "position": r.position,
            "paramName": r.param_name,
            "crmField": r.crm_field,
            "sampleValue": r.sample_value,
            "fallbackValue": r.fallback_value,
        }
        for r in rows
    ]


@router.get("/channels/templates/{template_id}/status-history")
async def get_status_history(template_id: int, actor: Reader, db: Db) -> list[dict]:
    rows = (
        await db.execute(
            select(TemplateStatusHistory).where(
                TemplateStatusHistory.template_id == template_id,
                TemplateStatusHistory.tenant_id == actor.session.tenant_id,
            ).order_by(TemplateStatusHistory.created_at.desc())
        )
    ).scalars().all()
    return [
        {
            "id": str(h.id),
            "oldStatus": h.old_status,
            "newStatus": h.new_status,
            "reason": h.reason,
            "source": h.source,
            "createdAt": h.created_at.isoformat(),
        }
        for h in rows
    ]


@router.get("/channels/templates/{template_id}/analytics")
async def get_template_analytics(
    template_id: int, actor: Reader, db: Db
) -> TemplateAnalytics:
    tenant_id = actor.session.tenant_id
    rows = (
        await db.execute(
            select(OutboundMessage).where(
                OutboundMessage.tenant_id == tenant_id,
                OutboundMessage.template_id == template_id,
            )
        )
    ).scalars().all()
    sent = sum(1 for r in rows if r.status in ("sent", "delivered", "read"))
    delivered = sum(1 for r in rows if r.status in ("delivered", "read"))
    read = sum(1 for r in rows if r.status == "read")
    failed = sum(1 for r in rows if r.status == "failed")
    return TemplateAnalytics(
        sent=sent, delivered=delivered, read=read, failed=failed, total=len(rows)
    )


@router.get("/channels/variables")
async def list_variables(actor: Reader, db: Db) -> list[dict]:
    return VARIABLE_CATALOGUE


@router.get("/channels/suppression")
async def list_suppression(actor: Admin, db: Db) -> list[SuppressionEntryOut]:
    rows = (
        await db.execute(
            select(SuppressionEntry).where(
                SuppressionEntry.tenant_id == actor.session.tenant_id
            ).order_by(SuppressionEntry.created_at.desc())
        )
    ).scalars().all()
    return [
        SuppressionEntryOut(
            id=str(s.id),
            channel=s.channel,
            recipient=s.recipient,
            reason=s.reason,
            source=s.source,
            createdAt=s.created_at.isoformat(),
        )
        for s in rows
    ]


@router.delete("/channels/suppression/{recipient}")
async def delete_suppression(recipient: str, actor: Admin, db: Db) -> dict:
    await remove_suppression(db, actor.session.tenant_id, recipient)
    return {"status": "removed"}


@router.post("/unsubscribe/{token}")
async def one_click_unsubscribe(token: str, db: Db) -> dict:
    await process_unsubscribe(db, token)
    return {"status": "unsubscribed"}


def _conn_out(c: ChannelConnection) -> ChannelConnectionOut:
    return ChannelConnectionOut(
        id=str(c.id),
        channel=c.channel,
        provider=c.provider,
        name=c.name,
        status=c.status,
        wabaId=c.waba_id,
        phoneNumberId=c.phone_number_id,
        displayPhone=c.display_phone,
        verifiedName=c.verified_name,
        connectionMode=c.connection_mode,
        phoneQuality=c.phone_quality,
        messagingLimit=c.messaging_limit,
        sendingDomain=c.sending_domain,
        senderEmail=c.sender_email,
        senderName=c.sender_name,
        spfVerified=c.spf_verified,
        dkimVerified=c.dkim_verified,
        dmarcVerified=c.dmarc_verified,
        webhookVerifiedAt=c.webhook_verified_at.isoformat() if c.webhook_verified_at else None,
        createdAt=c.created_at.isoformat(),
    )
