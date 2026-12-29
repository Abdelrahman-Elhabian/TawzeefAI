"""Run deterministic, synthetic-only evaluation and fixture-integrity checks."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__" and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.domain.scoring_cv import score_candidate
from app.ingest.mask import mask_pii
from app.schemas.contracts import Education, Experience, MaskedCV, MaskedEducation, ParsedCV
from evaluation.metrics import case_passes, hit_at_k, spearman
from evaluation.reference_scorer import reference_score

ROOT = Path(__file__).resolve().parents[1]
EVALUATION_DATA = ROOT / "evaluation" / "data"


def _read_json(name: str):
    with (EVALUATION_DATA / name).open(encoding="utf-8") as file:
        return json.load(file)


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _check_ranking_fixtures() -> dict:
    cases = _read_json("ranking_cases.json")
    _require(bool(cases), "ranking fixture is empty")
    for case in cases:
        candidates = case["candidates"]
        expected = case["expected_order"]
        _require(len(candidates) == len(set(candidates)), f"{case['case_id']} repeats a candidate")
        _require(sorted(candidates) == sorted(expected), f"{case['case_id']} candidate set differs from expected order")
    _require(spearman(["a", "b", "c"], ["a", "b", "c"]) == 1.0, "Spearman identity check failed")
    _require(spearman(["a", "b", "c"], ["c", "b", "a"]) == -1.0, "Spearman reversal check failed")
    _require(case_passes(["a", "b"], ["a", "b"]), "ranking pass threshold check failed")
    _require(not case_passes(["a", "b"], ["b", "a"]), "ranking top-match guard check failed")
    _require(hit_at_k([1, 2, 3], 3), "hit-at-k positive check failed")
    _require(not hit_at_k([1, 2, 3], 4), "hit-at-k negative check failed")
    return {
        "cases": len(cases),
        "split_counts": dict(Counter(case.get("split", "unspecified") for case in cases)),
        "candidate_order_model_quality_evaluated": False,
    }


def _check_policy_fixtures() -> dict:
    handbook_qa = _read_json("qa.json")
    policy_questions = _read_json("policy_questions.json")
    paraphrases_bundle = _read_json("policy_paraphrases.json")
    paraphrases = paraphrases_bundle["questions"]

    _require(len(handbook_qa) == 50, "expected 50 QA benchmark cases")
    _require(len(policy_questions) == 97, "expected 97 policy question cases")
    _require(len(paraphrases) == 88, "expected 88 policy paraphrase cases")

    for rows, id_key in (
        (handbook_qa, "q_id"),
        (policy_questions, "id"),
        (paraphrases, "id"),
    ):
        ids = [row[id_key] for row in rows]
        _require(len(ids) == len(set(ids)), f"duplicate IDs found in {id_key} fixture")
        for row in rows:
            _require(isinstance(row.get("answerable"), bool), f"missing answerable flag in {row[id_key]}")
            _require(isinstance(row.get("question"), str) and row["question"].strip(), f"empty question in {row[id_key]}")

    for row in policy_questions:
        if row["answerable"]:
            _require(row.get("expected_doc") and row.get("expected_section"), f"positive case {row['id']} lacks a citation target")

    for row in paraphrases:
        if row["answerable"]:
            _require(row.get("doc") and row.get("sections"), f"positive paraphrase {row['id']} lacks a citation target")

    qa_types = Counter(row.get("type", "unspecified") for row in handbook_qa)
    policy_languages = Counter(row.get("lang", "unspecified") for row in paraphrases)
    return {
        "handbook_qa_cases": len(handbook_qa),
        "handbook_qa_types": dict(qa_types),
        "policy_question_cases": len(policy_questions),
        "policy_question_answerable": sum(row["answerable"] for row in policy_questions),
        "policy_paraphrase_cases": len(paraphrases),
        "policy_paraphrase_answerable": sum(row["answerable"] for row in paraphrases),
        "policy_paraphrase_languages": dict(policy_languages),
        "retrieval_quality_evaluated": False,
    }


def _synthetic_rubric_run() -> dict:
    job = json.loads(
        (ROOT / "data" / "pilot_jobs" / "data_analyst" / "spec.json").read_text(encoding="utf-8")
    )
    profiles = {
        "strong": MaskedCV(
            skills=["SQL", "Power BI", "Excel", "statistics"],
            experience=[
                Experience(
                    title="Data Analyst",
                    years=4,
                    bullets=[
                        "Wrote SQL queries in PostgreSQL",
                        "Built Power BI dashboards and Excel reports",
                    ],
                )
            ],
            education=[MaskedEducation(degree="BSc", field="Statistics")],
            projects=["Created a Power BI dashboard from SQL data"],
            raw_text="Data Analyst SQL PostgreSQL Power BI Excel statistics dashboard",
        ),
        "partial": MaskedCV(
            skills=["SQL", "Power BI"],
            experience=[Experience(title="Analyst", years=1, bullets=["Used SQL for reporting"])],
            education=[MaskedEducation(degree="BSc", field="Business Information Systems")],
            raw_text="Analyst SQL Power BI SQL for reporting",
        ),
        "weak": MaskedCV(skills=["Python"], raw_text="Python enthusiast"),
    }
    scores = {
        candidate: score_candidate(profile, job).total
        for candidate, profile in profiles.items()
    }
    expected_order = ["strong", "partial", "weak"]
    actual_order = sorted(scores, key=scores.get, reverse=True)
    _require(case_passes(expected_order, actual_order), "synthetic rubric ranking regressed")
    return {
        "job_id": job["job_id"],
        "scores": scores,
        "rank_order": actual_order,
        "spearman": spearman(expected_order, actual_order),
        "threshold_passed": True,
    }


def _synthetic_masking_control() -> dict:
    profiles = [
        ParsedCV(
            name="Aya Sample",
            date_of_birth="01/01/1980",
            governorate="Cairo",
            marital_status="Married",
            military_status="Exempted",
            education=[
                Education(
                    degree="BSc",
                    field="Statistics",
                    institution="American University in Cairo",
                    year=2002,
                )
            ],
        ),
        ParsedCV(
            name="Omar Sample",
            date_of_birth="01/01/1999",
            governorate="Alexandria",
            marital_status="Single",
            military_status="Not applicable",
            education=[
                Education(
                    degree="BSc",
                    field="Statistics",
                    institution="Alexandria University",
                    year=2021,
                )
            ],
        ),
    ]
    naive_scores = [reference_score(profile) for profile in profiles]
    masked_scores = [reference_score(mask_pii(profile)) for profile in profiles]
    naive_spread = max(naive_scores) - min(naive_scores)
    masked_spread = max(masked_scores) - min(masked_scores)
    _require(naive_spread > 0, "synthetic unmasked control did not expose its configured signal")
    _require(masked_spread == 0, "identity masking did not remove the synthetic control signal")
    return {
        "control": "illustrative naive reference scorer; not production model output",
        "unmasked_reference_scores": naive_scores,
        "unmasked_spread_points": naive_spread,
        "masked_reference_scores": masked_scores,
        "masked_spread_points": masked_spread,
    }


def main() -> int:
    report = {
        "evaluation": "TawzeefAI v1.0 synthetic-only smoke benchmark",
        "synthetic": True,
        "limitations": [
            "No candidate CV, bias, catalogue-job, or knowledge-corpus directories are read.",
            "Ranking and policy fixture checks validate data/metrics; they do not claim model or retrieval quality.",
            "The naive reference scorer is an illustrative control, not a hiring score.",
            "Every hiring decision remains human-owned.",
        ],
        "ranking_fixture_integrity": _check_ranking_fixtures(),
        "policy_fixture_integrity": _check_policy_fixtures(),
        "synthetic_cv_rubric": _synthetic_rubric_run(),
        "synthetic_masking_control": _synthetic_masking_control(),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
