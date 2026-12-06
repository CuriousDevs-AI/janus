"""The worker's "calls" lane: each new recording fetched, transcribed and summarised, and audio
removed once a company stops keeping it.

process_once claims one recording (claim_call_recording, migration 0440) and takes it as far as
it can, saving where it stands after each step so the call shows it: fetching → transcribing →
summarizing → done. What stops it is said plainly on the call:

- off: the company has transcription switched off (nothing is downloaded);
- skipped: not a call the settings ask for (not connected, or shorter than N seconds);
- no_link: the provider gives no link (MyOperator); unreachable: the link does not open;
- no_ai_key: the audio is kept and playable, but there is no key with speech-to-text;
- failed: with the reason, after up to MAX_ATTEMPTS tries for anything that may pass (a busy
  provider, a rate limit).

A summary that cannot be written (no chat key, budget, provider error) does not fail the call: the
transcript and insights are kept and the reason is shown.
"""

import json
import logging
import time
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.callintel import insights, intake, speech, summary
from janus_api.callintel.models import CallIntelSettings, CallRecording
from janus_api.core import blobstore
from janus_api.core.errors import ApiError
from janus_api.core.security import now
from janus_api.core.tenancy import set_context

log = logging.getLogger("janus")
MAX_ATTEMPTS = 4
IST = ZoneInfo("Asia/Kolkata")
PURGE_EVERY = 600.0
_next_purge = 0.0
RETRYABLE = {"ai_rate_limited", "ai_busy", "ai_timeout", "ai_unreachable"}
BROWSER_CHANNELS = {"S1": "agent", "S2": "customer"}


def _event(**fields: object) -> None:
    log.info(json.dumps({"event": "call_recording", **fields}))


def wanted(settings: CallIntelSettings | None, row: CallRecording) -> tuple[str, str] | None:
    """(status, reason) when this call is not to be transcribed; None when it is."""
    if settings is None or not settings.enabled:
        return "off", "Call transcription is switched off for your company."
    if settings.which_calls == "connected":
        if row.answered is False:
            return "skipped", "Not transcribed: the call was not connected."
        if row.call_seconds is not None and row.call_seconds < settings.min_seconds:
            return "skipped", (
                f"Not transcribed: shorter than {settings.min_seconds} seconds "
                "(see call transcription settings)."
            )
    return None


def prompt_for(settings: CallIntelSettings) -> str:
    """A hint for the speech model: the call's kind, and the company's tracker words so they are
    spelt as the company writes them."""
    words = [str(p) for t in settings.trackers or [] for p in t.get("phrases") or []][:40]
    hint = "Sales call in India in Hindi, Hinglish or English."
    return (hint + " Words: " + ", ".join(words))[:800] if words else hint


async def _save(
    factory: async_sessionmaker[AsyncSession], tenant_id: int, row_id: int, **values: object
) -> None:
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        row = await db.get(CallRecording, row_id)
        if row is None:
            return
        for name, value in values.items():
            setattr(row, name, value)
        row.updated_at = now()


async def _finish(
    factory: async_sessionmaker[AsyncSession],
    tenant_id: int,
    row_id: int,
    status: str,
    reason: str | None,
    **values: object,
) -> None:
    await _save(
        factory,
        tenant_id,
        row_id,
        status=status,
        reason=reason,
        claimed_at=None,
        finished_at=now(),
        **values,
    )
    _event(recording=row_id, status=status)


async def _again(
    factory: async_sessionmaker[AsyncSession],
    tenant_id: int,
    row_id: int,
    attempts: int,
    reason: str,
) -> None:
    """Tried again later with a growing wait, or failed after MAX_ATTEMPTS."""
    if attempts >= MAX_ATTEMPTS:
        await _finish(
            factory, tenant_id, row_id, "failed", f"{reason} Gave up after {attempts} tries."
        )
        return
    wait = timedelta(minutes=min(60, 2 * 3 ** (attempts - 1)))
    await _save(
        factory,
        tenant_id,
        row_id,
        reason=f"{reason} Trying again shortly.",
        claimed_at=None,
        available_at=now() + wait,
    )


async def process_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_call_recording()"))).first()
    if claim is None:
        return False
    tenant_id, row_id, attempts = int(claim.tenant_id), int(claim.id), int(claim.attempts)
    try:
        await process(factory, tenant_id, row_id, attempts)
    except Exception as error:  # Never leave a call half-way without a word.
        log.error(
            json.dumps(
                {
                    "event": "call_recording_crashed",
                    "recording": row_id,
                    "exception_type": type(error).__name__,
                }
            )
        )
        await _again(factory, tenant_id, row_id, attempts, "Something went wrong in Janus.")
    return True


async def process(
    factory: async_sessionmaker[AsyncSession], tenant_id: int, row_id: int, attempts: int
) -> None:
    language: str | None = None
    hint, summary_language, trackers = "", "en", []
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        row = await db.get(CallRecording, row_id)
        if row is None:
            return
        settings = await db.scalar(
            select(CallIntelSettings).where(CallIntelSettings.tenant_id == tenant_id)
        )
        skip = wanted(settings, row)
        auth, headers = await intake.provider_auth(db, row)
        storage_key, mime = row.storage_key, row.mime_type or "audio/mpeg"
        source_url = row.source_url
        provider = row.provider
        browser = row.source == "browser"
        choice, no_speech = await speech.speech_choice(db)
        if settings is not None:
            language = None if settings.language == "auto" else settings.language
            hint = prompt_for(settings)
            summary_language = settings.summary_language
            trackers = list(settings.trackers or [])
    if skip is not None:
        await _finish(factory, tenant_id, row_id, *skip)
        return
    assert settings is not None

    # 1. The audio, once.
    if storage_key is None:
        if not source_url:
            await _finish(factory, tenant_id, row_id, "no_link", "The provider gave no link.")
            return
        await _save(factory, tenant_id, row_id, status="fetching", reason=None)
        try:
            got = await intake.fetch(source_url, provider, auth, headers)
        except intake.FetchError as error:
            if error.retry:
                await _again(factory, tenant_id, row_id, attempts, error.reason)
            else:
                await _finish(factory, tenant_id, row_id, error.status, error.reason)
            return
        storage_key = f"calls/{tenant_id}/{row_id}"
        await blobstore.put(storage_key, got.data)
        mime = got.mime
        await _save(
            factory,
            tenant_id,
            row_id,
            storage_key=storage_key,
            mime_type=mime,
            size_bytes=len(got.data),
        )
    if choice is None:
        await _finish(factory, tenant_id, row_id, "no_ai_key", no_speech)
        return

    # 2. The words.
    await _save(factory, tenant_id, row_id, status="transcribing", reason=None)
    try:
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=tenant_id)
            await summary.check_budget(db)
        audio = await blobstore.get(storage_key)
        heard = await speech.hear(choice, audio, mime, language, hint)
    except ApiError as error:
        if error.code in RETRYABLE:
            await _again(factory, tenant_id, row_id, attempts, error.message)
        else:
            await _finish(factory, tenant_id, row_id, "failed", error.message[:300])
        return
    except FileNotFoundError:
        await _finish(factory, tenant_id, row_id, "failed", "The stored audio is missing.")
        return
    segments = heard.segments
    # A Janus browser call is recorded with the agent on the left channel and the customer on the
    # right (components/calls/customer-call.tsx), so who spoke is known, not guessed.
    known = browser and heard.method == "channels"
    if known:
        for seg in segments:
            seg["speaker"] = BROWSER_CHANNELS.get(str(seg.get("speaker")))
    await _save(
        factory,
        tenant_id,
        row_id,
        status="summarizing",
        segments=segments,
        language=heard.language,
        channels=heard.channels,
        audio_seconds=round(heard.seconds) if heard.seconds else None,
        stt_provider=choice.credential.provider,
        stt_model=choice.model,
        speaker_method="channels" if heard.method == "channels" else "none",
    )

    # 3. The summary and who spoke (by the chat model), then the insights (by rules).
    written: dict[str, object] | None = None
    method = "none"
    note: str | None = None
    if segments:
        today = datetime.now(UTC).astimezone(IST).date()
        try:
            async with factory() as db, db.begin():
                await set_context(db, tenant_id=tenant_id)
                written, method = await summary.write(
                    db, segments, language=summary_language, today=today
                )
            method = "channels" if known else method
        except ApiError as error:
            if error.code in RETRYABLE and attempts < MAX_ATTEMPTS:
                await _again(factory, tenant_id, row_id, attempts, error.message)
                return
            note = "Transcribed. The summary could not be written: " + error.message
            # Two channels stay "Speaker 1" and "Speaker 2"; who is the agent is not known (except
            # on a browser call, where the channels say it).
            method = "channels" if known else "none"
    else:
        note = "Transcribed: no speech was heard in this recording."
        method = "channels" if known else method
    measured = insights.measure(segments, trackers)
    await _finish(
        factory,
        tenant_id,
        row_id,
        "done",
        note[:300] if note else None,
        segments=segments,
        summary=written,
        insights=measured,
        speaker_method=method,
    )


async def retention_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    """Every ten minutes, the audio past what each company keeps is removed."""
    global _next_purge
    if time.monotonic() < _next_purge:
        return False
    _next_purge = time.monotonic() + PURGE_EVERY
    await purge_audio(factory)
    return False  # Never busy: a sweep, not a queue.


async def purge_audio(factory: async_sessionmaker[AsyncSession]) -> int:
    """Removes audio past what each company keeps; the transcript and summary stay."""
    removed = 0
    async with factory() as db, db.begin():
        due = (await db.execute(text("SELECT * FROM public.due_call_audio_purges(50)"))).all()
    for item in due:
        async with factory() as db, db.begin():
            await set_context(db, tenant_id=int(item.tenant_id))
            row = await db.get(CallRecording, int(item.id))
            if row is None or row.storage_key is None:
                continue
            key = row.storage_key
            row.storage_key, row.audio_deleted_at, row.updated_at = None, now(), now()
        removed += 1
        try:
            await blobstore.delete(key)
        except OSError:
            pass
    return removed
