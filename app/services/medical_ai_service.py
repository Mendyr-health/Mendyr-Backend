"""Medical Document AI Service.

Handles:
- Single-shot multimodal extraction (cached in Postgres with SHA-256 deduplication)
- Plain-language family explanations in English and Hindi (zero extra LLM calls)
- Grounded Q&A strictly scoped to the requesting patient's own documents
- Merged one-page Pre-Visit Brief for the assigned professional on a booking
"""

import hashlib
import uuid
from datetime import UTC, datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import COMMITTED_STATUSES, UserRole
from app.core.exceptions import ForbiddenError, NotFoundError
from app.core.logging import get_logger
from app.integrations.gemini_client import GeminiClient
from app.models.booking import Booking
from app.models.medical_ai import MedicalDocumentExtraction
from app.models.medical_document import MedicalDocument
from app.models.professional import ProfessionalProfile
from app.models.user import User
from app.schemas.ai import (
    CitedDocument,
    ExtractedLabValue,
    ExtractedMedication,
    MedicalAskOut,
    MedicalDocumentInsightsOut,
    NurseBrief,
    PreVisitBriefOut,
)
from app.services.storage_service import StorageService

logger = get_logger(__name__)


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class MedicalAIService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        ai_client: GeminiClient | None = None,
        storage: StorageService | None = None,
    ) -> None:
        self.session = session
        self.ai = ai_client or GeminiClient()
        self.storage = storage or StorageService()

    async def ensure_extraction_row(self, doc: MedicalDocument) -> MedicalDocumentExtraction:
        existing = (
            await self.session.execute(
                select(MedicalDocumentExtraction).where(
                    MedicalDocumentExtraction.document_id == doc.id
                )
            )
        ).scalars().first()
        if existing is not None:
            return existing
        row = MedicalDocumentExtraction(
            document_id=doc.id,
            user_id=doc.user_id,
            status="pending",
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def process_document(
        self, document_id: uuid.UUID, *, force: bool = False
    ) -> MedicalDocumentExtraction:
        """Extract structured data, nurse brief, and EN/HI summaries once per document."""
        doc = await self.session.get(MedicalDocument, document_id)
        if doc is None:
            raise NotFoundError("Document not found.")

        row = await self.ensure_extraction_row(doc)
        if row.status == "ready" and not force:
            return row

        row.status = "processing"
        row.error_message = None
        await self.session.flush()

        try:
            file_bytes = self.storage.get_bytes(doc.file_key)
            content_hash = _sha256_hex(file_bytes)
            row.content_hash = content_hash

            # Deduplicate: reuse an existing ready extraction for the exact same file & user.
            dup = (
                await self.session.execute(
                    select(MedicalDocumentExtraction)
                    .where(
                        MedicalDocumentExtraction.user_id == doc.user_id,
                        MedicalDocumentExtraction.content_hash == content_hash,
                        MedicalDocumentExtraction.status == "ready",
                        MedicalDocumentExtraction.document_id != doc.id,
                    )
                    .order_by(MedicalDocumentExtraction.processed_at.desc())
                )
            ).scalars().first()

            if dup is not None and not force:
                row.extracted_data = dup.extracted_data
                row.raw_text = dup.raw_text
                row.nurse_brief = dup.nurse_brief
                row.family_summary_en = dup.family_summary_en
                row.family_summary_hi = dup.family_summary_hi
                row.questions_for_doctor_en = dup.questions_for_doctor_en
                row.questions_for_doctor_hi = dup.questions_for_doctor_hi
                row.model_name = dup.model_name
                row.processed_at = datetime.now(UTC)
                row.status = "ready"
                await self.session.flush()
                return row

            payload = await self.ai.extract_medical_document(
                data=file_bytes,
                content_type=doc.content_type or "application/pdf",
                document_type=doc.document_type,
            )

            row.extracted_data = {
                "medications": [m.model_dump() for m in payload.medications],
                "allergies": payload.allergies,
                "lab_values": [v.model_dump() for v in payload.lab_values],
            }
            row.raw_text = payload.raw_text
            row.nurse_brief = payload.nurse_brief.model_dump()
            row.family_summary_en = payload.family_summary_en
            row.family_summary_hi = payload.family_summary_hi
            row.questions_for_doctor_en = payload.questions_for_doctor_en
            row.questions_for_doctor_hi = payload.questions_for_doctor_hi
            row.model_name = "mock" if self.ai.is_mock() else self.ai.model
            row.processed_at = datetime.now(UTC)
            row.status = "ready"
            await self.session.flush()
            return row
        except Exception as e:
            logger.error("medical_ai.extraction_failed", document_id=str(doc.id), error=str(e))
            row.status = "failed"
            row.error_message = str(e)[:500]
            await self.session.flush()
            raise

    def _to_insights_out(
        self, row: MedicalDocumentExtraction, language: Literal["en", "hi"]
    ) -> MedicalDocumentInsightsOut:
        extracted = row.extracted_data or {}
        medications = [ExtractedMedication(**m) for m in (extracted.get("medications") or [])]
        lab_values = [ExtractedLabValue(**v) for v in (extracted.get("lab_values") or [])]
        allergies = list(extracted.get("allergies") or [])
        nurse_brief = NurseBrief(**row.nurse_brief) if row.nurse_brief else None

        summary = row.family_summary_hi if language == "hi" else row.family_summary_en
        questions = (
            list(row.questions_for_doctor_hi or [])
            if language == "hi"
            else list(row.questions_for_doctor_en or [])
        )

        return MedicalDocumentInsightsOut(
            document_id=row.document_id,
            status=row.status,  # type: ignore[arg-type]
            language=language,
            family_summary=summary,
            questions_for_doctor=questions,
            medications=medications,
            allergies=allergies,
            lab_values=lab_values,
            nurse_brief=nurse_brief,
            error_message=row.error_message,
            processed_at=row.processed_at,
            is_mock=row.model_name == "mock",
        )

    async def get_insights(
        self,
        document_id: uuid.UUID,
        user_id: uuid.UUID,
        *,
        language: Literal["en", "hi"] = "en",
        process_if_pending: bool = False,
    ) -> MedicalDocumentInsightsOut:
        doc = await self.session.get(MedicalDocument, document_id)
        if doc is None or doc.user_id != user_id:
            raise NotFoundError("Document not found.")

        row = await self.ensure_extraction_row(doc)
        if process_if_pending and row.status in ("pending", "failed"):
            row = await self.process_document(doc.id)
        return self._to_insights_out(row, language)

    async def ask_documents(
        self,
        user_id: uuid.UUID,
        *,
        question: str,
        document_ids: list[uuid.UUID] | None = None,
        language: Literal["en", "hi"] = "en",
    ) -> MedicalAskOut:
        """Answer a patient's question strictly from their own extracted documents."""
        stmt = (
            select(MedicalDocument, MedicalDocumentExtraction)
            .join(
                MedicalDocumentExtraction,
                MedicalDocumentExtraction.document_id == MedicalDocument.id,
            )
            .where(
                MedicalDocument.user_id == user_id,
                MedicalDocumentExtraction.status == "ready",
            )
        )
        if document_ids:
            stmt = stmt.where(MedicalDocument.id.in_(document_ids))
        stmt = stmt.order_by(MedicalDocument.created_at.desc()).limit(10)

        rows = (await self.session.execute(stmt)).all()
        if not rows:
            empty_msg = (
                "आपके पास अभी कोई प्रोसेस्ड रिपोर्ट नहीं है। कृपया पहले अपनी रिपोर्ट अपलोड करें।"
                if language == "hi"
                else "No analyzed reports found yet. Upload a prescription or lab report first."
            )
            return MedicalAskOut(
                answer=empty_msg,
                language=language,
                grounded=False,
                cited_documents=[],
                is_mock=self.ai.is_mock(),
            )

        context_chunks: list[str] = []
        cited: list[CitedDocument] = []
        for doc, ext in rows:
            title = doc.title or doc.document_type.replace("_", " ").title()
            cited.append(
                CitedDocument(
                    document_id=doc.id,
                    title=title,
                    document_type=doc.document_type,
                )
            )
            context_chunks.append(
                f"--- Document: {title} ({doc.document_type}) ---\n"
                f"Structured data: {ext.extracted_data}\n"
                f"Text: {(ext.raw_text or '')[:3000]}"
            )

        result = await self.ai.answer_from_documents(
            question=question,
            context="\n\n".join(context_chunks),
            language=language,
        )
        return MedicalAskOut(
            answer=str(result.get("answer", "")),
            language=language,
            grounded=bool(result.get("grounded", True)),
            cited_documents=cited,
            is_mock=self.ai.is_mock(),
        )

    async def get_booking_pre_visit_brief(
        self, booking_id: uuid.UUID, actor_user: User
    ) -> PreVisitBriefOut:
        """Merge extracted meds, allergies, abnormal labs, and alerts for a booking's documents."""
        booking = await self.session.get(Booking, booking_id)
        if booking is None:
            raise NotFoundError("Booking not found.")

        is_admin = actor_user.role in (UserRole.ADMIN, UserRole.OPS)
        is_patient = booking.patient_id == actor_user.id
        is_assigned_pro = False
        if actor_user.role == UserRole.PROFESSIONAL and booking.professional_id is not None:
            pro = await self.session.get(ProfessionalProfile, booking.professional_id)
            if pro is not None and pro.user_id == actor_user.id and booking.status in COMMITTED_STATUSES:
                is_assigned_pro = True

        if not (is_admin or is_patient or is_assigned_pro):
            raise ForbiddenError("You are not authorized to view this visit brief.")

        docs = (
            await self.session.execute(
                select(MedicalDocument)
                .where(MedicalDocument.booking_id == booking_id)
                .order_by(MedicalDocument.created_at.desc())
            )
        ).scalars().all()

        if not docs:
            return PreVisitBriefOut(
                booking_id=booking_id,
                documents_count=0,
                documents_ready=0,
                documents_pending=0,
            )

        doc_ids = [d.id for d in docs]
        extractions = (
            await self.session.execute(
                select(MedicalDocumentExtraction).where(
                    MedicalDocumentExtraction.document_id.in_(doc_ids)
                )
            )
        ).scalars().all()
        ext_map = {e.document_id: e for e in extractions}

        ready_count = 0
        pending_count = 0
        alerts: list[str] = []
        allergies: list[str] = []
        meds: list[ExtractedMedication] = []
        abnormal_labs: list[ExtractedLabValue] = []
        watch_outs: list[str] = []
        summaries: list[str] = []

        seen_allergies: set[str] = set()
        seen_meds: set[str] = set()
        seen_alerts: set[str] = set()
        seen_watch: set[str] = set()

        for d in docs:
            ext = ext_map.get(d.id)
            if ext is None or ext.status != "ready":
                pending_count += 1
                continue
            ready_count += 1
            data = ext.extracted_data or {}

            for a in data.get("allergies") or []:
                key = str(a).strip().lower()
                if key and key not in seen_allergies:
                    seen_allergies.add(key)
                    allergies.append(str(a).strip())

            for m in data.get("medications") or []:
                med = ExtractedMedication(**m)
                key = f"{med.name.lower()}|{med.strength or ''}"
                if key not in seen_meds:
                    seen_meds.add(key)
                    meds.append(med)

            for lv in data.get("lab_values") or []:
                lab = ExtractedLabValue(**lv)
                if lab.is_abnormal:
                    abnormal_labs.append(lab)

            brief = ext.nurse_brief or {}
            if brief.get("summary"):
                summaries.append(str(brief["summary"]))
            for al in brief.get("alerts") or []:
                if al not in seen_alerts:
                    seen_alerts.add(al)
                    alerts.append(str(al))
            for wo in brief.get("watch_outs") or []:
                if wo not in seen_watch:
                    seen_watch.add(wo)
                    watch_outs.append(str(wo))

        return PreVisitBriefOut(
            booking_id=booking_id,
            documents_count=len(docs),
            documents_ready=ready_count,
            documents_pending=pending_count,
            alerts=alerts,
            allergies=allergies,
            medications=meds,
            abnormal_labs=abnormal_labs,
            watch_outs=watch_outs,
            summaries=summaries,
        )
