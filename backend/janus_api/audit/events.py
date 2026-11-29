"""The company's audit trail, read back for its Owner and administrators in words.

Everything is already recorded as it happens (audit.service.record). Reading a page and refreshing a
sign-in are left out: they are thousands of rows a day and say nothing about who changed what.
"""

from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from janus_api.audit.models import AuditLog

Area = Literal["sign-in", "sales", "money", "people", "workflows", "settings", "support", "other"]
# Reads and token refreshes: recorded for security, not shown as changes.
QUIET = ("portfolio.company_read", "auth.refresh")
WORDS = {
    "auth.login": "Signed in",
    "auth.login_failed": "Sign-in failed",
    "auth.logout": "Signed out",
    "auth.signup": "Created the account",
    "auth.email_verified": "Confirmed their email",
    "auth.tenant_switched": "Switched company",
    "auth.invitation_accepted": "Accepted an invitation",
    "auth.password_changed": "Changed their password",
    "lead.captured": "A lead came in",
    "deal.created": "Created a deal",
    "deal.updated": "Updated a deal",
    "deal.stage_changed": "Changed a deal's stage",
    "deal.won": "Won a deal",
    "deal.lost": "Lost a deal",
    "deal.reopened": "Reopened a deal",
    "deal.close_date_changed": "Changed a deal's close date",
    "deal.amount_changed": "Changed a deal's amount",
    "goal.set": "Set a goal",
    "goal.deleted": "Deleted a goal",
    "quote.created": "Created a quote",
    "quote.status_changed": "Changed a quote's status",
    "quote.revised": "Revised a quote",
    "business.automation_created": "Created a workflow",
    "business.automation_published": "Switched a workflow on",
    "business.automation_run_finished": "A workflow ran",
    "business.automation_approved": "Approved a workflow run",
    "business.export_downloaded": "Downloaded all records",
    "invitation.created": "Invited someone",
    "invitation.revoked": "Cancelled an invitation",
    "membership.updated": "Changed someone's role or access",
    "membership.workspace_access_set": "Changed someone's workspace access",
    "organization.profile_updated": "Updated the organization profile",
    "business.settings_updated": "Changed business settings",
    "business.settings_general_updated": "Changed general settings",
    "business.settings_ai_updated": "Changed AI settings",
    "business.settings_automation_updated": "Changed automation settings",
    "business.settings_notifications_updated": "Changed notification settings",
    "business.settings_security_updated": "Changed security settings",
    "business.settings_data_management_updated": "Changed data management settings",
    "business.exported": "Downloaded all records",
    "workspace.updated": "Updated workspace settings",
    "report.saved": "Saved a report",
    "report.deleted": "Deleted a saved report",
    "report.scheduled": "Scheduled a report delivery",
    "billing.details_set": "Updated billing details",
    "billing.plan_changed": "Changed the plan",
    "billing.paid": "Payment confirmed",
    "crm.sequence.created": "Created a sequence",
    "crm.sequence.updated": "Changed a sequence",
    "crm.sequence.steps_changed": "Changed a sequence's steps",
    "crm.sequence.activated": "Turned a sequence on",
    "crm.sequence.paused": "Paused a sequence",
    "crm.sequence.resumed": "Resumed a sequence",
    "crm.sequence.archived": "Archived a sequence",
    "crm.sequence.duplicated": "Copied a sequence",
    "crm.sequence.enrolled": "Added people to a sequence",
    "crm.sequence.enrollment_changed": "Paused, resumed or stopped someone in a sequence",
    "crm.sequence.task_outcome": "Logged a sequence call or task",
    "crm.sequence.step_sent": "A sequence message went out",
    "channel.unsubscribed": "A customer unsubscribed",
    "support.ticket_created": "Opened a support ticket",
    "support.ticket_status_changed": "Changed a ticket's status",
    "support.ticket_assigned": "Assigned a support ticket",
    "support.ticket_resolved": "Resolved a support ticket",
    "auth.account_deleted": "Deleted their account",
    "auth.avatar_updated": "Changed their avatar",
    "auth.email_changed": "Changed their email address",
    "auth.password_reset_requested": "Requested a password reset",
    "auth.password_reset": "Reset their password",
    "auth.profile_updated": "Updated their profile",
    "auth.refresh_rejected": "Session refresh rejected",
    "auth.reset_email_failed": "Password-reset email failed to send",
    "auth.verification_resent": "Resent the verification email",
    "billing.checkout": "Started a checkout",
    "billing.company_archived": "Archived a company",
    "billing.company_restored": "Restored a company",
    "billing.sample_invoices": "Viewed sample invoices",
    "business.setup_updated": "Updated the business setup",
    "portfolio.ai_key_saved": "Saved an AI provider key",
    "portfolio.ai_key_revoked": "Revoked an AI provider key",
    "portfolio.company_updated": "Updated a company's details",
    "portfolio.compliance_plan_set": "Set a compliance plan",
    "portfolio.digest_sent": "Sent a portfolio digest",
    "portfolio.questions_cleared": "Cleared AI question history",
    "portfolio.registration_set": "Updated company registration",
    "portfolio.targets_set": "Set company targets",
    "tag.created": "Created a tag",
    "tag.deleted": "Deleted a tag",
    "activity.created": "Logged an activity",
    "activity.updated": "Updated an activity",
    "activity.completed": "Completed an activity",
    "activity.rescheduled": "Rescheduled an activity",
    "activity.reopened": "Reopened an activity",
    "activity.deleted": "Deleted an activity",
    "activity.bulk_complete": "Bulk-completed activities",
    "activity.bulk_reassign": "Bulk-reassigned activities",
    "activity.bulk_reschedule": "Bulk-rescheduled activities",
    "activity.bulk_delete": "Bulk-deleted activities",
    # Security
    "auth.two_step_enabled": "Switched on two-step sign-in",
    "auth.two_step_disabled": "Switched off two-step sign-in",
    "auth.two_step_failed": "Entered a wrong two-step code",
    "auth.recovery_code_used": "Signed in with a recovery code",
    "auth.recovery_codes_regenerated": "Made new recovery codes",
    "auth.session_timed_out": "Was signed out after a time without use",
    "auth.session_revoked": "Signed out one of their devices",
    "auth.logout_all": "Signed out everywhere",
    "auth.member_session_ended": "Signed out someone's device",
    "auth.member_signed_out": "Signed someone out of every device",
    "organization.security_policy_updated": "Changed the sign-in policy",
}
AREAS: dict[str, Area] = {
    "auth": "sign-in",
    "lead": "sales",
    "deal": "sales",
    "crm": "sales",
    "contact": "sales",
    "activity": "sales",
    "tag": "sales",
    "goal": "sales",
    "forecast": "sales",
    "finance": "money",
    "billing": "money",
    "invitation": "people",
    "membership": "people",
    "team": "people",
    "hr": "people",
    "business": "settings",
    "organization": "settings",
    "workspace": "settings",
    "portfolio": "settings",
    "org": "settings",
    "ai": "settings",
    "report": "settings",
    "support": "support",
}


class AuditEvent(BaseModel):
    id: str
    at: str
    area: Area
    what: str
    action: str
    who: str | None
    ip: str | None


def _words(action: str) -> str:
    if action in WORDS:
        return WORDS[action]
    record, _, name = action.partition(".")
    name = name.replace("_", " ")
    # "lead.updated" says what changed only with its record: "Lead updated", not "Updated".
    if " " not in name:
        name = f"{record.replace('_', ' ')} {name}"
    return name[:1].upper() + name[1:]


def _area(action: str) -> Area:
    if action.startswith("business.automation"):
        return "workflows"
    return AREAS.get(action.split(".", 1)[0], "other")


async def events(
    db: AsyncSession, tenant_id: int, area: Area | None, before: int | None, limit: int
) -> list[AuditEvent]:
    from janus_api.auth.service import user_directory

    query = select(AuditLog).where(AuditLog.tenant_id == tenant_id, AuditLog.action.not_in(QUIET))
    if before:
        query = query.where(AuditLog.id < before)
    # Filtering by area happens in Python, so fetch more than one page's worth to fill it.
    rows = (
        await db.scalars(query.order_by(AuditLog.id.desc()).limit(limit * (5 if area else 1)))
    ).all()
    picked = [row for row in rows if area is None or _area(row.action) == area][:limit]
    people: dict[int, Any] = await user_directory(
        db, sorted({row.user_id for row in picked if row.user_id})
    )
    return [
        AuditEvent(
            id=str(row.id),
            at=row.created_at.isoformat(),
            area=_area(row.action),
            what=_words(row.action),
            action=row.action,
            who=people[row.user_id].name if row.user_id in people else None,
            ip=row.ip,
        )
        for row in picked
    ]
