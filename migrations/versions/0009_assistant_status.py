"""Assistant reply status: answer, clarify, or unknown.

Adds the envelope columns to stored messages plus the per-conversation clarification streak
used to stop the assistant from asking the same kind of question forever.
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_assistant_status"
down_revision = "0008_workflow_cron"
branch_labels = None
depends_on = None


def _cols(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    msg_cols = _cols("conversation_messages")
    if "status" not in msg_cols:
        op.add_column(
            "conversation_messages",
            sa.Column("status", sa.String(length=16), nullable=True),
        )
    if "clarify_options" not in msg_cols:
        op.add_column(
            "conversation_messages",
            sa.Column("clarify_options", sa.JSON(), nullable=True),
        )
    conv_cols = _cols("conversations")
    if "clarify_streak" not in conv_cols:
        op.add_column(
            "conversations",
            sa.Column("clarify_streak", sa.Integer(), nullable=False, server_default="0"),
        )


def downgrade() -> None:
    op.drop_column("conversations", "clarify_streak")
    op.drop_column("conversation_messages", "clarify_options")
    op.drop_column("conversation_messages", "status")
