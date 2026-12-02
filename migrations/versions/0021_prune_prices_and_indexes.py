"""Drop the unused model price columns and add the composite indexes the list paths need."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_prune_prices_and_indexes"
down_revision: str | None = "c180a73fa1a1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PRICE_COLUMNS = (
    "price_in_micros",
    "price_out_micros",
    "price_cache_write_micros",
    "price_cache_read_micros",
)

INDEXES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "ix_conversation_messages_conversation_created",
        "conversation_messages",
        ("conversation_id", "created_at"),
    ),
    (
        "ix_conversations_tenant_owner_updated",
        "conversations",
        ("tenant_id", "owner_id", "updated_at"),
    ),
    (
        "ix_knowledge_chunks_document_chunk",
        "knowledge_chunks",
        ("document_id", "chunk_index"),
    ),
)


def _existing_indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def _existing_columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    columns = _existing_columns("model_registry")
    for column in PRICE_COLUMNS:
        if column in columns:
            op.drop_column("model_registry", column)

    for name, table, index_columns in INDEXES:
        if name not in _existing_indexes(table):
            op.create_index(name, table, list(index_columns))


def downgrade() -> None:
    for name, table, _ in INDEXES:
        if name in _existing_indexes(table):
            op.drop_index(name, table_name=table)

    columns = _existing_columns("model_registry")
    for column in PRICE_COLUMNS:
        if column not in columns:
            op.add_column(
                "model_registry",
                sa.Column(column, sa.BigInteger(), nullable=False, server_default="0"),
            )
