"""add base_revision and base_resume_data to ai_chat_messages for pending rebase"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0054_ai_chat_pending_rebase"
down_revision: Union[str, Sequence[str], None] = "0053_reconcile_baseline_drift"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _column_names(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {col["name"] for col in inspector.get_columns(table)}


def upgrade() -> None:
    cols = _column_names("ai_chat_messages")
    if "base_revision" not in cols:
        op.add_column("ai_chat_messages", sa.Column("base_revision", sa.Integer(), nullable=True))
    if "base_resume_data" not in cols:
        op.add_column("ai_chat_messages", sa.Column("base_resume_data", sa.JSON(), nullable=True))


def downgrade() -> None:
    cols = _column_names("ai_chat_messages")
    if "base_resume_data" in cols:
        op.drop_column("ai_chat_messages", "base_resume_data")
    if "base_revision" in cols:
        op.drop_column("ai_chat_messages", "base_revision")
