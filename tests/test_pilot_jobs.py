from __future__ import annotations

import math

import pytest

from app.domain.question_bank import (
    build_interview_plan,
    select_followup_for_missing_anchor,
    validate_job_bank_coverage,
)
from tests.pilot_helpers import PILOT_JOB_IDS, bank_candidates, load_pilot_job


@pytest.mark.parametrize("job_id", PILOT_JOB_IDS)
def test_pilot_bundle_has_bilingual_specs_and_valid_question_coverage(job_id: str):
    spec, bank, faq = load_pilot_job(job_id)
    assert spec["job_id"] == job_id == bank["job_id"]
    assert spec["title"] and spec["title_ar"]
    assert spec["description_text"]
    assert spec["must_have"] and spec["responsibilities"]
    assert math.isclose(sum(skill["weight"] for skill in spec["interview_skills"]), 1.0, abs_tol=1e-12)
    assert len({skill["skill_key"] for skill in spec["interview_skills"]}) == len(spec["interview_skills"])
    if job_id == "data_analyst":
        assert [skill["weight"] for skill in spec["interview_skills"]] == [0.35, 0.30, 0.20, 0.15]

    questions = bank["questions"]
    by_code = {question["code"]: question for question in questions}
    assert len(by_code) == len(questions)
    for question in questions:
        assert question["text_en"] and question["text_ar"]
        if question["kind"] == "primary":
            keys = [anchor["key"] for anchor in question["rubric_anchors"]]
            assert len(keys) == 4 and len(set(keys)) == 4
        if question["kind"] == "followup":
            parent = by_code[question["parent_code"]]
            parent_anchor_keys = {anchor["key"] for anchor in parent["rubric_anchors"]}
            assert question["difficulty"] == parent["difficulty"]
            assert question["missing_anchor_key"] in parent_anchor_keys

    expected_faq_fields = {"question_en", "question_ar", "answer_en", "answer_ar"}
    assert faq
    for entry in faq:
        assert expected_faq_fields <= entry.keys()
        assert not {"rubric_anchors", "anchor_keys", "answer_key"} & entry.keys()

    candidates = bank_candidates(bank)
    required_skills = [skill["skill_key"] for skill in spec["interview_skills"]]
    covered, errors = validate_job_bank_coverage(
        required_skills,
        candidates,
        min_primary_per_skill=spec["min_skill_coverage"],
    )
    assert covered, errors

    for seed in range(10):
        plan = build_interview_plan(required_skills=required_skills, questions=candidates, seed=seed)
        primary_ids = [step["primary_id"] for step in plan]
        assert len(primary_ids) == len(set(primary_ids))
        assert [step["skill_key"] for step in plan] == required_skills
        for step in plan:
            if step["followup_map"]:
                missing_anchor = next(iter(step["followup_map"]))
                assert select_followup_for_missing_anchor(step, set(step["anchor_keys"]) - {missing_anchor})


def test_coverage_rejects_primary_questions_without_four_anchors():
    from app.domain.question_bank import BankCandidateQuestion

    valid, errors = validate_job_bank_coverage(
        ["api_design"],
        [
            BankCandidateQuestion(
                id="primary-1",
                code="API-01",
                skill_key="api_design",
                kind="primary",
                lifecycle="published",
                version=1,
                difficulty="medium",
                missing_anchor_key=None,
                anchor_keys=("contract", "validation", "errors"),
            )
        ],
    )
    assert not valid
    assert any("exactly 4" in error for error in errors)


def test_data_analyst_split_payment_question_is_an_equivalent_alternative():
    _, bank, _ = load_pilot_job("data_analyst")
    by_code = {question["code"]: question for question in bank["questions"]}
    primary = by_code["DA-J03"]
    alternative = by_code["DA-J03-P1"]
    assert primary["kind"] == "primary"
    assert alternative["kind"] == "alternative"
    assert alternative["parent_code"] == primary["code"]
    assert alternative["difficulty"] == primary["difficulty"]
