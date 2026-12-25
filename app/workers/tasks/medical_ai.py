"""Celery background task for extracting insights from uploaded medical documents."""

import asyncio
import uuid

from app.core.logging import get_logger
from app.db.session import AsyncSessionLocal
from app.services.medical_ai_service import MedicalAIService
from app.workers.celery_app import celery_app

logger = get_logger(__name__)


async def _run_extraction(document_id: str) -> str:
    async with AsyncSessionLocal() as session:
        service = MedicalAIService(session)
        row = await service.process_document(uuid.UUID(document_id))
        await session.commit()
        return row.status


@celery_app.task(
    name="app.workers.tasks.medical_ai.process_medical_document_task",
    bind=True,
    max_retries=2,
    default_retry_delay=30,
)
def process_medical_document_task(self, document_id: str) -> str:
    try:
        return asyncio.run(_run_extraction(document_id))
    except Exception as exc:
        logger.warning("medical_ai.celery_task_retry", document_id=document_id, error=str(exc))
        raise self.retry(exc=exc) from exc
