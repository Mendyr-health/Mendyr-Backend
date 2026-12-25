"""Pydantic schemas for Medical Document AI, Pre-Visit Briefs, and Care-Plan Triage."""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.constants import ProfessionalType
from app.schemas.common import GeoPoint


class ExtractedMedication(BaseModel):
    name: str
    strength: str | None = None
    frequency: str | None = None
    duration: str | None = None
    instructions: str | None = None


class ExtractedLabValue(BaseModel):
    name: str
    value: str
    unit: str | None = None
    reference_range: str | None = None
    is_abnormal: bool = False
    severity: Literal["normal", "mild", "moderate", "high", "unknown"] = "normal"


class NurseBrief(BaseModel):
    summary: str
    alerts: list[str] = Field(default_factory=list)
    active_medications: list[str] = Field(default_factory=list)
    abnormal_labs: list[str] = Field(default_factory=list)
    watch_outs: list[str] = Field(default_factory=list)


class DocumentExtractionPayload(BaseModel):
    """Unified single-shot output returned by the multimodal model."""

    document_category: str = "other"
    raw_text: str = ""
    medications: list[ExtractedMedication] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    lab_values: list[ExtractedLabValue] = Field(default_factory=list)
    nurse_brief: NurseBrief
    family_summary_en: str
    family_summary_hi: str
    questions_for_doctor_en: list[str] = Field(default_factory=list)
    questions_for_doctor_hi: list[str] = Field(default_factory=list)


class MedicalDocumentInsightsOut(BaseModel):
    document_id: uuid.UUID
    status: Literal["pending", "processing", "ready", "failed"]
    language: Literal["en", "hi"] = "en"
    family_summary: str | None = None
    questions_for_doctor: list[str] = Field(default_factory=list)
    medications: list[ExtractedMedication] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    lab_values: list[ExtractedLabValue] = Field(default_factory=list)
    nurse_brief: NurseBrief | None = None
    error_message: str | None = None
    processed_at: datetime | None = None
    disclaimer: str = (
        "AI-generated summary for informational purposes only. "
        "Please verify all medications and findings with your doctor or nurse."
    )
    is_mock: bool = False


class MedicalAskIn(BaseModel):
    question: str = Field(..., min_length=3, max_length=1000)
    document_ids: list[uuid.UUID] | None = None
    language: Literal["en", "hi"] = "en"


class CitedDocument(BaseModel):
    document_id: uuid.UUID
    title: str
    document_type: str


class MedicalAskOut(BaseModel):
    answer: str
    language: Literal["en", "hi"]
    grounded: bool = True
    cited_documents: list[CitedDocument] = Field(default_factory=list)
    disclaimer: str = (
        "Answers are generated strictly from your uploaded reports and do not constitute "
        "medical advice. Consult your doctor before making any changes."
    )
    is_mock: bool = False


class PreVisitBriefOut(BaseModel):
    booking_id: uuid.UUID
    documents_count: int
    documents_ready: int
    documents_pending: int
    alerts: list[str] = Field(default_factory=list)
    allergies: list[str] = Field(default_factory=list)
    medications: list[ExtractedMedication] = Field(default_factory=list)
    abnormal_labs: list[ExtractedLabValue] = Field(default_factory=list)
    watch_outs: list[str] = Field(default_factory=list)
    summaries: list[str] = Field(default_factory=list)


class TriageIn(BaseModel):
    text: str = Field(..., min_length=5, max_length=2000)
    language: Literal["en", "hi"] = "en"
    location: GeoPoint | None = None
    max_distance_km: float = Field(default=20.0, ge=1.0, le=50.0)


class TriageRecommendation(BaseModel):
    recommended_professional_type: ProfessionalType
    recommended_service_ids: list[str] = Field(default_factory=list)
    urgency: Literal["routine", "soon", "emergency"] = "routine"
    suggested_visits: int = Field(default=1, ge=1, le=60)
    schedule_summary: str
    preferred_languages: list[str] = Field(default_factory=list)
    reasoning_summary: str
    red_flag_warning: str | None = None


class RankedProfessionalOut(BaseModel):
    professional_id: uuid.UUID
    full_name: str
    professional_type: ProfessionalType
    years_of_experience: int
    average_rating: float
    total_visits_completed: int
    distance_km: float | None = None
    languages_spoken: list[str] = Field(default_factory=list)
    digilocker_verified: bool = False
    match_score: float
    match_reasons: list[str] = Field(default_factory=list)


class TriageOut(BaseModel):
    session_id: uuid.UUID
    recommendation: TriageRecommendation
    recommended_services: list[dict] = Field(default_factory=list)
    matched_professionals: list[RankedProfessionalOut] = Field(default_factory=list)
    is_mock: bool = False
    disclaimer: str = (
        "Care-plan suggestions are informational. For severe or life-threatening symptoms, "
        "call emergency services or visit the nearest hospital immediately."
    )
