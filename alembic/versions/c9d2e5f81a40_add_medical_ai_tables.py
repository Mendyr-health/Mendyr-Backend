"""add medical_document_extractions and care_triage_sessions tables

Revision ID: c9d2e5f81a40
Revises: b8e1f4a92c30
Create Date: 2026-12-26 03:06:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c9d2e5f81a40"
down_revision: str | None = "a7c3e9d41b20"
branch_labels: Sequence[str] | None = None
depends_on: Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "medical_document_extractions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "document_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("medical_documents.id", ondelete="CASCADE"),
            nullable=False,
            unique=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("content_hash", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
        sa.Column("extracted_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("raw_text", sa.Text(), nullable=True),
        sa.Column("nurse_brief", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("family_summary_en", sa.Text(), nullable=True),
        sa.Column("family_summary_hi", sa.Text(), nullable=True),
        sa.Column("questions_for_doctor_en", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("questions_for_doctor_hi", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("model_name", sa.String(length=100), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_med_doc_extractions_user_id", "medical_document_extractions", ["user_id"])
    op.create_index(
        "ix_med_doc_extractions_user_hash",
        "medical_document_extractions",
        ["user_id", "content_hash"],
    )
    op.create_index("ix_med_doc_extractions_status", "medical_document_extractions", ["status"])

    op.create_table(
        "care_triage_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("input_text", sa.Text(), nullable=False),
        sa.Column("language", sa.String(length=10), server_default="en", nullable=False),
        sa.Column("urgency", sa.String(length=20), server_default="routine", nullable=False),
        sa.Column("recommended_bundle", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "selected_booking_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("bookings.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_care_triage_sessions_user_id", "care_triage_sessions", ["user_id"])
    op.create_index("ix_care_triage_sessions_urgency", "care_triage_sessions", ["urgency"])


def downgrade() -> None:
    op.drop_index("ix_care_triage_sessions_urgency", table_name="care_triage_sessions")
    op.drop_index("ix_care_triage_sessions_user_id", table_name="care_triage_sessions")
    op.drop_table("care_triage_sessions")

    op.drop_index("ix_med_doc_extractions_status", table_name="medical_document_extractions")
    op.drop_index("ix_med_doc_extractions_user_hash", table_name="medical_document_extractions")
    op.drop_index("ix_med_doc_extractions_user_id", table_name="medical_document_extractions")
    op.drop_table("medical_document_extractions")
