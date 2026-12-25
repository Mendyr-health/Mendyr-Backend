"""API endpoints for Medical Document AI, Family Report Explainer, Pre-Visit Brief, and Triage."""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.deps import get_current_user
from app.core.permissions import require_patient
from app.core.rate_limit import limiter
from app.db.session import get_db
from app.models.user import User
from app.schemas.ai import (
    MedicalAskIn,
    MedicalAskOut,
    MedicalDocumentInsightsOut,
    PreVisitBriefOut,
    TriageIn,
    TriageOut,
)
from app.services.medical_ai_service import MedicalAIService
from app.services.triage_service import TriageService

router = APIRouter(tags=["ai"])


@router.get(
    "/medical-documents/{document_id}/insights",
    response_model=MedicalDocumentInsightsOut,
)
async def get_document_insights(
    document_id: uuid.UUID,
    lang: Literal["en", "hi"] = Query(default="en"),
    process: bool = Query(
        default=False,
        description="If true and analysis is still pending/failed, run extraction synchronously.",
    ),
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> MedicalDocumentInsightsOut:
    """Return cached plain-language family summary, medications, labs, and nurse brief."""
    return await MedicalAIService(db).get_insights(
        document_id,
        current_user.id,
        language=lang,
        process_if_pending=process,
    )


@router.post(
    "/medical-documents/{document_id}/analyze",
    response_model=MedicalDocumentInsightsOut,
)
@limiter.limit("10/hour")
async def analyze_document_now(
    request: Request,
    document_id: uuid.UUID,
    lang: Literal["en", "hi"] = Query(default="en"),
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> MedicalDocumentInsightsOut:
    """Trigger immediate AI extraction for an uploaded medical document."""
    return await MedicalAIService(db).get_insights(
        document_id,
        current_user.id,
        language=lang,
        process_if_pending=True,
    )


@router.post("/medical-documents/ask", response_model=MedicalAskOut)
@limiter.limit("20/hour")
async def ask_about_documents(
    request: Request,
    payload: MedicalAskIn,
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> MedicalAskOut:
    """Ask a question strictly grounded in your own uploaded medical reports (EN or HI)."""
    return await MedicalAIService(db).ask_documents(
        current_user.id,
        question=payload.question,
        document_ids=payload.document_ids,
        language=payload.language,
    )


@router.get(
    "/bookings/{booking_id}/pre-visit-brief",
    response_model=PreVisitBriefOut,
)
async def get_booking_pre_visit_brief(
    booking_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PreVisitBriefOut:
    """One-page merged Pre-Visit Brief for the assigned professional (or patient/admin)."""
    return await MedicalAIService(db).get_booking_pre_visit_brief(booking_id, current_user)


@router.post("/ai/triage", response_model=TriageOut)
@limiter.limit("30/hour")
async def triage_and_match(
    request: Request,
    payload: TriageIn,
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> TriageOut:
    """Convert a family's need into a care plan and rank nearby verified professionals."""
    return await TriageService(db).triage_and_match(current_user.id, payload)
