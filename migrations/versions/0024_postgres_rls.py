"""Enable PostgreSQL Row-Level Security (RLS) defense-in-depth on tenant tables."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024_postgres_rls"
down_revision: str | None = "0023_message_evidence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TENANT_TABLES: tuple[str, ...] = (
    "conversations",
    "knowledge_documents",
    "knowledge_chunks",
    "usage_events",
    "tenant_budgets",
    "provider_settings",
    "provider_profiles",
    "provider_keys",
    "tenant_policies",
    "workflows",
    "workflow_runs",
    "chat_widgets",
    "widget_visitor_sessions",
    "channel_connectors",
    "channel_sessions",
    "eval_cases",
    "action_approvals",
    "audit_logs",
    "artifacts",
    "prompt_templates",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    for table in TENANT_TABLES:
        if not inspector.has_table(table):
            continue
        op.execute(sa.text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
        op.execute(
            sa.text(
                f"CREATE POLICY {table}_tenant_isolation ON {table} "
                "USING (tenant_id = current_setting('app.tenant_id', true)) "
                "WITH CHECK (tenant_id = current_setting('app.tenant_id', true))"
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    for table in reversed(TENANT_TABLES):
        if not inspector.has_table(table):
            continue
        op.execute(sa.text(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}"))
        op.execute(sa.text(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY"))
