"""The company's approved networks: the Owner may allow sign-in only from listed addresses and
ranges (an office, a VPN). Kept on the company row (migration 0260), next to the rest of its
sign-in policy, and read in the same query that already checks the policy on every signed-in
request (two_step.enforce_policy), so it adds no query; the parsed list is cached by its contents,
so an edit applies on the very next request on every API worker.

What is not signed in is not checked: public webhooks, /health, plugin and form endpoints that
take their own keys, and the worker never pass through it.

Recovery, if the Owner's own network changes while the list is on: whoever runs Janus switches
it off for that company with

    python -m janus_api.auth.ip_allowlist off <company id>

(run in the API's environment, as the API's database role). It is recorded in the company's
activity log. The Owner is not exempt from the list, because an exemption would let anyone with
the Owner's password in from anywhere, which is what the list is there to stop.
"""

import argparse
import asyncio
import ipaddress
import time
from functools import lru_cache
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.service import record
from janus_api.auth import schemas
from janus_api.auth.models import User
from janus_api.core.config import get_settings
from janus_api.core.errors import ApiError
from janus_api.core.tenancy import set_context
from janus_api.org.models import Tenant

MAX_ENTRIES = 100
# Wider than this is not "a network of the company's": a /8 is sixteen million addresses.
MIN_PREFIX = {4: 8, 6: 16}
# A blocked request is recorded once per person, company and address in this many seconds.
BLOCK_AUDIT_SECONDS = 600
_last_blocked: dict[tuple[str, int, int | None, str], float] = {}

Network = ipaddress.IPv4Network | ipaddress.IPv6Network
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def address(value: str) -> Address | None:
    try:
        parsed = ipaddress.ip_address(value.strip().split("%", 1)[0])
    except ValueError:
        return None
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped:
        return parsed.ipv4_mapped
    return parsed


def parse_network(value: str) -> Network:
    """One address or range, as typed; raises ApiError with what is wrong with it."""
    text = value.strip()
    try:
        network = ipaddress.ip_network(text, strict=False)
    except ValueError as error:
        raise ApiError(
            "validation_error",
            f"{text or 'An empty entry'} is not an IP address or range, like 203.0.113.7,"
            " 203.0.113.0/24 or 2001:db8::/48.",
            422,
        ) from error
    if network.prefixlen == 0:
        raise ApiError(
            "validation_error",
            f"{network} allows every address on the internet, which is the same as switching"
            " this off. List your office or VPN addresses instead.",
            422,
        )
    if network.prefixlen < MIN_PREFIX[network.version]:
        raise ApiError(
            "validation_error",
            f"{network} is far too wide to be your company's network. Use a range of"
            f" /{MIN_PREFIX[network.version]} or narrower.",
            422,
        )
    if network.is_unspecified or network.is_multicast:
        raise ApiError(
            "validation_error", f"{network} is not an address anyone signs in from.", 422
        )
    return network


@lru_cache(maxsize=512)
def _networks(cidrs: tuple[str, ...]) -> tuple[Network, ...]:
    return tuple(ipaddress.ip_network(cidr, strict=False) for cidr in cidrs)


def _cidrs(entries: Any) -> tuple[str, ...]:
    if not isinstance(entries, list):
        return ()
    return tuple(
        str(entry["cidr"]) for entry in entries if isinstance(entry, dict) and entry.get("cidr")
    )


def covers(entries: Any, ip: str) -> bool:
    found = address(ip)
    if found is None:
        return False
    return any(found in network for network in _networks(_cidrs(entries)))


def blocked_message(ip: str) -> str:
    return (
        "Your company only allows sign-in from its approved networks."
        f" You are on {ip}. Ask your company's Owner to add it."
    )


def _should_record(action: str, tenant_id: int, user_id: int | None, ip: str) -> bool:
    key, moment = (action, tenant_id, user_id, ip), time.monotonic()
    last = _last_blocked.get(key)
    if last is not None and moment - last < BLOCK_AUDIT_SECONDS:
        return False
    if len(_last_blocked) > 10_000:
        _last_blocked.clear()
    _last_blocked[key] = moment
    return True


def check(
    db: AsyncSession,
    *,
    enabled: bool,
    entries: Any,
    tenant_id: int,
    user_id: int | None,
    ip: str,
    sign_in: bool = False,
) -> None:
    """Raises 403 when the company's list is on and this address is not in it."""
    if not enabled or covers(entries, ip):
        return
    action = "auth.sign_in_blocked_network" if sign_in else "auth.request_blocked_network"
    recorded = _should_record(action, tenant_id, user_id, ip)
    if recorded:
        record(db, action, user_id=user_id, tenant_id=tenant_id, ip=ip[:45])
    raise ApiError("network_not_allowed", blocked_message(ip), 403, commit=recorded)


async def check_sign_in(db: AsyncSession, tenant_id: int, user_id: int, ip: str) -> None:
    """Before a session for this company is issued (sign-in, two-step, switching company,
    accepting an invitation)."""
    await check_company(db, tenant_id, user_id, ip, sign_in=True)


async def check_company(
    db: AsyncSession, tenant_id: int, user_id: int, ip: str, *, sign_in: bool = False
) -> None:
    """The company's approved networks for one request without a session (an API key's)."""
    row = (
        await db.execute(
            select(Tenant.ip_allowlist_enabled, Tenant.ip_allowlist).where(Tenant.id == tenant_id)
        )
    ).first()
    if row is None:
        return
    check(
        db,
        enabled=bool(row[0]),
        entries=row[1],
        tenant_id=tenant_id,
        user_id=user_id,
        ip=ip,
        sign_in=sign_in,
    )


# --- The Owner's settings ----------------------------------------------------------------------


def rules_out(tenant: Tenant, role: str, ip: str, via_proxy: bool) -> schemas.NetworkRules:
    entries = tenant.ip_allowlist if isinstance(tenant.ip_allowlist, list) else []
    return schemas.NetworkRules(
        enabled=tenant.ip_allowlist_enabled,
        entries=[
            schemas.NetworkEntry(cidr=str(entry.get("cidr", "")), label=str(entry.get("label", "")))
            for entry in entries
            if isinstance(entry, dict)
        ],
        currentIp=ip,
        currentIpAllowed=covers(entries, ip),
        addressSeenByServer=not via_proxy,
        canEdit=role == "owner",
        maxEntries=MAX_ENTRIES,
    )


async def rules(
    db: AsyncSession, tenant_id: int, role: str, ip: str, via_proxy: bool
) -> schemas.NetworkRules:
    tenant = await db.get(Tenant, tenant_id)
    if tenant is None:
        raise ApiError("not_found", "Company not found.", 404)
    return rules_out(tenant, role, ip, via_proxy)


async def set_rules(
    db: AsyncSession,
    user: User,
    tenant_id: int,
    role: str,
    data: schemas.NetworkRulesUpdate,
    ip: str,
    via_proxy: bool,
) -> schemas.NetworkRules:
    from janus_api.org.service import lock_workspace

    if role != "owner":
        raise ApiError("forbidden", "Only the Owner can change the approved networks.", 403)
    tenant = await lock_workspace(db, tenant_id, user.id, "settings:manage")
    entries = tenant.ip_allowlist if isinstance(tenant.ip_allowlist, list) else []
    if data.entries is not None:
        if len(data.entries) > MAX_ENTRIES:
            raise ApiError(
                "validation_error", f"List no more than {MAX_ENTRIES} addresses and ranges.", 422
            )
        seen: set[str] = set()
        entries = []
        for item in data.entries:
            cidr = str(parse_network(item.cidr))
            if cidr in seen:
                raise ApiError("validation_error", f"{cidr} is listed twice.", 422)
            seen.add(cidr)
            entries.append({"cidr": cidr, "label": item.label.strip()})
    enabled = tenant.ip_allowlist_enabled if data.enabled is None else data.enabled
    if enabled:
        if not entries:
            raise ApiError("validation_error", "Add at least one address or range first.", 422)
        if not covers(entries, ip):
            raise ApiError(
                "would_lock_out",
                f"You would be locked out: add your current IP {ip} first.",
                409,
            )
        if not via_proxy and get_settings().environment == "production":
            # Every browser's request reaches the API through the web app, so without a trusted
            # proxy the address here is the web app's own, and the list would mean nothing.
            raise ApiError(
                "address_unknown",
                f"Janus cannot see your network's address yet (it sees {ip}, its own web"
                " server). Ask whoever runs Janus to set JANUS_TRUSTED_PROXIES and"
                " JANUS_CLIENT_IP_FROM, then try again.",
                409,
            )
    changed: dict[str, str | int | bool] = {}
    if enabled != tenant.ip_allowlist_enabled:
        tenant.ip_allowlist_enabled = enabled
        changed["enabled"] = enabled
    before = {entry.get("cidr") for entry in tenant.ip_allowlist or [] if isinstance(entry, dict)}
    after = {entry["cidr"] for entry in entries}
    if entries != (tenant.ip_allowlist or []):
        tenant.ip_allowlist = entries
        changed["count"] = len(entries)
        if added := sorted(after - before):
            changed["added"] = ", ".join(added)[:500]
        if removed := sorted(str(cidr) for cidr in before - after):
            changed["removed"] = ", ".join(removed)[:500]
    if changed:
        record(
            db,
            "organization.network_rules_updated",
            tenant_id=tenant_id,
            user_id=user.id,
            ip=ip[:45],
            details=changed,
        )
        await db.flush()
    return rules_out(tenant, role, ip, via_proxy)


# --- Recovery, for whoever runs Janus ----------------------------------------------------------


async def switch_off(tenant_id: int) -> bool:
    """Switches the list off for one company (the list itself is kept). True if it was on."""
    from janus_api.core.db import session_factory

    async with session_factory()() as db, db.begin():
        await set_context(db, tenant_id=tenant_id)
        tenant = await db.scalar(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update(key_share=True)
        )
        if tenant is None:
            raise SystemExit(f"No company with id {tenant_id}.")
        was_on = tenant.ip_allowlist_enabled
        if was_on:
            tenant.ip_allowlist_enabled = False
            record(
                db,
                "organization.network_rules_updated",
                tenant_id=tenant_id,
                details={"enabled": False, "by_support": True},
            )
        return was_on


def main() -> None:
    parser = argparse.ArgumentParser(description="The company's approved networks (recovery).")
    sub = parser.add_subparsers(dest="command", required=True)
    off = sub.add_parser("off", help="Switch the approved-networks rule off for one company.")
    off.add_argument("tenant_id", type=int)
    args = parser.parse_args()
    was_on = asyncio.run(switch_off(args.tenant_id))
    print("Switched off." if was_on else "It was already off.")


if __name__ == "__main__":
    main()
