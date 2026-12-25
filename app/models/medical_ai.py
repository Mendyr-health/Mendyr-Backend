"""AI extraction cache for patient medical documents and care-plan triage sessions."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base_class import Base, TimestampMixin, UUIDPKMixin


class MedicalDocumentExtraction(Base, UUIDPKMixin, TimestampMixin):
    """One-to-one cached AI analysis of a `MedicalDocument`."""

    __tablename__ = "medical_document_extractions"

    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("medical_documents.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False)
    extracted_data: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    raw_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    nurse_brief: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    family_summary_en: Mapped[str | None] = mapped_column(Text, nullable=True)
    family_summary_hi: Mapped[str | None] = mapped_column(Text, nullable=True)
    questions_for_doctor_en: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    questions_for_doctor_hi: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_med_doc_extractions_user_id", "user_id"),
        Index("ix_med_doc_extractions_user_hash", "user_id", "content_hash"),
        Index("ix_med_doc_extractions_status", "status"),
    )


class CareTriageSession(Base, UUIDPKMixin, TimestampMixin):
    """Stores patient care-plan triage requests and AI recommendations."""

    __tablename__ = "care_triage_sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    input_text: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(10), default="en", nullable=False)
    urgency: Mapped[str] = mapped_column(String(20), default="routine", nullable=False)
    recommended_bundle: Mapped[dict] = mapped_column(JSONB, nullable=False)
    selected_booking_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("bookings.id", ondelete="SET NULL"),
        nullable=True,
    )

    __table_args__ = (
        Index("ix_care_triage_sessions_user_id", "user_id"),
        Index("ix_care_triage_sessions_urgency", "urgency"),
    )
