"""Deterministic 4-anchor × 25pt interview scoring with verbatim quote span verification.

Hard rules:
- NO FastAPI imports, NO LLM calls here.
- CV score is NEVER added to interview score.
- 0 requires a gradable confirmed answer meeting zero anchors.
- Audio failure / unasked question / conflicting evidence => `score=None` ("unmeasured"), blocking total publication.
- Every positive anchor quote MUST match verbatim inside the confirmed candidate turn text.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class VerbatimSpanCheck:
    verified: bool
    char_start: int | None
    char_end: int | None
    quote_text: str


@dataclass(frozen=True)
class AnchorEvidenceInput:
    turn_id: str
    confirmed_text: str
    skill_key: str
    anchor_key: str
    anchor_met: bool
    quote_text: str


@dataclass(frozen=True)
class SkillScoreOutput:
    skill_key: str
    weight: float
    score: float | None  # None = unmeasured
    unmeasured_reason: str | None
    anchors_met: list[str]
    anchors_total: int
    evidence: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class InterviewScoreOutput:
    total_score: float | None  # None when any required skill is unmeasured
    coverage_complete: bool
    status: str  # 'complete' | 'needs_completion'
    skills: list[SkillScoreOutput]
    weights_sum: float


def verify_verbatim_span(confirmed_text: str, quote_text: str) -> VerbatimSpanCheck:
    """Verify exact substring match inside the candidate's confirmed answer."""
    if not confirmed_text or not quote_text or not quote_text.strip():
        return VerbatimSpanCheck(verified=False, char_start=None, char_end=None, quote_text="")
    q = quote_text.strip()
    idx = confirmed_text.find(q)
    if idx == -1:
        return VerbatimSpanCheck(verified=False, char_start=None, char_end=None, quote_text=q)
    return VerbatimSpanCheck(verified=True, char_start=idx, char_end=idx + len(q), quote_text=q)


def score_interview(
    *,
    skill_weights: dict[str, float],
    skill_expected_anchors: dict[str, list[str]],
    answered_skills: set[str],
    evidence_claims: list[AnchorEvidenceInput],
    technical_failure_skills: set[str] | None = None,
    conflicting_skills: set[str] | None = None,
) -> InterviewScoreOutput:
    """Compute weighted 4-anchor × 25pt interview score deterministically.

    Each unique verified anchor per skill grants 25 points ONCE (max 100 per skill).
    Any unverified quote is rejected (never counted as met!).
    """
    if not skill_weights:
        raise ValueError("skill_weights cannot be empty")
    weights_sum = round(sum(skill_weights.values()), 6)
    if abs(weights_sum - 1.0) > 1e-4:
        raise ValueError(f"interview skill weights must sum to 1.0, got {weights_sum}")

    tech_fail = technical_failure_skills or set()
    conflicts = conflicting_skills or set()

    claims_by_skill: dict[str, list[AnchorEvidenceInput]] = {}
    for claim in evidence_claims:
        claims_by_skill.setdefault(claim.skill_key, []).append(claim)

    results: list[SkillScoreOutput] = []
    any_unmeasured = False

    for skill_key, weight in skill_weights.items():
        expected = skill_expected_anchors.get(skill_key, [])
        if len(expected) != 4:
            results.append(
                SkillScoreOutput(
                    skill_key=skill_key,
                    weight=weight,
                    score=None,
                    unmeasured_reason="invalid_rubric_anchor_count",
                    anchors_met=[],
                    anchors_total=len(expected),
                )
            )
            any_unmeasured = True
            continue

        if skill_key in tech_fail:
            results.append(
                SkillScoreOutput(
                    skill_key=skill_key,
                    weight=weight,
                    score=None,
                    unmeasured_reason="technical_audio_failure",
                    anchors_met=[],
                    anchors_total=4,
                )
            )
            any_unmeasured = True
            continue

        if skill_key in conflicts:
            results.append(
                SkillScoreOutput(
                    skill_key=skill_key,
                    weight=weight,
                    score=None,
                    unmeasured_reason="conflicting_evidence",
                    anchors_met=[],
                    anchors_total=4,
                )
            )
            any_unmeasured = True
            continue

        if skill_key not in answered_skills:
            results.append(
                SkillScoreOutput(
                    skill_key=skill_key,
                    weight=weight,
                    score=None,
                    unmeasured_reason="question_not_asked_or_unanswered",
                    anchors_met=[],
                    anchors_total=4,
                )
            )
            any_unmeasured = True
            continue

        met_set: set[str] = set()
        ev_rows: list[dict] = []
        allowed_anchors = set(expected)

        for claim in claims_by_skill.get(skill_key, []):
            if claim.anchor_key not in allowed_anchors:
                continue
            span = verify_verbatim_span(claim.confirmed_text, claim.quote_text)
            counted = bool(claim.anchor_met and span.verified and claim.anchor_key not in met_set)
            if counted:
                met_set.add(claim.anchor_key)
            ev_rows.append({
                "turn_id": claim.turn_id,
                "anchor_key": claim.anchor_key,
                "anchor_met": counted,
                "claimed_met": claim.anchor_met,
                "quote_text": span.quote_text,
                "char_start": span.char_start,
                "char_end": span.char_end,
                "verified_verbatim": span.verified,
            })

        score = round(len(met_set) * 25.0, 2)
        results.append(
            SkillScoreOutput(
                skill_key=skill_key,
                weight=weight,
                score=score,
                unmeasured_reason=None,
                anchors_met=sorted(met_set),
                anchors_total=4,
                evidence=ev_rows,
            )
        )

    if any_unmeasured:
        return InterviewScoreOutput(
            total_score=None,
            coverage_complete=False,
            status="needs_completion",
            skills=results,
            weights_sum=weights_sum,
        )

    total = round(sum((s.score or 0.0) * s.weight for s in results), 2)
    return InterviewScoreOutput(
        total_score=total,
        coverage_complete=True,
        status="complete",
        skills=results,
        weights_sum=weights_sum,
    )
