"""Three tables nothing uses any more are gone

business_workspace_members stopped being read or written in 0170 (who opens a workspace comes from
role permissions plus extra access); its last rows are dead data. business_agents (0010) has no
rows and no reader, and channel_connections_legacy was kept read-only by 0152 when channel
connections were folded into plugins. messages_outbound.connection_id still had a foreign key to
that legacy table; the column stays, without it. No view, function, trigger or policy names these
tables.

The downgrade recreates them empty, as they were, and clears the connection ids the messages kept.
"""

from alembic import op

revision = "0545"
down_revision = "0544"


def upgrade() -> None:
    op.execute("ALTER TABLE messages_outbound DROP CONSTRAINT messages_outbound_connection_id_fkey")
    op.execute("DROP TABLE business_workspace_members")
    op.execute("DROP TABLE business_agents")
    op.execute("DROP TABLE channel_connections_legacy")


def _tenant_only(name: str) -> None:
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_access ON {name} USING (tenant_id = app_tenant()) "
        "WITH CHECK (tenant_id = app_tenant())"
    )


def downgrade() -> None:
    op.execute(
        """CREATE TABLE business_workspace_members (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            tenant_id bigint NOT NULL REFERENCES tenants(id),
            workspace_id bigint NOT NULL REFERENCES business_workspaces(id) ON DELETE CASCADE,
            membership_id bigint NOT NULL REFERENCES memberships(id) ON DELETE CASCADE,
            access_level varchar(20) NOT NULL DEFAULT 'member',
            permissions varchar[] NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (workspace_id, membership_id)
        )"""
    )
    op.execute(
        "CREATE INDEX ix_business_workspace_members_tenant_id "
        "ON business_workspace_members (tenant_id)"
    )
    op.execute(
        """CREATE TABLE business_agents (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            tenant_id bigint NOT NULL REFERENCES tenants(id),
            workspace_id bigint REFERENCES business_workspaces(id),
            agent_key varchar(80) NOT NULL,
            name varchar(160) NOT NULL,
            department varchar(40) NOT NULL,
            status varchar(20) NOT NULL DEFAULT 'draft',
            configuration jsonb NOT NULL DEFAULT '{}',
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (tenant_id, agent_key)
        )"""
    )
    for name in ("business_workspace_members", "business_agents"):
        _tenant_only(name)
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO janus_app")
        op.execute(f"GRANT SELECT, UPDATE, DELETE ON {name} TO janus_worker")
    op.execute(
        """CREATE TABLE channel_connections_legacy (
            id bigint GENERATED ALWAYS AS IDENTITY,
            tenant_id bigint NOT NULL,
            channel varchar(20) NOT NULL,
            provider varchar(30) NOT NULL,
            name varchar(200) NOT NULL,
            status varchar(20) NOT NULL DEFAULT 'pending',
            waba_id varchar(40),
            phone_number_id varchar(40),
            display_phone varchar(80),
            verified_name varchar(200),
            business_token_encrypted text,
            app_secret_encrypted text,
            verify_token_hash varchar(64),
            webhook_verified_at timestamptz,
            connection_mode varchar(20),
            phone_quality varchar(20),
            messaging_limit varchar(20),
            sending_domain varchar(255),
            sender_email varchar(255),
            sender_name varchar(200),
            smtp_config_encrypted text,
            spf_verified boolean NOT NULL DEFAULT false,
            dkim_verified boolean NOT NULL DEFAULT false,
            dmarc_verified boolean NOT NULL DEFAULT false,
            created_by bigint NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now(),
            CONSTRAINT channel_connections_pkey PRIMARY KEY (id),
            CONSTRAINT ck_channel_connections_channel CHECK (channel IN ('whatsapp', 'email')),
            CONSTRAINT ck_channel_connections_provider CHECK (provider IN
                ('meta_cloud', 'sandbox', 'smtp', 'ses', 'gmail_send', 'microsoft_send')),
            CONSTRAINT ck_channel_connections_status CHECK (status IN
                ('pending', 'active', 'suspended', 'disconnected'))
        )"""
    )
    op.execute(
        "CREATE INDEX ix_channel_connections_tenant ON channel_connections_legacy (tenant_id)"
    )
    _tenant_only("channel_connections_legacy")
    # Read-only, as 0152 left it (default privileges would grant more).
    op.execute("REVOKE ALL ON channel_connections_legacy FROM janus_app, janus_worker")
    op.execute("GRANT SELECT ON channel_connections_legacy TO janus_app")
    # The upgrade dropped the legacy rows, so an id a message kept names nothing any more; it is
    # cleared, as the key now requires, rather than the key being left unchecked.
    op.execute("UPDATE messages_outbound SET connection_id = NULL WHERE connection_id IS NOT NULL")
    op.execute(
        "ALTER TABLE messages_outbound ADD CONSTRAINT messages_outbound_connection_id_fkey "
        "FOREIGN KEY (connection_id) REFERENCES channel_connections_legacy(id)"
    )
