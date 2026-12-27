"""Where an event goes and who gets it.

The route is chosen when the event arrives and copied onto the raw event (snapshot); processing
reads only the copy, so switching a source to another CRM never moves events already received.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.core.errors import ProcessingError
from janus_api.org.service import active_member
from janus_api.plugins import registry
from janus_api.plugins.models import PluginConnection, PluginRoute
from janus_api.sources.models import RawEvent, SourceConnection
from janus_api.sources.presets import contact_payload, value_at


def endpoint_mapping(route: PluginRoute, source: SourceConnection) -> list[dict[str, str]]:
    # A CSV source maps each file's own columns, so its mapping always comes from the source.
    if route.field_mapping and source.kind != "csv":
        return list(route.field_mapping)
    return list(source.field_mapping)


def _field_values(
    payload: dict[str, object], mapping: list[dict[str, str]], preset: str, flat: bool
) -> dict[str, str]:
    try:
        shaped = contact_payload(preset, payload)
    except ProcessingError:
        return {}
    values: dict[str, str] = {}
    for item in mapping:
        value = shaped.get(item["rawField"]) if flat else value_at(shaped, item["rawField"])
        if isinstance(value, (str, int, float)) and not isinstance(value, bool):
            values[item["mapsTo"]] = str(value).strip()
    return values


def field_value(
    name: str, fields: dict[str, str], payload: dict[str, object], flat: bool = False
) -> str | None:
    """A mapped contact field ("campaign") or, failing that, the provider's own field."""
    if name in fields:
        return fields[name]
    raw = payload.get(name) if flat else value_at(payload, name)
    if isinstance(raw, (str, int, float)) and not isinstance(raw, bool):
        return str(raw).strip()
    return None


def matches(
    rules: list[dict[str, Any]],
    fields: dict[str, str],
    payload: dict[str, object],
    flat: bool = False,
) -> bool:
    for rule in rules:
        wanted = {str(v).casefold() for v in rule.get("values", []) if isinstance(v, str)}
        value = field_value(str(rule.get("field", "")), fields, payload, flat)
        if value is None or value.casefold() not in wanted:
            return False
    return True


async def arrival_routes(
    db: AsyncSession, source: SourceConnection, payload: dict[str, object]
) -> tuple[PluginConnection | None, list[PluginRoute]]:
    """The routes this event goes to: every route switched on whose filter it passes. A chat
    number files everything in its one CRM; a CSV row goes to one CRM (the file's)."""
    if source.plugin_connection_id is None:
        return None, []
    plugin = await db.get(PluginConnection, source.plugin_connection_id)
    if plugin is None:
        return None, []
    routes = list(
        (
            await db.scalars(
                select(PluginRoute)
                .where(
                    PluginRoute.connection_id == plugin.id,
                    PluginRoute.workspace == "crm_sales",
                )
                .order_by(PluginRoute.id)
            )
        ).all()
    )
    spec = registry.PLUGINS.get(plugin.plugin)
    if source.kind == "oauth" or (spec and spec.single_route):
        # A chat is always filed: with no route it goes where the number itself says.
        return (plugin, routes[:1]) if routes else (None, [])
    flat = source.kind == "csv"
    chosen = []
    for route in routes:
        if not route.enabled:
            continue
        if route.filter:
            values = _field_values(payload, endpoint_mapping(route, source), source.preset, flat)
            if not matches(route.filter, values, payload, flat):
                continue
        chosen.append(route)
    return plugin, chosen[:1] if flat else chosen


def snapshot(route: PluginRoute, source: SourceConnection) -> dict[str, object]:
    return {
        "route_id": route.id,
        "plugin_connection_id": route.connection_id,
        "crm_id": route.crm_id,
        "stage": route.stage,
        "owner_rule": route.owner_rule,
        "owner_rules": dict(route.owner_rules or {}),
        "repeat_mode": route.repeat_mode,
        "source_label": route.source_label or None,
        "field_mapping": endpoint_mapping(route, source),
    }


async def route_turn(
    db: AsyncSession, tenant_id: int, route_id: int, members: list[int]
) -> int | None:
    """The next active person in the route's own round-robin. The route row is locked while the
    turn moves on, so two leads arriving together go to different people."""
    route = await db.scalar(select(PluginRoute).where(PluginRoute.id == route_id).with_for_update())
    if route is None or not members:
        return None
    for step in range(1, len(members) + 1):
        index = (route.rr_cursor + step) % len(members)
        if await active_member(db, tenant_id, members[index]):
            route.rr_cursor = index
            return members[index]
    return None


@dataclass
class OwnerPlan:
    owner_id: int | None
    # A row that names its owner: nobody else's rule applies.
    fixed: bool = False
    # Whether a turn (the route's or the CRM's round-robin) may pick the owner.
    rotate: bool = True
    rotation: Callable[[], Awaitable[int | None]] | None = None


def _as_int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


async def owner_plan(
    db: AsyncSession,
    event: RawEvent,
    fields: dict[str, str],
    payload: dict[str, object],
    flat: bool,
) -> OwnerPlan:
    """Who gets the lead, from the rule copied onto the event when it arrived.

    crm_rule     the CRM's own assignment (its round-robin when on), else the fallback person
    fixed        always the chosen person (a known customer still keeps their rep)
    round_robin  the route's people in turn
    by_field     the person set for the value of a field (city, product), else the CRM's rule
    """
    rules = dict(event.owner_rules or {})
    fallback = _as_int(rules.get("userId")) or event.owner_id
    rule = event.owner_rule or "crm_rule"
    if rule == "fixed":
        return OwnerPlan(_as_int(rules.get("userId")) or event.owner_id, rotate=False)
    if rule == "round_robin":
        members = [m for m in (_as_int(x) for x in rules.get("members") or []) if m]
        if members and event.route_id is not None:
            route_id, tenant_id = event.route_id, event.tenant_id

            async def turn() -> int | None:
                return await route_turn(db, tenant_id, route_id, members)

            return OwnerPlan(fallback, rotation=turn)
        return OwnerPlan(fallback)
    if rule == "by_field":
        value = field_value(str(rules.get("field") or ""), fields, payload, flat)
        for item in rules.get("rules") or []:
            if (
                isinstance(item, dict)
                and value is not None
                and str(item.get("value", "")).strip().casefold() == value.casefold()
            ):
                person = _as_int(item.get("userId"))
                if person and await active_member(db, event.tenant_id, person):
                    return OwnerPlan(person, rotate=False)
        return OwnerPlan(fallback)
    return OwnerPlan(fallback)


async def note_failure(db: AsyncSession, plugin_connection_id: int | None, words: str) -> None:
    """The last failure, in words, on the account it came from (the worker may only touch these
    columns)."""
    if plugin_connection_id is None:
        return
    await db.execute(
        text(
            "UPDATE plugin_connections SET last_error = :words, last_error_at = now() "
            "WHERE id = :id"
        ),
        {"words": words[:300], "id": plugin_connection_id},
    )
