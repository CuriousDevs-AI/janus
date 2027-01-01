"""Who got into the business, and who changed it: the audit log's access events, in words.

Everything here is already recorded as it happens (members, invitations, teams). The audit log
(audit/events.py) is the one place these are read back; this module only words them, with names
instead of ids ("Set Meera's role to Manager"), for its "What" column and CSV.
"""

from collections.abc import Sequence
from typing import Any, Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.org.models import Invitation, Membership, Role, Team

ACTIONS = (
    "invitation.created",
    "invitation.resent",
    "invitation.revoked",
    "auth.invitation_accepted",
    "membership.updated",
    "membership.workspace_access_set",
    "team.created",
    "team.updated",
    "team.deleted",
    "team.member_added",
    "team.member_removed",
    "portfolio.access_removed",
)
ROLE_WORDS = {
    "owner": "Owner",
    "admin": "Admin",
    "manager": "Manager",
    "agent": "Agent",
    "group_finance": "Group finance",
    "group_analyst": "Read-only",
    "group_admin": "Portfolio administrator",
    "company_admin": "Company administrator",
    "finance_manager": "Finance manager",
    "operations_manager": "Operations manager",
}
ACCESS_WORDS = {
    "billing:manage": "Finance",
    "stock:adjust": "Stock",
    "projects:manage": "Projects",
    "it:manage": "IT & Infrastructure",
    # Given before IT had its own permission (migration 0173).
    "settings:manage": "Settings and IT",
    "approvals:manage": "Approvals",
    "reports:read": "Reports",
}


def _whose(name: str) -> str:
    return f"{name}'" if name.endswith("s") else f"{name}'s"


def _id(details: dict[str, Any], key: str) -> int | None:
    value = details.get(key)
    return int(value) if isinstance(value, int | str) and str(value).isdigit() else None


class Row(Protocol):
    """An audit row, or what the audit trail tells other modules of one (audit.overview.Event)."""

    @property
    def id(self) -> int: ...
    @property
    def action(self) -> str: ...
    @property
    def details(self) -> Any: ...


async def access_words(db: AsyncSession, tenant_id: int, rows: Sequence[Row]) -> dict[int, str]:
    """The sentence for each access event among these audit rows, by audit row id."""
    from janus_api.auth.service import user_directory

    rows = [row for row in rows if row.action in ACTIONS]
    if not rows:
        return {}
    members = {
        m.id: m.user_id
        for m in await db.scalars(select(Membership).where(Membership.tenant_id == tenant_id))
    }
    invites = {
        row.id: (row.email, row.name)
        for row in await db.execute(
            select(Invitation.id, Invitation.email, Role.name)
            .join(Role, Role.id == Invitation.role_id)
            .where(Invitation.tenant_id == tenant_id)
        )
    }
    teams = {
        t.id: t.name for t in await db.scalars(select(Team).where(Team.tenant_id == tenant_id))
    }
    people = await user_directory(db, list(set(members.values())))

    def person(user_id: int | None) -> str:
        return people[user_id].name if user_id in people else "someone no longer here"

    def member(details: dict[str, Any]) -> str:
        return person(members.get(_id(details, "membership_id") or 0))

    def team(details: dict[str, Any]) -> str:
        found = teams.get(_id(details, "team_id") or 0)
        return f"the {found} team" if found else "a team since deleted"

    def invite(details: dict[str, Any]) -> str:
        email, role = invites.get(_id(details, "invitation_id") or 0, ("someone", ""))
        return f"{email} as {ROLE_WORDS.get(role, role)}" if role else email

    out: dict[int, str] = {}
    for row in rows:
        d = row.details or {}
        match row.action:
            case "invitation.created":
                text = f"invited {invite(d)}"
            case "invitation.resent":
                text = f"sent the invitation again to {invite(d)}"
            case "invitation.revoked":
                text = f"cancelled the invitation to {invite(d)}"
            case "auth.invitation_accepted":
                text = "accepted an invitation and joined"
            case "membership.updated":
                role = ROLE_WORDS.get(str(d.get("role", "")), str(d.get("role", "")))
                text = (
                    f"handed what {member(d)} had open to {member({'membership_id': taker})}"
                    if (taker := d.get("handover_to"))
                    else f"switched off {member(d)}"
                    if d.get("status") == "disabled"
                    else f"set {_whose(member(d))} role to {role}"
                )
            case "membership.workspace_access_set":
                given = [ACCESS_WORDS.get(p, p) for p in str(d.get("permissions", "")).split(",")]
                extra = ", ".join(p for p in given if p and p != "none")
                text = (
                    f"gave {member(d)} access to {extra}"
                    if extra
                    else f"removed {_whose(member(d))} extra access"
                )
            case "portfolio.access_removed":
                text = f"removed {_whose(member(d))} Portfolio access"
            case "team.created":
                text = f"created {team(d)}"
            case "team.updated":
                text = f"renamed or described {team(d)}"
            case "team.deleted":
                text = "deleted a team"
            case "team.member_added":
                text = f"added {member(d)} to {team(d)}"
            case _:
                text = f"removed {member(d)} from {team(d)}"
        out[row.id] = text[:1].upper() + text[1:]
    return out
