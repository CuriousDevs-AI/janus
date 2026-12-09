"""Wrong passwords and codes count only within their 15-minute window

`login_attempts` kept one lifetime count per account and address, stamped with the last wrong try,
so tries from days before counted as recent once a new one touched the row. Each row now keeps the
times of its wrong tries inside the window (`failed_at`); older ones are dropped at the next try and
never counted. Rows touched in the last 15 minutes keep their count, dated at that last touch.
"""

from alembic import op

revision = "0567"
down_revision = "0566"


def upgrade() -> None:
    op.execute(
        "ALTER TABLE login_attempts ADD COLUMN failed_at timestamptz[] NOT NULL DEFAULT '{}'"
    )
    op.execute("""UPDATE login_attempts
       SET failed_at = array_fill(updated_at, ARRAY[least(failed_count, 20)])
     WHERE failed_count > 0 AND updated_at > now() - interval '15 minutes'""")


def downgrade() -> None:
    op.execute("ALTER TABLE login_attempts DROP COLUMN failed_at")
