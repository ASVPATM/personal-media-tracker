from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from watchtracker.authorization import Principal, current_user_id
from watchtracker.models import (
    CatalogItem,
    RatingAssessment,
    RatingComparison,
    RatingRefinementRun,
    WatchEntry,
    utcnow,
)
from watchtracker.schemas import (
    RatingAssessmentComplete,
    RatingAssessmentCreate,
    RatingAssessmentPatch,
    RatingComparisonUpdate,
)
from watchtracker.services.entries import serialize_entry
from watchtracker.taxonomy import effective_values, normalize_title

RUBRIC_VERSION = "guided-rubric-v4"
RANKING_VERSION = "advanced-ranking-v2"
DIRECT_SESSION_POLICY = "direct-first-v2"
SKIPPED_ANSWERS = {"skip", "not_applicable"}
V1_RUBRIC_DIMENSIONS: tuple[dict[str, Any], ...] = (
    {
        "key": "enjoyment",
        "group": "core",
        "weight": 1.0,
        "prompt": "How rewarding was the experience for you?",
        "low_label": "Not rewarding",
        "high_label": "Extremely rewarding",
    },
    {
        "key": "execution",
        "group": "core",
        "weight": 1.0,
        "prompt": "How well did it achieve what it seemed to attempt?",
        "low_label": "Poorly achieved",
        "high_label": "Exceptionally achieved",
    },
    {
        "key": "impact",
        "group": "core",
        "weight": 1.0,
        "prompt": "How much emotional or intellectual impact did it have?",
        "low_label": "Very little",
        "high_label": "Lasting impact",
    },
    {
        "key": "memorability",
        "group": "core",
        "weight": 1.0,
        "prompt": "How distinct does it remain in your memory?",
        "low_label": "Fades quickly",
        "high_label": "Unforgettable",
    },
    {
        "key": "consistency",
        "group": "optional",
        "weight": 0.5,
        "prompt": "How consistent were its pacing and quality?",
        "low_label": "Very uneven",
        "high_label": "Consistently strong",
    },
    {
        "key": "personal_significance",
        "group": "optional",
        "weight": 0.5,
        "prompt": "How personally significant is it beyond general craft?",
        "low_label": "Not personal",
        "high_label": "Deeply personal",
    },
    {
        "key": "rewatch_desire",
        "group": "optional",
        "weight": 0.5,
        "prompt": "How much would you like to experience it again?",
        "low_label": "No desire",
        "high_label": "Strong desire",
    },
)
V3_RUBRIC_DIMENSIONS: tuple[dict[str, Any], ...] = (
    {
        "key": "impact",
        "group": "core",
        "weight": 1.15,
        "prompt": "How strong was its emotional or intellectual impact?",
        "low_label": "Little impact",
        "high_label": "Deep, lasting impact",
        "insight_label": "Impact",
    },
    {
        "key": "distinctiveness",
        "group": "core",
        "weight": 1.0,
        "prompt": "Did it have a unique factor or identity you could recognize as its own?",
        "low_label": "Hard to distinguish",
        "high_label": "Singular identity",
        "insight_label": "Distinctiveness",
    },
    {
        "key": "formula_freshness",
        "group": "core",
        "weight": 0.9,
        "prompt": "Did it feel overly formulaic, or did it use familiar ideas in a fresh way?",
        "low_label": "Very formulaic",
        "high_label": "Fresh or inventive",
        "insight_label": "Freshness",
    },
    {
        "key": "engagement",
        "group": "core",
        "weight": 1.0,
        "prompt": "How consistently did it hold your attention and involvement?",
        "low_label": "Frequently disengaging",
        "high_label": "Completely absorbing",
        "insight_label": "Engagement",
    },
    {
        "key": "coherence",
        "group": "core",
        "weight": 0.95,
        "prompt": "How well did its ideas, craft, pacing, and ending work together?",
        "low_label": "Disconnected or uneven",
        "high_label": "Exceptionally cohesive",
        "insight_label": "Coherence",
    },
    {
        "key": "lasting_value",
        "group": "core",
        "weight": 1.0,
        "prompt": "How strongly did it stay with you later?",
        "low_label": "Barely remembered later",
        "high_label": "Stayed with me strongly",
        "insight_label": "Staying power",
    },
    {
        "key": "consistency",
        "group": "optional",
        "weight": 0.55,
        "prompt": "Across its full runtime, how consistent was the quality?",
        "low_label": "Very uneven",
        "high_label": "Consistently strong",
        "insight_label": "Consistency",
    },
    {
        "key": "personal_significance",
        "group": "optional",
        "weight": 0.55,
        "prompt": "How personally meaningful was it beyond general craft?",
        "low_label": "Not personally meaningful",
        "high_label": "Deeply personal",
        "insight_label": "Personal significance",
    },
    {
        "key": "rewatch_desire",
        "group": "optional",
        "weight": 0.45,
        "prompt": "Independent of how often you already watched it, how strong is your desire to return?",
        "low_label": "No desire to return",
        "high_label": "Strong desire to return",
        "insight_label": "Return desire",
    },
    {
        "key": "reward_vs_flaws",
        "group": "optional",
        "weight": 0.5,
        "prompt": "How much did its strengths outweigh the flaws you noticed?",
        "low_label": "Flaws dominated",
        "high_label": "Rewards dominated",
        "insight_label": "Reward over flaws",
    },
)
RUBRIC_DIMENSIONS: tuple[dict[str, Any], ...] = (
    {
        "key": "engagement_pacing",
        "group": "core",
        "weight": 1.0,
        "prompt": "How well did its pacing keep you engaged?",
        "low_label": "Rarely engaging",
        "high_label": "Consistently engaging",
        "insight_label": "Pacing and engagement",
    },
    {
        "key": "distinctiveness_freshness",
        "group": "core",
        "weight": 1.0,
        "prompt": "How distinctive or fresh did it feel to you?",
        "low_label": "Very familiar",
        "high_label": "Highly distinctive",
        "insight_label": "Distinctiveness",
    },
    {
        "key": "emotional_intellectual_intensity",
        "group": "core",
        "weight": 1.0,
        "prompt": "How strong was the emotional or intellectual experience?",
        "low_label": "Very light",
        "high_label": "Very intense",
        "insight_label": "Intensity",
    },
    {
        "key": "consistency_tolerance",
        "group": "core",
        "weight": 0.9,
        "prompt": "How well did it hold together despite any uneven parts?",
        "low_label": "Unevenness overwhelmed it",
        "high_label": "Strongly consistent",
        "insight_label": "Consistency",
    },
    {
        "key": "personal_significance",
        "group": "optional",
        "weight": 0.65,
        "prompt": "How personally meaningful was it to you?",
        "low_label": "Not personally meaningful",
        "high_label": "Deeply meaningful",
        "insight_label": "Personal significance",
    },
    {
        "key": "return_desire",
        "group": "optional",
        "weight": 0.6,
        "prompt": "How strongly would you want to return to it?",
        "low_label": "No desire to return",
        "high_label": "Strong desire to return",
        "insight_label": "Return desire",
    },
    {
        "key": "commitment_fit",
        "group": "optional",
        "weight": 0.45,
        "prompt": "Did its length or episode commitment feel worthwhile?",
        "low_label": "Not worth the commitment",
        "high_label": "Well worth the commitment",
        "insight_label": "Commitment fit",
    },
)
RUBRICS = {
    "guided-rubric-v1": V1_RUBRIC_DIMENSIONS,
    "guided-rubric-v2": V3_RUBRIC_DIMENSIONS,
    "guided-rubric-v3": V3_RUBRIC_DIMENSIONS,
    RUBRIC_VERSION: RUBRIC_DIMENSIONS,
}


class RatingFeatureDisabled(RuntimeError):
    pass


class RatingNotFound(LookupError):
    pass


class RatingConflict(RuntimeError):
    pass


def rubric_contract(version: str = RUBRIC_VERSION) -> dict[str, Any]:
    if version not in RUBRICS:
        raise RatingNotFound("Rating rubric not found")
    dimensions = _rubric(version)
    return {
        "mode": "guided_v4" if version == RUBRIC_VERSION else "guided_v2",
        "rubric_version": version,
        "dimensions": list(dimensions),
        "answer_values": [1, 1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5],
        "skip_values": sorted(SKIPPED_ANSWERS),
        "minimum_core_answers": 3 if version == "guided-rubric-v1" else 4,
        "formula": "dimension_score = 1 + 9 * ((answer - 1) / 4)",
        "actual_rewatches_policy": "context_only",
        "actual_rewatches_explanation": (
            "Stored rewatch count is shown as context but never adds points automatically. "
            "Your optional return-desire answer is deliberate evidence instead."
        ),
        "session_policy_version": (
            DIRECT_SESSION_POLICY if version == RUBRIC_VERSION else "comparisons-first-v1"
        ),
        "focused_interaction_cap": 8 if version == RUBRIC_VERSION else None,
        "partial_completion_minimum_answers": 2 if version == RUBRIC_VERSION else None,
    }


def _rubric(version: str) -> tuple[dict[str, Any], ...]:
    return RUBRICS.get(version, RUBRIC_DIMENSIONS)


def validate_answers(
    answers: dict[str, Any], *, rubric_version: str = RUBRIC_VERSION
) -> dict[str, float | str]:
    if not isinstance(answers, dict):
        raise ValueError("answers must be an object")
    dimensions = {item["key"]: item for item in _rubric(rubric_version)}
    unknown = set(answers) - set(dimensions)
    if unknown:
        raise ValueError(f"unknown rubric dimension: {sorted(unknown)[0]}")
    validated: dict[str, float | str] = {}
    for key, value in answers.items():
        if isinstance(value, bool):
            raise ValueError(f"{key} must be 1–5 in 0.5 steps, skip, or not_applicable")
        if (
            isinstance(value, (int, float))
            and 1 <= float(value) <= 5
            and float(value) * 2 % 1 == 0
        ):
            validated[key] = float(value)
        elif value in SKIPPED_ANSWERS:
            validated[key] = str(value)
        else:
            raise ValueError(f"{key} must be 1–5 in 0.5 steps, skip, or not_applicable")
    return validated


def _round_tenth(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def calculate_rubric(
    answers: dict[str, Any], *, rubric_version: str = RUBRIC_VERSION
) -> dict[str, Any]:
    rubric = _rubric(rubric_version)
    dimensions = {item["key"]: item for item in rubric}
    core_dimensions = tuple(item["key"] for item in rubric if item["group"] == "core")
    total_weight = sum(item["weight"] for item in rubric)
    minimum_core = 3 if rubric_version == "guided-rubric-v1" else 4
    validated = validate_answers(answers, rubric_version=rubric_version)
    answered = {key: value for key, value in validated.items() if isinstance(value, float)}
    core_answered = sum(key in answered for key in core_dimensions)
    answered_weight = sum(dimensions[key]["weight"] for key in answered)
    coverage = answered_weight / total_weight
    breakdown = {key: 1 + 9 * ((value - 1) / 4) for key, value in answered.items()}
    rubric_score = None
    suggested_rating = None
    if core_answered >= minimum_core and answered_weight:
        rubric_score = (
            sum(dimensions[key]["weight"] * score for key, score in breakdown.items())
            / answered_weight
        )
        suggested_rating = _round_tenth(rubric_score)
    return {
        "answers": validated,
        "core_answered": core_answered,
        "core_total": len(core_dimensions),
        "minimum_core_answers": minimum_core,
        "core_complete": core_answered == len(core_dimensions),
        "answered_weight": answered_weight,
        "total_weight": total_weight,
        "rubric_coverage": coverage,
        "rubric_score": rubric_score,
        "suggested_rating": suggested_rating,
        "partial_suggestion": rubric_score is not None and core_answered < len(core_dimensions),
        "breakdown": breakdown,
    }


def assessment_payload(
    assessment: RatingAssessment, *, include_private: bool = True
) -> dict[str, Any]:
    calculation = calculate_rubric(
        assessment.answers or {}, rubric_version=assessment.rubric_version
    )
    value = {
        "id": assessment.id,
        "entry_id": assessment.entry_id,
        "mode": assessment.mode,
        "rubric_version": assessment.rubric_version,
        "state": assessment.state,
        "answers": assessment.answers or {},
        "question_order": list(
            assessment.question_order
            or [item["key"] for item in _rubric(assessment.rubric_version)]
        ),
        "rubric_score": assessment.rubric_score,
        "rubric_coverage": assessment.rubric_coverage,
        "suggested_rating": assessment.suggested_rating,
        "final_rating_snapshot": assessment.final_rating_snapshot,
        "version": assessment.version,
        "created_at": assessment.created_at,
        "updated_at": assessment.updated_at,
        "completed_at": assessment.completed_at,
        "core_answered": calculation["core_answered"],
        "core_total": calculation["core_total"],
        "minimum_core_answers": calculation["minimum_core_answers"],
        "core_complete": calculation["core_complete"],
        "partial_suggestion": calculation["partial_suggestion"],
        "breakdown": calculation["breakdown"],
    }
    if include_private:
        value["private_reflection"] = assessment.private_reflection
    return value


def _adaptive_question_order(session: Session, *, user_id: str, entry: WatchEntry) -> list[str]:
    keys = [item["key"] for item in RUBRIC_DIMENSIONS]
    rows = list(
        session.scalars(
            select(RatingAssessment)
            .join(WatchEntry, RatingAssessment.entry_id == WatchEntry.id)
            .where(
                WatchEntry.user_id == user_id,
                RatingAssessment.rubric_version == RUBRIC_VERSION,
                RatingAssessment.state == "completed",
            )
            .order_by(RatingAssessment.completed_at, RatingAssessment.id)
        )
    )
    coverage = {key: 0 for key in keys}
    values: dict[str, list[float]] = {key: [] for key in keys}
    for row in rows:
        for key, raw in (row.answers or {}).items():
            if key in coverage and isinstance(raw, (int, float)) and not isinstance(raw, bool):
                coverage[key] += 1
                values[key].append(float(raw))
    ordered = sorted(
        keys,
        key=lambda key: (
            coverage[key],
            abs((sum(values[key]) / len(values[key])) - 3) if values[key] else 0,
            key,
        ),
    )
    catalog = entry.catalog_item
    if not any(
        (
            catalog.runtime_minutes,
            catalog.episode_count,
            catalog.released_episode_count,
        )
    ):
        ordered.remove("commitment_fit")
    return ordered


class RatingAssessmentService:
    def __init__(
        self,
        session: Session,
        *,
        enabled: bool,
        principal: Principal | None = None,
    ):
        self.session = session
        self.enabled = enabled
        self.user_id = current_user_id(session, principal)

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise RatingFeatureDisabled(
                "Advanced ratings are disabled. Enable them in Settings → Ratings & Rankings."
            )

    def _entry(self, entry_id: str) -> WatchEntry:
        entry = self.session.scalar(
            select(WatchEntry).where(
                WatchEntry.id == entry_id,
                WatchEntry.user_id == self.user_id,
                WatchEntry.deleted_at.is_(None),
            )
        )
        if not entry:
            raise RatingNotFound("Watch entry not found")
        return entry

    def _assessment(self, assessment_id: str) -> RatingAssessment:
        assessment = self.session.scalar(
            select(RatingAssessment)
            .join(WatchEntry, RatingAssessment.entry_id == WatchEntry.id)
            .where(
                RatingAssessment.id == assessment_id,
                WatchEntry.user_id == self.user_id,
            )
        )
        if not assessment:
            raise RatingNotFound("Rating assessment not found")
        return assessment

    @staticmethod
    def _set_calculation(assessment: RatingAssessment) -> dict[str, Any]:
        calculated = calculate_rubric(
            assessment.answers or {}, rubric_version=assessment.rubric_version
        )
        assessment.rubric_score = calculated["rubric_score"]
        assessment.rubric_coverage = calculated["rubric_coverage"]
        assessment.suggested_rating = calculated["suggested_rating"]
        return calculated

    def create(self, payload: RatingAssessmentCreate) -> dict[str, Any]:
        self._require_enabled()
        entry = self._entry(payload.entry_id)
        rubric_version = payload.rubric_version or RUBRIC_VERSION
        if rubric_version not in RUBRICS:
            raise RatingNotFound("Rating rubric not found")
        existing = self.session.scalar(
            select(RatingAssessment).where(
                RatingAssessment.entry_id == payload.entry_id,
                RatingAssessment.rubric_version == rubric_version,
                RatingAssessment.state == "draft",
            )
        )
        if existing:
            return assessment_payload(existing)
        assessment = RatingAssessment(
            entry_id=payload.entry_id,
            mode="guided_v4" if rubric_version == RUBRIC_VERSION else "guided_v2",
            rubric_version=rubric_version,
            question_order=(
                _adaptive_question_order(self.session, user_id=self.user_id, entry=entry)
                if rubric_version == RUBRIC_VERSION
                else [item["key"] for item in _rubric(rubric_version)]
            ),
            answers=validate_answers(payload.answers, rubric_version=rubric_version),
            private_reflection=(payload.private_reflection or None),
        )
        self._set_calculation(assessment)
        self.session.add(assessment)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise RatingConflict("An assessment draft already exists for this title") from exc
        return assessment_payload(assessment)

    def get(self, assessment_id: str) -> dict[str, Any]:
        return assessment_payload(self._assessment(assessment_id))

    def patch(self, assessment_id: str, payload: RatingAssessmentPatch) -> dict[str, Any]:
        self._require_enabled()
        assessment = self._assessment(assessment_id)
        if assessment.state != "draft":
            raise RatingConflict("Only a draft assessment can be edited")
        if assessment.version != payload.expected_version:
            raise RatingConflict("This draft changed in another tab. Reload it before saving.")
        if payload.answers is not None:
            assessment.answers = validate_answers(
                payload.answers, rubric_version=assessment.rubric_version
            )
        if "private_reflection" in payload.model_fields_set:
            assessment.private_reflection = payload.private_reflection or None
        self._set_calculation(assessment)
        assessment.version += 1
        assessment.updated_at = utcnow()
        self.session.commit()
        return assessment_payload(assessment)

    def complete(self, assessment_id: str, payload: RatingAssessmentComplete) -> dict[str, Any]:
        self._require_enabled()
        assessment = self._assessment(assessment_id)
        if assessment.state != "draft":
            raise RatingConflict("This assessment has already been completed")
        if assessment.version != payload.expected_version:
            raise RatingConflict(
                "This draft changed in another tab. Reload it before completing."
            )
        entry = self._entry(assessment.entry_id)
        calculated = self._set_calculation(assessment)
        numeric_answers = sum(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            for value in (assessment.answers or {}).values()
        )
        partial_allowed = (
            assessment.rubric_version == RUBRIC_VERSION
            and payload.finish_early
            and numeric_answers >= 2
        )
        if calculated["rubric_score"] is None and not partial_allowed:
            raise RatingConflict(
                f"Answer at least {calculated['minimum_core_answers']} core questions before completing"
            )
        if payload.rating_action == "use_suggestion" and assessment.suggested_rating is None:
            raise RatingConflict(
                "A partial reflection has no rating suggestion; keep or set the rating instead"
            )
        if payload.refinement_run_id:
            refinement = RatingRefinementService(self.session, enabled=True).get(
                payload.refinement_run_id
            )
            next_entry = refinement.get("next_entry")
            next_entry_id = getattr(next_entry, "id", None)
            if next_entry_id is None and isinstance(next_entry, dict):
                next_entry_id = next_entry.get("id")
            if (
                refinement["state"] != "active"
                or refinement["stage"] != "assessments"
                or not next_entry
                or next_entry_id != entry.id
            ):
                raise RatingConflict(
                    "This title is no longer the current step in that refinement run"
                )
        if payload.rating_action == "use_suggestion":
            entry.personal_rating = assessment.suggested_rating
        elif payload.rating_action == "set_rating":
            entry.personal_rating = payload.final_rating
        previous = list(
            self.session.scalars(
                select(RatingAssessment).where(
                    RatingAssessment.entry_id == entry.id,
                    RatingAssessment.rubric_version == assessment.rubric_version,
                    RatingAssessment.state == "completed",
                    RatingAssessment.id != assessment.id,
                )
            )
        )
        now = utcnow()
        for item in previous:
            item.state = "superseded"
            item.updated_at = now
        assessment.state = "completed"
        assessment.completed_at = now
        assessment.updated_at = now
        assessment.version += 1
        assessment.final_rating_snapshot = entry.personal_rating
        self.session.commit()
        if payload.refinement_run_id:
            refinement_service = RatingRefinementService(self.session, enabled=True)
            refinement_service.record_assessment(payload.refinement_run_id, entry.id)
            if payload.finish_early:
                refinement_service.finish_early(payload.refinement_run_id)
        return {
            "assessment": assessment_payload(assessment),
            "entry": serialize_entry(entry),
            "rating_changed": payload.rating_action in {"use_suggestion", "set_rating"},
        }

    def discard(self, assessment_id: str) -> None:
        self._require_enabled()
        assessment = self._assessment(assessment_id)
        if assessment.state != "draft":
            raise RatingConflict("Completed assessment history cannot be discarded")
        self.session.delete(assessment)
        self.session.commit()


def _current_assessments(session: Session, user_id: str) -> dict[str, RatingAssessment]:
    assessments = list(
        session.scalars(
            select(RatingAssessment)
            .join(WatchEntry, RatingAssessment.entry_id == WatchEntry.id)
            .where(
                RatingAssessment.state == "completed",
                WatchEntry.user_id == user_id,
            )
            .order_by(RatingAssessment.completed_at.desc(), RatingAssessment.id.desc())
        )
    )
    result: dict[str, RatingAssessment] = {}
    for assessment in assessments:
        result.setdefault(assessment.entry_id, assessment)
    return result


def _score_band(value: float) -> int:
    return min(3, max(0, int((value - 1) // 2.5)))


def _comparison_is_current(
    comparison: RatingComparison, entries: dict[str, WatchEntry]
) -> bool:
    """A completed pair is reusable after either title's evidence changes."""

    low = entries.get(comparison.entry_low_id)
    high = entries.get(comparison.entry_high_id)
    if low is None or high is None:
        return False
    compared_at = comparison.updated_at
    if compared_at.tzinfo is None:
        compared_at = compared_at.replace(tzinfo=UTC)
    revisions: list[datetime] = []
    for entry in (low, high):
        revised_at = entry.updated_at
        if revised_at.tzinfo is None:
            revised_at = revised_at.replace(tzinfo=UTC)
        revisions.append(revised_at)
    return compared_at >= max(revisions)


class AdvancedRankingService:
    def __init__(self, session: Session, principal: Principal | None = None):
        self.session = session
        self.user_id = current_user_id(session, principal)

    def _entries(self) -> list[WatchEntry]:
        return list(
            self.session.scalars(
                select(WatchEntry)
                .where(
                    WatchEntry.user_id == self.user_id,
                    WatchEntry.deleted_at.is_(None),
                    WatchEntry.personal_rating.is_not(None),
                )
                .options(selectinload(WatchEntry.catalog_item))
            )
        )

    def calculate(self) -> list[dict[str, Any]]:
        entries = self._entries()
        by_id = {entry.id: entry for entry in entries}
        assessments = _current_assessments(self.session, self.user_id)
        current_rubric_entry_ids = set(
            self.session.scalars(
                select(RatingAssessment.entry_id).where(
                    RatingAssessment.entry_id.in_(by_id),
                    RatingAssessment.rubric_version == RUBRIC_VERSION,
                    RatingAssessment.state == "completed",
                )
            )
        )
        priors: dict[str, float] = {}
        assessment_data: dict[str, dict[str, Any]] = {}
        for entry in entries:
            rating = float(entry.personal_rating)
            assessment = assessments.get(entry.id)
            if assessment and assessment.rubric_score is not None:
                coverage = float(assessment.rubric_coverage or 0)
                weight = min(0.30, 0.30 * coverage)
                adjustment = max(
                    -0.75,
                    min(0.75, weight * (float(assessment.rubric_score) - rating)),
                )
                calculated = calculate_rubric(
                    assessment.answers or {}, rubric_version=assessment.rubric_version
                )
                assessment_data[entry.id] = {
                    "rubric_score": float(assessment.rubric_score),
                    "rubric_coverage": coverage,
                    "rubric_adjustment": adjustment,
                    "core_complete": calculated["core_complete"],
                }
            else:
                adjustment = 0.0
                assessment_data[entry.id] = {
                    "rubric_score": None,
                    "rubric_coverage": 0.0,
                    "rubric_adjustment": 0.0,
                    "core_complete": False,
                }
            priors[entry.id] = max(1.0, min(10.0, rating + adjustment))

        residuals: dict[str, list[float]] = defaultdict(list)
        opponent_bands: dict[str, set[int]] = defaultdict(set)
        comparisons = list(
            self.session.scalars(
                select(RatingComparison).where(
                    RatingComparison.user_id == self.user_id,
                    RatingComparison.result != "skip",
                )
            )
        )
        for comparison in comparisons:
            low = comparison.entry_low_id
            high = comparison.entry_high_id
            if not _comparison_is_current(comparison, by_id):
                continue
            expected_low = 1 / (1 + math.exp(-(priors[low] - priors[high]) / 1.25))
            observed_low = {"low": 1.0, "tie": 0.5, "high": 0.0}[comparison.result]
            residual = observed_low - expected_low
            residuals[low].append(residual)
            residuals[high].append(-residual)
            opponent_bands[low].add(_score_band(priors[high]))
            opponent_bands[high].add(_score_band(priors[low]))

        rows: list[dict[str, Any]] = []
        for entry in entries:
            values = residuals[entry.id]
            count = len(values)
            mean_residual = sum(values) / count if count else 0.0
            reliability = count / (count + 8)
            pair_adjustment = max(-0.75, min(0.75, 1.5 * mean_residual * reliability))
            technical = max(1.0, min(10.0, priors[entry.id] + pair_adjustment))
            evidence = assessment_data[entry.id]
            if (
                evidence["rubric_coverage"] >= 0.75
                and count >= 12
                and len(opponent_bands[entry.id]) > 1
            ):
                level = "well_supported"
            elif evidence["core_complete"] and count >= 5:
                level = "supported"
            elif assessments.get(entry.id) is not None or 1 <= count <= 4:
                level = "developing"
            else:
                level = "base"
            rows.append(
                {
                    "entry": entry,
                    "personal_rating": float(entry.personal_rating),
                    "technical_score": technical,
                    "prior_score": priors[entry.id],
                    "pairwise_adjustment": pair_adjustment,
                    "comparison_count": count,
                    "opponent_band_count": len(opponent_bands[entry.id]),
                    "evidence_level": level,
                    "refined": entry.id in assessments,
                    "recommendation_signal_ready": entry.id in current_rubric_entry_ids,
                    "rewatch_count": entry.rewatch_count,
                    "algorithm_version": RANKING_VERSION,
                    **evidence,
                }
            )
        rows.sort(
            key=lambda row: (
                -row["technical_score"],
                -row["personal_rating"],
                -row["rubric_coverage"],
                row["entry"].catalog_item.normalized_title,
                row["entry"].id,
            )
        )
        return rows

    @staticmethod
    def _matches(
        row: dict[str, Any],
        *,
        media_type: str | None,
        status: str | None,
        genre: str | None,
        year_min: int | None,
        year_max: int | None,
        q: str | None,
    ) -> bool:
        entry: WatchEntry = row["entry"]
        item = entry.catalog_item
        if media_type and item.media_type != media_type:
            return False
        if status and entry.status != status:
            return False
        if year_min is not None and (item.release_year is None or item.release_year < year_min):
            return False
        if year_max is not None and (item.release_year is None or item.release_year > year_max):
            return False
        if q:
            needle = normalize_title(q)
            words = item.normalized_title.split()
            if not (
                item.normalized_title.startswith(needle)
                or any(word.startswith(needle) for word in words)
            ):
                return False
        if genre:
            values = [
                *effective_values(
                    item.normalized_genres or [],
                    entry.genre_additions or [],
                    entry.genre_removals or [],
                ),
                *effective_values(
                    item.inferred_subgenres or [],
                    entry.subgenre_additions or [],
                    entry.subgenre_removals or [],
                ),
            ]
            needle = genre.strip().casefold()
            if not any(needle in value.casefold() for value in values):
                return False
        return True

    def _personal_page(
        self, *, page, page_size, show_all, media_type, status, genre, year_min, year_max, q
    ):
        filters = [
            WatchEntry.user_id == self.user_id,
            WatchEntry.deleted_at.is_(None),
            WatchEntry.personal_rating.is_not(None),
        ]
        if media_type:
            filters.append(CatalogItem.media_type == media_type)
        if status:
            filters.append(WatchEntry.status == status)
        if year_min is not None:
            filters.append(CatalogItem.release_year >= year_min)
        if year_max is not None:
            filters.append(CatalogItem.release_year <= year_max)
        if q:
            needle = normalize_title(q)
            filters.append(
                or_(
                    CatalogItem.normalized_title.startswith(needle, autoescape=True),
                    CatalogItem.normalized_title.contains(" " + needle, autoescape=True),
                )
            )
        if genre:
            # Effective user genre overrides need exact semantics on both SQLite and PostgreSQL.
            candidates = self.session.execute(
                select(
                    WatchEntry.id,
                    CatalogItem.normalized_genres,
                    CatalogItem.inferred_subgenres,
                    WatchEntry.genre_additions,
                    WatchEntry.genre_removals,
                    WatchEntry.subgenre_additions,
                    WatchEntry.subgenre_removals,
                )
                .join(CatalogItem)
                .where(*filters)
            )
            needle = genre.strip().casefold()
            ids = [
                row.id
                for row in candidates
                if any(
                    needle in value.casefold()
                    for value in [
                        *effective_values(
                            row.normalized_genres or [],
                            row.genre_additions or [],
                            row.genre_removals or [],
                        ),
                        *effective_values(
                            row.inferred_subgenres or [],
                            row.subgenre_additions or [],
                            row.subgenre_removals or [],
                        ),
                    ]
                )
            ]
            filters.append(WatchEntry.id.in_(ids))
        base = select(WatchEntry).join(CatalogItem).where(*filters)
        total = self.session.scalar(select(func.count()).select_from(base.subquery())) or 0
        page = 1 if show_all else min(page, max(1, math.ceil(total / page_size)))
        statement = base.order_by(
            WatchEntry.personal_rating.desc(), CatalogItem.normalized_title, WatchEntry.id
        )
        if not show_all:
            statement = statement.offset((page - 1) * page_size).limit(page_size)
        statement = statement.options(
            selectinload(WatchEntry.catalog_item).selectinload(CatalogItem.external_identities)
        )
        rows = [
            {
                "entry": entry,
                "personal_rating": float(entry.personal_rating),
                "rewatch_count": entry.rewatch_count,
            }
            for entry in self.session.scalars(statement)
        ]
        return rows, total, page

    def rankings(
        self,
        *,
        advanced: bool,
        page: int,
        page_size: int,
        show_all: bool = False,
        media_type: str | None = None,
        status: str | None = None,
        genre: str | None = None,
        year_min: int | None = None,
        year_max: int | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        filters = dict(
            media_type=media_type,
            status=status,
            genre=genre,
            year_min=year_min,
            year_max=year_max,
            q=q,
        )
        if advanced:
            filtered = [row for row in self.calculate() if self._matches(row, **filters)]
            total = len(filtered)
            page = 1 if show_all else min(page, max(1, math.ceil(total / page_size)))
            start = (page - 1) * page_size
            page_rows = filtered if show_all else filtered[start : start + page_size]
        else:
            page_rows, total, page = self._personal_page(
                page=page, page_size=page_size, show_all=show_all, **filters
            )
            start = (page - 1) * page_size
        items = []
        rank_start = 1 if show_all else start + 1
        for rank, row in enumerate(page_rows, start=rank_start):
            entry = row.pop("entry")
            items.append(
                {
                    "rank": rank,
                    "entry": serialize_entry(entry, include_events=False),
                    "personal_rating": row["personal_rating"],
                    "technical_score": row["technical_score"] if advanced else None,
                    "prior_score": row["prior_score"] if advanced else None,
                    "rubric_score": row["rubric_score"] if advanced else None,
                    "rubric_coverage": row["rubric_coverage"] if advanced else 0.0,
                    "rubric_adjustment": row["rubric_adjustment"] if advanced else 0.0,
                    "pairwise_adjustment": row["pairwise_adjustment"] if advanced else 0.0,
                    "comparison_count": row["comparison_count"] if advanced else 0,
                    "opponent_band_count": row["opponent_band_count"] if advanced else 0,
                    "evidence_level": row["evidence_level"] if advanced else "base",
                    "refined": row["refined"] if advanced else False,
                    "recommendation_signal_ready": (
                        row["recommendation_signal_ready"] if advanced else False
                    ),
                    "rewatch_count": row["rewatch_count"],
                    "rewatch_policy": "context_only" if advanced else None,
                    "algorithm_version": RANKING_VERSION if advanced else None,
                    "explanation_reason_codes": [
                        "canonical_anchor",
                        *(
                            ["rubric_blend"]
                            if advanced and row["rubric_score"] is not None
                            else []
                        ),
                        *(
                            ["pairwise_residual"]
                            if advanced and row["comparison_count"]
                            else []
                        ),
                        "stable_tie_break",
                    ],
                }
            )
        return {
            "mode": "technical" if advanced else "personal",
            "advanced_ratings_enabled": advanced,
            "algorithm_version": RANKING_VERSION if advanced else None,
            "items": items,
            "total": total,
            "page": page,
            "page_size": total if show_all else page_size,
            "pages": 1 if show_all and total else math.ceil(total / page_size) if total else 0,
        }


class RatingRefinementService:
    """Persist a bounded, resumable calibration followed by title evidence."""

    def __init__(
        self,
        session: Session,
        *,
        enabled: bool,
        principal: Principal | None = None,
    ):
        self.session = session
        self.enabled = enabled
        self.user_id = current_user_id(session, principal)

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise RatingFeatureDisabled(
                "Advanced ratings are disabled. Enable them in Settings → Ratings & Rankings."
            )

    def _run(self, run_id: str) -> RatingRefinementRun:
        run = self.session.scalar(
            select(RatingRefinementRun).where(
                RatingRefinementRun.id == run_id,
                RatingRefinementRun.user_id == self.user_id,
            )
        )
        if not run:
            raise RatingNotFound("Rating refinement run not found")
        return run

    def active(self) -> dict[str, Any] | None:
        run = self.session.scalar(
            select(RatingRefinementRun)
            .where(
                RatingRefinementRun.user_id == self.user_id,
                RatingRefinementRun.state == "active",
            )
            .order_by(RatingRefinementRun.updated_at.desc())
        )
        return self.payload(run) if run else None

    def _available_comparisons(self, rows: list[dict[str, Any]]) -> int:
        by_type: dict[str, list[str]] = defaultdict(list)
        entries: dict[str, WatchEntry] = {}
        for row in rows:
            entry: WatchEntry = row["entry"]
            entries[entry.id] = entry
            by_type[entry.catalog_item.media_type].append(entry.id)
        possible = sum(len(ids) * (len(ids) - 1) // 2 for ids in by_type.values())
        eligible = {row["entry"].id for row in rows}
        existing = sum(
            1
            for item in self.session.scalars(
                select(RatingComparison).where(
                    RatingComparison.user_id == self.user_id,
                    RatingComparison.result != "skip",
                )
            )
            if item.entry_low_id in eligible
            and item.entry_high_id in eligible
            and _comparison_is_current(item, entries)
        )
        return max(0, possible - existing)

    def start(self, scope: str, *, entry_id: str | None = None) -> dict[str, Any]:
        self._require_enabled()
        existing = self.session.scalar(
            select(RatingRefinementRun)
            .where(
                RatingRefinementRun.user_id == self.user_id,
                RatingRefinementRun.state == "active",
            )
            .order_by(RatingRefinementRun.updated_at.desc())
        )
        if existing:
            if entry_id and entry_id not in set(existing.target_entry_ids or []):
                raise RatingConflict(
                    "Finish or end the current refinement before starting another title"
                )
            return self.payload(existing)
        rows = AdvancedRankingService(self.session).calculate()
        if not rows:
            raise RatingConflict("Add a personal rating to at least one title first")
        evidence_order = {"base": 0, "developing": 1, "supported": 2, "well_supported": 3}
        rows.sort(
            key=lambda row: (
                evidence_order.get(row["evidence_level"], 0),
                row["comparison_count"],
                row["rubric_coverage"],
                row["entry"].catalog_item.normalized_title,
            )
        )
        if entry_id:
            selected = [row for row in rows if row["entry"].id == entry_id]
            if not selected:
                raise RatingConflict("Add a personal rating to this title before refining it")
        else:
            cooldown_start = utcnow() - timedelta(days=30)
            recently_skipped = {
                skipped_id
                for previous in self.session.scalars(
                    select(RatingRefinementRun).where(
                        RatingRefinementRun.user_id == self.user_id,
                        RatingRefinementRun.updated_at >= cooldown_start,
                        RatingRefinementRun.state.in_(("completed", "cancelled")),
                    )
                )
                for skipped_id in (previous.skipped_entry_ids or [])
            }
            rows = [row for row in rows if row["entry"].id not in recently_skipped]
            if not rows:
                raise RatingConflict(
                    "Recently skipped titles are resting for 30 days; choose a title directly to override this pause"
                )
            selected = rows if scope == "full" else rows[:1]
        target_ids = [row["entry"].id for row in selected]
        completed_v2 = set(
            self.session.scalars(
                select(RatingAssessment.entry_id).where(
                    RatingAssessment.entry_id.in_(target_ids),
                    RatingAssessment.rubric_version == RUBRIC_VERSION,
                    RatingAssessment.state == "completed",
                )
            )
        )
        available = self._available_comparisons(rows)
        if entry_id:
            entry_type = selected[0]["entry"].catalog_item.media_type
            available = min(
                available,
                sum(
                    row["entry"].id != entry_id
                    and row["entry"].catalog_item.media_type == entry_type
                    for row in rows
                ),
            )
            desired = 1
        elif scope == "full":
            # A logarithmic, capped sample captures useful close calls without
            # turning refinement into an exhausting all-pairs exercise.
            desired = min(12, max(6, math.ceil(math.log2(len(rows) + 1) * 2)))
        else:
            desired = 1
        comparison_target = min(desired, available)
        stage = (
            "assessments"
            if len(completed_v2) < len(target_ids)
            else ("comparisons" if comparison_target else "complete")
        )
        now = utcnow()
        run = RatingRefinementRun(
            user_id=self.user_id,
            scope=scope,
            state="completed" if stage == "complete" else "active",
            stage=stage,
            rubric_version=RUBRIC_VERSION,
            ranking_version=RANKING_VERSION,
            session_policy_version=DIRECT_SESSION_POLICY,
            target_entry_ids=target_ids,
            completed_entry_ids=sorted(completed_v2),
            skipped_entry_ids=[],
            completed_pair_keys=[],
            comparison_target=comparison_target,
            comparisons_completed=0,
            assessment_target=len(target_ids),
            assessments_completed=len(completed_v2),
            completed_at=now if stage == "complete" else None,
        )
        self.session.add(run)
        self.session.commit()
        return self.payload(run)

    def get(self, run_id: str) -> dict[str, Any]:
        return self.payload(self._run(run_id))

    def _advance(self, run: RatingRefinementRun) -> None:
        if run.state != "active":
            return
        direct_first = run.session_policy_version == DIRECT_SESSION_POLICY
        if direct_first:
            if (
                run.stage == "assessments"
                and run.assessments_completed >= run.assessment_target
            ):
                run.stage = (
                    "comparisons"
                    if run.comparisons_completed < run.comparison_target
                    else "complete"
                )
            if (
                run.stage == "comparisons"
                and run.comparisons_completed >= run.comparison_target
            ):
                run.stage = "complete"
        else:
            if (
                run.stage == "comparisons"
                and run.comparisons_completed >= run.comparison_target
            ):
                run.stage = "assessments"
            if (
                run.stage == "assessments"
                and run.assessments_completed >= run.assessment_target
            ):
                run.stage = "complete"
        if run.stage == "complete":
            run.state = "completed"
            run.completed_at = utcnow()
        run.updated_at = utcnow()

    def finish_comparisons_early(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run.state != "active" or run.stage != "comparisons":
            return self.payload(run)
        run.comparison_target = run.comparisons_completed
        self._advance(run)
        self.session.commit()
        return self.payload(run)

    def finish_early(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run.state != "active":
            return self.payload(run)
        if not self._has_useful_completion(run):
            raise RatingConflict("Complete at least one useful refinement step first")
        run.assessment_target = run.assessments_completed
        run.comparison_target = run.comparisons_completed
        run.stage = "complete"
        run.state = "completed"
        run.completed_at = utcnow()
        run.updated_at = utcnow()
        self.session.commit()
        return self.payload(run)

    def _has_useful_completion(self, run: RatingRefinementRun) -> bool:
        useful_entry_ids = set(run.completed_entry_ids or []) - set(run.skipped_entry_ids or [])
        if useful_entry_ids:
            return True
        completed_pairs = set(run.completed_pair_keys or [])
        if not completed_pairs:
            return False
        comparisons = self.session.scalars(
            select(RatingComparison).where(
                RatingComparison.user_id == self.user_id,
                RatingComparison.result != "skip",
            )
        )
        return any(
            canonical_pair(item.entry_low_id, item.entry_high_id)[2] in completed_pairs
            for item in comparisons
        )

    def record_comparison(self, run_id: str, pair_key: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run.state != "active" or run.stage != "comparisons":
            raise RatingConflict("This refinement run is no longer accepting comparisons")
        completed = list(run.completed_pair_keys or [])
        if pair_key not in completed:
            completed.append(pair_key)
            run.completed_pair_keys = completed
            run.comparisons_completed = len(completed)
        self._advance(run)
        self.session.commit()
        return self.payload(run)

    def record_assessment(self, run_id: str, entry_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run.state != "active" or run.stage != "assessments":
            raise RatingConflict("This refinement run is not in its title-reflection stage")
        if entry_id not in set(run.target_entry_ids or []):
            raise RatingConflict("This title is not part of the selected refinement scope")
        completed = list(run.completed_entry_ids or [])
        if entry_id not in completed:
            completed.append(entry_id)
            run.completed_entry_ids = completed
            run.assessments_completed = len(completed)
        self._advance(run)
        self.session.commit()
        return self.payload(run)

    def skip_assessment(self, run_id: str, entry_id: str) -> dict[str, Any]:
        """Advance without inventing evidence when the title is not remembered."""
        self._require_enabled()
        run = self._run(run_id)
        if run.state != "active" or run.stage != "assessments":
            raise RatingConflict("This refinement run is not in its title-reflection stage")
        target_ids = list(run.target_entry_ids or [])
        completed = list(run.completed_entry_ids or [])
        if entry_id not in set(target_ids):
            raise RatingConflict("This title is not part of the selected refinement scope")
        current_entry_id = next(
            (target_id for target_id in target_ids if target_id not in set(completed)),
            None,
        )
        if current_entry_id != entry_id:
            raise RatingConflict("This title is not the current refinement step")
        skipped = list(run.skipped_entry_ids or [])
        if entry_id not in skipped:
            skipped.append(entry_id)
            run.skipped_entry_ids = skipped
        completed.append(entry_id)
        run.completed_entry_ids = completed
        run.assessments_completed = len(completed)
        if run.scope == "focused":
            run.comparison_target = run.comparisons_completed
        self._advance(run)
        self.session.commit()
        return self.payload(run)

    def undo_last_comparison(self, run_id: str) -> dict[str, Any]:
        """Remove the most recent run comparison so it can be answered again."""
        self._require_enabled()
        run = self._run(run_id)
        if run.state != "active" or run.stage not in {"comparisons", "assessments"}:
            raise RatingConflict("This refinement run cannot go back to a comparison")
        if run.stage == "assessments" and run.assessments_completed:
            raise RatingConflict(
                "Finish or pause the current title before revisiting comparisons"
            )
        completed = list(run.completed_pair_keys or [])
        if not completed:
            raise RatingConflict("There is no earlier comparison in this run")
        pair_key = completed.pop()
        low, high = parse_pair_key(pair_key)
        comparison = self.session.scalar(
            select(RatingComparison).where(
                RatingComparison.user_id == self.user_id,
                RatingComparison.entry_low_id == low,
                RatingComparison.entry_high_id == high,
            )
        )
        if comparison:
            self.session.delete(comparison)
        run.completed_pair_keys = completed
        run.comparisons_completed = len(completed)
        run.stage = "comparisons"
        run.updated_at = utcnow()
        self.session.commit()
        payload = self.payload(run)
        payload["undone_pair_key"] = pair_key
        return payload

    def cancel(self, run_id: str) -> dict[str, Any]:
        run = self._run(run_id)
        if run.state == "active":
            run.state = "cancelled"
            run.updated_at = utcnow()
            self.session.commit()
        return self.payload(run)

    def payload(self, run: RatingRefinementRun) -> dict[str, Any]:
        target_ids = list(run.target_entry_ids or [])
        completed_ids = set(run.completed_entry_ids or [])
        next_id = next((item for item in target_ids if item not in completed_ids), None)
        next_entry = None
        if next_id and run.stage == "assessments":
            entry = self.session.scalar(
                select(WatchEntry)
                .where(
                    WatchEntry.id == next_id,
                    WatchEntry.user_id == self.user_id,
                    WatchEntry.deleted_at.is_(None),
                )
                .options(selectinload(WatchEntry.catalog_item))
            )
            if entry:
                next_entry = serialize_entry(entry, include_events=False)
        total = run.comparison_target + run.assessment_target
        done = min(run.comparisons_completed, run.comparison_target) + min(
            run.assessments_completed, run.assessment_target
        )
        question_total = None
        if run.rubric_version == RUBRIC_VERSION:
            target_entries = list(
                self.session.scalars(
                    select(WatchEntry)
                    .where(
                        WatchEntry.id.in_(target_ids),
                        WatchEntry.user_id == self.user_id,
                    )
                    .options(selectinload(WatchEntry.catalog_item))
                )
            )
            question_total = sum(
                len(_adaptive_question_order(self.session, user_id=self.user_id, entry=entry))
                for entry in target_entries
            )
        return {
            "id": run.id,
            "scope": run.scope,
            "state": run.state,
            "stage": run.stage,
            "rubric_version": run.rubric_version,
            "ranking_version": run.ranking_version,
            "session_policy_version": run.session_policy_version,
            "comparison_target": run.comparison_target,
            "comparisons_completed": run.comparisons_completed,
            "assessment_target": run.assessment_target,
            "assessments_completed": run.assessments_completed,
            "overall_completed": done,
            "overall_target": total,
            "overall_percent": round(100 * done / total) if total else 100,
            "next_entry": next_entry,
            "created_at": run.created_at,
            "updated_at": run.updated_at,
            "completed_at": run.completed_at,
            "rewatch_policy": "context_only",
            "target_entry_ids": target_ids,
            "skipped_entry_ids": list(run.skipped_entry_ids or []),
            "question_count_per_title": (
                question_total // len(target_ids)
                if question_total is not None and target_ids
                else None
            ),
            "interaction_target": (
                question_total + run.comparison_target if question_total is not None else total
            ),
            "can_undo_comparison": bool(run.completed_pair_keys),
            "can_finish_early": self._has_useful_completion(run),
            "partial_completion_minimum_answers": (
                2 if run.rubric_version == RUBRIC_VERSION else None
            ),
        }


def canonical_pair(first: str, second: str) -> tuple[str, str, str]:
    if first == second:
        raise RatingConflict("A title cannot be compared with itself")
    low, high = sorted((first, second))
    return low, high, f"{low}~{high}"


def parse_pair_key(pair_key: str) -> tuple[str, str]:
    parts = pair_key.split("~")
    if len(parts) != 2 or any(len(part) != 36 for part in parts):
        raise RatingNotFound("Comparison pair not found")
    low, high, canonical = canonical_pair(parts[0], parts[1])
    if canonical != pair_key:
        raise RatingNotFound("Comparison pair not found")
    return low, high


class RatingComparisonService:
    def __init__(
        self,
        session: Session,
        *,
        enabled: bool,
        principal: Principal | None = None,
    ):
        self.session = session
        self.enabled = enabled
        self.user_id = current_user_id(session, principal)

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise RatingFeatureDisabled(
                "Advanced ratings are disabled. Enable them in Settings → Ratings & Rankings."
            )

    def _valid_entries(self, ids: tuple[str, str]) -> dict[str, WatchEntry]:
        entries = list(
            self.session.scalars(
                select(WatchEntry)
                .where(
                    WatchEntry.id.in_(ids),
                    WatchEntry.user_id == self.user_id,
                    WatchEntry.deleted_at.is_(None),
                    WatchEntry.personal_rating.is_not(None),
                )
                .options(selectinload(WatchEntry.catalog_item))
            )
        )
        if len(entries) != 2:
            raise RatingConflict("Both comparison titles must be rated and active")
        return {entry.id: entry for entry in entries}

    def next(
        self,
        *,
        cross_media: bool = False,
        session_size: int = 5,
        refinement_run_id: str | None = None,
    ) -> dict[str, Any]:
        self._require_enabled()
        refinement = None
        if refinement_run_id:
            refinement = RatingRefinementService(self.session, enabled=True).get(
                refinement_run_id
            )
            if refinement["state"] != "active" or refinement["stage"] != "comparisons":
                return {"pair": None, "session_size": session_size, "refinement": refinement}
            refinement_targets = set(refinement.get("target_entry_ids") or [])
            refinement_targets -= set(refinement.get("skipped_entry_ids") or [])
        else:
            refinement_targets = set()
        rows = AdvancedRankingService(self.session).calculate()
        if len(rows) < 2:
            return {
                "pair": None,
                "session_size": session_size,
                "refinement": refinement,
            }
        comparisons = list(
            self.session.scalars(
                select(RatingComparison).where(RatingComparison.user_id == self.user_id)
            )
        )
        existing = {(item.entry_low_id, item.entry_high_id): item for item in comparisons}
        entries = {row["entry"].id: row["entry"] for row in rows}
        counts: dict[str, int] = defaultdict(int)
        left_counts: dict[str, int] = defaultdict(int)
        for item in comparisons:
            if not _comparison_is_current(item, entries):
                continue
            left_counts[item.displayed_left_entry_id] += 1
            if item.result != "skip":
                counts[item.entry_low_id] += 1
                counts[item.entry_high_id] += 1
        now = datetime.now(UTC)
        candidates: list[tuple[Any, ...]] = []
        window = 8
        for index, row in enumerate(rows):
            for other in rows[index + 1 : index + 1 + window]:
                first: WatchEntry = row["entry"]
                second: WatchEntry = other["entry"]
                if len(refinement_targets) == 1 and not (
                    first.id in refinement_targets or second.id in refinement_targets
                ):
                    continue
                if (
                    not cross_media
                    and first.catalog_item.media_type != second.catalog_item.media_type
                ):
                    continue
                low, high, pair_key = canonical_pair(first.id, second.id)
                previous = existing.get((low, high))
                previous_is_current = bool(
                    previous and _comparison_is_current(previous, entries)
                )
                if previous_is_current and previous.result != "skip":
                    continue
                if previous_is_current and previous.skipped_until:
                    until = previous.skipped_until
                    if until.tzinfo is None:
                        until = until.replace(tzinfo=UTC)
                    if until > now:
                        continue
                disagreement = max(
                    abs(row["rubric_adjustment"]), abs(other["rubric_adjustment"])
                )
                candidates.append(
                    (
                        abs(row["technical_score"] - other["technical_score"]),
                        counts[first.id] + counts[second.id],
                        -disagreement,
                        pair_key,
                        first,
                        second,
                    )
                )
        if not candidates:
            if refinement_run_id and refinement and refinement["stage"] == "comparisons":
                refinement = RatingRefinementService(
                    self.session, enabled=True
                ).finish_comparisons_early(refinement_run_id)
            return {
                "pair": None,
                "session_size": session_size,
                "refinement": refinement,
            }
        _, _, disagreement, pair_key, first, second = min(candidates)
        if left_counts[first.id] < left_counts[second.id]:
            left, right = first, second
        elif left_counts[second.id] < left_counts[first.id]:
            left, right = second, first
        else:
            left, right = (first, second) if pair_key[-1] < "8" else (second, first)
        return {
            "pair": {
                "pair_key": pair_key,
                "left": serialize_entry(left, include_events=False),
                "right": serialize_entry(right, include_events=False),
                "selection_reason": (
                    "rubric_disagreement" if disagreement < 0 else "nearby_score"
                ),
            },
            "session_size": session_size,
            "refinement": refinement,
        }

    def put(self, pair_key: str, payload: RatingComparisonUpdate) -> dict[str, Any]:
        self._require_enabled()
        low, high = parse_pair_key(pair_key)
        self._valid_entries((low, high))
        if payload.refinement_run_id:
            refinement = RatingRefinementService(self.session, enabled=True).get(
                payload.refinement_run_id
            )
            if refinement["state"] != "active" or refinement["stage"] != "comparisons":
                raise RatingConflict("This refinement run is no longer accepting comparisons")
        if payload.displayed_left_entry_id not in {low, high}:
            raise RatingConflict("The displayed-left title must belong to this pair")
        comparison = self.session.scalar(
            select(RatingComparison).where(
                RatingComparison.user_id == self.user_id,
                RatingComparison.entry_low_id == low,
                RatingComparison.entry_high_id == high,
            )
        )
        now = utcnow()
        if comparison is None:
            comparison = RatingComparison(
                user_id=self.user_id,
                entry_low_id=low,
                entry_high_id=high,
                displayed_left_entry_id=payload.displayed_left_entry_id,
                result=payload.result,
                selection_reason="nearby_score",
            )
            self.session.add(comparison)
        else:
            comparison.displayed_left_entry_id = payload.displayed_left_entry_id
            comparison.result = payload.result
            comparison.updated_at = now
        comparison.skipped_until = (
            now + timedelta(days=30) if payload.result == "skip" else None
        )
        self.session.commit()
        refinement = None
        if payload.refinement_run_id:
            refinement = RatingRefinementService(self.session, enabled=True).record_comparison(
                payload.refinement_run_id, pair_key
            )
        return {
            "id": comparison.id,
            "pair_key": pair_key,
            "entry_low_id": low,
            "entry_high_id": high,
            "displayed_left_entry_id": comparison.displayed_left_entry_id,
            "result": comparison.result,
            "selection_reason": comparison.selection_reason,
            "algorithm_version": comparison.algorithm_version,
            "created_at": comparison.created_at,
            "updated_at": comparison.updated_at,
            "refinement": refinement,
        }

    def delete(self, pair_key: str) -> None:
        self._require_enabled()
        low, high = parse_pair_key(pair_key)
        comparison = self.session.scalar(
            select(RatingComparison).where(
                RatingComparison.user_id == self.user_id,
                RatingComparison.entry_low_id == low,
                RatingComparison.entry_high_id == high,
            )
        )
        if not comparison:
            raise RatingNotFound("Comparison pair not found")
        self.session.delete(comparison)
        self.session.commit()


def advanced_rating_export(
    session: Session, principal: Principal | None = None
) -> dict[str, Any]:
    """Return the deliberate private structured export, including reflections."""
    user_id = current_user_id(session, principal)
    assessments = list(
        session.scalars(
            select(RatingAssessment)
            .join(WatchEntry, RatingAssessment.entry_id == WatchEntry.id)
            .where(WatchEntry.user_id == user_id)
            .order_by(RatingAssessment.created_at, RatingAssessment.id)
        )
    )
    comparisons = list(
        session.scalars(
            select(RatingComparison)
            .where(RatingComparison.user_id == user_id)
            .order_by(RatingComparison.created_at, RatingComparison.id)
        )
    )
    runs = list(
        session.scalars(
            select(RatingRefinementRun)
            .order_by(RatingRefinementRun.created_at, RatingRefinementRun.id)
            .where(RatingRefinementRun.user_id == user_id)
        )
    )
    return {
        "format": "personal-media-tracker-advanced-ratings",
        "format_version": 1,
        "private_data_notice": (
            "This export contains guided answers and may contain private reflections."
        ),
        "rubric": rubric_contract(),
        "ranking_algorithm": RANKING_VERSION,
        "assessments": [assessment_payload(item) for item in assessments],
        "comparisons": [
            {
                "id": item.id,
                "pair_key": f"{item.entry_low_id}~{item.entry_high_id}",
                "entry_low_id": item.entry_low_id,
                "entry_high_id": item.entry_high_id,
                "displayed_left_entry_id": item.displayed_left_entry_id,
                "dimension": item.dimension,
                "result": item.result,
                "selection_reason": item.selection_reason,
                "algorithm_version": item.algorithm_version,
                "created_at": item.created_at.isoformat(),
                "updated_at": item.updated_at.isoformat(),
            }
            for item in comparisons
        ],
        "refinement_runs": [
            {
                "id": item.id,
                "scope": item.scope,
                "state": item.state,
                "stage": item.stage,
                "rubric_version": item.rubric_version,
                "ranking_version": item.ranking_version,
                "target_entry_ids": item.target_entry_ids,
                "completed_entry_ids": item.completed_entry_ids,
                "completed_pair_keys": item.completed_pair_keys,
                "comparison_target": item.comparison_target,
                "comparisons_completed": item.comparisons_completed,
                "assessment_target": item.assessment_target,
                "assessments_completed": item.assessments_completed,
                "created_at": item.created_at.isoformat(),
                "updated_at": item.updated_at.isoformat(),
                "completed_at": item.completed_at.isoformat() if item.completed_at else None,
            }
            for item in runs
        ],
    }
