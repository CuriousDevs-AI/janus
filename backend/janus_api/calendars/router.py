"""Calendar and booking endpoints.

- /v1/me/calendar: a person's own calendar (any signed-in member; it is theirs alone).
- /v1/booking-pages: booking links in CRM & Sales (leads:write to make your own; leads:assign
  for a team's or someone else's).
- /v1/public/calendar-feed/{token}: the ICS feed (no sign-in; the secret token is the key).
- /v1/public/booking/...: the customer's booking page, and their reschedule / cancel link.
"""

from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response

from janus_api.auth.service import Actor
from janus_api.calendars import booking, ics, service
from janus_api.core.deps import CurrentActor, Db, request_ip, require

router = APIRouter(prefix="/v1", tags=["Calendar and booking links"])
pages_router = APIRouter(prefix="/v1", tags=["Booking links"])
public = APIRouter(prefix="/v1/public", tags=["Booking links (customer)"])

Reader = Annotated[Actor, Depends(require("leads:read_own"))]
Writer = Annotated[Actor, Depends(require("leads:write"))]


# ── My account → Calendar ──


@router.get("/me/calendar", response_model=service.CalendarStatusOut)
async def calendar_status(actor: CurrentActor, db: Db) -> service.CalendarStatusOut:
    return await service.status(db, actor)


@router.post("/me/calendar/connect/{provider}", response_model=service.ConnectOut)
async def calendar_connect(provider: str, actor: CurrentActor) -> service.ConnectOut:
    return service.start(actor, provider)


@router.post("/me/calendar/oauth/{provider}/finish", response_model=service.CalendarStatusOut)
async def calendar_finish(
    provider: str, data: service.FinishIn, actor: CurrentActor, db: Db
) -> service.CalendarStatusOut:
    return await service.finish(db, actor, provider, data)


@router.post("/me/calendar/disconnect", response_model=service.CalendarStatusOut)
async def calendar_disconnect(actor: CurrentActor, db: Db) -> service.CalendarStatusOut:
    return await service.disconnect(db, actor)


@router.post("/me/calendar/sync", response_model=service.CalendarStatusOut)
async def calendar_sync(actor: CurrentActor, db: Db) -> service.CalendarStatusOut:
    return await service.sync_now(db, actor)


@router.post("/me/calendar/feed", response_model=service.FeedOut)
async def calendar_feed_make(actor: CurrentActor, db: Db) -> service.FeedOut:
    return await service.make_feed(db, actor)


@router.delete("/me/calendar/feed", response_model=service.FeedOut)
async def calendar_feed_revoke(actor: CurrentActor, db: Db) -> service.FeedOut:
    return await service.revoke_feed(db, actor)


# ── CRM & Sales → Booking links ──


@pages_router.get("/booking-pages", response_model=list[booking.BookingPageOut])
async def pages(actor: Reader, db: Db) -> list[booking.BookingPageOut]:
    return await booking.list_pages(db, actor)


@pages_router.get("/booking-pages/options")
async def page_options(actor: Reader, db: Db) -> dict[str, list[dict[str, str]]]:
    return await booking.options(db, actor)


@pages_router.post("/booking-pages", response_model=booking.BookingPageOut, status_code=201)
async def page_create(data: booking.BookingPageIn, actor: Writer, db: Db) -> booking.BookingPageOut:
    return await booking.create_page(db, actor, data)


@pages_router.get("/booking-pages/{page_id}", response_model=booking.BookingPageOut)
async def page_get(page_id: int, actor: Reader, db: Db) -> booking.BookingPageOut:
    return await booking.get_page(db, actor, page_id)


@pages_router.patch("/booking-pages/{page_id}", response_model=booking.BookingPageOut)
async def page_update(
    page_id: int, data: booking.BookingPageIn, actor: Writer, db: Db
) -> booking.BookingPageOut:
    return await booking.update_page(db, actor, page_id, data)


@pages_router.delete("/booking-pages/{page_id}", status_code=204)
async def page_archive(page_id: int, actor: Writer, db: Db) -> Response:
    await booking.archive_page(db, actor, page_id)
    return Response(status_code=204)


@pages_router.get("/booking-pages/{page_id}/bookings", response_model=list[booking.BookingOut])
async def page_bookings(page_id: int, actor: Reader, db: Db) -> list[booking.BookingOut]:
    return await booking.list_bookings(db, actor, page_id)


# ── Public ──


@public.get("/calendar-feed/{token}")
async def calendar_feed(token: str, db: Db) -> Response:
    body = await ics.feed(db, token.removesuffix(".ics"))
    return Response(
        body,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Cache-Control": "private, max-age=300",
            "Content-Disposition": 'inline; filename="janus.ics"',
            "X-Robots-Tag": "noindex",
        },
    )


@public.get("/booking/{slug}", response_model=booking.PublicPageOut)
async def booking_page(slug: str, db: Db) -> booking.PublicPageOut:
    return await booking.public_page(db, slug)


@public.get("/booking/{slug}/slots", response_model=booking.SlotsOut)
async def booking_slots(
    slug: str,
    db: Db,
    start: Annotated[date | None, Query(alias="from")] = None,
    days: Annotated[int, Query(ge=1, le=14)] = 7,
    duration: Annotated[int | None, Query(ge=10, le=240)] = None,
) -> booking.SlotsOut:
    return await booking.public_slots(db, slug, start, days, duration)


@public.post("/booking/{slug}/book", response_model=booking.BookedOut, status_code=201)
async def booking_book(
    slug: str, data: booking.BookIn, db: Db, request: Request
) -> booking.BookedOut:
    return await booking.book(db, slug, data, request_ip(request))


@public.get("/booking/manage/{token}", response_model=booking.ManageOut)
async def booking_manage(token: str, db: Db) -> booking.ManageOut:
    return await booking.manage(db, token)


@public.post("/booking/manage/{token}/cancel", response_model=booking.ManageOut)
async def booking_cancel(
    token: str, data: booking.CancelIn, db: Db, request: Request
) -> booking.ManageOut:
    return await booking.cancel(db, token, data, request_ip(request))


@public.post("/booking/manage/{token}/reschedule", response_model=booking.ManageOut)
async def booking_reschedule(
    token: str, data: booking.RescheduleIn, db: Db, request: Request
) -> booking.ManageOut:
    return await booking.reschedule(db, token, data, request_ip(request))
