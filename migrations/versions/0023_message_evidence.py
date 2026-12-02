"""Persist citations, tool calls, grounding reports, and reasoning on messages."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_message_evidence"
down_revision: str | None = "0022_security_and_perf_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS: tuple[tuple[str, sa.types.TypeEngine[object]], ...] = (
    ("citations_json", sa.JSON()),
    ("tool_calls_json", sa.JSON()),
    ("grounding_json", sa.JSON()),
    ("reasoning", sa.Text()),
)


def _existing_columns(table: str) -> set[str]:
    return {col["name"] for col in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    cols = _existing_columns("conversation_messages")
    for name, col_type in _COLUMNS:
        if name not in cols:
            op.add_column("conversation_messages", sa.Column(name, col_type, nullable=True))


def downgrade() -> None:
    cols = _existing_columns("conversation_messages")
    for name, _ in reversed(_COLUMNS):
        if name in cols:
            op.drop_column("conversation_messages", name)
