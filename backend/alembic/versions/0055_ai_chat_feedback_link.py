"""add turn_id, trace_id, feedback_rating, feedback_reason to ai_chat_messages"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0055_ai_chat_feedback_link"
down_revision: Union[str, Sequence[str], None] = "0054_ai_chat_pending_rebase"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _column_names(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {col["name"] for col in inspector.get_columns(table)}


def _index_names(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {idx["name"] for idx in inspector.get_indexes(table) if idx.get("name")}


def upgrade() -> None:
    cols = _column_names("ai_chat_messages")
    if "turn_id" not in cols:
        op.add_column("ai_chat_messages", sa.Column("turn_id", sa.BigInteger(), nullable=True))
    if "trace_id" not in cols:
        op.add_column("ai_chat_messages", sa.Column("trace_id", sa.String(64), nullable=True))
    if "feedback_rating" not in cols:
        op.add_column("ai_chat_messages", sa.Column("feedback_rating", sa.String(16), nullable=True))
    if "feedback_reason" not in cols:
        op.add_column("ai_chat_messages", sa.Column("feedback_reason", sa.String(64), nullable=True))

    indexes = _index_names("ai_chat_messages")
    if "ix_ai_chat_messages_turn_id" not in indexes:
        op.create_index("ix_ai_chat_messages_turn_id", "ai_chat_messages", ["turn_id"])
    if "ix_ai_chat_messages_trace_id" not in indexes:
        op.create_index("ix_ai_chat_messages_trace_id", "ai_chat_messages", ["trace_id"])


def downgrade() -> None:
    indexes = _index_names("ai_chat_messages")
    if "ix_ai_chat_messages_trace_id" in indexes:
        op.drop_index("ix_ai_chat_messages_trace_id", table_name="ai_chat_messages")
    if "ix_ai_chat_messages_turn_id" in indexes:
        op.drop_index("ix_ai_chat_messages_turn_id", table_name="ai_chat_messages")

    cols = _column_names("ai_chat_messages")
    if "feedback_reason" in cols:
        op.drop_column("ai_chat_messages", "feedback_reason")
    if "feedback_rating" in cols:
        op.drop_column("ai_chat_messages", "feedback_rating")
    if "trace_id" in cols:
        op.drop_column("ai_chat_messages", "trace_id")
    if "turn_id" in cols:
        op.drop_column("ai_chat_messages", "turn_id")
