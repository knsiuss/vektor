"""Add composite indexes for hot multi-tenant query paths."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_security_and_perf_indexes"
down_revision: str | None = "0021_prune_prices_and_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("ix_conversations_created_at", "conversations", ("created_at",)),
    (
        "ix_knowledge_documents_tenant_created",
        "knowledge_documents",
        ("tenant_id", "created_at"),
    ),
    (
        "ix_document_grants_doc_grantee",
        "document_grants",
        ("document_id", "grantee_id"),
    ),
    (
        "ix_provider_settings_tenant_user",
        "provider_settings",
        ("tenant_id", "user_id"),
    ),
    (
        "ix_provider_profiles_tenant_user_default",
        "provider_profiles",
        ("tenant_id", "user_id", "is_default"),
    ),
    (
        "ix_action_approvals_tenant_status_created",
        "action_approvals",
        ("tenant_id", "status", "created_at"),
    ),
    ("ix_api_keys_user_id", "api_keys", ("user_id",)),
    ("ix_auth_sessions_expires_at", "auth_sessions", ("expires_at",)),
)


def _existing_indexes(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table):
        return set()
    return {index["name"] for index in inspector.get_indexes(table)}


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    for name, table, columns in INDEXES:
        if inspector.has_table(table) and name not in _existing_indexes(table):
            op.create_index(name, table, list(columns))


def downgrade() -> None:
    for name, table, _ in INDEXES:
        if name in _existing_indexes(table):
            op.drop_index(name, table_name=table)
