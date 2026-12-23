"""Deterministic CV Rubric v5 scorer (NO FastAPI imports, NO LLM calls).

Preserves exact legacy v0.4.0 weights (45/25/10/15/5), project_credit=0.75, title_word_matching=true,
missing_mandatory_penalty=15, missing_must_have_cap=55, and shortlist_threshold=60.
Fixes legacy bug where config_version was hardcoded to 2 instead of reading CONFIG['version'] (5).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from app.schemas.contracts import EvidenceItem, MaskedCV, ScoreResult

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = PROJECT_ROOT / "data" / "config" / "scoring_config.json"


def load_scoring_config(path: Path = CONFIG_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


CONFIG = load_scoring_config()
CONFIG_HASH = hashlib.sha256(json.dumps(CONFIG, sort_keys=True).encode("utf-8")).hexdigest()[:16]

LISTED_CREDIT = float(CONFIG.get("listed_credit", 0.5))
MISSING_PENALTY = float(CONFIG.get("missing_mandatory_penalty", 15.0))
MISSING_CAP = CONFIG.get("missing_must_have_cap", 55.0)
SHORTLIST_THRESHOLD = float(CONFIG.get("shortlist_threshold", 60.0))
PROJECT_CREDIT = float(CONFIG.get("project_credit", 0.75))
TITLE_WORD_MATCHING = bool(CONFIG.get("title_word_matching", True))
CONFIG_VERSION = int(CONFIG.get("version", 5))
TITLE_STOPWORDS = frozenset({"senior", "junior", "mid", "level", "lead", "principal"})


def weights_for(job: dict, config: dict | None = None) -> dict:
    cfg = config or CONFIG
    weights_fresh = cfg.get("weights_fresh")
    fresh_max = cfg.get("fresh_max_years", 1)
    if weights_fresh and job.get("min_years", 0) <= fresh_max:
        return weights_fresh
    return cfg["weights"]


def _contains(text: str, term: str) -> bool:
    r"""Whole-word match with ASCII-only boundaries so Arabic text glued to English skills still matches."""
    if not text or not term:
        return False
    return bool(re.search(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", text, re.IGNORECASE))


def _skill_names(spec: dict) -> list[str]:
    return [spec["skill"], *spec.get("aliases", [])]


def _experience_text(cv: MaskedCV) -> list[str]:
    return [bullet for experience in cv.experience for bullet in (experience.bullets or []) if bullet]


def _in_raw(text: str, raw: str) -> bool:
    if not text or not raw:
        return False
    if text in raw:
        return True
    return re.sub(r"\s+", " ", text).strip() in re.sub(r"\s+", " ", raw)


def _skill_credit(cv: MaskedCV, spec: dict, *, project_credit: float = PROJECT_CREDIT) -> tuple[float, str | None, bool]:
    names = _skill_names(spec)
    for text in _experience_text(cv):
        if any(_contains(text, name) for name in names) and _in_raw(text, cv.raw_text):
            return 1.0, text, True
    for text in cv.projects:
        if any(_contains(text, name) for name in names) and _in_raw(text, cv.raw_text):
            return project_credit, text, True
    if any(_contains(" ".join(cv.skills), name) for name in names):
        for skill in cv.skills:
            if any(_contains(skill, name) for name in names) and _in_raw(skill, cv.raw_text):
                return LISTED_CREDIT, skill, False
        for name in names:
            match = re.search(re.escape(name), cv.raw_text, re.IGNORECASE)
            if match:
                return LISTED_CREDIT, match.group(0), False
        return LISTED_CREDIT, None, False
    return 0.0, None, False


def _skill_score(
    cv: MaskedCV,
    specs: list[dict],
    criterion: str,
    *,
    project_credit: float = PROJECT_CREDIT,
) -> tuple[float, list[EvidenceItem], list[str]]:
    if not specs:
        return 0.0, [], []
    credits, evidence, flags = [], [], []
    for spec in specs:
        credit, quote, in_evidence = _skill_credit(cv, spec, project_credit=project_credit)
        credits.append(credit)
        if criterion == "must_have" and spec.get("mandatory") and credit == 0:
            flags.append(f"missing_must_have:{spec['skill']}")
        if quote:
            evidence.append(EvidenceItem(criterion=criterion, skill=spec["skill"], quote=quote, in_evidence=in_evidence))
    return sum(credits) / len(credits), evidence, flags


def _role_terms(job: dict) -> list[str]:
    words = []
    for source in (str(job.get("role") or job.get("role_template") or job.get("job_id") or ""), job.get("title", "")):
        for word in re.split(r"[^A-Za-z]+", source):
            if len(word) >= 4 and word.lower() not in TITLE_STOPWORDS:
                words.append(word)
    return words


def _experience_score(cv: MaskedCV, job: dict) -> tuple[float, list[EvidenceItem]]:
    terms = [name for spec in job.get("must_have", []) + job.get("nice_to_have", []) for name in _skill_names(spec)]
    terms.append(job.get("title", ""))
    if TITLE_WORD_MATCHING:
        terms.extend(_role_terms(job))
    terms.extend(job.get("responsibilities", []))
    relevant_years = 0.0
    evidence = []
    for exp in cv.experience:
        text = " ".join([exp.title or "", *(exp.bullets or [])])
        if any(_contains(text, term) for term in terms if len(term) >= 3):
            relevant_years += float(exp.years or 0.0)
            if exp.title and exp.title in cv.raw_text:
                evidence.append(EvidenceItem(criterion="experience", quote=exp.title))
    min_years = float(job.get("min_years") or 0.0)
    if min_years <= 0.0:
        return 1.0, evidence
    return min(1.0, relevant_years / min_years), evidence


def _projects_score(cv: MaskedCV, job: dict) -> tuple[float, list[EvidenceItem]]:
    terms = [name for spec in job.get("must_have", []) + job.get("nice_to_have", []) for name in _skill_names(spec)]
    relevant = []
    for project in cv.projects:
        if any(_contains(project, term) for term in terms if len(term) >= 2):
            relevant.append(project)
    evidence = [
        EvidenceItem(criterion="projects", quote=p)
        for p in relevant[:3]
        if _in_raw(p, cv.raw_text)
    ]
    if not relevant:
        return 0.0, []
    return (0.5 if len(relevant) == 1 else 1.0), evidence


def _education_score(cv: MaskedCV, job: dict) -> tuple[float, list[EvidenceItem]]:
    fields = job.get("education", {}).get("fields", [])
    level_score = 0.0
    field_score = 0.0
    evidence = []
    level_terms = ("bachelor", "bsc", "b.sc", "bs", "ba", "licence", "master", "msc", "phd", "بكالوريوس", "ماجستير", "ليسانس")
    for edu in cv.education:
        degree = (edu.degree or "").lower()
        field = edu.field or ""
        if any(term in degree for term in level_terms):
            level_score = 0.5
        if any(_contains(field, allowed) for allowed in fields):
            field_score = 0.5
            if field and field in cv.raw_text:
                evidence.append(EvidenceItem(criterion="education", quote=field))
    return level_score + field_score, evidence


def score_candidate(cv: MaskedCV, job: dict, *, config: dict | None = None) -> ScoreResult:
    """Compute deterministic Rubric v5 score for a masked CV against a job specification."""
    cfg = config or CONFIG
    weights = weights_for(job, cfg)
    proj_credit = float(cfg.get("project_credit", PROJECT_CREDIT))
    penalty = float(cfg.get("missing_mandatory_penalty", MISSING_PENALTY))
    cap = cfg.get("missing_must_have_cap", MISSING_CAP)
    version = int(cfg.get("version", CONFIG_VERSION))
    rubric_hash = hashlib.sha256(json.dumps(cfg, sort_keys=True).encode("utf-8")).hexdigest()[:16]

    must_score, must_evidence, flags = _skill_score(cv, job.get("must_have", []), "must_have", project_credit=proj_credit)
    nice_score, nice_evidence, _ = _skill_score(cv, job.get("nice_to_have", []), "nice_to_have", project_credit=proj_credit)
    exp_score, exp_evidence = _experience_score(cv, job)
    proj_score, proj_evidence = _projects_score(cv, job)
    edu_score, edu_evidence = _education_score(cv, job)

    breakdown = {
        "must_have": round(must_score * weights["must_have"], 2),
        "experience": round(exp_score * weights["experience"], 2),
        "nice_to_have": round(nice_score * weights["nice_to_have"], 2),
        "projects": round(proj_score * weights["projects"], 2),
        "education": round(edu_score * weights["education"], 2),
    }
    missing = [flag for flag in flags if flag.startswith("missing_must_have:")]
    total = round(min(100.0, max(0.0, sum(breakdown.values()) - penalty * len(missing))), 2)
    if missing and cap is not None and total > float(cap):
        total = round(float(cap), 2)
        flags.append(f"capped_at:{float(cap):g}")

    all_evidence = must_evidence + nice_evidence + exp_evidence + proj_evidence + edu_evidence
    verified_evidence = [item for item in all_evidence if _in_raw(item.quote, cv.raw_text)]
    return ScoreResult(
        total=total,
        breakdown=breakdown,
        evidence=verified_evidence,
        flags=sorted(set(flags)),
        config_version=version,
        rubric_hash=rubric_hash,
    )


def skill_gap_report(cv: MaskedCV, job: dict) -> list[dict]:
    gaps = []
    for spec in job.get("must_have", []) + job.get("nice_to_have", []):
        credit, quote, in_evidence = _skill_credit(cv, spec)
        if credit == 0.0:
            gaps.append({"skill": spec["skill"], "credit": 0.0, "kind": "missing", "evidence": None})
        elif not in_evidence:
            gaps.append({"skill": spec["skill"], "credit": credit, "kind": "listed_only", "evidence": quote})
    return gaps
