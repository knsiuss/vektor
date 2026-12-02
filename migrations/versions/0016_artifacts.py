"""add_artifacts_and_versions

Revision ID: 0016_artifacts
Revises: 43d9721ac8ef
Create Date: 2026-11-24 13:20:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_artifacts"
down_revision: str | Sequence[str] | None = "43d9721ac8ef"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("artifacts") and inspector.has_table("artifact_versions"):
        # Provisioned out-of-band (metadata.create_all); keep the migration re-runnable.
        return
    if not inspector.has_table("artifacts"):
        _create_artifacts()
    if not inspector.has_table("artifact_versions"):
        _create_artifact_versions()


def _create_artifacts() -> None:
    op.create_table(
        "artifacts",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=256), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_artifacts_owner_conv",
        "artifacts",
        ["tenant_id", "user_id", "conversation_id"],
        unique=False,
    )


def _create_artifact_versions() -> None:
    op.create_table(
        "artifact_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("artifact_id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source_json", sa.Text(), nullable=False),
        sa.Column("created_by", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["artifact_id"], ["artifacts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_artifact_versions_art_ver",
        "artifact_versions",
        ["artifact_id", "version"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_artifact_versions_art_ver", table_name="artifact_versions")
    op.drop_table("artifact_versions")
    op.drop_index("ix_artifacts_owner_conv", table_name="artifacts")
    op.drop_table("artifacts")
