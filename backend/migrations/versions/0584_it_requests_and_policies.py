"""Software requests and IT policies are kept on the server

They were lists in the saved IT workspace, where one person could approve their own request twice
and acknowledge a policy in anyone's name. The server now keeps who asked, who approved each step
and who pressed Acknowledge. What the workspace held is copied over by name; an acknowledgement
from before is kept as recorded earlier, since nobody can tell who pressed it.
"""

import json
from datetime import date
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "0584"
down_revision = "0583"

TABLES = ("it_software_requests", "it_policies", "it_policy_acknowledgements")
STATUSES = ("pending", "manager_approved", "it_approved", "provisioned", "rejected")


def _company() -> list[sa.Column[Any]]:
    return [
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column(
            "tenant_id",
            sa.BigInteger(),
            sa.ForeignKey("tenants.id", ondelete="CASCADE"),
            nullable=False,
        ),
    ]


def _person(name: str) -> list[sa.Column[Any]]:
    """Who did a step: their account, and their name as it was (older rows have only the name)."""
    return [
        sa.Column(f"{name}_id", sa.BigInteger(), sa.ForeignKey("users.id")),
        sa.Column(f"{name}_name", sa.String(160)),
    ]


def _day(value: object) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return date.today()


def _rows(state: dict[str, Any], name: str) -> list[dict[str, Any]]:
    found = state.get(name)
    return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def _copy_workspaces() -> None:
    db = op.get_bind()
    stores = db.execute(
        sa.text("SELECT tenant_id, data FROM workspace_state WHERE store_key = 'janus.it.v1'")
    ).all()
    for tenant_id, data in stores:
        data = json.loads(data) if isinstance(data, str) else data
        state = data.get("state", data) if isinstance(data, dict) else {}
        if not isinstance(state, dict):
            continue
        for row in reversed(_rows(state, "softwareRequests")):
            status = row.get("status") if row.get("status") in STATUSES else "pending"
            decider = str(row["decidedBy"])[:160] if row.get("decidedBy") else None
            db.execute(
                sa.text(
                    "INSERT INTO it_software_requests (tenant_id, number, requester_name,"
                    " software, reason, status, raised_on, manager_name, it_name, rejected_name)"
                    " VALUES (:t, :number, :who, :software, :reason, :status, :day,"
                    " :manager, :it, :rejected)"
                ),
                {
                    "t": tenant_id,
                    "number": str(row.get("number") or "SW")[:20],
                    "who": str(row.get("requester") or "Unknown")[:160],
                    "software": str(row.get("software") or "")[:200],
                    "reason": str(row.get("reason") or "")[:500],
                    "status": status,
                    "day": _day(row.get("requestedAt")),
                    "manager": decider if status == "manager_approved" else None,
                    "it": decider if status in ("it_approved", "provisioned") else None,
                    "rejected": decider if status == "rejected" else None,
                },
            )
        for row in _rows(state, "itPolicies"):
            policy = db.scalar(
                sa.text(
                    "INSERT INTO it_policies (tenant_id, name, version, effective_on, body)"
                    " VALUES (:t, :name, :version, :day, :body) RETURNING id"
                ),
                {
                    "t": tenant_id,
                    "name": str(row.get("name") or "Policy")[:200],
                    "version": str(row.get("version") or "1.0")[:20],
                    "day": _day(row.get("effectiveDate")),
                    "body": str(row.get("body") or "")[:20000],
                },
            )
            names = row.get("acknowledgedBy")
            for name in names if isinstance(names, list) else []:
                db.execute(
                    sa.text(
                        "INSERT INTO it_policy_acknowledgements (tenant_id, policy_id, name)"
                        " VALUES (:t, :policy, :name)"
                    ),
                    {"t": tenant_id, "policy": policy, "name": str(name)[:160]},
                )


def upgrade() -> None:
    op.create_table(
        "it_software_requests",
        *_company(),
        sa.Column("number", sa.String(20), nullable=False),
        *_person("requester"),
        *_person("raised_by"),
        sa.Column("software", sa.String(200), nullable=False),
        sa.Column("reason", sa.String(500), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("raised_on", sa.Date(), nullable=False),
        *_person("manager"),
        *_person("it"),
        *_person("rejected"),
        sa.CheckConstraint(
            f"status IN ({', '.join(repr(s) for s in STATUSES)})",
            name="ck_it_software_requests_status",
        ),
    )
    op.create_table(
        "it_policies",
        *_company(),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("version", sa.String(20), nullable=False),
        sa.Column("effective_on", sa.Date(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        *_person("published"),
    )
    op.create_table(
        "it_policy_acknowledgements",
        *_company(),
        sa.Column(
            "policy_id",
            sa.BigInteger(),
            sa.ForeignKey("it_policies.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", sa.BigInteger(), sa.ForeignKey("users.id")),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("policy_id", "user_id", name="uq_it_policy_acknowledgements_person"),
    )
    _copy_workspaces()
    for table in TABLES:
        op.create_index(f"ix_{table}_tenant", table, ["tenant_id", "id"])
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY tenant_access ON {table} "
            "USING (tenant_id = app_tenant()) WITH CHECK (tenant_id = app_tenant())"
        )
        # Company backups and the company's own export read them; a restore writes them.
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO janus_worker")
    op.execute("GRANT SELECT, INSERT, UPDATE ON it_software_requests TO janus_app")
    # A policy, and that someone acknowledged it, is never changed or removed.
    op.execute("GRANT SELECT, INSERT ON it_policies, it_policy_acknowledgements TO janus_app")


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
