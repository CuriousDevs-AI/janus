"""Numbers and inboxes are read for the request's own company even where RLS does not apply
(a role that bypasses it): the CRM audit's finding on whatsapp/service.py."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.whatsapp import service
from janus_api.whatsapp.providers import email as email_provider
from tests.conftest import Mailbox
from tests.helpers import signup
from tests.test_chat_email import FakeSmtp


async def test_numbers_are_filtered_by_company_not_only_by_rls(
    client: httpx.AsyncClient,
    mailbox: Mailbox,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(email_provider, "_smtp", lambda account: FakeSmtp())
    made = {}
    for name in ("one", "two"):
        owner = await signup(client, mailbox, f"{name}@example.com")
        box = await client.post(
            "/v1/whatsapp/numbers/email",
            headers=owner.headers,
            json={
                "address": f"sales@{name}.example",
                "smtpHost": "smtp.example.com",
                "smtpPassword": "app-password",
            },
        )
        assert box.status_code == 201, box.text
        made[name] = (owner, box.json()["id"])
    owner, _ = made["one"]
    _, other_box = made["two"]
    # The admin role bypasses RLS: only the explicit filter keeps company two's inbox out.
    async with AsyncSession(admin_engine) as db, db.begin():
        await set_context(db, tenant_id=owner.tenant_id)
        rows = await service.all_numbers(db)
        assert [r.tenant_id for r in rows] == [owner.tenant_id]
        with pytest.raises(ApiError):
            await service.number(db, int(other_box))
        assert (await service.number(db)).tenant_id == owner.tenant_id
