"""Unit and mock-mode integration tests for Medical Document AI, Family Report Explainer, and Care-Plan Triage."""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.api.v1.deps import get_current_user
from app.core.constants import BookingStatus, ProfessionalType, UserRole, VerificationStatus
from app.core.exceptions import ForbiddenError, ThirdPartyServiceError
from app.core.rate_limit import limiter
from app.db.session import get_db
from app.integrations.gemini_client import GeminiClient, _strip_json_fences
from app.main import app
from app.models.booking import Booking
from app.models.medical_ai import CareTriageSession, MedicalDocumentExtraction
from app.models.medical_document import MedicalDocument
from app.models.professional import ProfessionalProfile
from app.models.service import Service
from app.models.user import User
from app.schemas.ai import TriageIn
from app.services.medical_ai_service import MedicalAIService
from app.services.triage_service import TriageService, score_professional


def test_strip_json_fences():
    assert _strip_json_fences('```json\n{"ok": true}\n```') == '{"ok": true}'
    assert _strip_json_fences('{"ok": true}') == '{"ok": true}'


@pytest.mark.asyncio
async def test_mock_extract_medical_document():
    client = GeminiClient()
    result = await client.extract_medical_document(
        data=b"%PDF-1.4 sample",
        content_type="application/pdf",
        document_type="lab_report",
    )
    assert len(result.medications) >= 1
    assert "Penicillin" in result.allergies
    assert any(lab.is_abnormal for lab in result.lab_values)
    assert result.nurse_brief.summary
    assert result.family_summary_en
    assert result.family_summary_hi
    assert len(result.questions_for_doctor_en) >= 1
    assert len(result.questions_for_doctor_hi) >= 1


@pytest.mark.asyncio
async def test_mock_answer_from_documents_en_and_hi():
    client = GeminiClient()
    ans_en = await client.answer_from_documents(
        question="Is my HbA1c high?", context="HbA1c 7.4%", language="en"
    )
    assert ans_en["grounded"] is True
    assert "7.4%" in ans_en["answer"]

    ans_hi = await client.answer_from_documents(
        question="क्या मेरी HbA1c ज़्यादा है?", context="HbA1c 7.4%", language="hi"
    )
    assert ans_hi["grounded"] is True
    assert "7.4%" in ans_hi["answer"]


@pytest.mark.asyncio
async def test_mock_triage_care_plan():
    client = GeminiClient()
    catalog = [
        {"id": "svc-physio-1", "name": "Post-op Physio", "required_professional_type": "physiotherapist"},
        {"id": "svc-nurse-1", "name": "Home Nursing", "required_professional_type": "nurse"},
        {"id": "svc-care-1", "name": "Elderly Care", "required_professional_type": "caretaker"},
    ]

    physio = await client.triage_care_plan(
        text="My father just got discharged after knee replacement surgery.",
        services_catalog=catalog,
        language="en",
    )
    assert physio.recommended_professional_type == ProfessionalType.PHYSIOTHERAPIST
    assert physio.recommended_service_ids == ["svc-physio-1"]
    assert physio.urgency != "emergency"

    emergency = await client.triage_care_plan(
        text="He is having severe chest pain and not breathing properly.",
        services_catalog=catalog,
        language="en",
    )
    assert emergency.urgency == "emergency"
    assert emergency.red_flag_warning is not None


@pytest.mark.asyncio
async def test_gemini_missing_key_fails_when_mock_disabled():
    client = GeminiClient()
    client.mock_enabled = False
    client._has_key = False
    with pytest.raises(ThirdPartyServiceError):
        await client.extract_medical_document(
            data=b"bytes", content_type="application/pdf", document_type="prescription"
        )


def test_score_professional_ranking():
    strong_score, strong_reasons = score_professional(
        service_match=True,
        distance_km=2.0,
        max_distance_km=20.0,
        average_rating=4.9,
        total_visits_completed=60,
        languages_spoken=["Hindi", "English"],
        preferred_languages=["Hindi"],
        digilocker_verified=True,
    )
    weak_score, _ = score_professional(
        service_match=False,
        distance_km=18.0,
        max_distance_km=20.0,
        average_rating=3.2,
        total_visits_completed=2,
        languages_spoken=["Marathi"],
        preferred_languages=["Hindi"],
        digilocker_verified=False,
    )
    assert strong_score > weak_score
    assert "DigiLocker verified" in strong_reasons
    assert any("Hindi" in r for r in strong_reasons)


class _FakeScalars:
    def __init__(self, items):
        self._items = list(items)

    def first(self):
        return self._items[0] if self._items else None

    def all(self):
        return list(self._items)


class _FakeResult:
    def __init__(self, items):
        self._items = list(items)

    def scalars(self):
        return _FakeScalars(self._items)

    def all(self):
        return list(self._items)


class _FakeStorage:
    def __init__(self, files: dict[str, bytes]):
        self.files = files

    def get_bytes(self, file_key: str) -> bytes:
        return self.files[file_key]


class _FakeSession:
    """Minimal in-memory AsyncSession stand-in for testing AI services & endpoints in mock mode."""

    def __init__(self):
        self.objects: dict[tuple[type, uuid.UUID], object] = {}
        self.added: list[object] = []

    def put(self, model_cls, obj):
        self.objects[(model_cls, obj.id)] = obj
        if obj not in self.added:
            self.added.append(obj)

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        self.added.append(obj)
        self.objects[(type(obj), obj.id)] = obj

    async def flush(self):
        return None

    async def get(self, model_cls, obj_id):
        return self.objects.get((model_cls, obj_id))

    async def execute(self, stmt):
        sql_str = str(stmt)
        if "FROM medical_documents JOIN medical_document_extractions" in sql_str:
            pairs = []
            for doc in [o for o in self.added if isinstance(o, MedicalDocument)]:
                ext = next(
                    (
                        e
                        for e in self.added
                        if isinstance(e, MedicalDocumentExtraction)
                        and e.document_id == doc.id
                        and e.status == "ready"
                    ),
                    None,
                )
                if ext is not None:
                    pairs.append((doc, ext))
            return _FakeResult(pairs)
        if "FROM medical_document_extractions" in sql_str:
            items = [o for o in self.added if isinstance(o, MedicalDocumentExtraction)]
            params = stmt.compile().params
            if " IN " in sql_str:
                in_ids = set()
                for k, v in params.items():
                    if "document_id" in k:
                        if isinstance(v, (list, tuple)):
                            in_ids.update(v)
                        else:
                            in_ids.add(v)
                items = [e for e in items if e.document_id in in_ids]
                return _FakeResult(items)
            doc_id_eq = next((v for k, v in params.items() if k == "document_id_1"), None)
            hash_eq = next((v for k, v in params.items() if k == "content_hash_1"), None)
            if hash_eq is not None:
                items = [e for e in items if e.content_hash == hash_eq and e.status == "ready"]
                if doc_id_eq is not None:
                    items = [e for e in items if e.document_id != doc_id_eq]
            elif doc_id_eq is not None:
                items = [e for e in items if e.document_id == doc_id_eq]
            return _FakeResult(items)
        if "FROM medical_documents" in sql_str:
            return _FakeResult([o for o in self.added if isinstance(o, MedicalDocument)])
        if "FROM services" in sql_str:
            return _FakeResult([o for o in self.added if isinstance(o, Service)])
        if "FROM professional_services" in sql_str:
            return _FakeResult(
                [o.id for o in self.added if isinstance(o, ProfessionalProfile)]
            )
        if "FROM professional_profiles" in sql_str:
            pros = [o for o in self.added if isinstance(o, ProfessionalProfile)]
            users = {o.id: o for o in self.added if isinstance(o, User)}
            return _FakeResult([(p, users[p.user_id]) for p in pros if p.user_id in users])
        return _FakeResult([])


def _build_fixture():
    db = _FakeSession()
    patient = SimpleNamespace(
        id=uuid.uuid4(),
        full_name="Ananya Verma",
        role=UserRole.PATIENT,
        digilocker_verified=False,
    )
    pro_user = SimpleNamespace(
        id=uuid.uuid4(),
        full_name="Priya Sharma",
        role=UserRole.PROFESSIONAL,
        digilocker_verified=True,
    )
    other_pro_user = SimpleNamespace(
        id=uuid.uuid4(),
        full_name="Ravi Kumar",
        role=UserRole.PROFESSIONAL,
        digilocker_verified=False,
    )
    pro_profile = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=pro_user.id,
        professional_type=ProfessionalType.PHYSIOTHERAPIST,
        years_of_experience=7,
        average_rating=4.9,
        total_visits_completed=45,
        languages_spoken=["Hindi", "English"],
        verification_status=VerificationStatus.APPROVED,
        is_accepting_bookings=True,
    )
    booking = SimpleNamespace(
        id=uuid.uuid4(),
        patient_id=patient.id,
        professional_id=pro_profile.id,
        status=BookingStatus.CONFIRMED,
    )
    doc1 = MedicalDocument(
        id=uuid.uuid4(),
        user_id=patient.id,
        booking_id=booking.id,
        document_type="lab_report",
        title="Blood Panel Dec 2026",
        file_key=f"medical/{patient.id}/doc1.pdf",
        content_type="application/pdf",
        size_bytes=2048,
    )
    doc2 = MedicalDocument(
        id=uuid.uuid4(),
        user_id=patient.id,
        booking_id=booking.id,
        document_type="lab_report",
        title="Blood Panel Duplicate",
        file_key=f"medical/{patient.id}/doc2.pdf",
        content_type="application/pdf",
        size_bytes=2048,
    )
    svc = Service(
        id=uuid.uuid4(),
        category_id=uuid.uuid4(),
        name="Post-op Knee Physiotherapy",
        slug="post-op-knee-physio",
        required_professional_type=ProfessionalType.PHYSIOTHERAPIST,
        duration_minutes=60,
        base_price=900,
        is_active=True,
    )

    db.put(Booking, booking)
    db.put(ProfessionalProfile, pro_profile)
    db.put(MedicalDocument, doc1)
    db.put(MedicalDocument, doc2)
    db.put(Service, svc)
    # Register plain objects for SELECT scans using real isinstance checks via monkey-friendly lists
    storage = _FakeStorage(
        {
            doc1.file_key: b"%PDF-1.4 identical-report-bytes",
            doc2.file_key: b"%PDF-1.4 identical-report-bytes",
        }
    )
    return db, storage, patient, pro_user, other_pro_user, pro_profile, booking, doc1, doc2, svc


@pytest.mark.asyncio
async def test_service_dedup_insights_ask_and_pre_visit_brief():
    db, storage, patient, pro_user, other_pro_user, _pro_profile, booking, doc1, doc2, _svc = (
        _build_fixture()
    )

    class _CountingGemini(GeminiClient):
        def __init__(self):
            super().__init__()
            self.extract_calls = 0

        async def extract_medical_document(self, **kwargs):
            self.extract_calls += 1
            return await super().extract_medical_document(**kwargs)

    ai = _CountingGemini()
    svc = MedicalAIService(db, ai_client=ai, storage=storage)

    ext1 = await svc.process_document(doc1.id)
    assert ext1.status == "ready"
    assert ai.extract_calls == 1

    # Uploading the exact same file bytes reuses cached extraction (0 extra LLM calls!)
    ext2 = await svc.process_document(doc2.id)
    assert ext2.status == "ready"
    assert ext2.content_hash == ext1.content_hash
    assert ai.extract_calls == 1

    # EN and HI family summaries come straight from cache
    ins_en = await svc.get_insights(doc1.id, patient.id, language="en")
    ins_hi = await svc.get_insights(doc1.id, patient.id, language="hi")
    assert ins_en.family_summary and "mock mode" in ins_en.family_summary.lower()
    assert ins_hi.family_summary and "मॉक मोड" in ins_hi.family_summary
    assert len(ins_en.questions_for_doctor) >= 1
    assert len(ins_hi.questions_for_doctor) >= 1

    # Grounded Q&A
    ask_res = await svc.ask_documents(patient.id, question="Any allergy?", language="en")
    assert ask_res.grounded is True
    assert len(ask_res.cited_documents) == 2

    # Assigned professional can view merged Pre-Visit Brief
    brief = await svc.get_booking_pre_visit_brief(booking.id, pro_user)
    assert brief.documents_count == 2
    assert brief.documents_ready == 2
    assert "Penicillin" in brief.allergies
    assert len(brief.medications) == 2  # deduplicated across both docs!
    assert len(brief.abnormal_labs) >= 1

    # Unassigned professional is blocked (403)
    with pytest.raises(ForbiddenError):
        await svc.get_booking_pre_visit_brief(booking.id, other_pro_user)


@pytest.mark.asyncio
async def test_triage_service_end_to_end():
    db, _storage, patient, pro_user, _other_pro_user, pro_profile, _booking, _doc1, _doc2, svc = (
        _build_fixture()
    )
    # Match isinstance(o, User) / isinstance(o, ProfessionalProfile) in FakeSession
    real_user = User(
        id=pro_user.id,
        full_name=pro_user.full_name,
        email="priya@example.com",
        hashed_password="x",
        phone_number="+919999999999",
        role=UserRole.PROFESSIONAL,
        referral_code="REF123",
    )
    real_user.digilocker_verified = True  # type: ignore[attr-defined]
    real_pro = ProfessionalProfile(
        id=pro_profile.id,
        user_id=pro_user.id,
        professional_type=ProfessionalType.PHYSIOTHERAPIST,
        years_of_experience=7,
        average_rating=4.9,
        total_visits_completed=45,
        languages_spoken=["Hindi", "English"],
        verification_status=VerificationStatus.APPROVED,
        is_accepting_bookings=True,
    )
    db.added = [o for o in db.added if o is not pro_profile]
    db.put(User, real_user)
    db.put(ProfessionalProfile, real_pro)

    triage_svc = TriageService(db)
    out = await triage_svc.triage_and_match(
        patient.id,
        TriageIn(text="My father just got discharged after knee replacement", language="en"),
    )
    assert out.recommendation.recommended_professional_type == ProfessionalType.PHYSIOTHERAPIST
    assert out.recommended_services and out.recommended_services[0]["id"] == str(svc.id)
    assert len(out.matched_professionals) == 1
    assert out.matched_professionals[0].full_name == "Priya Sharma"
    assert out.matched_professionals[0].digilocker_verified is True
    assert any(isinstance(o, CareTriageSession) for o in db.added)

    # Emergency short-circuits professional matching
    emerg = await triage_svc.triage_and_match(
        patient.id,
        TriageIn(text="Severe chest pain and unconscious", language="en"),
    )
    assert emerg.recommendation.urgency == "emergency"
    assert emerg.matched_professionals == []


@pytest.mark.asyncio
async def test_ai_http_endpoints_smoke(monkeypatch):
    db, storage, patient, pro_user, _other_pro_user, _pro_profile, booking, doc1, _doc2, svc = (
        _build_fixture()
    )
    # Use real User/ProProfile models for TriageService lookup
    real_user = User(
        id=pro_user.id,
        full_name=pro_user.full_name,
        email="priya@example.com",
        hashed_password="x",
        phone_number="+919999999999",
        role=UserRole.PROFESSIONAL,
        referral_code="REF123",
    )
    real_user.digilocker_verified = True  # type: ignore[attr-defined]
    db.put(User, real_user)

    monkeypatch.setattr("app.services.medical_ai_service.StorageService", lambda: storage)

    active_user = {"user": patient}

    async def _override_db():
        yield db

    async def _override_user():
        return active_user["user"]

    prev_limiter = limiter.enabled
    limiter.enabled = False
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user

    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Analyze document
            r = await client.post(f"/api/v1/medical-documents/{doc1.id}/analyze?lang=en")
            assert r.status_code == 200, r.text
            body = r.json()["data"]
            assert body["status"] == "ready"
            assert body["is_mock"] is True
            assert len(body["medications"]) == 2

            # 2. Fetch Hindi insights from cache
            r = await client.get(f"/api/v1/medical-documents/{doc1.id}/insights?lang=hi")
            assert r.status_code == 200, r.text
            assert "मॉक मोड" in r.json()["data"]["family_summary"]

            # 3. Grounded Q&A
            r = await client.post(
                "/api/v1/medical-documents/ask",
                json={"question": "What allergies are noted?", "language": "en"},
            )
            assert r.status_code == 200, r.text
            assert r.json()["data"]["grounded"] is True

            # 4. Pre-visit brief (patient allowed)
            r = await client.get(f"/api/v1/bookings/{booking.id}/pre-visit-brief")
            assert r.status_code == 200, r.text
            assert "Penicillin" in r.json()["data"]["allergies"]

            # 5. Care-plan triage
            r = await client.post(
                "/api/v1/ai/triage",
                json={"text": "Father had knee surgery, needs home physio", "language": "en"},
            )
            assert r.status_code == 200, r.text
            assert r.json()["data"]["recommendation"]["recommended_professional_type"] == "physiotherapist"
            assert r.json()["data"]["recommended_services"][0]["id"] == str(svc.id)
    finally:
        limiter.enabled = prev_limiter
        app.dependency_overrides.clear()
