"""add indexes for slow SQL hotspots across messages, resumes, uploads, and point transactions"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0056_slow_sql_indexes"
down_revision: Union[str, Sequence[str], None] = "0055_ai_chat_feedback_link"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _index_names(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    return {idx["name"] for idx in inspector.get_indexes(table) if idx.get("name")}


def upgrade() -> None:
    msg_indexes = _index_names("ai_chat_messages")
    if "ix_ai_chat_messages_role_create_id" not in msg_indexes:
        op.create_index(
            "ix_ai_chat_messages_role_create_id",
            "ai_chat_messages",
            ["role", "create_time", "id"],
        )

    resume_indexes = _index_names("resumes")
    if "ix_resumes_user_updated" not in resume_indexes:
        op.create_index("ix_resumes_user_updated", "resumes", ["user_id", "update_time"])
    if "ix_resumes_create_time" not in resume_indexes:
        op.create_index("ix_resumes_create_time", "resumes", ["create_time"])

    upload_indexes = _index_names("uploaded_files")
    if "ix_uploaded_files_object_name" not in upload_indexes:
        op.create_index(
            "ix_uploaded_files_object_name",
            "uploaded_files",
            ["object_name"],
            mysql_length=191,
        )

    tx_indexes = _index_names("flow_point_transactions")
    if "ix_flow_point_tx_feature_desc" not in tx_indexes:
        op.create_index(
            "ix_flow_point_tx_feature_desc",
            "flow_point_transactions",
            ["feature_type", "description"],
            mysql_length={"description": 64},
        )


def downgrade() -> None:
    tx_indexes = _index_names("flow_point_transactions")
    if "ix_flow_point_tx_feature_desc" in tx_indexes:
        op.drop_index("ix_flow_point_tx_feature_desc", table_name="flow_point_transactions")

    upload_indexes = _index_names("uploaded_files")
    if "ix_uploaded_files_object_name" in upload_indexes:
        op.drop_index("ix_uploaded_files_object_name", table_name="uploaded_files")

    resume_indexes = _index_names("resumes")
    if "ix_resumes_create_time" in resume_indexes:
        op.drop_index("ix_resumes_create_time", table_name="resumes")
    if "ix_resumes_user_updated" in resume_indexes:
        op.drop_index("ix_resumes_user_updated", table_name="resumes")

    msg_indexes = _index_names("ai_chat_messages")
    if "ix_ai_chat_messages_role_create_id" in msg_indexes:
        op.drop_index("ix_ai_chat_messages_role_create_id", table_name="ai_chat_messages")
