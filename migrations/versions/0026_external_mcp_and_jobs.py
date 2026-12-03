"""Add external_mcp_servers, ingestion_jobs, and knowledge metadata columns."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026_external_mcp_and_jobs"
down_revision: str | None = "0025_org_and_pii_policy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("external_mcp_servers"):
        op.create_table(
            "external_mcp_servers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("base_url", sa.String(512), nullable=False),
            sa.Column("auth_header_ciphertext", sa.Text(), nullable=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_external_mcp_tenant_enabled",
            "external_mcp_servers",
            ["tenant_id", "enabled"],
        )

    if not inspector.has_table("ingestion_jobs"):
        op.create_table(
            "ingestion_jobs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(64), nullable=False),
            sa.Column(
                "document_id",
                sa.String(36),
                sa.ForeignKey("knowledge_documents.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index(
            "ix_ingestion_jobs_tenant_status", "ingestion_jobs", ["tenant_id", "status"]
        )

    if inspector.has_table("knowledge_documents"):
        cols = {c["name"] for c in inspector.get_columns("knowledge_documents")}
        for col_name in ("doc_type", "service", "environment"):
            if col_name not in cols:
                op.add_column(
                    "knowledge_documents",
                    sa.Column(col_name, sa.String(64), nullable=True),
                )
                op.create_index(
                    f"ix_knowledge_documents_{col_name}", "knowledge_documents", [col_name]
                )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("knowledge_documents"):
        cols = {c["name"] for c in inspector.get_columns("knowledge_documents")}
        for col_name in ("environment", "service", "doc_type"):
            if col_name in cols:
                op.drop_index(
                    f"ix_knowledge_documents_{col_name}",
                    table_name="knowledge_documents",
                )
                op.drop_column("knowledge_documents", col_name)
    if inspector.has_table("ingestion_jobs"):
        op.drop_index("ix_ingestion_jobs_tenant_status", table_name="ingestion_jobs")
        op.drop_table("ingestion_jobs")
    if inspector.has_table("external_mcp_servers"):
        op.drop_index("ix_external_mcp_tenant_enabled", table_name="external_mcp_servers")
        op.drop_table("external_mcp_servers")
