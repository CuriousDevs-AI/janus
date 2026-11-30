"""In-app browser calls recorded with the customer's consent.

customer_calls       whether the company asked to record this call (its setting when the call was
                     made), the customer's answer (agreed or declined), when, under which notice
                     text, and the recording it became.
crm_consent_events   a new purpose, "call_recording", and a new source, "browser_call": the
                     customer's answer on the call page goes into the DPDP consent log too.

Revision ID: 0450
Revises: 0440
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0450"
down_revision: str = "0440"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_PURPOSES = "('marketing_email', 'whatsapp', 'calls', 'sms')"
NEW_PURPOSES = "('marketing_email', 'whatsapp', 'calls', 'sms', 'call_recording')"
OLD_SOURCES = (
    "('web_form', 'whatsapp', 'import', 'booking_page', 'manual', "
    "'email_unsubscribe', 'privacy_request', 'lead_source')"
)
NEW_SOURCES = (
    "('web_form', 'whatsapp', 'import', 'booking_page', 'manual', "
    "'email_unsubscribe', 'privacy_request', 'lead_source', 'browser_call')"
)


def _checks(purposes: str, sources: str) -> None:
    op.drop_constraint("ck_crm_consent_events_purpose", "crm_consent_events", type_="check")
    op.drop_constraint("ck_crm_consent_events_source", "crm_consent_events", type_="check")
    op.create_check_constraint(
        "ck_crm_consent_events_purpose", "crm_consent_events", f"purpose IN {purposes}"
    )
    op.create_check_constraint(
        "ck_crm_consent_events_source", "crm_consent_events", f"source IN {sources}"
    )


def upgrade() -> None:
    op.add_column(
        "customer_calls",
        sa.Column("recording_asked", sa.Boolean, nullable=False, server_default="false"),
    )
    op.add_column("customer_calls", sa.Column("recording_consent", sa.String(10)))
    op.add_column("customer_calls", sa.Column("recording_consent_at", sa.DateTime(timezone=True)))
    op.add_column("customer_calls", sa.Column("recording_notice_version", sa.String(40)))
    op.add_column(
        "customer_calls",
        sa.Column(
            "recording_id",
            sa.BigInteger,
            sa.ForeignKey(
                "call_recordings.id",
                ondelete="SET NULL",
                name="fk_customer_calls_recording",
            ),
        ),
    )
    op.create_check_constraint(
        "ck_customer_calls_recording_consent",
        "customer_calls",
        "recording_consent IS NULL OR recording_consent IN ('agreed', 'declined')",
    )
    _checks(NEW_PURPOSES, NEW_SOURCES)


def downgrade() -> None:
    # The older constraints cannot hold the new purpose and source: those log rows go first.
    op.execute(
        "DELETE FROM crm_consent_events WHERE purpose = 'call_recording' OR source = 'browser_call'"
    )
    _checks(OLD_PURPOSES, OLD_SOURCES)
    op.drop_constraint("ck_customer_calls_recording_consent", "customer_calls", type_="check")
    op.drop_constraint("fk_customer_calls_recording", "customer_calls", type_="foreignkey")
    for name in (
        "recording_id",
        "recording_notice_version",
        "recording_consent_at",
        "recording_consent",
        "recording_asked",
    ):
        op.drop_column("customer_calls", name)
