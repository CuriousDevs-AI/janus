"""Transcribe older calls: telephony call activities logged before call transcription existed (or
while their recording was never filed) are filed for the worker, as a new call would be.

- Which activities: call activities a telephony plugin logged (plugins/calls.py, source key
  "call:<provider>:…"), in the chosen India-time date range (at most 90 days back), that have no
  call_recordings row yet. The unique (tenant, activity) index means a call is never filed twice,
  even when two admins press the button at once.
- The recording: from the call's own webhook event when Janus still has it (the link, direction,
  whether it was answered, how long, the plugin connection whose sign-in fetches it); else the
  "Recording: <link>" line the activity was written with; else the lead's recording link, only
  when that lead has no other telephony call (so a link is never given to the wrong call).
- The company's rules apply as for new calls (which calls, minimum seconds): calls the settings
  would skip, and calls whose provider gives only a file name, are counted but not filed.
- Only while transcription is switched on; filed as "waiting", so the worker takes them in turn
  and the monthly AI budget stops them as it stops new calls.
"""

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.ai.models import AIUsage
from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.callintel import speech, summary
from janus_api.callintel.jobs import wanted
from janus_api.callintel.models import CallIntelSettings, CallRecording
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm.models import Activity, Lead
from janus_api.org.service import lock_workspace
from janus_api.plugins.calls import PROVIDER_NAMES
from janus_api.sources.models import RawEvent

IST = ZoneInfo("Asia/Kolkata")
MAX_DAYS_BACK = 90
MAX_CALLS = 2000


class RangeIn(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    start: date = Field(alias="from")
    end: date = Field(alias="to")


@dataclass
class Found:
    activity: Activity
    provider: str
    url: str | None
    ref: str | None
    direction: str | None
    answered: bool | None
    seconds: int | None
    plugin_connection_id: int | None


def _window(start: date, end: date) -> tuple[datetime, datetime]:
    today = now().astimezone(IST).date()
    if end < start:
        raise ApiError("bad_range", "The start date is after the end date.", 422)
    if end > today:
        raise ApiError("bad_range", "The end date is in the future.", 422)
    if start < today - timedelta(days=MAX_DAYS_BACK):
        raise ApiError(
            "bad_range", f"Older calls can be transcribed up to {MAX_DAYS_BACK} days back.", 422
        )
    return (
        datetime.combine(start, time.min, IST),
        datetime.combine(end + timedelta(days=1), time.min, IST),
    )


def _from_text(description: str) -> tuple[str | None, str | None]:
    """The link (or the provider's file name) the activity was written with (plugins/calls._log)."""
    for line in (description or "").splitlines():
        if line.startswith("Recording: https://"):
            return line.removeprefix("Recording: ").strip() or None, None
        if line.startswith("Recording file at ") and ": " in line:
            return None, line.split(": ", 1)[1].strip()[:500] or None
    return None, None


async def _find(
    db: AsyncSession, tenant_id: int, start: datetime, end: datetime
) -> tuple[list[Found], bool]:
    filed = select(CallRecording.id).where(
        CallRecording.tenant_id == tenant_id, CallRecording.activity_id == Activity.id
    )
    acts = list(
        (
            await db.scalars(
                select(Activity)
                .where(
                    Activity.tenant_id == tenant_id,
                    Activity.kind == "call",
                    Activity.deleted_at.is_(None),
                    Activity.source_key.like("call:%"),
                    Activity.created_at >= start,
                    Activity.created_at < end,
                    ~filed.exists(),
                )
                .order_by(Activity.created_at, Activity.id)
                .limit(MAX_CALLS + 1)
            )
        ).all()
    )
    too_many = len(acts) > MAX_CALLS
    acts = acts[:MAX_CALLS]
    if not acts:
        return [], False
    # The webhook events these calls came from, by provider and the hash of the provider's call id.
    events: dict[tuple[str, str], RawEvent] = {}
    raw = await db.scalars(
        select(RawEvent).where(
            RawEvent.tenant_id == tenant_id,
            RawEvent.preset.in_(list(PROVIDER_NAMES)),
            RawEvent.received_day >= (start - timedelta(days=1)).date(),
            RawEvent.received_day <= (end + timedelta(days=1)).date(),
            RawEvent.payload.has_key("call"),
        )
    )
    for event in raw.all():
        call = event.payload.get("call")
        if isinstance(call, dict) and call.get("call_id"):
            digest = hashlib.sha256(str(call["call_id"]).encode()).hexdigest()[:40]
            events.setdefault((event.preset, digest), event)
    # Leads whose single telephony call can take the lead's own recording link.
    lead_ids = {a.lead_id for a in acts if a.lead_id}
    leads: dict[int, Lead] = {}
    calls_on: dict[int, int] = {}
    if lead_ids:
        leads = {
            lead.id: lead
            for lead in (
                await db.scalars(
                    select(Lead).where(Lead.tenant_id == tenant_id, Lead.id.in_(lead_ids))
                )
            ).all()
        }
        calls_on = {
            int(lead): int(count)
            for lead, count in (
                await db.execute(
                    select(Activity.lead_id, func.count())
                    .where(
                        Activity.tenant_id == tenant_id,
                        Activity.lead_id.in_(lead_ids),
                        Activity.kind == "call",
                        Activity.source_key.like("call:%"),
                    )
                    .group_by(Activity.lead_id)
                )
            ).all()
        }
    found: list[Found] = []
    for act in acts:
        parts = (act.source_key or "").split(":")
        provider = parts[1] if len(parts) > 2 else ""
        selected_event = events.get((provider, parts[2])) if len(parts) > 2 else None
        call_data = selected_event.payload.get("call") if selected_event else None
        if not isinstance(call_data, dict):
            call_data = {}
        url = str(call_data.get("recording_url") or "") or None
        ref = str(call_data.get("recording_ref") or "")[:500] or None
        if not url and not ref:
            url, ref = _from_text(act.description)
        lead = leads.get(act.lead_id or 0)
        if not url and not ref and lead is not None and calls_on.get(lead.id) == 1:
            url = lead.recording_url if (lead.recording_url or "").startswith("https://") else None
            ref = None if url else (lead.recording_reference or "")[:500] or None
        if not url and not ref:
            continue
        missed = act.subject.startswith("Call back:")
        direction = str(call_data.get("direction") or "") or (
            "outbound" if act.subject.startswith("Outgoing") else "inbound"
        )
        given = call_data.get("answered")
        answered = (
            given if isinstance(given, bool) else False if missed else act.outcome == "connected"
        )
        duration = call_data.get("duration")
        found.append(
            Found(
                activity=act,
                provider=provider,
                url=url,
                ref=ref,
                direction=direction,
                answered=answered,
                seconds=duration if isinstance(duration, int) else act.duration_seconds,
                plugin_connection_id=(
                    selected_event.plugin_connection_id if selected_event else None
                ),
            )
        )
    return found, too_many


def _sort(settings: CallIntelSettings | None, found: list[Found]) -> tuple[list[Found], int, int]:
    """(calls to file, calls with only a file name, calls the settings skip)."""
    queue, no_link, skipped = [], 0, 0
    for item in found:
        if not item.url:
            no_link += 1
            continue
        probe = CallRecording(answered=item.answered, call_seconds=item.seconds)
        if settings is not None and settings.enabled and wanted(settings, probe) is not None:
            skipped += 1
            continue
        queue.append(item)
    return queue, no_link, skipped


async def _spent(db: AsyncSession) -> Decimal:
    from janus_api.knowledge.service import month_start

    return Decimal(
        await db.scalar(
            select(func.coalesce(func.sum(AIUsage.cost_usd), 0)).where(
                AIUsage.feature.in_(summary.FEATURES), AIUsage.created_at >= month_start()
            )
        )
        or 0
    )


async def preview(db: AsyncSession, actor: Actor, data: RangeIn) -> dict[str, Any]:
    tenant_id = actor.session.tenant_id
    start, end = _window(data.start, data.end)
    settings = await db.scalar(
        select(CallIntelSettings).where(CallIntelSettings.tenant_id == tenant_id)
    )
    found, too_many = await _find(db, tenant_id, start, end)
    queue, no_link, skipped = _sort(settings, found)
    choice, why = await speech.speech_choice(db)
    known = [q.seconds for q in queue if q.seconds]
    return {
        "from": data.start.isoformat(),
        "to": data.end.isoformat(),
        "enabled": bool(settings and settings.enabled),
        "speechReady": choice is not None,
        "speechMessage": why,
        "withRecording": len(found),
        "toQueue": len(queue),
        "noLink": no_link,
        "skippedBySettings": skipped,
        "audioMinutes": round(sum(known) / 60),
        "unknownLength": len(queue) - len(known),
        "tooMany": too_many,
        "maxCalls": MAX_CALLS,
        "monthlyBudgetUsd": str(summary.monthly_usd()),
        "spentThisMonthUsd": f"{await _spent(db):.2f}",
    }


async def run(db: AsyncSession, actor: Actor, data: RangeIn, ip: str) -> dict[str, Any]:
    tenant_id = actor.session.tenant_id
    start, end = _window(data.start, data.end)
    await lock_workspace(db, tenant_id, actor.user.id, "settings:manage")
    settings = await db.scalar(
        select(CallIntelSettings).where(CallIntelSettings.tenant_id == tenant_id)
    )
    if settings is None or not settings.enabled:
        raise ApiError(
            "transcription_off", "Switch call transcription on and save before this.", 409
        )
    found, _ = await _find(db, tenant_id, start, end)
    queue, no_link, skipped = _sort(settings, found)
    queued = 0
    for item in queue:
        act = item.activity
        made = await db.execute(
            insert(CallRecording)
            .values(
                tenant_id=tenant_id,
                activity_id=act.id,
                contact_id=act.contact_id,
                lead_id=act.lead_id,
                deal_id=act.deal_id,
                agent_id=act.completed_by,
                plugin_connection_id=item.plugin_connection_id,
                provider=item.provider,
                source="telephony",
                direction=item.direction,
                answered=item.answered,
                call_seconds=item.seconds,
                source_url=item.url,
                source_ref=item.ref,
                status="waiting",
            )
            .on_conflict_do_nothing(index_elements=["tenant_id", "activity_id"])
            .returning(CallRecording.id)
        )
        queued += 1 if made.scalar_one_or_none() is not None else 0
    record(
        db,
        "calls.older_calls_queued",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={
            "from": data.start.isoformat(),
            "to": data.end.isoformat(),
            "queued": queued,
            "no_link": no_link,
            "skipped": skipped,
        },
    )
    await db.flush()
    out = await preview(db, actor, data)
    out["queued"] = queued
    return out
