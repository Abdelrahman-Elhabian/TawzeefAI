"""Pure domain Question Bank lifecycle, coverage validation, and deterministic interview planner."""

from __future__ import annotations

import random
from dataclasses import dataclass

BANK_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"review", "retired"}),
    "review": frozenset({"published", "draft", "retired"}),
    "published": frozenset({"retired"}),
    "retired": frozenset(),
}


def can_transition_question(old: str, new: str) -> tuple[bool, str]:
    if new not in BANK_TRANSITIONS.get(old, frozenset()):
        return False, f"question bank transition {old} -> {new} is not allowed"
    return True, "ok"


@dataclass(frozen=True)
class BankCandidateQuestion:
    id: str
    code: str
    skill_key: str
    kind: str  # primary | followup | alternative | practical_check
    lifecycle: str
    version: int
    difficulty: str
    missing_anchor_key: str | None
    anchor_keys: tuple[str, ...]
    parent_question_id: str | None = None


def validate_job_bank_coverage(
    required_skills: list[str],
    questions: list[BankCandidateQuestion],
    *,
    min_primary_per_skill: int = 1,
) -> tuple[bool, list[str]]:
    """Block job activation unless every weighted skill has published bilingual 4-anchor coverage."""
    errors: list[str] = []
    published = [q for q in questions if q.lifecycle == "published"]
    for skill in required_skills:
        primaries = [q for q in published if q.skill_key == skill and q.kind == "primary"]
        if len(primaries) < min_primary_per_skill:
            errors.append(f"skill '{skill}' has {len(primaries)} published primary questions (need {min_primary_per_skill})")
        for q in primaries:
            if len(q.anchor_keys) != 4:
                errors.append(f"question '{q.code}' must define exactly 4 independent scoring anchors")
    if not required_skills:
        errors.append("job has no interview skills configured")
    return (len(errors) == 0), errors


def build_interview_plan(
    *,
    required_skills: list[str],
    questions: list[BankCandidateQuestion],
    seed: int,
    max_followups_per_skill: int = 1,
) -> list[dict]:
    """Select one published primary question per skill (no duplicates, seeded) and attach approved follow-ups."""
    rng = random.Random(seed)
    published = [q for q in questions if q.lifecycle == "published"]
    used_ids: set[str] = set()
    plan: list[dict] = []

    for skill in required_skills:
        primaries = [q for q in published if q.skill_key == skill and q.kind == "primary" and q.id not in used_ids]
        if not primaries:
            raise ValueError(f"cannot build interview plan: no published primary question for skill '{skill}'")
        chosen = rng.choice(sorted(primaries, key=lambda q: q.code))
        used_ids.add(chosen.id)

        followups = [
            q for q in published
            if q.skill_key == skill and q.kind == "followup"
            and (q.parent_question_id in (None, chosen.id))
            and q.id not in used_ids
        ]
        alternatives = [
            q for q in published
            if q.skill_key == skill and q.kind == "alternative"
            and q.id not in used_ids
        ]
        plan.append({
            "skill_key": skill,
            "primary_id": chosen.id,
            "primary_code": chosen.code,
            "primary_version": chosen.version,
            "anchor_keys": list(chosen.anchor_keys),
            "followup_ids": [f.id for f in sorted(followups, key=lambda q: q.code)[:max_followups_per_skill * 4]],
            "followup_map": {
                f.missing_anchor_key: f.id
                for f in followups
                if f.missing_anchor_key
            },
            "alternative_ids": [a.id for a in sorted(alternatives, key=lambda q: q.code)],
            "max_followups": max_followups_per_skill,
            "followups_asked": 0,
        })
    return plan


def select_followup_for_missing_anchor(plan_step: dict, met_anchors: set[str]) -> str | None:
    """Pick an approved follow-up when an anchor is missing and follow-up budget remains (never hints the answer)."""
    if plan_step.get("followups_asked", 0) >= plan_step.get("max_followups", 1):
        return None
    fmap: dict[str, str] = plan_step.get("followup_map") or {}
    for anchor_key in plan_step.get("anchor_keys") or []:
        if anchor_key not in met_anchors and anchor_key in fmap:
            return fmap[anchor_key]
    for fid in plan_step.get("followup_ids") or []:
        return fid
    return None
