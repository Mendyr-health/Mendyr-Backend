"""AI Care-Plan Triage & deterministic Smart Matching service.

Uses the LLM ONCE to convert a family's description into structured care tags
(`professional_type`, `service_ids`, `urgency`, `preferred_languages`), then ranks
verified nearby professionals deterministically in SQL/Python (sub-10ms, zero LLM cost).
"""

import uuid
from typing import Any

from geoalchemy2.functions import ST_Distance, ST_DWithin
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import VerificationStatus
from app.integrations.gemini_client import GeminiClient
from app.models.medical_ai import CareTriageSession
from app.models.professional import ProfessionalProfile
from app.models.service import ProfessionalService as ProfessionalServiceOptIn
from app.models.service import Service
from app.models.user import User
from app.schemas.ai import RankedProfessionalOut, TriageIn, TriageOut, TriageRecommendation
from app.services.professional_service import _point


def score_professional(
    *,
    service_match: bool,
    distance_km: float | None,
    max_distance_km: float,
    average_rating: float,
    total_visits_completed: int,
    languages_spoken: list[str],
    preferred_languages: list[str],
    digilocker_verified: bool,
) -> tuple[float, list[str]]:
    """Deterministic weighted ranking score (0.0 to 1.0) with human-readable reasons."""
    reasons: list[str] = []

    skill_score = 1.0 if service_match else 0.5
    if service_match:
        reasons.append("Offers recommended service")

    if distance_km is not None and max_distance_km > 0:
        dist_score = max(0.0, 1.0 - (distance_km / max_distance_km))
        reasons.append(f"{distance_km:.1f} km away")
    else:
        dist_score = 0.5

    rating_norm = min(max(average_rating / 5.0, 0.0), 1.0)
    exp_bonus = min(total_visits_completed / 50.0, 1.0)
    outcome_score = 0.7 * rating_norm + 0.3 * exp_bonus
    if average_rating >= 4.0:
        reasons.append(f"{average_rating:.1f}★ rating")

    spoken_lower = {l.strip().lower() for l in languages_spoken if l}
    pref_lower = {l.strip().lower() for l in preferred_languages if l}
    if pref_lower:
        overlap = spoken_lower & pref_lower
        lang_score = len(overlap) / len(pref_lower)
        if overlap:
            reasons.append("Speaks " + ", ".join(sorted(x.title() for x in overlap)))
    else:
        lang_score = 1.0

    dl_score = 1.0 if digilocker_verified else 0.0
    if digilocker_verified:
        reasons.append("DigiLocker verified")

    total = (
        0.35 * skill_score
        + 0.25 * dist_score
        + 0.20 * outcome_score
        + 0.15 * lang_score
        + 0.05 * dl_score
    )
    return round(total, 4), reasons


class TriageService:
    def __init__(
        self, session: AsyncSession, *, ai_client: GeminiClient | None = None
    ) -> None:
        self.session = session
        self.ai = ai_client or GeminiClient()

    async def triage_and_match(self, user_id: uuid.UUID, payload: TriageIn) -> TriageOut:
        # 1. Load active services catalog
        services = list(
            (
                await self.session.execute(
                    select(Service).where(Service.is_active.is_(True))
                )
            )
            .scalars()
            .all()
        )
        catalog_dicts = [
            {
                "id": str(s.id),
                "name": s.name,
                "required_professional_type": s.required_professional_type.value,
                "base_price": float(s.base_price),
                "duration_minutes": s.duration_minutes,
            }
            for s in services
        ]
        service_map = {str(s.id): d for s, d in zip(services, catalog_dicts)}

        # 2. Ask LLM once to convert free-text into structured care plan
        rec: TriageRecommendation = await self.ai.triage_care_plan(
            text=payload.text,
            services_catalog=catalog_dicts,
            language=payload.language,
        )

        # Keep only valid catalog service IDs
        valid_service_ids = [sid for sid in rec.recommended_service_ids if sid in service_map]
        rec.recommended_service_ids = valid_service_ids
        recommended_services = [service_map[sid] for sid in valid_service_ids]

        # 3. Persist triage session for analytics
        session_row = CareTriageSession(
            user_id=user_id,
            input_text=payload.text,
            language=payload.language,
            urgency=rec.urgency,
            recommended_bundle=rec.model_dump(mode="json"),
        )
        self.session.add(session_row)
        await self.session.flush()

        # If emergency, do not match home-visit professionals
        if rec.urgency == "emergency":
            return TriageOut(
                session_id=session_row.id,
                recommendation=rec,
                recommended_services=[],
                matched_professionals=[],
                is_mock=self.ai.is_mock(),
            )

        # 4. Deterministic PostGIS / SQL ranking of nearby verified professionals
        matched = await self._rank_professionals(rec=rec, payload=payload)
        return TriageOut(
            session_id=session_row.id,
            recommendation=rec,
            recommended_services=recommended_services,
            matched_professionals=matched,
            is_mock=self.ai.is_mock(),
        )

    async def _rank_professionals(
        self, *, rec: TriageRecommendation, payload: TriageIn
    ) -> list[RankedProfessionalOut]:
        distance_expr: Any = func.cast(None, type_=None)
        stmt = (
            select(ProfessionalProfile, User)
            .join(User, User.id == ProfessionalProfile.user_id)
            .where(
                ProfessionalProfile.verification_status == VerificationStatus.APPROVED,
                ProfessionalProfile.is_accepting_bookings.is_(True),
                ProfessionalProfile.professional_type == rec.recommended_professional_type,
            )
        )

        if payload.location is not None:
            origin = _point(payload.location)
            radius_m = payload.max_distance_km * 1000.0
            distance_expr = (ST_Distance(ProfessionalProfile.current_location, origin) / 1000.0).label(
                "distance_km"
            )
            stmt = (
                select(ProfessionalProfile, User, distance_expr)
                .join(User, User.id == ProfessionalProfile.user_id)
                .where(
                    ProfessionalProfile.verification_status == VerificationStatus.APPROVED,
                    ProfessionalProfile.is_accepting_bookings.is_(True),
                    ProfessionalProfile.professional_type == rec.recommended_professional_type,
                    ProfessionalProfile.current_location.is_not(None),
                    ST_DWithin(ProfessionalProfile.current_location, origin, radius_m),
                )
            )

        rows = (await self.session.execute(stmt.limit(50))).all()
        if not rows:
            return []

        pro_ids = [r[0].id for r in rows]
        opted_in_pro_ids: set[uuid.UUID] = set()
        if rec.recommended_service_ids:
            try:
                svc_uuids = [uuid.UUID(s) for s in rec.recommended_service_ids]
                opt_rows = (
                    await self.session.execute(
                        select(ProfessionalServiceOptIn.professional_id).where(
                            ProfessionalServiceOptIn.professional_id.in_(pro_ids),
                            ProfessionalServiceOptIn.service_id.in_(svc_uuids),
                        )
                    )
                ).scalars().all()
                opted_in_pro_ids = set(opt_rows)
            except ValueError:
                pass

        ranked: list[RankedProfessionalOut] = []
        for row in rows:
            pro: ProfessionalProfile = row[0]
            user: User = row[1]
            dist_km: float | None = float(row[2]) if len(row) > 2 and row[2] is not None else None
            languages = list(pro.languages_spoken or [])
            service_match = (pro.id in opted_in_pro_ids) or (not rec.recommended_service_ids)

            score, reasons = score_professional(
                service_match=service_match,
                distance_km=dist_km,
                max_distance_km=payload.max_distance_km,
                average_rating=float(pro.average_rating or 0),
                total_visits_completed=int(pro.total_visits_completed or 0),
                languages_spoken=languages,
                preferred_languages=rec.preferred_languages,
                digilocker_verified=bool(getattr(user, "digilocker_verified", False)),
            )
            ranked.append(
                RankedProfessionalOut(
                    professional_id=pro.id,
                    full_name=user.full_name,
                    professional_type=pro.professional_type,
                    years_of_experience=pro.years_of_experience,
                    average_rating=float(pro.average_rating or 0),
                    total_visits_completed=int(pro.total_visits_completed or 0),
                    distance_km=round(dist_km, 2) if dist_km is not None else None,
                    languages_spoken=languages,
                    digilocker_verified=bool(getattr(user, "digilocker_verified", False)),
                    match_score=score,
                    match_reasons=reasons,
                )
            )

        ranked.sort(key=lambda x: x.match_score, reverse=True)
        return ranked[:5]
