"""Variable catalogue and renderer for templates, sequences, automations and AI.

One catalogue of CRM fields, used everywhere a template is rendered. Each variable
maps to a CRM field path. The renderer takes a template + record and produces the
provider payload, applying fallbacks and failing clearly when required.
"""

from __future__ import annotations

import re
from typing import Any

VARIABLE_CATALOGUE: list[dict[str, str]] = [
    {"key": "contact.first_name", "label": "First Name", "group": "Contact", "sample": "Priya"},
    {"key": "contact.last_name", "label": "Last Name", "group": "Contact", "sample": "Sharma"},
    {
        "key": "contact.full_name",
        "label": "Full Name",
        "group": "Contact",
        "sample": "Priya Sharma",
    },
    {"key": "contact.email", "label": "Email", "group": "Contact", "sample": "priya@example.com"},
    {"key": "contact.phone", "label": "Phone", "group": "Contact", "sample": "+919876543210"},
    {"key": "contact.company", "label": "Company", "group": "Contact", "sample": "Acme Corp"},
    {"key": "company.name", "label": "Company Name", "group": "Company", "sample": "Acme Corp"},
    {
        "key": "company.address",
        "label": "Company Address",
        "group": "Company",
        "sample": "123 Main St, Mumbai",
    },
    {"key": "deal.name", "label": "Deal Name", "group": "Deal", "sample": "Enterprise License"},
    {"key": "deal.value", "label": "Deal Value", "group": "Deal", "sample": "₹50,000"},
    {
        "key": "deal.expected_close",
        "label": "Expected Close Date",
        "group": "Deal",
        "sample": "2026-12-15",
    },
    {"key": "deal.stage", "label": "Deal Stage", "group": "Deal", "sample": "Proposal"},
    {"key": "lead.stage", "label": "Lead Stage", "group": "Lead", "sample": "Qualified"},
    {"key": "lead.source", "label": "Lead Source", "group": "Lead", "sample": "Website"},
    {"key": "owner.name", "label": "Owner Name", "group": "Team", "sample": "Pankaj Kumar"},
    {"key": "owner.email", "label": "Owner Email", "group": "Team", "sample": "pankaj@janus.app"},
    {"key": "owner.phone", "label": "Owner Phone", "group": "Team", "sample": "+919876543210"},
    {
        "key": "invoice.number",
        "label": "Invoice Number",
        "group": "Invoice",
        "sample": "INV-2026-001",
    },
    {"key": "invoice.amount", "label": "Invoice Amount", "group": "Invoice", "sample": "25,000"},
    {"key": "invoice.due_date", "label": "Due Date", "group": "Invoice", "sample": "2026-12-01"},
    {
        "key": "invoice.link",
        "label": "Invoice Link",
        "group": "Invoice",
        "sample": "https://janus.app/pay/abc",
    },
]

VARIABLE_BY_KEY = {v["key"]: v for v in VARIABLE_CATALOGUE}


def resolve_field(context: dict[str, str], field_key: str, fallback: str = "") -> str:
    value = context.get(field_key, "")
    if not value and fallback:
        return fallback
    return value


def render_positional(
    text: str,
    parameters: list[dict[str, Any]],
    context: dict[str, str],
) -> tuple[str, list[str], list[str]]:
    """Render positional {{1}}, {{2}} etc. Returns (rendered, param_values, missing)."""
    param_values: list[str] = []
    missing: list[str] = []
    for param in sorted(parameters, key=lambda p: p.get("position", 0)):
        field = param.get("crm_field", "")
        fallback = param.get("fallback_value", "")
        value = resolve_field(context, field, fallback)
        if not value:
            missing.append(field)
            value = fallback or f"[{field}]"
        param_values.append(value)

    def sub(m: re.Match[str]) -> str:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(param_values):
            return param_values[idx]
        return m.group(0)

    rendered = re.sub(r"\{\{(\d+)\}\}", sub, text)
    return rendered, param_values, missing


def render_named(
    text: str,
    parameters: list[dict[str, Any]],
    context: dict[str, str],
) -> tuple[str, dict[str, str], list[str]]:
    """Render named {{param_name}} etc. Returns (rendered, param_map, missing)."""
    param_map: dict[str, str] = {}
    missing: list[str] = []
    by_name = {p["param_name"]: p for p in parameters}

    def sub(m: re.Match[str]) -> str:
        name = m.group(1)
        param = by_name.get(name)
        if not param:
            return m.group(0)
        field = param.get("crm_field", "")
        fallback = param.get("fallback_value", "")
        value = resolve_field(context, field, fallback)
        if not value:
            missing.append(field)
            value = fallback or f"[{name}]"
        param_map[name] = value
        return value

    rendered = re.sub(r"\{\{([a-z_]+)\}\}", sub, text)
    return rendered, param_map, missing


def build_meta_components(
    template_components: dict[str, Any],
    parameters: list[dict[str, Any]],
    context: dict[str, str],
    parameter_format: str,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Build Meta API component payloads with resolved parameters."""
    meta_components: list[dict[str, Any]] = []
    all_missing: list[str] = []

    body_text = template_components.get("body", "")
    body_params = [p for p in parameters if not p.get("param_name", "").startswith("header_")]

    if parameter_format == "positional":
        _, param_values, missing = render_positional(body_text, body_params, context)
        all_missing.extend(missing)
        if param_values:
            meta_components.append(
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": v} for v in param_values],
                }
            )
    else:
        _, param_map, missing = render_named(body_text, body_params, context)
        all_missing.extend(missing)
        if param_map:
            meta_components.append(
                {
                    "type": "body",
                    "parameters": [
                        {"type": "text", "parameter_name": k, "text": v}
                        for k, v in param_map.items()
                    ],
                }
            )

    header = template_components.get("header", {})
    if isinstance(header, dict) and header.get("type") == "text":
        header_params = [p for p in parameters if p.get("param_name", "").startswith("header_")]
        if header_params:
            if parameter_format == "positional":
                _, hvals, hmissing = render_positional(
                    header.get("text", ""), header_params, context
                )
                all_missing.extend(hmissing)
                meta_components.append(
                    {
                        "type": "header",
                        "parameters": [{"type": "text", "text": v} for v in hvals],
                    }
                )

    return meta_components, all_missing
