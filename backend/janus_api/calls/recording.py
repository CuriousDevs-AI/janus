"""Recording in-app browser calls, with the customer's consent.

- The company switches it on in Call Transcription settings (record_browser_calls). Each call
  remembers whether recording was on as it was made (recording_asked).
- Both sides are told. The agent sees "This call will be recorded" before the customer joins; the
  customer's call page shows the notice and they choose: agree, or talk without recording. The
  answer is kept on the call (who: the call's customer; when; which notice text) and in the DPDP
  consent log (purpose "call_recording", source "browser_call"). They can change it by joining
  again; a "no" at any point means nothing is kept.
- The agent's browser records a stereo file (agent's microphone on the left channel, the customer
  on the right) and uploads it once the call ends. It becomes a call activity on the customer (and
  their open lead) and a call_recordings row (source "browser"), which the worker transcribes like
  a telephony recording; the two channels make the speakers known, not guessed.
- Upload limits: 50 MB (as recordings from providers), WebM, Ogg or MP4 audio only, checked by
  the file's first bytes and not only its declared type.
"""

from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth.service import Actor
from janus_api.callintel import intake
from janus_api.callintel.models import CallIntelSettings, CallRecording
from janus_api.calls.models import CustomerCall
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.crm.models import Activity, Contact, Deal, Lead

Consent = Literal["agreed", "declined"]
MAX_BYTES = intake.MAX_BYTES
PROVIDER = "janus_browser"
NOTICE_VERSION = "browser-call-recording-v1"
NOTICE = (
    "{company} records this call so {agent} and their team can go back to what was said and "
    "agreed. The recording and its transcript stay with {company} for that purpose only. You can "
    "say no and still talk: the call will then not be recorded."
)
# The audio types a browser's MediaRecorder makes, and the family each declared type must be.
TYPES = {
    "audio/webm": "webm",
    "video/webm": "webm",
    "audio/ogg": "ogg",
    "application/ogg": "ogg",
    "audio/mp4": "mp4",
    "video/mp4": "mp4",
    "audio/x-m4a": "mp4",
}
STORED_AS = {"webm": "audio/webm", "ogg": "audio/ogg", "mp4": "audio/mp4"}
CLOSED_LEADS = ("converted", "lost", "won")


def notice(company: str, agent: str) -> str:
    return NOTICE.format(company=company or "The company", agent=agent or "your contact")


def recording_state(call: CustomerCall) -> str:
    """off (not asked), asked (no answer yet), agreed or declined."""
    if not call.recording_asked:
        return "off"
    return call.recording_consent or "asked"


async def company_records(db: AsyncSession, tenant_id: int) -> bool:
    on = await db.scalar(
        select(CallIntelSettings.record_browser_calls).where(
            CallIntelSettings.tenant_id == tenant_id
        )
    )
    return bool(on)


async def set_consent(db: AsyncSession, call: CustomerCall, answer: Consent) -> None:
    """The customer's answer on the call page, on the call and in the consent log."""
    if not call.recording_asked or call.recording_consent == answer:
        return
    from janus_api.privacy.consent import record_consent

    call.recording_consent = answer
    call.recording_consent_at = now()
    call.recording_notice_version = NOTICE_VERSION
    contact = await db.scalar(
        select(Contact).where(Contact.tenant_id == call.tenant_id, Contact.id == call.contact_id)
    )
    if contact is not None:
        await record_consent(
            db,
            contact,
            "call_recording",
            "granted" if answer == "agreed" else "withdrawn",
            "browser_call",
            note=f"Browser call {call.id}: "
            + ("agreed on the call page" if answer == "agreed" else "declined on the call page"),
            version=NOTICE_VERSION,
        )
    await db.flush()


def audio_kind(data: bytes, declared: str) -> str:
    """The stored type of an uploaded recording, or ApiError when it is not audio we take."""
    base = declared.split(";")[0].strip().lower()
    family = TYPES.get(base)
    if family is None:
        raise ApiError("unsupported_audio", "Upload the call as WebM, Ogg or MP4 audio.", 415)
    found = (
        "webm"
        if data[:4] == b"\x1aE\xdf\xa3"
        else "ogg"
        if data[:4] == b"OggS"
        else "mp4"
        if data[4:8] == b"ftyp"
        else None
    )
    if found != family:
        raise ApiError("unsupported_audio", "This file is not the audio it says it is.", 415)
    return STORED_AS[family]


async def _lead_for(db: AsyncSession, tenant_id: int, contact_id: int) -> Lead | None:
    """The customer's open lead (newest), else their newest lead."""
    query = select(Lead).where(Lead.tenant_id == tenant_id, Lead.contact_id == contact_id)
    lead = await db.scalar(
        query.where(Lead.stage.not_in(CLOSED_LEADS)).order_by(Lead.id.desc()).limit(1)
    )
    return lead or await db.scalar(query.order_by(Lead.id.desc()).limit(1))


def _length(seconds: int | None) -> str:
    if not seconds:
        return ""
    minutes, rest = divmod(seconds, 60)
    return f"{minutes}m {rest:02d}s" if minutes else f"{rest}s"


async def save_upload(
    db: AsyncSession,
    actor: Actor,
    call: CustomerCall,
    data: bytes,
    declared: str,
    ip: str,
) -> dict[str, Any]:
    """Keeps the agent's recording of their own browser call and files it for transcription.
    `call` is the agent's own call, locked (service._own_call)."""
    tenant_id = actor.session.tenant_id
    if call.method != "browser":
        raise ApiError("not_browser_call", "Only browser calls are recorded in Janus.", 409)
    if not call.recording_asked or not await company_records(db, tenant_id):
        raise ApiError("recording_off", "Your company does not record browser calls.", 409)
    if call.recording_consent != "agreed":
        raise ApiError(
            "no_recording_consent",
            "Not recorded: the customer did not agree to this call being recorded.",
            409,
        )
    if call.recording_id is not None:
        raise ApiError("already_recorded", "This call's recording is already saved.", 409)
    if call.started_at is None:
        raise ApiError("call_not_started", "The customer never joined this call.", 409)
    if not data:
        raise ApiError("empty_recording", "The recording is empty.", 422)
    if len(data) > MAX_BYTES:
        raise ApiError("payload_too_large", "The recording is larger than 50 MB.", 413)
    mime = audio_kind(data, declared)
    if call.status in ("ringing", "live"):
        # The agent's tab closed mid-call: the call ends here, and what was recorded is kept.
        from janus_api.calls.service import finish

        await finish(db, call)

    lead = await _lead_for(db, tenant_id, call.contact_id)
    deal_id = None
    if lead is not None:
        deal_id = await db.scalar(
            select(Deal.id)
            .where(Deal.tenant_id == tenant_id, Deal.lead_id == lead.id)
            .order_by(Deal.id.desc())
            .limit(1)
        )
    took = _length(call.duration_seconds)
    agreed_at = call.recording_consent_at
    when = f" (agreed on the call page at {agreed_at.isoformat()[:16]} UTC)" if agreed_at else ""
    activity = Activity(
        tenant_id=tenant_id,
        kind="call",
        subject=f"Browser call{f' ({took})' if took else ''}",
        description=(
            f"Call in the browser from Janus, recorded with the customer's consent{when}."
        ),
        lead_id=lead.id if lead else None,
        deal_id=deal_id,
        contact_id=call.contact_id,
        crm_id=lead.crm_id if lead else None,
        owner_id=(lead.owner_id if lead else None) or actor.user.id,
        assigned_to=actor.user.id,
        created_by=actor.user.id,
        completed_by=actor.user.id,
        completed_at=call.ended_at or now(),
        outcome=call.outcome or "connected",
        duration_seconds=call.duration_seconds,
        source="manual",
    )
    db.add(activity)
    await db.flush()
    key = f"calls/{tenant_id}/browser-{call.id}"
    await blobstore.put(key, data)
    row = CallRecording(
        tenant_id=tenant_id,
        activity_id=activity.id,
        contact_id=call.contact_id,
        lead_id=lead.id if lead else None,
        deal_id=deal_id,
        agent_id=actor.user.id,
        provider=PROVIDER,
        source="browser",
        direction=call.direction,
        answered=True,
        call_seconds=call.duration_seconds,
        status="waiting",
        storage_key=key,
        mime_type=mime,
        size_bytes=len(data),
    )
    db.add(row)
    await db.flush()
    call.recording_id = row.id
    record(
        db,
        "calls.browser_recording_saved",
        user_id=actor.user.id,
        tenant_id=tenant_id,
        ip=ip,
        details={"call_id": call.id, "recording_id": row.id, "bytes": len(data)},
    )
    await db.flush()
    return {"recordingId": str(row.id), "activityId": str(activity.id), "status": row.status}
