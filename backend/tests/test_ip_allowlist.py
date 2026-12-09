"""A company's approved networks: who may change them, what they let in, and what they leave
alone (public webhooks, /health, other companies)."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from janus_api.auth import ip_allowlist
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.main import app
from tests.conftest import Mailbox
from tests.helpers import PASSWORD, Account, accept_new, invite, signup
from tests.test_ingestion import deliver, source

OFFICE = {"cidr": "203.0.113.0/24", "label": "Head office"}
VPN = {"cidr": "2001:db8:abcd::/48", "label": "VPN"}
HERE = {"cidr": "127.0.0.1", "label": "This computer"}


@pytest.fixture(autouse=True)
def fresh_block_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ip_allowlist, "_last_blocked", {})


@asynccontextmanager
async def at(ip: str) -> AsyncIterator[httpx.AsyncClient]:
    """A client whose requests come from this address."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=(ip, 40000)),
        base_url="http://test",
        headers={"user-agent": "Janus tests"},
    ) as client:
        yield client


async def put(
    client: httpx.AsyncClient, account: Account | dict[str, str], **body: Any
) -> httpx.Response:
    headers = account.headers if isinstance(account, Account) else account
    return await client.put("/v1/security/networks", headers=headers, json=body)


async def switch_on(client: httpx.AsyncClient, owner: Account) -> None:
    response = await put(client, owner, enabled=True, entries=[HERE, OFFICE, VPN])
    assert response.status_code == 200, response.text


async def audit_count(admin_engine: AsyncEngine, action: str) -> int:
    async with admin_engine.connect() as db:
        return int(
            await db.scalar(text("SELECT count(*) FROM audit_log WHERE action = :a"), {"a": action})
            or 0
        )


async def test_owner_sets_networks_and_only_they_get_in(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    rules = (await client.get("/v1/security/networks", headers=owner.headers)).json()
    assert rules["enabled"] is False and rules["entries"] == []
    assert rules["currentIp"] == "127.0.0.1" and rules["canEdit"] is True

    # Lockout safety: the Owner's own address must be in the list before it goes on.
    refused = await put(client, owner, enabled=True, entries=[OFFICE])
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "would_lock_out"
    assert "add your current IP 127.0.0.1 first" in refused.json()["error"]["message"]
    # Allow-everything and nonsense are refused with the reason.
    for cidr in ("0.0.0.0/0", "::/0"):
        wide = await put(client, owner, enabled=True, entries=[HERE, {"cidr": cidr}])
        assert wide.status_code == 422 and "every address" in wide.json()["error"]["message"]
    too_wide = await put(client, owner, entries=[{"cidr": "10.0.0.0/7"}])
    assert too_wide.status_code == 422 and "too wide" in too_wide.json()["error"]["message"]
    junk = await put(client, owner, entries=[{"cidr": "office wifi"}])
    assert junk.status_code == 422 and "not an IP address" in junk.json()["error"]["message"]
    many = [{"cidr": f"198.51.100.{n}"} for n in range(101)]
    assert (await put(client, owner, entries=many)).status_code == 422
    assert (await put(client, owner, enabled=True, entries=[])).status_code == 422

    await switch_on(client, owner)
    rules = (await client.get("/v1/security/networks", headers=owner.headers)).json()
    assert rules["enabled"] is True and rules["currentIpAllowed"] is True
    assert [e["cidr"] for e in rules["entries"]] == [
        "127.0.0.1/32",
        "203.0.113.0/24",
        "2001:db8:abcd::/48",
    ]
    assert rules["entries"][1]["label"] == "Head office"
    assert await audit_count(admin_engine, "organization.network_rules_updated") == 1

    # CIDR and IPv6 matching.
    for ip in ("203.0.113.77", "2001:db8:abcd:12::5"):
        async with at(ip) as inside:
            assert (await inside.get("/v1/me", headers=owner.headers)).status_code == 200, ip
    async with at("198.51.100.9") as outside:
        blocked = await outside.get("/v1/me", headers=owner.headers)
        assert blocked.status_code == 403
        assert blocked.json()["error"] == {
            "code": "network_not_allowed",
            "message": "Your company only allows sign-in from its approved networks."
            " You are on 198.51.100.9. Ask your company's Owner to add it.",
        }
        assert (await outside.get("/v1/leads", headers=owner.headers)).status_code == 403
        # Recorded once, not on every request.
        assert await audit_count(admin_engine, "auth.request_blocked_network") == 1
        # Signing in and refreshing from there are refused too.
        login = await outside.post(
            "/v1/auth/login", json={"email": owner.email, "password": PASSWORD}
        )
        assert login.status_code == 403 and login.json()["error"]["code"] == "network_not_allowed"
        assert await audit_count(admin_engine, "auth.sign_in_blocked_network") == 1
        refresh = await outside.post("/v1/auth/refresh", json={"refresh_token": owner.refresh})
        assert refresh.status_code == 403
    async with at("203.0.113.8") as inside:
        login = await inside.post(
            "/v1/auth/login", json={"email": owner.email, "password": PASSWORD}
        )
        assert login.status_code == 200, login.text

    # While on, an edit that would leave the Owner outside is refused; the list is unchanged.
    dropped = await put(client, owner, entries=[OFFICE])
    assert dropped.status_code == 409 and dropped.json()["error"]["code"] == "would_lock_out"
    rules = (await client.get("/v1/security/networks", headers=owner.headers)).json()
    assert len(rules["entries"]) == 3

    # Signing out still works from anywhere.
    async with at("198.51.100.9") as outside:
        assert (await outside.post("/v1/auth/logout", headers=owner.headers)).status_code == 200


async def test_members_are_held_too_and_only_the_owner_changes_it(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    admin = await accept_new(
        client, await invite(client, mailbox, owner, "admin@example.com", "admin")
    )
    rules = (await client.get("/v1/security/networks", headers=admin)).json()
    assert rules["canEdit"] is False
    forbidden = await put(client, admin, enabled=True, entries=[HERE])
    assert forbidden.status_code == 403
    await switch_on(client, owner)
    async with at("198.51.100.20") as outside:
        assert (await outside.get("/v1/me", headers=admin)).status_code == 403
    async with at("203.0.113.20") as inside:
        assert (await inside.get("/v1/me", headers=admin)).status_code == 200


async def test_webhooks_health_and_other_companies_are_not_affected(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    owner = await signup(client, mailbox)
    connection = await source(client, owner)
    await switch_on(client, owner)
    async with at("198.51.100.9") as outside:
        assert (await outside.get("/health")).status_code == 200
        delivered = await deliver(outside, connection, {"name": "Asha", "phone": "98765 43210"})
        assert delivered.status_code == 202, delivered.text
        # Another company, without a list, signs up and works from the same address.
        other = await signup(outside, mailbox, "other@example.com")
        assert (await outside.get("/v1/me", headers=other.headers)).status_code == 200
        rules = (await outside.get("/v1/security/networks", headers=other.headers)).json()
        assert rules["enabled"] is False


async def test_api_keys_are_held_to_the_approved_networks(
    client: httpx.AsyncClient, mailbox: Mailbox
) -> None:
    from tests.test_public_api import _auth, _key

    owner = await signup(client, mailbox)
    key = await _key(client, owner, ["leads:read"])
    await switch_on(client, owner)
    async with at("203.0.113.8") as inside:
        assert (await inside.get("/public/v1/leads", headers=_auth(key))).status_code == 200
    async with at("198.51.100.9") as outside:
        refused = await outside.get("/public/v1/leads", headers=_auth(key))
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "network_not_allowed"


async def test_support_can_switch_it_off(client: httpx.AsyncClient, mailbox: Mailbox) -> None:
    owner = await signup(client, mailbox)
    await switch_on(client, owner)
    async with at("198.51.100.9") as outside:
        assert (await outside.get("/v1/me", headers=owner.headers)).status_code == 403
        assert await ip_allowlist.switch_off(owner.tenant_id) is True
        assert (await outside.get("/v1/me", headers=owner.headers)).status_code == 200
    assert await ip_allowlist.switch_off(owner.tenant_id) is False


async def test_client_address_header_only_from_a_trusted_proxy(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    named = {**owner.headers, "X-Janus-Client-IP": "203.0.113.5"}
    rules = (await client.get("/v1/security/networks", headers=named)).json()
    assert rules["currentIp"] == "127.0.0.1" and rules["addressSeenByServer"] is True
    monkeypatch.setattr(get_settings(), "trusted_proxies", ["127.0.0.0/8"])
    rules = (await client.get("/v1/security/networks", headers=named)).json()
    assert rules["currentIp"] == "203.0.113.5" and rules["addressSeenByServer"] is False
    # A peer that is not a trusted proxy cannot name its own address.
    async with at("198.51.100.9") as outside:
        rules = (await outside.get("/v1/security/networks", headers=named)).json()
        assert rules["currentIp"] == "198.51.100.9"
    # Through the proxy, the list sees the browser's address.
    response = await put(client, named, enabled=True, entries=[OFFICE])
    assert response.status_code == 200, response.text
    elsewhere = {**owner.headers, "X-Janus-Client-IP": "198.51.100.9"}
    assert (await client.get("/v1/me", headers=elsewhere)).status_code == 403
    assert (await client.get("/v1/me", headers=named)).status_code == 200


async def test_production_needs_the_real_address(
    client: httpx.AsyncClient, mailbox: Mailbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signup(client, mailbox)
    monkeypatch.setattr(get_settings(), "environment", "production")
    refused = await put(client, owner, enabled=True, entries=[HERE])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "address_unknown"


def test_matching_rules() -> None:
    entries = [OFFICE, VPN]
    assert ip_allowlist.covers(entries, "203.0.113.255")
    assert not ip_allowlist.covers(entries, "203.0.114.1")
    assert ip_allowlist.covers(entries, "::ffff:203.0.113.9")  # IPv4 written as IPv6
    assert ip_allowlist.covers(entries, "2001:db8:abcd:ffff::1")
    assert not ip_allowlist.covers(entries, "2001:db8:abce::1")
    assert not ip_allowlist.covers(entries, "unknown")
    assert str(ip_allowlist.parse_network("203.0.113.7/24")) == "203.0.113.0/24"
    assert str(ip_allowlist.parse_network("2001:DB8::1")) == "2001:db8::1/128"
    with pytest.raises(ApiError):
        ip_allowlist.parse_network("::/8")


async def test_a_switch_refused_for_networks_keeps_you_where_you_were(
    client: httpx.AsyncClient, mailbox: Mailbox, admin_engine: AsyncEngine
) -> None:
    owner = await signup(client, mailbox)
    created = await client.post(
        "/v1/portfolio/companies", headers=owner.headers, json={"name": "Pune Retail"}
    )
    assert created.status_code == 201, created.text
    second = int(created.json()["id"])
    switched = await client.post(
        "/v1/me/switch-tenant", headers=owner.headers, json={"tenant_id": second}
    )
    assert switched.status_code == 200, switched.text
    in_second = {"Authorization": f"Bearer {switched.json()['access_token']}"}
    # A successful switch signs the old session out.
    assert (await client.get("/v1/me", headers=owner.headers)).status_code == 401
    assert (await put(client, in_second, enabled=True, entries=[HERE])).status_code == 200

    async with at("198.51.100.9") as outside:
        first = await client.post(
            "/v1/auth/login", json={"email": owner.email, "password": PASSWORD}
        )
        assert first.status_code == 200, first.text
        mine = {"Authorization": f"Bearer {first.json()['access_token']}"}
        me = (await client.get("/v1/me", headers=mine)).json()
        assert me["tenant"]["id"] == str(owner.tenant_id)
        refused = await outside.post(
            "/v1/me/switch-tenant", headers=mine, json={"tenant_id": second}
        )
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "network_not_allowed"
        assert await audit_count(admin_engine, "auth.sign_in_blocked_network") == 1
        # Still signed in to the company she was in.
        assert (await outside.get("/v1/me", headers=mine)).status_code == 200
