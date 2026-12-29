"""Every plugin Janus knows, in catalogue order. Adding a plugin family: one module under
plugins/catalog/ and one line here."""

from janus_api.core.config import Settings
from janus_api.core.errors import ApiError
from janus_api.plugins.catalog import (
    CATEGORIES,
    Method,
    Plugin,
    ads,
    automation,
    commerce,
    data,
    email,
    finance,
    forms,
    later,
    marketplaces,
    messaging,
    productivity,
    telephony,
)

FAMILIES = (
    marketplaces.PLUGINS,
    ads.PLUGINS,
    messaging.PLUGINS,
    email.PLUGINS,
    forms.PLUGINS,
    telephony.PLUGINS,
    automation.PLUGINS,
    data.PLUGINS,
    finance.PLUGINS,
    productivity.PLUGINS,
    commerce.PLUGINS,
    later.PLUGINS,
)

PLUGINS: dict[str, Plugin] = {}
for family in FAMILIES:
    for plugin in family:
        if plugin.key in PLUGINS:
            raise RuntimeError(f"Plugin {plugin.key} is listed twice")
        if plugin.category not in CATEGORIES:
            raise RuntimeError(f"Plugin {plugin.key} has an unknown category")
        PLUGINS[plugin.key] = plugin


def get(key: str) -> Plugin:
    plugin = PLUGINS.get(key)
    if plugin is None:
        raise ApiError("unknown_plugin", "Janus has no plugin by that name.", 404)
    return plugin


def method_gaps(plugin: Plugin, settings: Settings) -> dict[Method, str]:
    """Connect methods this deployment cannot offer yet, with the honest reason."""
    gaps: dict[Method, str] = {}
    for requirement in plugin.requirements:
        reason = requirement.missing(settings)
        if reason:
            gaps[requirement.method] = reason
    return gaps


def availability(plugin: Plugin, settings: Settings) -> tuple[str, str]:
    """("available" | "needs_approval" | "coming_next" | "later", what to say about it)."""
    if plugin.stage == "next":
        return "coming_next", plugin.note or "Being built now."
    if plugin.stage == "later":
        return "later", plugin.note or "Planned for a later release."
    gaps = method_gaps(plugin, settings)
    if gaps and len(gaps) == len(plugin.methods):
        return "needs_approval", next(iter(gaps.values()))
    return "available", ""
