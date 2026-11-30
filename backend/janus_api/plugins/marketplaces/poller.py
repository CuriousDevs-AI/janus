"""The "marketplaces" worker lane: IndiaMART Pull API v2 and TradeIndia, one call per job.

Each run claims one due account (claim_marketplace_poll, FOR UPDATE SKIP LOCKED), takes a lease
long enough that a crash can never cause a second call inside the provider's minimum gap, calls
the provider with no transaction open, then stores what came back and moves the cursor. Leads go
through store_event like any webhook, deduplicated on the provider's own id (IndiaMART
UNIQUE_QUERY_ID, TradeIndia rfi_id), so overlapping windows and push+pull never double a lead.
"""

import hashlib
import json
import logging
from datetime import date, datetime, timedelta

import httpx
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from janus_api.core.security import now
from janus_api.core.tenancy import set_context
from janus_api.plugins.marketplaces import indiamart, tradeindia
from janus_api.plugins.marketplaces.models import MarketplaceState
from janus_api.plugins.marketplaces.service import IST, credentials
from janus_api.plugins.models import PluginConnection
from janus_api.sources.models import SourceConnection

# Tests swap this for an httpx.MockTransport.
TRANSPORT: httpx.AsyncBaseTransport | None = None
LEASE = {"indiamart": indiamart.MIN_GAP + timedelta(seconds=30), "tradeindia": timedelta(minutes=3)}
# A push older than this that the pull finds means the push missed it.
PUSH_GRACE = timedelta(minutes=20)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=httpx.Timeout(25.0, connect=10.0),
        follow_redirects=False,
        transport=TRANSPORT,
        headers={"User-Agent": "Janus CRM lead sync"},
    )


def _backoff(failures: int) -> timedelta:
    return timedelta(minutes=min(60, 5 * 2 ** max(0, failures - 1)))


async def poll_once(factory: async_sessionmaker[AsyncSession]) -> bool:
    # 1. Claim and lease.
    async with factory() as db, db.begin():
        claim = (await db.execute(text("SELECT * FROM public.claim_marketplace_poll()"))).first()
        if claim is None:
            return False
        await set_context(db, tenant_id=claim.tenant_id)
        state = await db.get(MarketplaceState, claim.id)
        plugin = await db.get(PluginConnection, state.connection_id) if state else None
        if state is None or plugin is None:
            return True
        moment = now()
        gap = indiamart.MIN_GAP if state.provider == "indiamart" else tradeindia.MIN_GAP
        if state.blocked_until and state.blocked_until > moment:
            state.due_at = state.blocked_until
            return True
        if state.last_call_at and state.last_call_at + gap > moment:
            state.due_at = state.last_call_at + gap
            return True
        creds = credentials(plugin)
        if not creds:
            state.poll_enabled = False
            state.poll_problem = (
                "The key could not be read with this server's keys: paste it again."
            )
            return True
        state.last_call_at = moment
        state.due_at = moment + LEASE.get(state.provider, timedelta(minutes=6))
        provider, cursor, state_id = state.provider, dict(state.cursor or {}), state.id
    # 2. Call the provider, outside any transaction.
    async with client() as http:
        if provider == "indiamart":
            raw = cursor.get("at")
            cursor_at = datetime.fromisoformat(raw) if isinstance(raw, str) else moment
            start, end = indiamart.window(cursor_at, moment)
            im = await indiamart.pull(http, creds.get("crm_key", ""), start, end)
            outcome, records, message = im.outcome, im.records, im.message
            blocked = im.blocked
        else:
            day = date.fromisoformat(str(cursor.get("day") or moment.astimezone(IST).date()))
            page = int(str(cursor.get("page") or 1))
            ti = await tradeindia.pull(http, creds, day, page)
            outcome, records, message, blocked = ti.outcome, ti.records, ti.message, True
    # 3. Store and move on.
    async with factory() as db, db.begin():
        await set_context(db, tenant_id=claim.tenant_id)
        state = await db.get(MarketplaceState, state_id)
        plugin = await db.get(PluginConnection, state.connection_id) if state else None
        if state is None or plugin is None:
            return True
        done = now()
        old_problem = state.poll_problem
        if outcome == "ok":
            new = await _store(db, state, plugin, records)
            state.pulled += new
            state.failures = 0
            state.poll_problem = None
            state.blocked_until = None
            state.last_ok_at = done
            if provider == "indiamart":
                state.cursor = {"at": end.isoformat()}
                behind = done - end > timedelta(minutes=20)
                state.due_at = done + (indiamart.MIN_GAP if behind else indiamart.STEADY_EVERY)
            else:
                today = done.astimezone(IST).date()
                if len(records) >= tradeindia.PAGE:
                    state.cursor = {"day": day.isoformat(), "page": page + 1}
                    state.due_at = done + tradeindia.MIN_GAP
                elif day < today:
                    state.cursor = {"day": (day + timedelta(days=1)).isoformat(), "page": 1}
                    state.due_at = done + tradeindia.MIN_GAP
                else:
                    state.cursor = {"day": today.isoformat(), "page": 1}
                    state.due_at = done + tradeindia.STEADY_EVERY
        elif outcome == "later":
            # IndiaMART releases leads from before a new key 24 hours after it was made.
            state.last_ok_at = done
            state.poll_problem = None
            state.due_at = done + timedelta(hours=1)
        elif outcome == "wait":
            if blocked:
                state.blocked_until = done + (
                    indiamart.BLOCK if provider == "indiamart" else tradeindia.BLOCK
                )
                state.due_at = state.blocked_until
            else:
                state.due_at = done + indiamart.MIN_GAP
        elif outcome == "key":
            state.failures += 1
            state.poll_problem = message[:300]
            state.due_at = done + timedelta(hours=6)
        elif outcome == "dates" and provider == "indiamart":
            state.failures += 1
            if start < done - indiamart.HISTORY + timedelta(days=1):
                state.cursor = {"at": (done - indiamart.HISTORY + timedelta(days=1)).isoformat()}
                state.due_at = done + indiamart.MIN_GAP
            else:
                state.poll_problem = f"IndiaMART refused the dates: {message}"[:300]
                state.due_at = done + timedelta(hours=1)
        else:
            state.failures += 1
            state.due_at = done + _backoff(state.failures)
            if state.failures >= 3:
                state.poll_problem = (
                    f"{message} Janus keeps trying; the last {state.failures} tries failed."
                )[:300]
        if state.poll_problem and state.poll_problem != old_problem:
            plugin.last_error = state.poll_problem
            plugin.last_error_at = done
        elif not state.poll_problem and old_problem and plugin.last_error == old_problem:
            plugin.last_error = None
        plugin.health_checked_at = done
        logging.getLogger("janus").info(
            json.dumps(
                {
                    "event": "marketplace_polled",
                    "provider": provider,
                    "connection_id": plugin.id,
                    "outcome": outcome,
                    "records": len(records),
                }
            )
        )
    return True


async def _store(
    db: AsyncSession,
    state: MarketplaceState,
    plugin: PluginConnection,
    records: list[dict[str, object]],
) -> int:
    from janus_api.sources.ingest import store_event

    source = await db.scalar(
        select(SourceConnection)
        .where(
            SourceConnection.plugin_connection_id == plugin.id,
            SourceConnection.tenant_id == plugin.tenant_id,
        )
        .order_by(SourceConnection.id)
        .limit(1)
    )
    if source is None or source.status != "connected":
        return 0
    reader = indiamart.read if state.provider == "indiamart" else tradeindia.read
    name = "IndiaMART" if state.provider == "indiamart" else "TradeIndia"
    new = 0
    for record in records[:500]:
        lead = reader(record)
        if not lead.provider_id:
            continue
        payload = lead.payload(name)
        receipt = await store_event(
            db,
            source,
            payload,
            json.dumps(payload, ensure_ascii=False, sort_keys=True).encode(),
            f"{state.provider}:" + hashlib.sha256(lead.provider_id.encode()).hexdigest(),
            strict_payload=False,
        )
        if receipt.duplicate:
            continue
        new += 1
        if (
            state.provider == "indiamart"
            and state.pushed_at is not None
            and lead.enquiry_at is not None
            and lead.enquiry_at > state.pushed_at - timedelta(hours=1)
            and now() - lead.enquiry_at > PUSH_GRACE
        ):
            # The push had been working, yet this lead came only through the key.
            state.pull_only += 1
            state.pull_only_at = now()
    return new
