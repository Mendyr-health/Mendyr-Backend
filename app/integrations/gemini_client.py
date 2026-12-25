"""Lightweight Gemini REST API client for medical document intelligence and care-plan triage.

Uses httpx (already installed) so no extra SDK dependency is needed. Provides a realistic
mock mode for local development and tests when GEMINI_API_KEY is blank or GEMINI_MOCK_ENABLED
is true (strictly disabled in production).
"""

import base64
import json
from typing import Any

import httpx

from app.core.config import settings
from app.core.constants import ProfessionalType
from app.core.exceptions import ThirdPartyServiceError, ValidationAppError
from app.core.logging import get_logger
from app.schemas.ai import (
    DocumentExtractionPayload,
    ExtractedLabValue,
    ExtractedMedication,
    NurseBrief,
    TriageRecommendation,
)

logger = get_logger(__name__)

_GEMINI_API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def _strip_json_fences(raw: str) -> str:
    text = raw.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text


class GeminiClient:
    def __init__(self) -> None:
        self.api_key = settings.GEMINI_API_KEY
        self.model = settings.GEMINI_MODEL
        self._has_key = bool(self.api_key)
        self.mock_enabled = (
            not settings.is_production and (settings.GEMINI_MOCK_ENABLED or not self._has_key)
        )

    def is_mock(self) -> bool:
        return self.mock_enabled

    def _ensure_configured(self) -> None:
        if not self.mock_enabled and not self._has_key:
            logger.error("gemini.missing_api_key")
            raise ThirdPartyServiceError(
                "AI service is not configured. Missing GEMINI_API_KEY."
            )

    async def _generate_json(
        self, parts: list[dict[str, Any]], *, system_instruction: str, temperature: float = 0.1
    ) -> dict[str, Any]:
        self._ensure_configured()
        url = f"{_GEMINI_API_BASE}/{self.model}:generateContent"
        body = {
            "system_instruction": {"parts": [{"text": system_instruction}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=45.0) as client:
            try:
                resp = await client.post(
                    url,
                    params={"key": self.api_key},
                    json=body,
                )
            except Exception as e:
                logger.error("gemini.request_error", error=str(e))
                raise ThirdPartyServiceError("AI service is temporarily unavailable.") from e

        if resp.status_code == 429:
            logger.warning("gemini.rate_limited", status=resp.status_code)
            raise ThirdPartyServiceError(
                "AI service is busy right now. Please try again in a moment."
            )
        if resp.status_code != 200:
            logger.error("gemini.api_error", status=resp.status_code, body=resp.text[:500])
            raise ThirdPartyServiceError("AI processing failed.")

        data = resp.json()
        try:
            text = data["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(_strip_json_fences(text))
        except (KeyError, IndexError, json.JSONDecodeError) as e:
            logger.error("gemini.invalid_response", error=str(e))
            raise ValidationAppError(
                "Could not parse AI response. Please try again.",
                code="ai_parse_error",
            ) from e

    async def extract_medical_document(
        self, *, data: bytes, content_type: str, document_type: str
    ) -> DocumentExtractionPayload:
        """Single-shot multimodal extraction: meds, allergies, labs, nurse brief, EN/HI family summary."""
        self._ensure_configured()
        if self.mock_enabled:
            return DocumentExtractionPayload(
                document_category=document_type,
                raw_text=(
                    "Sample extracted report (mock mode): "
                    "Patient advised Tab Metformin 500mg BD after meals, Tab Telmisartan 40mg OD. "
                    "Allergy: Penicillin. HbA1c 7.4% (High, ref 4.0-5.6%), Fasting Glucose 142 mg/dL "
                    "(High, ref 70-100 mg/dL), Hemoglobin 13.1 g/dL (Normal)."
                ),
                medications=[
                    ExtractedMedication(
                        name="Metformin",
                        strength="500 mg",
                        frequency="Twice daily (BD)",
                        duration="Ongoing",
                        instructions="Take after meals",
                    ),
                    ExtractedMedication(
                        name="Telmisartan",
                        strength="40 mg",
                        frequency="Once daily (OD)",
                        duration="Ongoing",
                        instructions="Take in the morning",
                    ),
                ],
                allergies=["Penicillin"],
                lab_values=[
                    ExtractedLabValue(
                        name="HbA1c",
                        value="7.4",
                        unit="%",
                        reference_range="4.0 - 5.6 %",
                        is_abnormal=True,
                        severity="moderate",
                    ),
                    ExtractedLabValue(
                        name="Fasting Blood Glucose",
                        value="142",
                        unit="mg/dL",
                        reference_range="70 - 100 mg/dL",
                        is_abnormal=True,
                        severity="mild",
                    ),
                    ExtractedLabValue(
                        name="Hemoglobin",
                        value="13.1",
                        unit="g/dL",
                        reference_range="12.0 - 15.5 g/dL",
                        is_abnormal=False,
                        severity="normal",
                    ),
                ],
                nurse_brief=NurseBrief(
                    summary=(
                        "Sample mock brief: Elevated glycemic markers (HbA1c 7.4%, FBG 142 mg/dL). "
                        "Known Penicillin allergy. On Metformin 500mg BD and Telmisartan 40mg OD."
                    ),
                    alerts=["Allergy: Penicillin", "Elevated HbA1c (7.4%)"],
                    active_medications=["Metformin 500 mg BD", "Telmisartan 40 mg OD"],
                    abnormal_labs=["HbA1c: 7.4% (ref 4.0-5.6%)", "Fasting Blood Glucose: 142 mg/dL"],
                    watch_outs=[
                        "Check blood glucose and BP during visit",
                        "Avoid beta-lactam/penicillin antibiotics",
                    ],
                ),
                family_summary_en=(
                    "This is a sample summary generated in local mock mode. Most values look stable "
                    "(like Hemoglobin), while blood sugar markers (HbA1c and fasting glucose) are "
                    "slightly above the usual range. Keep taking the prescribed medicines on time "
                    "and note the Penicillin allergy for any visiting doctor or nurse."
                ),
                family_summary_hi=(
                    "यह लोकल मॉक मोड में तैयार किया गया एक सैंपल सारांश है। हीमोग्लोबिन जैसे "
                    "ज़्यादातर मान सामान्य हैं, जबकि शुगर से जुड़े मान (HbA1c और फास्टिंग ग्लूकोज़) "
                    "सामान्य से थोड़े अधिक हैं। दी गई दवाइयाँ समय पर लें और किसी भी डॉक्टर या नर्स "
                    "को पेनिसिलिन एलर्जी के बारे में ज़रूर बताएँ।"
                ),
                questions_for_doctor_en=[
                    "Should the Metformin dose or diet plan be adjusted for the HbA1c reading?",
                    "How often should fasting blood sugar be checked at home?",
                    "When is the next recommended HbA1c re-test?",
                ],
                questions_for_doctor_hi=[
                    "क्या HbA1c रिपोर्ट के आधार पर दवा या डाइट में बदलाव की ज़रूरत है?",
                    "घर पर फास्टिंग शुगर कितनी बार चेक करनी चाहिए?",
                    "अगली बार HbA1c टेस्ट कब करवाना होगा?",
                ],
            )

        system_instruction = (
            "You are a careful clinical document extraction assistant for a home-healthcare app in India. "
            "Read the attached medical document (prescription, lab report, or referral — may include "
            "handwriting or abbreviations like OD/BD/TDS/SOS). Do NOT invent facts not visible in the document. "
            "Ignore or redact patient phone numbers/emails/addresses from summaries. "
            "Return ONLY valid JSON matching the exact schema:\n"
            "{"
            '"document_category": "prescription|lab_report|referral|other",'
            '"raw_text": "clean transcribed text",'
            '"medications": [{"name":"","strength":null,"frequency":null,"duration":null,"instructions":null}],'
            '"allergies": ["..."],'
            '"lab_values": [{"name":"","value":"","unit":null,"reference_range":null,"is_abnormal":false,"severity":"normal|mild|moderate|high|unknown"}],'
            '"nurse_brief": {"summary":"","alerts":[],"active_medications":[],"abnormal_labs":[],"watch_outs":[]},'
            '"family_summary_en": "warm, simple plain-English explanation without jargon",'
            '"family_summary_hi": "warm, simple Hindi (Devanagari) explanation without jargon",'
            '"questions_for_doctor_en": ["..."],'
            '"questions_for_doctor_hi": ["..."]'
            "}"
        )
        encoded = base64.b64encode(data).decode("ascii")
        parts: list[dict[str, Any]] = [
            {"text": f"Extract structured clinical info from this {document_type}."},
            {"inline_data": {"mime_type": content_type, "data": encoded}},
        ]
        raw_json = await self._generate_json(parts, system_instruction=system_instruction)
        return DocumentExtractionPayload.model_validate(raw_json)

    async def answer_from_documents(
        self, *, question: str, context: str, language: str = "en"
    ) -> dict[str, Any]:
        """Answer a patient's question strictly grounded in their own extracted documents."""
        self._ensure_configured()
        if self.mock_enabled:
            if language == "hi":
                return {
                    "answer": (
                        "आपकी अपलोड की गई सैंपल रिपोर्ट (मॉक मोड) के अनुसार, HbA1c 7.4% है जो "
                        "सामान्य सीमा (4.0-5.6%) से अधिक है, और पेनिसिलिन से एलर्जी दर्ज है। "
                        "किसी भी बदलाव से पहले अपने डॉक्टर से सलाह लें।"
                    ),
                    "grounded": True,
                }
            return {
                "answer": (
                    "Based on your uploaded sample report (mock mode), your HbA1c is 7.4% "
                    "(above the 4.0–5.6% range) and a Penicillin allergy is noted. "
                    "Please confirm any medication or care decisions with your doctor."
                ),
                "grounded": True,
            }

        lang_label = "Hindi (Devanagari script)" if language == "hi" else "simple plain English"
        system_instruction = (
            "You are a helpful home-healthcare assistant explaining a patient's OWN uploaded reports. "
            "RULES:\n"
            "1. Answer STRICTLY using the provided document context. If the answer is not in the context, "
            'set "grounded": false and say you do not see that information in the uploaded reports.\n'
            "2. Never diagnose or tell the patient to start/stop/change medication doses.\n"
            f"3. Reply in {lang_label}.\n"
            '4. Return ONLY valid JSON: {"answer": "...", "grounded": true|false}.'
        )
        parts = [
            {"text": f"DOCUMENT CONTEXT:\n{context}\n\nPATIENT QUESTION:\n{question}"},
        ]
        return await self._generate_json(parts, system_instruction=system_instruction)

    async def triage_care_plan(
        self,
        *,
        text: str,
        services_catalog: list[dict[str, Any]],
        language: str = "en",
    ) -> TriageRecommendation:
        """Map a patient's plain-language need to a structured care bundle and matching criteria."""
        self._ensure_configured()
        if self.mock_enabled:
            lowered = text.lower()
            if any(w in lowered for w in ("chest pain", "unconscious", "not breathing", "stroke", "bleeding heavily")):
                return TriageRecommendation(
                    recommended_professional_type=ProfessionalType.DOCTOR,
                    recommended_service_ids=[],
                    urgency="emergency",
                    suggested_visits=1,
                    schedule_summary="Immediate emergency hospital evaluation recommended.",
                    preferred_languages=["Hindi", "English"],
                    reasoning_summary=(
                        "The symptoms described may be a medical emergency and should not wait "
                        "for a home visit."
                    ),
                    red_flag_warning=(
                        "Please call emergency services (108/112) or go to the nearest hospital immediately."
                    ),
                )
            if any(w in lowered for w in ("knee", "physio", "surgery", "walk", "pain", "rehab", "stroke recovery")):
                rec_type = ProfessionalType.PHYSIOTHERAPIST
                visits = 6
                sched = "6 physiotherapy sessions over 2 weeks (alternate days)."
                reason = "Post-recovery mobility and pain management are best handled by a physiotherapist at home."
            elif any(w in lowered for w in ("elder", "bedridden", "bath", "feed", "caretaker", "attendant")):
                rec_type = ProfessionalType.CARETAKER
                visits = 7
                sched = "Daily attendant support for 1 week (adjustable as needed)."
                reason = "Daily personal care and mobility assistance match a trained caretaker."
            else:
                rec_type = ProfessionalType.NURSE
                visits = 3
                sched = "3 home nursing visits (initial assessment + 2 follow-ups)."
                reason = "Clinical monitoring, dressing, or medication support is best handled by a registered nurse."

            matched_ids = [
                str(s["id"])
                for s in services_catalog
                if s.get("required_professional_type") == rec_type.value
            ][:2]
            return TriageRecommendation(
                recommended_professional_type=rec_type,
                recommended_service_ids=matched_ids,
                urgency="soon",
                suggested_visits=visits,
                schedule_summary=sched,
                preferred_languages=["Hindi", "English"] if language == "hi" else ["English"],
                reasoning_summary=reason,
            )

        catalog_summary = json.dumps(
            [
                {
                    "id": str(s["id"]),
                    "name": s["name"],
                    "required_professional_type": s["required_professional_type"],
                    "base_price": s.get("base_price"),
                }
                for s in services_catalog
            ],
            ensure_ascii=False,
        )
        lang_label = "Hindi (Devanagari script)" if language == "hi" else "simple English"
        system_instruction = (
            "You are a home-healthcare care coordinator for Mendyr in India. "
            "Given a family's description, recommend the right professional type, service IDs ONLY "
            "from the provided catalog, urgency, suggested visit count, and preferred languages.\n"
            "If symptoms suggest an emergency (chest pain, difficulty breathing, stroke signs, severe bleeding, "
            'unconsciousness), set urgency="emergency" and populate red_flag_warning.\n'
            f"Write reasoning_summary and schedule_summary in {lang_label}.\n"
            "Return ONLY valid JSON matching:\n"
            "{"
            '"recommended_professional_type": "nurse|physiotherapist|caretaker|doctor",'
            '"recommended_service_ids": ["<uuid from catalog>"],'
            '"urgency": "routine|soon|emergency",'
            '"suggested_visits": 1,'
            '"schedule_summary": "...",'
            '"preferred_languages": ["English", "Hindi"],'
            '"reasoning_summary": "...",'
            '"red_flag_warning": null'
            "}"
        )
        parts = [
            {"text": f"AVAILABLE SERVICES CATALOG:\n{catalog_summary}\n\nUSER DESCRIPTION:\n{text}"},
        ]
        raw_json = await self._generate_json(parts, system_instruction=system_instruction)
        return TriageRecommendation.model_validate(raw_json)
