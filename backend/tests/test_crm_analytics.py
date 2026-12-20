"""Sales Analytics: every figure checked against a seeded company, for the owner, a manager and a
rep, with drill-downs that list exactly the records each figure counts.

The company (November 2025, India time):
- Owner; Meera (manager) with reps Ravi and Sneha on her team; Arif, a rep on another team.
- 14 leads across four sources, two of them either side of IST midnight on 31 October.
- Deals: two won in November (one split 60/40 between Ravi and Sneha), one lost at Proposal,
  two open; one won and one lost in October.
- Calls, a meeting and tasks; chats written by the app role so the 0142 triggers record the waits:
  a person's reply in 4 minutes, an automatic reply followed by a person two hours later, a chat
  closed with the customer still waiting, and a customer waiting now.
"""

import os
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.conftest import Mailbox
from tests.helpers import Account, accept_new, invite, login, signup

NOV = "from=2025-11-01&to=2025-11-30"
OCT = "from=2025-10-01&to=2025-10-31"
_TODAY = datetime.now(ZoneInfo("Asia/Kolkata")).date()
# An open deal expected to close well ahead: the same month next year is never this month,
# quarter or financial year, whenever the tests run.
LATER = date(_TODAY.year + 1, _TODAY.month, 15).isoformat()

LEADS = [
    # key, owner, source, created (IST), stage, follow-up
    ("L1", "ra", "indiamart", "2025-11-03 10:00:00+05:30", "converted", None),
    ("L2", "ra", "indiamart", "2025-11-05 11:00:00+05:30", "converted", None),
    ("L3", "rb", "meta_lead_ads", "2025-11-06 09:30:00+05:30", "converted", None),
    ("L4", "rb", "website", "2025-11-10 15:00:00+05:30", "new", None),
    ("L5", "rc", "website", "2025-11-12 12:00:00+05:30", "converted", None),
    ("L6", None, "whatsapp", "2025-11-14 18:00:00+05:30", "new", None),
    ("L7", "ra", "meta_lead_ads", "2025-11-15 10:00:00+05:30", "lost", None),
    ("L8", "rc", "indiamart", "2025-11-01 00:00:00+05:30", "contacted", None),
    ("L9", "rb", "website", "2025-10-31 23:59:59+05:30", "qualified", None),
    ("L10", "ra", "whatsapp", "2025-11-20 10:00:00+05:30", "converted", None),
    ("L11", "mgr", "indiamart", "2025-11-25 09:00:00+05:30", "contacted", None),
    ("L12", "ra", "website", "2025-10-10 10:00:00+05:30", "converted", None),
    ("L13", "rc", "meta_lead_ads", "2025-10-15 10:00:00+05:30", "converted", None),
    ("L14", "rb", "indiamart", "2025-11-27 16:00:00+05:30", "new", "2025-11-28"),
]
DEALS = [
    # key, amount, stage, created, closed, lost category, expected close, owner
    (
        "L1",
        100000,
        "won",
        "2025-11-04 10:00+05:30",
        "2025-11-20 15:00+05:30",
        None,
        "2025-11-25",
        "ra",
    ),
    (
        "L2",
        40000,
        "lost",
        "2025-11-06 10:00+05:30",
        "2025-11-22 15:00+05:30",
        "price",
        "2025-11-30",
        "ra",
    ),
    ("L3", 250000, "proposal", "2025-11-07 10:00+05:30", None, None, "2025-10-31", "rb"),
    (
        "L5",
        75000,
        "won",
        "2025-11-13 10:00+05:30",
        "2025-11-25 11:00+05:30",
        None,
        "2025-11-30",
        "rc",
    ),
    ("L10", 60000, "demo", "2025-11-21 10:00+05:30", None, None, LATER, "ra"),
    (
        "L12",
        30000,
        "won",
        "2025-10-12 10:00+05:30",
        "2025-10-28 10:00+05:30",
        None,
        "2025-10-30",
        "ra",
    ),
    (
        "L13",
        90000,
        "lost",
        "2025-10-16 10:00+05:30",
        "2025-10-30 10:00+05:30",
        "competitor",
        "2025-10-31",
        "rc",
    ),
]
ACTIVITIES = [
    # lead, kind, who, due, done, outcome
    ("L1", "call", "ra", "2025-11-03 10:20+05:30", "2025-11-03 10:20+05:30", "connected"),
    ("L3", "call", "rb", "2025-11-06 12:30+05:30", "2025-11-06 12:30+05:30", "no_answer"),
    ("L11", "call", "mgr", "2025-11-25 09:45+05:30", "2025-11-25 09:45+05:30", "interested"),
    ("L5", "meeting", "rc", "2025-11-12 16:00+05:30", "2025-11-12 16:00+05:30", "completed"),
    ("L8", "call", "rc", "2025-11-01 11:00+05:30", "2025-11-01 11:00+05:30", "connected"),
    ("L1", "task", "ra", "2025-11-21 18:00+05:30", "2025-11-21 17:00+05:30", None),
    ("L3", "task", "rb", "2025-11-22 18:00+05:30", "2025-11-24 12:00+05:30", None),
    ("L10", "task", "ra", "2025-11-26 12:00+05:30", None, None),
]


def _typed(params: dict[str, Any]) -> dict[str, Any]:
    """asyncpg wants real dates and times, not strings."""
    out: dict[str, Any] = {}
    for key, value in params.items():
        if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            out[key] = date.fromisoformat(value)
        elif isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}.*", value):
            out[key] = datetime.fromisoformat(value)
        else:
            out[key] = value
    return out


class _Db:
    """A connection whose statements take dates and times written as text."""

    def __init__(self, connection: Any) -> None:
        self.connection = connection

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        return await self.connection.execute(statement, _typed(params or {}))

    async def scalar(self, statement: Any, params: dict[str, Any] | None = None) -> Any:
        return await self.connection.scalar(statement, _typed(params or {}))


async def _member(
    client: httpx.AsyncClient, mailbox: Mailbox, owner: Account, address: str, role: str
) -> Account:
    await accept_new(client, await invite(client, mailbox, owner, address, role))
    return await login(client, address)


async def _seed(admin: AsyncEngine, tenant: int, people: dict[str, int]) -> dict[str, int]:
    leads: dict[str, int] = {}
    async with admin.begin() as connection:
        db = _Db(connection)
        await db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        names = {"mgr": "Meera Iyer", "ra": "Ravi Kumar", "rb": "Sneha Patil", "rc": "Arif Khan"}
        for key, name in names.items():
            await db.execute(
                text("UPDATE users SET name = :n WHERE id = :u"), {"n": name, "u": people[key]}
            )
        member = {
            key: await db.scalar(
                text("SELECT id FROM memberships WHERE tenant_id = :t AND user_id = :u"),
                {"t": tenant, "u": people[key]},
            )
            for key in names
        }
        north = await db.scalar(
            text(
                "INSERT INTO teams (tenant_id, name, description) VALUES (:t, 'North', '')"
                " RETURNING id"
            ),
            {"t": tenant},
        )
        south = await db.scalar(
            text(
                "INSERT INTO teams (tenant_id, name, description) VALUES (:t, 'South', '')"
                " RETURNING id"
            ),
            {"t": tenant},
        )
        for key, team in (("mgr", north), ("ra", north), ("rb", north), ("rc", south)):
            await db.execute(
                text(
                    "INSERT INTO team_members (tenant_id, team_id, membership_id) VALUES (:t,"
                    " :team, :m)"
                ),
                {"t": tenant, "team": team, "m": member[key]},
            )
        ws = await db.scalar(
            text("SELECT id FROM crm_workspaces WHERE tenant_id = :t AND is_default"), {"t": tenant}
        )
        src = await db.scalar(
            text(
                "INSERT INTO source_connections (tenant_id, name, description, kind, preset,"
                " field_mapping,"
                " public_key, status) VALUES (:t, 'Seed', '', 'manual', 'manual', '{}'::jsonb, :k,"
                " 'connected') RETURNING id"
            ),
            {"t": tenant, "k": f"seed-{tenant}"},
        )
        for index, (key, owner, source, created, stage, follow) in enumerate(LEADS):
            contact = await db.scalar(
                text(
                    "INSERT INTO contacts (tenant_id, name, phone_e164, company, created_at)"
                    " VALUES (:t, :n, :p, :n, CAST(:c AS timestamptz)) RETURNING id"
                ),
                {"t": tenant, "n": f"Customer {key}", "p": f"+9198100{index:05d}", "c": created},
            )
            receipt = await db.scalar(
                text(
                    "INSERT INTO ingest_receipts (tenant_id, connection_id, idempotency_key,"
                    " payload_hash, received_day) VALUES (:t, :s, :k, :k, CURRENT_DATE) RETURNING"
                    " id"
                ),
                {"t": tenant, "s": src, "k": f"seed-{key}"},
            )
            lead = await db.scalar(
                text(
                    "INSERT INTO leads (tenant_id, crm_id, contact_id, receipt_id, source, stage,"
                    " owner_id,"
                    " requirement, created_at, last_activity_at, next_follow_up_on) VALUES (:t,"
                    " :ws, :c,"
                    " :r, :s, 'new', :o, '', CAST(:at AS timestamptz), CAST(:at AS timestamptz),"
                    " CAST(:f AS date)) RETURNING id"
                ),
                {
                    "t": tenant,
                    "ws": ws,
                    "c": contact,
                    "r": receipt,
                    "s": source,
                    "o": people[owner] if owner else None,
                    "at": created,
                    "f": follow,
                },
            )
            if stage == "lost":
                await db.execute(
                    text(
                        "UPDATE leads SET stage = 'lost', lost_category = 'no_budget', lost_reason"
                        " = 'Budget',"
                        " lost_at = '2025-11-18 12:00+05:30' WHERE id = :l"
                    ),
                    {"l": lead},
                )
            elif stage != "new":
                await db.execute(
                    text("UPDATE leads SET stage = :s WHERE id = :l"), {"s": stage, "l": lead}
                )
            leads[key] = int(lead)
        for key, amount, stage, created, closed, cat, close, owner in DEALS:
            deal = await db.scalar(
                text(
                    "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage,"
                    " expected_close_at,"
                    " lost_reason, lost_category, lost_at, owner_id, won_at, closed_at, version,"
                    " created_at,"
                    " updated_at) VALUES (:t, :ws, :l, :n, :a, :s, CAST(:e AS date), :lr, :cat,"
                    " CAST(:lost AS timestamptz), :o, CAST(:won AS timestamptz), CAST(:cl AS"
                    " timestamptz), 1,"
                    " CAST(:cr AS timestamptz), CAST(:cr AS timestamptz)) RETURNING id"
                ),
                {
                    "t": tenant,
                    "ws": ws,
                    "l": leads[key],
                    "n": f"Deal {key}",
                    "a": amount,
                    "s": stage,
                    "e": close,
                    "lr": "Wanted 20% off" if cat else "",
                    "cat": cat,
                    "cl": closed,
                    "lost": closed if stage == "lost" else None,
                    "won": closed if stage == "won" else None,
                    "o": people[owner],
                    "cr": created,
                },
            )
            if stage in ("won", "lost"):
                await db.execute(
                    text(
                        "INSERT INTO crm_deal_history (tenant_id, deal_id, field, old_value,"
                        " new_value,"
                        " changed_by, changed_at) VALUES (:t, :d, 'stage', 'proposal', :s, :u,"
                        " CAST(:at AS timestamptz))"
                    ),
                    {"t": tenant, "d": deal, "s": stage, "u": people[owner], "at": closed},
                )
            if key == "L1":
                await db.execute(
                    text(
                        "INSERT INTO crm_deal_splits (tenant_id, deal_id, user_id, share_pct)"
                        " VALUES (:t, :d, :a, 60), (:t, :d, :b, 40)"
                    ),
                    {"t": tenant, "d": deal, "a": people["ra"], "b": people["rb"]},
                )
        for key, kind, who, due, done, outcome in ACTIVITIES:
            await db.execute(
                text(
                    "INSERT INTO crm_activities (tenant_id, kind, subject, lead_id, owner_id,"
                    " assigned_to,"
                    " created_by, completed_by, due_at, completed_at, outcome, source, crm_id)"
                    " VALUES (:t, :k, :k, :l, :u, :u, :u, :by,"
                    " CAST(:due AS timestamptz), CAST(:d AS timestamptz), :o, 'manual', :ws)"
                ),
                {
                    "t": tenant,
                    "k": kind,
                    "l": leads[key],
                    "u": people[who],
                    "due": due,
                    "d": done,
                    "by": people[who] if done else None,
                    "o": outcome,
                    "ws": ws,
                },
            )
        wa = await db.scalar(
            text(
                "INSERT INTO source_connections (tenant_id, name, description, kind, preset,"
                " field_mapping,"
                " public_key, status) VALUES (:t, 'WhatsApp', '', 'oauth', 'whatsapp',"
                " '{}'::jsonb, :k,"
                " 'connected') RETURNING id"
            ),
            {"t": tenant, "k": f"wa-{tenant}"},
        )
        await db.execute(
            text(
                "INSERT INTO whatsapp_connections (tenant_id, connection_id, waba_id,"
                " phone_number_id,"
                " display_phone, verified_name, access_token_encrypted, app_secret_encrypted,"
                " verify_token_hash, crm_id, sla_first_minutes, sla_next_minutes) VALUES (:t, :c,"
                " 'w',"
                " 'p', '+91', 'Seed', 'x', 'x', 'x', :ws, 15, 60)"
            ),
            {"t": tenant, "c": wa, "ws": ws},
        )
    # The chats, written as the app role (row-level security on) in the order the chat code writes.
    app = create_async_engine(os.environ["JANUS_DATABASE_URL"])
    try:
        async with app.begin() as connection:
            db = _Db(connection)
            await db.execute(
                text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)}
            )

            async def conv(key: str, who: str | None) -> int:
                return int(
                    await db.scalar(
                        text(
                            "INSERT INTO whatsapp_conversations (tenant_id, connection_id,"
                            " contact_id,"
                            " status, assigned_user_id, lead_id, crm_id, last_message_at) SELECT"
                            " :t, :c,"
                            " contact_id, 'open', :u, id, crm_id, now() FROM leads WHERE id = :l"
                            " RETURNING id"
                        ),
                        {"t": tenant, "c": wa, "u": people[who] if who else None, "l": leads[key]},
                    )
                )

            async def inbound(c: int, at: str, target: int) -> None:
                await db.execute(
                    text(
                        "INSERT INTO whatsapp_messages (tenant_id, connection_id, conversation_id,"
                        " direction, kind, body, payload, status, created_at) VALUES (:t, :w, :c,"
                        " 'inbound', 'text', 'Price?', '{}'::jsonb, 'received', CAST(:at AS"
                        " timestamptz))"
                    ),
                    {"t": tenant, "w": wa, "c": c, "at": at},
                )
                await db.execute(
                    text(
                        "UPDATE whatsapp_conversations SET awaiting_since = CAST(:at AS"
                        " timestamptz),"
                        " sla_due_at = CAST(:at AS timestamptz) + make_interval(mins => :m) WHERE"
                        " id = :c"
                    ),
                    {"at": at, "m": target, "c": c},
                )

            async def reply(c: int, at: str, who: str, auto: bool = False) -> None:
                await db.execute(
                    text(
                        "INSERT INTO whatsapp_messages (tenant_id, connection_id, conversation_id,"
                        " direction, kind, body, payload, status, sender_id, client_key,"
                        " created_at)"
                        " VALUES (:t, :w, :c, 'outbound', 'text', 'Sharing it', '{}'::jsonb,"
                        " 'sent', :u,"
                        " :k, CAST(:at AS timestamptz))"
                    ),
                    {
                        "t": tenant,
                        "w": wa,
                        "c": c,
                        # Automatic sends look like a sequence's: sent as the owner, keyed
                        # "seq:..."; they must not count as the person answering.
                        "u": people[who],
                        "k": f"seq:{c}:1" if auto else f"r-{c}-{at}",
                        "at": at,
                    },
                )
                if not auto:
                    await db.execute(
                        text(
                            "UPDATE whatsapp_conversations SET awaiting_since = NULL, sla_due_at ="
                            " NULL,"
                            " first_replied_at = COALESCE(first_replied_at, CAST(:at AS"
                            " timestamptz))"
                            " WHERE id = :c"
                        ),
                        {"at": at, "c": c},
                    )

            c1 = await conv("L2", "ra")
            await inbound(c1, "2025-11-05 11:05+05:30", 15)
            await reply(c1, "2025-11-05 11:09+05:30", "ra")
            await inbound(c1, "2025-11-06 09:00+05:30", 60)
            await reply(c1, "2025-11-06 09:30+05:30", "ra")
            c2 = await conv("L10", "ra")
            await inbound(c2, "2025-11-20 10:05+05:30", 15)
            await reply(c2, "2025-11-20 10:06+05:30", "ra", auto=True)
            await reply(c2, "2025-11-20 12:05+05:30", "ra")
            c3 = await conv("L6", None)
            await inbound(c3, "2025-11-14 18:05+05:30", 15)
            await db.execute(
                text(
                    "UPDATE whatsapp_conversations SET status = 'closed', closed_reason = 'spam'"
                    " WHERE id = :c"
                ),
                {"c": c3},
            )
            c4 = await conv("L14", "rb")
            now = await db.scalar(text("SELECT (now() - interval '30 minutes')::text"))
            await inbound(c4, str(now), 15)
    finally:
        await app.dispose()
    return leads


@pytest.fixture
async def company(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> dict[str, Any]:
    owner = await signup(client, mailbox)
    mgr = await _member(client, mailbox, owner, "meera@example.com", "manager")
    ra = await _member(client, mailbox, owner, "ravi@example.com", "agent")
    rb = await _member(client, mailbox, owner, "sneha@example.com", "agent")
    rc = await _member(client, mailbox, owner, "arif@example.com", "agent")
    people = {
        "owner": owner.user_id,
        "mgr": mgr.user_id,
        "ra": ra.user_id,
        "rb": rb.user_id,
        "rc": rc.user_id,
    }
    leads = await _seed(admin_engine, owner.tenant_id, people)
    return {
        "owner": owner,
        "mgr": mgr,
        "ra": ra,
        "rb": rb,
        "rc": rc,
        "people": people,
        "leads": leads,
    }


async def _get(client: httpx.AsyncClient, who: Account, path: str) -> Any:
    response = await client.get(f"/v1/crm/analytics/{path}", headers=who.headers)
    assert response.status_code == 200, response.text
    return response.json()


async def _drill(
    client: httpx.AsyncClient, who: Account, query: str
) -> tuple[int, list[dict[str, Any]]]:
    data = await _get(client, who, f"drill?{query}&limit=500")
    return data["total"], data["rows"]


async def test_headline_figures_for_owner_manager_and_rep(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    owner, mgr, ra, rb = company["owner"], company["mgr"], company["ra"], company["rb"]
    got = await _get(client, owner, f"summary?{NOV}&cmp=none")
    assert got["before"] is None and got["previous"] is None
    assert got["current"] == {
        "leadsIn": 11,  # L8 at 00:00 IST on 1 Nov is in; L9 at 23:59:59 IST on 31 Oct is not
        # L1 call after 20 min, L2 chat reply after 9 min, L11 call after 45 min
        "contactedFast": 3,
        "contactedFastPct": 27.3,
        "notContacted": 3,  # L4, L6, L14: still New, nobody reached them
        "contactedUnlogged": 0,  # every lead past New has a call, chat or meeting logged
        "dealsWon": 2,
        "wonValue": "175000.00",
        "dealsLost": 1,
        "leadsDropped": 1,
        "winRate": 66.7,
        "avgDeal": "87500.00",
        "cycleMedianDays": 15.1,
        "cycleMeanDays": 15.1,
    }
    assert got["now"] == {
        "openDeals": 2,
        "openValue": "310000.00",
        "weightedValue": "174000.00",  # 2,50,000 at Proposal 60% + 60,000 at Demo 40%
        "overdueActivities": 1,
        "overdueFollowUps": 1,
        "unassignedIncluded": True,
    }
    # The manager: her team and the unassigned pool; the split deal counts whole for the team.
    # The answer says the pool is counted, so the screen's note can say so.
    managed = await _get(client, mgr, f"summary?{NOV}")
    assert managed["now"]["unassignedIncluded"] is True
    assert (await _get(client, mgr, "pipeline"))["unassignedIncluded"] is True
    team = managed["current"]
    assert (team["leadsIn"], team["contactedFast"], team["notContacted"]) == (9, 3, 3)
    assert (team["dealsWon"], team["wonValue"], team["dealsLost"], team["leadsDropped"]) == (
        1,
        "100000.00",
        1,
        1,
    )
    # Ravi: only his own leads, never the pool; his 60% of the split deal.
    own = await _get(client, ra, f"summary?{NOV}")
    assert (
        own["current"]["leadsIn"],
        own["current"]["contactedFast"],
        own["current"]["notContacted"],
    ) == (4, 2, 0)
    assert (own["current"]["dealsWon"], own["current"]["wonValue"]) == (1, "60000.00")
    assert own["now"]["openValue"] == "60000.00"
    assert own["now"]["unassignedIncluded"] is False
    assert (await _get(client, ra, "pipeline"))["unassignedIncluded"] is False
    sneha = (await _get(client, rb, f"summary?{NOV}"))["current"]
    assert (sneha["leadsIn"], sneha["dealsWon"], sneha["wonValue"]) == (3, 1, "40000.00")


async def test_the_ist_midnight_boundary_and_previous_period(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    owner, leads = company["owner"], company["leads"]
    _, nov = await _drill(client, owner, f"{NOV}&metric=leads_in")
    _, oct_ = await _drill(client, owner, f"{OCT}&metric=leads_in")
    assert str(leads["L8"]) in {r["id"] for r in nov} and str(leads["L9"]) not in {
        r["id"] for r in nov
    }
    assert {r["id"] for r in oct_} == {str(leads[k]) for k in ("L9", "L12", "L13")}
    got = await _get(client, owner, f"summary?{NOV}&cmp=previous")
    # 30 days just before 1 November: 2 - 31 October.
    assert got["previous"] == {"start": "2025-10-02", "end": "2025-10-31", "days": 30}
    assert (got["before"]["leadsIn"], got["before"]["dealsWon"], got["before"]["wonValue"]) == (
        3,
        1,
        "30000.00",
    )
    last_year = await _get(client, owner, f"summary?{NOV}&cmp=last_year")
    assert last_year["previous"]["start"] == "2024-11-01"


async def test_trend_has_every_day_of_the_period(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    owner = company["owner"]
    trend = await _get(client, owner, f"trend?{NOV}&metric=leads&bucket=day")
    assert len(trend["points"]) == 30
    assert trend["points"][0]["bucket"] == "2025-11-01" and trend["points"][0]["value"] == "1"
    assert sum(int(p["value"]) for p in trend["points"]) == 11
    week = await _get(client, owner, "trend?from=2025-11-03&to=2025-11-09&metric=leads&bucket=day")
    assert len(week["points"]) == 7
    won = await _get(client, owner, f"trend?{NOV}&metric=won_value&bucket=month")
    assert [(p["bucket"], p["value"]) for p in won["points"]] == [("2025-11-01", "175000.00")]


async def test_the_funnel_counts_how_far_each_lead_got(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    funnel = await _get(client, company["owner"], f"funnel?{NOV}")
    counts = [step["count"] for step in funnel["steps"]]
    # Leads in, contacted, qualified (converted counts), deal, proposal or further (lost at Proposal
    # counts), won.
    assert counts == [11, 7, 5, 5, 4, 2]
    assert counts == sorted(counts, reverse=True)
    assert funnel["lost"] == 2
    _, qualified = await _drill(client, company["owner"], f"{NOV}&metric=funnel&bucket=qualified")
    assert {r["stage"] for r in qualified} == {"converted"}


async def test_split_credit_and_the_leaderboard(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    people = company["people"]
    rows = {r["ownerId"]: r for r in (await _get(client, company["owner"], f"reps?{NOV}"))["rows"]}
    assert rows[str(people["ra"])]["wonValue"] == "60000.00"
    assert rows[str(people["rb"])]["wonValue"] == "40000.00"
    assert rows[str(people["rc"])]["wonValue"] == "75000.00"
    assert sum(float(r["wonValue"]) for r in rows.values()) == 175000
    ravi = rows[str(people["ra"])]
    # Due in the period: the call (logged as it was made), the quote task (on time) and the demo
    # task (never done).
    assert (ravi["leads"], ravi["calls"], ravi["connected"], ravi["tasksDue"], ravi["onTime"]) == (
        4,
        1,
        1,
        3,
        2,
    )
    assert (ravi["won"], ravi["lost"], ravi["winRate"]) == (1, 1, 50.0)
    assert rows[None]["kind"] == "unassigned" and rows[None]["leads"] == 1
    # The manager sees her team and the pool, never Arif.
    team = (await _get(client, company["mgr"], f"reps?{NOV}"))["rows"]
    assert {r["ownerId"] for r in team} == {str(people[k]) for k in ("mgr", "ra", "rb")} | {None}
    # Ravi sees his own row and the team's middle, with no names.
    own = await _get(client, company["ra"], f"reps?{NOV}")
    assert own["ownOnly"] is True
    assert [(r["kind"], r["ownerId"]) for r in own["rows"]] == [
        ("person", str(people["ra"])),
        ("median", None),
    ]


async def test_the_shares_of_a_split_deal_add_up_to_it(
    client: httpx.AsyncClient, company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    owner, people, rc_whole = company["owner"], company["people"], Decimal("75000.00")
    async with admin_engine.begin() as db:
        deal = await db.scalar(
            text("UPDATE deals SET amount = 1000.01 WHERE name = 'Deal L1' RETURNING id")
        )
        await db.execute(text("DELETE FROM crm_deal_splits WHERE deal_id = :d"), {"d": deal})
        for who, share in (("ra", "33.33"), ("rb", "33.33"), ("rc", "33.34")):
            await db.execute(
                text(
                    "INSERT INTO crm_deal_splits (tenant_id, deal_id, user_id, share_pct)"
                    f" VALUES (:t, :d, :u, {share})"
                ),
                {"t": owner.tenant_id, "d": deal, "u": people[who]},
            )
    # Rounded one by one they are 333.30 + 333.30 + 333.40 = 1,000.00.
    parts = {"ra": Decimal("333.30"), "rb": Decimal("333.31"), "rc": Decimal("333.40")}
    shown = await client.get(f"/v1/deals/{deal}/splits", headers=owner.headers)
    assert {s["userId"]: Decimal(s["amount"]) for s in shown.json()} == {
        str(people[who]): part for who, part in parts.items()
    }
    # The same part on the leaderboard, for one person, on their own screen and in the list.
    whole = (await _get(client, owner, f"summary?{NOV}"))["current"]["wonValue"]
    assert whole == "76000.01"
    board = (await _get(client, owner, f"reps?{NOV}"))["rows"]
    assert sum(Decimal(r["wonValue"]) for r in board) == Decimal(whole)
    won = {r["ownerId"]: Decimal(r["wonValue"]) for r in board}
    for who, part in parts.items():
        mine = part + (rc_whole if who == "rc" else 0)
        one = await _get(client, owner, f"summary?{NOV}&owner={people[who]}")
        own = await _get(client, company[who], f"summary?{NOV}")
        _, rows = await _drill(client, company[who], f"{NOV}&metric=won_value")
        assert won[str(people[who])] == mine == Decimal(one["current"]["wonValue"]), who
        assert Decimal(own["current"]["wonValue"]) == mine, who
        assert sum(Decimal(r["amount"]) for r in rows) == mine, who
    # A team's figure is the sum of its people's.
    team = (await _get(client, company["mgr"], f"summary?{NOV}"))["current"]["wonValue"]
    assert Decimal(team) == parts["ra"] + parts["rb"]


async def test_losses_include_deals_lost_after_conversion(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    losses = await _get(client, company["owner"], f"losses?{NOV}")
    # The deal lost after its lead was converted counts; the most valuable reason comes first.
    assert [
        (r["category"], r["deals"], r["leads"], r["value"], r["stageAtLoss"]) for r in losses
    ] == [
        ("price", 1, 0, "40000.00", "Proposal"),
        ("no_budget", 0, 1, "0.00", None),
    ]
    _, rows = await _drill(client, company["owner"], f"{NOV}&metric=loss_deals&bucket=price")
    assert len(rows) == 1 and "Wanted 20% off" in rows[0]["detail"]


async def test_sources_to_revenue(client: httpx.AsyncClient, company: dict[str, Any]) -> None:
    rows = {r["source"]: r for r in await _get(client, company["owner"], f"sources?{NOV}")}
    assert (rows["indiamart"]["leads"], rows["indiamart"]["won"], rows["indiamart"]["revenue"]) == (
        5,
        1,
        "100000.00",
    )
    assert (rows["website"]["leads"], rows["website"]["won"], rows["website"]["wonValue"]) == (
        2,
        1,
        "75000.00",
    )
    assert rows["meta_lead_ads"]["lost"] == 1 and rows["whatsapp"]["notContacted"] == 1
    for r in rows.values():
        assert r["won"] + r["lost"] + r["open"] == r["leads"]


async def test_response_times_from_the_chat_triggers(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    got = await _get(client, company["owner"], f"response?{NOV}")
    c = got["current"]
    assert (c["firstWaits"], c["frtMedianMinutes"]) == (3, 62.0)  # 4 min and 120 min
    assert (c["waits"], c["replied"], c["replyMedianMinutes"]) == (4, 3, 30.0)
    assert (c["slaMeasured"], c["slaMet"], c["slaMetPct"]) == (4, 2, 50.0)
    assert (c["missed"], c["autoReplied"]) == (1, 1)
    # Speed to lead: 9, 20, 45, 125, 180, 240, 660 minutes; the automatic reply does not count.
    assert (c["touched"], c["speedMedianMinutes"]) == (7, 125.0)
    assert got["waitingNow"] == 1
    agents = {a["userId"]: a for a in got["agents"]}
    ravi = agents[str(company["people"]["ra"])]
    assert (ravi["waits"], ravi["frtMedianMinutes"], ravi["missed"]) == (3, 62.0, 0)
    # Ravi sees his chats only; the closed-unanswered one was in the pool.
    own = (await _get(client, company["ra"], f"response?{NOV}"))["current"]
    assert (own["waits"], own["missed"]) == (3, 0)


async def test_every_figure_lists_exactly_its_records(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    owner, people = company["owner"], company["people"]
    s = await _get(client, owner, f"summary?{NOV}")
    r = await _get(client, owner, f"response?{NOV}")
    f = await _get(client, owner, f"funnel?{NOV}")
    p = await _get(client, owner, f"pipeline?{NOV}")
    expected = {
        "leads_in": s["current"]["leadsIn"],
        "contacted_fast": s["current"]["contactedFast"],
        "not_contacted": s["current"]["notContacted"],
        "deals_won": s["current"]["dealsWon"],
        "deals_lost": s["current"]["dealsLost"],
        "leads_dropped": s["current"]["leadsDropped"],
        "open_pipeline": s["now"]["openDeals"],
        "overdue_activities": s["now"]["overdueActivities"],
        "overdue_followups": s["now"]["overdueFollowUps"],
        "frt": 2,
        "missed": r["current"]["missed"],
        "auto_replied": r["current"]["autoReplied"],
        "sla_met": r["current"]["slaMet"],
        "waiting_now": r["waitingNow"],
        "slipped": p["slipped"],
    }
    for metric, value in expected.items():
        total, rows = await _drill(client, owner, f"{NOV}&metric={metric}")
        assert total == value == len(rows), metric
    for step in f["steps"]:
        total, _ = await _drill(client, owner, f"{NOV}&metric=funnel&bucket={step['key']}")
        assert total == step["count"], step["key"]
    total, rows = await _drill(client, owner, f"{NOV}&metric=won_value")
    assert sum(float(row["amount"]) for row in rows) == float(s["current"]["wonValue"])
    # A rep's drill shows their credited share.
    _, own = await _drill(client, company["ra"], f"{NOV}&metric=won_value")
    assert [row["amount"] for row in own] == ["60000.00"]
    total, _ = await _drill(client, owner, f"{NOV}&metric=rep_leads&bucket={people['ra']}")
    assert total == 4


async def test_out_of_scope_people_are_refused_not_zero(
    client: httpx.AsyncClient, company: dict[str, Any]
) -> None:
    people = company["people"]
    arif = await client.get(
        f"/v1/crm/analytics/summary?{NOV}&owner={people['rc']}", headers=company["mgr"].headers
    )
    assert arif.status_code == 403
    pool = await client.get(
        f"/v1/crm/analytics/summary?{NOV}&owner=unassigned", headers=company["ra"].headers
    )
    assert pool.status_code == 403
    drill = await client.get(
        f"/v1/crm/analytics/drill?{NOV}&metric=rep_leads&bucket={people['rc']}",
        headers=company["ra"].headers,
    )
    assert drill.status_code == 403
    one = (await _get(client, company["mgr"], f"summary?{NOV}&owner={people['ra']}"))["current"]
    assert (one["leadsIn"], one["wonValue"]) == (4, "60000.00")
    meta = await _get(client, company["ra"], "meta")
    assert (meta["scope"], meta["people"], meta["showUnassigned"]) == ("own", [], False)
    assert "speed_to_lead" in meta["definitions"]


async def test_a_managers_report_email_covers_only_her_team(
    client: httpx.AsyncClient, mailbox: Mailbox, company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    owner, people = company["owner"], company["people"]
    # Leads this month for Ravi (her team) and Arif (not), so the monthly report has figures.
    async with admin_engine.begin() as db:
        await db.execute(
            text("UPDATE leads SET created_at = now() WHERE id IN (:a, :b)"),
            {"a": company["leads"]["L4"], "b": company["leads"]["L5"]},
        )
    made = await client.post(
        "/v1/business/reports/schedules",
        headers=owner.headers,
        json={
            "report": "rep-performance",
            "frequency": "weekly",
            "recipients": [people["mgr"], people["owner"]],
        },
    )
    assert made.status_code == 201, made.text
    sent = await client.post(
        f"/v1/business/reports/schedules/{made.json()['id']}/send", headers=owner.headers
    )
    assert sent.status_code == 200, sent.text
    assert sent.json()["lastProblem"] is None
    bodies = {to: body for to, _subject, body in mailbox.messages[-2:]}
    assert (
        "Sneha Patil" in bodies["meera@example.com"]
        and "Arif Khan" not in bodies["meera@example.com"]
    )
    assert "Arif Khan" in bodies["owner@example.com"]


async def test_period_filters_use_the_date_indexes(
    company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    from datetime import date

    from janus_api.crm import analytics as engine
    from janus_api.org.overview import DEFAULT_CALENDAR

    tenant = company["owner"].tenant_id
    c = engine.context(
        engine.company_scope(tenant),
        DEFAULT_CALENDAR,
        engine.Filters(start=date(2025, 11, 1), end=date(2025, 11, 30)),
        may_assign=True,
    )
    async with admin_engine.connect() as db:
        tx = await db.begin()
        # A company with years of history (rolled back after): 20,000 leads, 5,000 won deals.
        await db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        await db.execute(
            text(
                "WITH r AS (INSERT INTO ingest_receipts (tenant_id, connection_id, idempotency_key,"
                " payload_hash, received_day) SELECT :t, (SELECT min(id) FROM source_connections"
                " WHERE"
                " tenant_id = :t), 'bulk-' || g, 'x', CURRENT_DATE FROM generate_series(1, 20000) g"
                " RETURNING id), c AS (SELECT min(id) AS id FROM contacts WHERE tenant_id = :t)"
                " INSERT INTO leads (tenant_id, crm_id, contact_id, receipt_id, source, stage,"
                " requirement,"
                " created_at) SELECT :t, (SELECT id FROM crm_workspaces WHERE tenant_id = :t AND"
                " is_default), c.id, r.id, 'website', 'new', '', timestamptz '2021-01-01' + (r.id %"
                " 1800) * interval '1 day' FROM r, c"
            ),
            {"t": tenant},
        )
        await db.execute(
            text(
                "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage, won_at,"
                " version,"
                " lost_reason)"
                " SELECT tenant_id, crm_id, id, 'Bulk', 1000, 'won', created_at + interval '9"
                " days', 1, ''"
                " FROM leads WHERE tenant_id = :t AND id % 4 = 0 AND receipt_id IN (SELECT id FROM"
                " ingest_receipts WHERE idempotency_key LIKE 'bulk-%')"
            ),
            {"t": tenant},
        )
        await db.execute(text("ANALYZE leads"))
        await db.execute(text("ANALYZE deals"))
        checks = (
            (engine.leads_in_ids(c), "ix_leads_tenant_created", "created_at"),
            (engine.deals_won_ids(c), "ix_deals_won_at", "won_at"),
        )
        for ids, index, column in checks:
            compiled = ids.compile(dialect=postgresql.dialect(paramstyle="named"))
            plan = "\n".join(
                row[0] for row in await db.execute(text(f"EXPLAIN {compiled}"), compiled.params)
            )
            assert index in plan, plan
            # The period is an index condition (a range scan), not a filter applied row by row.
            assert "Index Cond: ((tenant_id = " in plan and f"({column} >= " in plan, plan
        await tx.rollback()


async def test_rep_figures_hold_for_any_team_size(
    client: httpx.AsyncClient, company: dict[str, Any], admin_engine: AsyncEngine
) -> None:
    """Each leaderboard line is that person's own figures, in the same few queries for 5 people
    or 500 (each person's figures side by side in one select outgrew Postgres's 1,664 columns at
    138 people), and the screens built on it keep working."""
    from sqlalchemy import event

    from janus_api.crm import analytics as engine
    from janus_api.crm.models import Lead
    from janus_api.org.overview import DEFAULT_CALENDAR

    owner = company["owner"]
    tenant = owner.tenant_id
    c = engine.context(
        engine.company_scope(tenant),
        DEFAULT_CALENDAR,
        engine.Filters(start=date(2025, 11, 1), end=date(2025, 11, 30)),
        may_assign=True,
    )
    statements: list[str] = []

    def counted(*args: Any) -> None:
        statements.append(args[2])

    async def check(db: Any, lines: list[Any]) -> None:
        """Every line equals its person's own figures, as the drill-downs count them."""
        minutes = engine._minutes(engine.FIRST_TOUCH, Lead.created_at)
        for line in lines:
            p = engine.person_ctx(c, line.owner_id)
            work = (
                engine.calls_ids,
                engine.connected_ids,
                engine.tasks_due_ids,
                engine.on_time_ids,
            )
            speed = await engine._percentiles(
                db,
                minutes,
                Lead.id,
                engine.leads_in_ids(p).where(engine.FIRST_TOUCH.is_not(None)),
                Lead.tenant_id == tenant,
            )
            assert (
                line.leads,
                line.open_leads,
                line.not_contacted,
                line.speed_median,
                [line.calls, line.connected, line.tasks_due, line.on_time],
                line.won,
                line.won_value,
                line.lost,
                line.open_value,
            ) == (
                await engine._count(db, engine.leads_in_ids(p)),
                await engine._count(db, engine.open_leads_ids(p)),
                await engine._count(db, engine.not_contacted_ids(p)),
                speed[0],
                [0] * 4
                if line.owner_id is None
                else [await engine._count(db, ids(p)) for ids in work],
                await engine._count(db, engine.deals_won_ids(p)),
                await engine._won_value(db, p, engine.deals_won_ids(p)),
                await engine._count(db, engine.deals_lost_ids(p)),
                await engine._won_value(db, p, engine.open_deal_ids(p)),
            ), line.name

    async def leaderboard() -> tuple[list[Any], int]:
        async with admin_engine.connect() as db:
            await db.execute(
                text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(tenant)}
            )
            statements.clear()
            event.listen(admin_engine.sync_engine, "before_cursor_execute", counted)
            try:
                lines = await engine.reps(db, c)  # type: ignore[arg-type]
            finally:
                event.remove(admin_engine.sync_engine, "before_cursor_execute", counted)
            return lines, len(statements)

    async def check_some(lines: list[Any]) -> None:
        async with admin_engine.connect() as db:
            await db.execute(
                text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(tenant)}
            )
            await check(db, lines)

    small, few = await leaderboard()
    await check_some(small)
    # The seeded team: a split deal, the pool, calls and tasks, so every figure is in play.
    assert len(small) == 5 and any(line.owner_id is None for line in small)
    assert {line.owner_id: line.won_value for line in small}[company["people"]["rb"]] == 40000

    # 500 more people, each with a lead this November; every other one won a deal, every fourth
    # deal split 70/30 with the person before, every third person logged a call.
    async with admin_engine.begin() as db:
        await db.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant)})
        await db.execute(
            text(
                "INSERT INTO users (name, email, password_hash, timezone, language,"
                " failed_login_count) SELECT 'Rep ' || g, 'rep' || g || '@example.com', 'x',"
                " 'Asia/Kolkata', 'en', 0 FROM generate_series(1, 500) g"
            )
        )
        await db.execute(
            text(
                "WITH r AS (INSERT INTO ingest_receipts (tenant_id, connection_id, idempotency_key,"
                " payload_hash, received_day) SELECT :t, (SELECT min(id) FROM source_connections"
                " WHERE tenant_id = :t), 'team-' || u.id, 'x', CURRENT_DATE FROM users u WHERE"
                " u.email LIKE 'rep%@example.com' RETURNING id, idempotency_key)"
                " INSERT INTO leads (tenant_id, crm_id, contact_id, receipt_id, source, stage,"
                " owner_id, requirement, created_at) SELECT :t, (SELECT id FROM crm_workspaces"
                " WHERE tenant_id = :t AND is_default), (SELECT min(id) FROM contacts WHERE"
                " tenant_id = :t), r.id, 'website', 'new', substr(r.idempotency_key, 6)::bigint,"
                " '', timestamptz '2025-11-08 10:00+05:30' FROM r"
            ),
            {"t": tenant},
        )
        await db.execute(
            text(
                "INSERT INTO deals (tenant_id, crm_id, lead_id, name, amount, stage, won_at,"
                " owner_id, version, lost_reason) SELECT tenant_id, crm_id, id, 'Team', 1000 +"
                " owner_id, 'won', timestamptz '2025-11-20 10:00+05:30', owner_id, 1, '' FROM"
                " leads WHERE tenant_id = :t AND owner_id % 2 = 0 AND receipt_id IN"
                " (SELECT id FROM ingest_receipts WHERE idempotency_key LIKE 'team-%')"
            ),
            {"t": tenant},
        )
        await db.execute(
            text(
                "INSERT INTO crm_deal_splits (tenant_id, deal_id, user_id, share_pct)"
                " SELECT tenant_id, id, owner_id, 70 FROM deals WHERE tenant_id = :t AND name ="
                " 'Team' AND owner_id % 4 = 0 UNION ALL SELECT tenant_id, id, owner_id - 1, 30"
                " FROM deals WHERE tenant_id = :t AND name = 'Team' AND owner_id % 4 = 0"
            ),
            {"t": tenant},
        )
        await db.execute(
            text(
                "INSERT INTO crm_activities (tenant_id, kind, subject, lead_id, owner_id,"
                " assigned_to, created_by, completed_by, due_at, completed_at, outcome, source,"
                " crm_id) SELECT tenant_id, 'call', 'call', id, owner_id, owner_id, owner_id,"
                " owner_id, timestamptz '2025-11-09 10:00+05:30', timestamptz '2025-11-09"
                " 10:00+05:30', 'connected', 'manual', crm_id FROM leads WHERE tenant_id = :t"
                " AND owner_id % 3 = 0 AND receipt_id IN (SELECT id FROM ingest_receipts WHERE"
                " idempotency_key LIKE 'team-%')"
            ),
            {"t": tenant},
        )

    large, many = await leaderboard()
    assert len(large) == 505
    assert many == few
    # The seeded team and some newcomers of each kind: a split deal's owner (100, 200, ...) and
    # the person before them (99, 199, ...), a whole deal (50, 150, ...), a call and no deal (51).
    seeded = {*company["people"].values(), None}
    await check_some(
        [line for line in large if line.owner_id in seeded or line.owner_id % 50 in (0, 49, 1)]
    )
    for path in (
        f"/v1/crm/analytics/reps?{NOV}",
        "/v1/portfolio/summary",
        "/v1/business/advisor",
    ):
        response = await client.get(path, headers=owner.headers)
        assert response.status_code == 200, (path, response.text[:300])
    rows = (await _get(client, owner, f"reps?{NOV}"))["rows"]
    assert len(rows) == 505
