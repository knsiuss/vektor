"""Add organizations, org_memberships, and tenant PII/fallback policy columns."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0025_org_and_pii_policy"
down_revision: str | None = "0024_postgres_rls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("tenant_policies"):
        cols = {c["name"] for c in inspector.get_columns("tenant_policies")}
        if "pii_redaction_enabled" not in cols:
            op.add_column(
                "tenant_policies",
                sa.Column(
                    "pii_redaction_enabled",
                    sa.Boolean(),
                    nullable=False,
                    server_default=sa.false(),
                ),
            )
        if "fallback_models_json" not in cols:
            op.add_column(
                "tenant_policies",
                sa.Column(
                    "fallback_models_json",
                    sa.Text(),
                    nullable=False,
                    server_default="[]",
                ),
            )

    if not inspector.has_table("organizations"):
        op.create_table(
            "organizations",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("slug", sa.String(length=64), nullable=False, unique=True, index=True),
            sa.Column("name", sa.String(length=128), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )

    if not inspector.has_table("org_memberships"):
        op.create_table(
            "org_memberships",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column(
                "org_id",
                sa.String(length=36),
                sa.ForeignKey("organizations.id", ondelete="CASCADE"),
                nullable=False,
                index=True,
            ),
            sa.Column("user_id", sa.String(length=128), nullable=False, index=True),
            sa.Column("role", sa.String(length=24), nullable=False, server_default="member"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("org_id", "user_id", name="uq_org_membership"),
        )


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("org_memberships"):
        op.drop_table("org_memberships")
    if inspector.has_table("organizations"):
        op.drop_table("organizations")
    if inspector.has_table("tenant_policies"):
        cols = {c["name"] for c in inspector.get_columns("tenant_policies")}
        if "fallback_models_json" in cols:
            op.drop_column("tenant_policies", "fallback_models_json")
        if "pii_redaction_enabled" in cols:
            op.drop_column("tenant_policies", "pii_redaction_enabled")
