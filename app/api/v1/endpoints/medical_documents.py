"""The patient's own medical documents — prescriptions, lab reports, referrals. Upload is two
steps (get an upload URL, PUT the file, then record it); a document can be attached to an
upcoming booking so the assigned professional can see it during the visit."""

from pathlib import Path
import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.logging import get_logger
from app.core.permissions import require_patient
from app.db.session import get_db
from app.models.user import User
from app.schemas.common import MessageResponse
from app.schemas.document import (
    MedicalDocumentAttachIn,
    MedicalDocumentIn,
    MedicalDocumentOut,
    UploadUrlIn,
    UploadUrlOut,
)
from app.services.document_service import DocumentService
from app.services.medical_ai_service import MedicalAIService
from app.services.storage_service import ALLOWED_CONTENT_TYPES, StorageService, medical_folder

logger = get_logger(__name__)

router = APIRouter(prefix="/medical-documents", tags=["medical documents"])


@router.put("/local-upload/{file_key:path}", include_in_schema=False)
async def local_upload_medical_document(
    file_key: str,
    request: Request,
    current_user: User = Depends(require_patient),
) -> MessageResponse:
    """Dev-only upload target used when S3 credentials are unconfigured."""
    if settings.is_production:
        raise NotFoundError("Not found.")
    folder = medical_folder(current_user.id)
    if not file_key.startswith(f"{folder}/") or ".." in file_key:
        raise ValidationAppError("Invalid upload key.", code="invalid_file_key")
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in ALLOWED_CONTENT_TYPES:
        raise ValidationAppError(
            "Upload a PDF or a photo (JPG, PNG, WEBP or HEIC).",
            code="unsupported_file_type",
        )
    data = await request.body()
    if not data or len(data) > settings.UPLOAD_MAX_BYTES:
        raise ValidationAppError("File size is out of allowed limits.", code="file_too_large")
    base = Path(".local_storage").resolve()
    target = (base / file_key).resolve()
    if base not in target.parents:
        raise ValidationAppError("Invalid upload key.", code="invalid_file_key")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return MessageResponse(message="Uploaded.")


@router.post("/upload-url", response_model=UploadUrlOut)
async def get_upload_url(
    payload: UploadUrlIn, current_user: User = Depends(require_patient)
) -> dict:
    """A presigned PUT URL for one file (PDF or photo, size-checked)."""
    return StorageService().presign_upload(
        folder=medical_folder(current_user.id),
        content_type=payload.content_type,
        size_bytes=payload.size_bytes,
    )


@router.get("", response_model=list[MedicalDocumentOut])
async def list_documents(
    booking_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> list[MedicalDocumentOut]:
    """Newest first, with short-lived view links; filter to one booking with `booking_id`."""
    service = DocumentService(db)
    docs = await service.list_medical(current_user.id, booking_id=booking_id)
    return [service.medical_out(d) for d in docs]


@router.post("", response_model=MedicalDocumentOut, status_code=201)
async def add_document(
    payload: MedicalDocumentIn,
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> MedicalDocumentOut:
    service = DocumentService(db)
    doc = await service.add_medical(current_user.id, payload)
    # Create a pending extraction row and queue async AI analysis if Celery/Redis is available.
    await MedicalAIService(db).ensure_extraction_row(doc)
    try:
        from app.workers.tasks.medical_ai import process_medical_document_task

        process_medical_document_task.delay(str(doc.id))
    except Exception as e:
        logger.warning("medical_ai.enqueue_skipped", document_id=str(doc.id), error=str(e))
    return service.medical_out(doc)


@router.patch("/{document_id}", response_model=MedicalDocumentOut)
async def attach_document(
    document_id: uuid.UUID,
    payload: MedicalDocumentAttachIn,
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> MedicalDocumentOut:
    """Attach to an upcoming booking of yours, or detach with `booking_id: null`."""
    service = DocumentService(db)
    doc = await service.attach_medical(document_id, current_user.id, payload.booking_id)
    return service.medical_out(doc)


@router.delete("/{document_id}", response_model=MessageResponse)
async def delete_document(
    document_id: uuid.UUID,
    current_user: User = Depends(require_patient),
    db: AsyncSession = Depends(get_db),
) -> MessageResponse:
    """Deletes the record and the file itself."""
    await DocumentService(db).delete_medical(document_id, current_user.id)
    return MessageResponse(message="Document deleted.")
