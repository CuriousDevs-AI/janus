"""Which workspace each piece of knowledge belongs to, and who may read or manage it.

Knowledge is one feature across Janus, but what it holds differs by workspace: price lists and
product FAQs for Sales, leave and pay policies for HR, runbooks for IT. Each source belongs to
one workspace, or to the whole company. AI in a workspace answers from that workspace's sources
and the company-wide ones only.

Reading follows the same rule as opening the workspace (lib/access.ts), so a payroll policy
never reaches a sales rep. HR & People is read by every employee, and it has no customers to keep
"internal only" sources from: there, an internal source (pay bands, a case note, or a file whose
name says salary) is for the HR team, read as the HR team's own knowledge is (hidden_internal).

Managing needs knowledge:manage, or the permission that runs that
workspace (an HR manager manages HR knowledge).
"""

from collections.abc import Iterable

from janus_api.core.errors import ApiError

COMPANY = "company"
# Workspace id → (label, permission to read it, permission that manages it).
AREAS: dict[str, tuple[str, str | None, str]] = {
    COMPANY: ("Whole company", None, "knowledge:manage"),
    "crm-sales": ("CRM & Sales", "leads:read_own", "leads:assign"),
    "customer-support": ("Customer Support", "leads:read_team", "leads:assign"),
    "hr-people": ("HR & People", "hr:self", "hr:manage"),
    # Pay bands, cases, investigations: for the HR team, never for every employee.
    "hr-private": ("HR team only", "hr:read", "hr:manage"),
    "finance-accounting": ("Finance", "billing:manage", "billing:manage"),
    "projects-delivery": ("Projects", "projects:manage", "projects:manage"),
    "operations-inventory": ("Operations", "stock:adjust", "stock:adjust"),
    "it-infrastructure": ("IT", "it:manage", "it:manage"),
}
# Department chats name their topic; this is the workspace whose knowledge they use.
TOPIC_AREA = {
    "sales": "crm-sales",
    "people": "hr-people",
    "finance": "finance-accounting",
    "stock": "operations-inventory",
    "support": "customer-support",
    "projects": "projects-delivery",
}


def label(area: str) -> str:
    return AREAS.get(area, (area, None, ""))[0]


def may_read(area: str, permissions: Iterable[str]) -> bool:
    held = set(permissions)
    if area not in AREAS:
        return False
    need = AREAS[area][1]
    if need is None or need in held or "knowledge:manage" in held:
        return True
    # People managers see HR & People without their own HR record (lib/access.ts).
    return area in ("hr-people", "hr-private") and "members:manage" in held


# Areas whose "internal only" sources need another area's reading permission.
INTERNAL_READ_AS = {"hr-people": "hr-private"}


def hidden_internal(permissions: Iterable[str]) -> list[str]:
    """Areas whose internal sources this person may not read (HR & People's, for anyone outside
    the HR team)."""
    held = set(permissions)
    return [area for area, like in INTERNAL_READ_AS.items() if not may_read(like, held)]


def may_read_source(area: str, internal: bool, permissions: Iterable[str]) -> bool:
    held = set(permissions)
    return may_read(area, held) and not (internal and area in hidden_internal(held))


def may_manage(area: str, permissions: Iterable[str]) -> bool:
    held = set(permissions)
    return area in AREAS and ("knowledge:manage" in held or AREAS[area][2] in held)


def readable(permissions: Iterable[str]) -> list[str]:
    held = set(permissions)
    return [a for a in AREAS if may_read(a, held)]


def manageable(permissions: Iterable[str]) -> list[str]:
    held = set(permissions)
    return [a for a in AREAS if may_manage(a, held)]


def scope(area: str | None, permissions: Iterable[str]) -> list[str]:
    """The areas a page or an answer covers: one workspace with the company-wide knowledge, or
    everything the person may read. Asking for a workspace one cannot open is refused."""
    held = set(permissions)
    if area is None:
        return readable(held)
    if not may_read(area, held):
        raise ApiError("forbidden", "You cannot see this workspace's knowledge.", 403)
    if area == COMPANY:
        return [area]
    # The HR team's own knowledge shows on HR's page for those who may read it.
    private = ["hr-private"] if area == "hr-people" and may_read("hr-private", held) else []
    return [area, *private, COMPANY]


def require_manage(area: str, permissions: Iterable[str]) -> None:
    if area not in AREAS:
        raise ApiError("invalid_area", "Choose a workspace from the list.", 422)
    if not may_manage(area, permissions):
        raise ApiError("forbidden", f"You cannot change {label(area)} knowledge.", 403)
