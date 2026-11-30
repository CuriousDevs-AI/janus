"""Company notification defaults: Janus's defaults, then the company's, then each person's own
choice. A company change reaches everyone who did not choose otherwise; a person's choice wins;
reset follows the company again; a locked channel stays on; only settings:manage changes them."""

import importlib.util
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from janus_api.crm import notifications
from tests.conftest import Mailbox
from tests.helpers import signup
from tests.test_crm_phase2_leads import _from_source
from tests.test_notification_prefs import _fake_push
from tests.test_notifications import _events, _team, worker  # noqa: F401  (fixture)

MINE = "/v1/notifications/preferences"
COMPANY = "/v1/notifications/company-defaults"


def _by_kind(body: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["kind"]: item for item in body["items"]}


async def _mine(client: httpx.AsyncClient, who: dict[str, str]) -> dict[str, dict[str, Any]]:
    got = await client.get(MINE, headers=who)
    assert got.status_code == 200, got.text
    return _by_kind(got.json())


async def _set_company(
    client: httpx.AsyncClient, who: dict[str, str], *items: dict[str, Any]
) -> httpx.Response:
    return await client.put(COMPANY, headers=who, json={"items": list(items)})


async def test_a_company_default_reaches_people_who_did_not_choose(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    got = await client.get(COMPANY, headers=owner.headers)
    assert got.status_code == 200, got.text
    start = _by_kind(got.json())
    assert start["lead_assigned"]["email"] is False and start["lead_assigned"]["locked"] == []
    assert start["lead_assigned"]["lockable"] == ["inApp", "push"]
    assert start["customer_waiting"]["email"] is None

    saved = await _set_company(
        client,
        owner.headers,
        {"kind": "lead_assigned", "email": True, "inApp": False},
        {"kind": "quote_viewed", "inApp": False},
    )
    assert saved.status_code == 200, saved.text
    assert _by_kind(saved.json())["lead_assigned"]["email"] is True

    mine = await _mine(client, rep)
    assert mine["lead_assigned"]["email"] is True
    assert mine["lead_assigned"]["companyDefault"]["email"] is True
    assert mine["lead_assigned"]["ownChoice"] == []
    assert mine["quote_viewed"]["inApp"] is False
    assert (await client.get(MINE, headers=rep)).json()["saved"] is False

    # The bell follows it too: a lead given to you is now left out of it.
    await _from_source(owner.tenant_id, "9000003101", owner_id=rep_id)
    assert await _events(client, rep) == []
    assert (await client.get("/v1/notifications/unread", headers=rep)).json()["unreadEvents"] == 0

    # Recorded in the company's audit log, in words.
    async with admin_engine.connect() as db:
        details = await db.scalar(
            text(
                "SELECT details->>'changes' FROM audit_log WHERE tenant_id = :t "
                "AND action = 'organization.notification_defaults_updated'"
            ),
            {"t": owner.tenant_id},
        )
    assert details is not None
    assert "Lead given to you: email on" in details and "Quote opened: bell off" in details
    assert "Lead given to you: bell off" in details


async def test_your_own_choice_wins_and_reset_follows_the_company_again(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _ = await _team(client, mailbox, admin_engine)
    await client.put(MINE, headers=rep, json={"items": [{"kind": "lead_assigned", "push": False}]})
    await _set_company(
        client, owner.headers, {"kind": "lead_assigned", "push": True, "email": True}
    )
    mine = await _mine(client, rep)
    # Their own "off" wins; the email they never touched follows the company.
    assert mine["lead_assigned"]["push"] is False
    assert mine["lead_assigned"]["email"] is True
    assert mine["lead_assigned"]["ownChoice"] == ["push"]

    reset = await client.put(
        MINE, headers=rep, json={"items": [{"kind": "lead_assigned", "reset": ["push"]}]}
    )
    assert reset.status_code == 200, reset.text
    lead = _by_kind(reset.json())["lead_assigned"]
    assert lead["push"] is True and lead["ownChoice"] == []
    assert reset.json()["saved"] is False

    # And a later company change reaches them again.
    await _set_company(client, owner.headers, {"kind": "lead_assigned", "push": False})
    assert (await _mine(client, rep))["lead_assigned"]["push"] is False

    # Only what each person changed is kept in their row.
    async with admin_engine.connect() as db:
        rows = (await db.execute(text("SELECT prefs FROM user_notification_prefs"))).all()
    assert [r[0] for r in rows] == [{}]


async def test_a_locked_channel_stays_on_for_everyone(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    await client.put(MINE, headers=rep, json={"items": [{"kind": "lead_assigned", "inApp": False}]})
    locked = await _set_company(
        client, owner.headers, {"kind": "lead_assigned", "locked": ["inApp"]}
    )
    assert locked.status_code == 200, locked.text
    assert _by_kind(locked.json())["lead_assigned"]["locked"] == ["inApp"]

    mine = await _mine(client, rep)
    assert mine["lead_assigned"]["inApp"] is True and mine["lead_assigned"]["locked"] == ["inApp"]
    assert "inApp" not in mine["lead_assigned"]["ownChoice"]
    refused = await client.put(
        MINE, headers=rep, json={"items": [{"kind": "lead_assigned", "inApp": False}]}
    )
    assert refused.status_code == 422 and refused.json()["error"]["code"] == "notification_locked"
    await _from_source(owner.tenant_id, "9000003201", owner_id=rep_id)
    assert len(await _events(client, rep)) == 1

    # Email is each person's call; a locked channel cannot be off by default.
    no_email = await _set_company(
        client, owner.headers, {"kind": "quote_viewed", "locked": ["email"]}
    )
    assert no_email.status_code == 422
    off = await _set_company(client, owner.headers, {"kind": "lead_assigned", "inApp": False})
    assert off.status_code == 422

    # Unlocked: the person's own earlier choice applies again.
    await _set_company(client, owner.headers, {"kind": "lead_assigned", "locked": []})
    assert (await _mine(client, rep))["lead_assigned"]["inApp"] is False


async def test_only_the_owner_and_admins_change_them_and_other_companies_are_untouched(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner, rep, _ = await _team(client, mailbox, admin_engine)
    assert (await client.get(COMPANY, headers=rep)).status_code == 403
    tried = await _set_company(client, rep, {"kind": "lead_assigned", "email": True})
    assert tried.status_code == 403
    assert (await client.get(COMPANY)).status_code == 401

    other = await signup(client, mailbox, "other-owner@example.com")
    assert other.tenant_id != owner.tenant_id
    await _set_company(client, owner.headers, {"kind": "lead_assigned", "email": True})
    theirs = _by_kind((await client.get(COMPANY, headers=other.headers)).json())
    assert theirs["lead_assigned"]["email"] is False
    assert (await _mine(client, other.headers))["lead_assigned"]["email"] is False

    # The database keeps each company to its own row.
    async with admin_engine.connect() as db:
        await db.execute(text("SET ROLE janus_app"))
        await db.execute(
            text("SELECT set_config('app.tenant_id', :t, false)"), {"t": str(other.tenant_id)}
        )
        assert await db.scalar(text("SELECT count(*) FROM company_notification_defaults")) == 0
        await db.rollback()


async def test_the_worker_sends_what_the_three_layers_resolve_to(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    worker: async_sessionmaker[AsyncSession],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner, rep, rep_id = await _team(client, mailbox, admin_engine)
    await _set_company(
        client, owner.headers, {"kind": "lead_assigned", "push": False, "email": True}
    )
    sent = await _fake_push(monkeypatch)
    before = len(mailbox.messages)
    await _from_source(owner.tenant_id, "9000003301", owner_id=rep_id)
    assert await notifications.push_once(worker) is True
    assert sent == []
    assert [m[0] for m in mailbox.messages[before:]] == ["rep@example.com"]

    # The rep's own choice wins over the company's.
    await client.put(
        MINE, headers=rep, json={"items": [{"kind": "lead_assigned", "push": True, "email": False}]}
    )
    before = len(mailbox.messages)
    await _from_source(owner.tenant_id, "9000003302", owner_id=rep_id)
    assert await notifications.push_once(worker) is True
    assert [user for user, _ in sent] == [rep_id]
    assert mailbox.messages[before:] == []


def test_the_migration_keeps_only_what_people_changed() -> None:
    path = Path(__file__).parents[1] / "migrations/versions/0270_company_notification_defaults.py"
    spec = importlib.util.spec_from_file_location("m0270", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    full = {
        "lead_assigned": {"in_app": True, "push": False, "email": False},
        "quote_viewed": {"in_app": True, "push": False, "email": False},
        "customer_waiting": {"in_app": False, "push": True},
    }
    assert module._only_changed(full) == {
        "lead_assigned": {"push": False},
        "customer_waiting": {"in_app": False},
    }
    assert module._only_changed({}) == {}
