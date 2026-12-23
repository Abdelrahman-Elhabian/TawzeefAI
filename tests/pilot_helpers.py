"""Helpers for validating and seeding the three synthetic pilot-job bundles."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PILOT_JOB_IDS = ("data_analyst", "backend_developer", "marketing_specialist")
PILOT_JOBS_DIR = ROOT / "data" / "pilot_jobs"


def load_pilot_job(job_id: str) -> tuple[dict, dict, list]:
    folder = PILOT_JOBS_DIR / job_id
    with (folder / "spec.json").open(encoding="utf-8") as file:
        spec = json.load(file)
    with (folder / "question_bank.json").open(encoding="utf-8") as file:
        bank = json.load(file)
    with (folder / "public_faq.json").open(encoding="utf-8") as file:
        faq = json.load(file)
    return spec, bank, faq


def bank_candidates(bank: dict):
    from app.domain.question_bank import BankCandidateQuestion

    questions = bank["questions"]
    question_ids = {row["code"]: f"{bank['job_id']}:{row['code']}" for row in questions}
    return [
        BankCandidateQuestion(
            id=question_ids[row["code"]],
            code=row["code"],
            skill_key=row["skill_key"],
            kind=row["kind"],
            lifecycle=row["lifecycle"],
            version=row.get("version", 1),
            difficulty=row["difficulty"],
            missing_anchor_key=row.get("missing_anchor_key"),
            anchor_keys=tuple(anchor["key"] for anchor in row.get("rubric_anchors", [])),
            parent_question_id=question_ids.get(row.get("parent_code")),
        )
        for row in questions
    ]


def seed_pilot_jobs(db):
    from app.db.models.identity import HRJobAssignment, User
    from app.db.models.jobs import Job, JobSkill, QuestionBankItem
    from app.security.passwords import hash_password

    hr_user = User(
        email="pilot-hr@example.com",
        full_name="Synthetic HR User",
        hashed_password=hash_password("PilotHrPass123!"),
        role="hr",
    )
    db.add(hr_user)
    db.flush()

    for job_id in PILOT_JOB_IDS:
        spec, bank, faq = load_pilot_job(job_id)
        job = Job(
            job_id=job_id,
            title=spec["title"],
            title_ar=spec["title_ar"],
            tier=spec.get("tier", "pilot"),
            status="draft",
            version=spec.get("version", 1),
            min_skill_coverage=spec["min_skill_coverage"],
            spec=spec,
            public_faq=faq,
        )
        db.add(job)
        db.flush()

        for order, skill in enumerate(spec["interview_skills"]):
            db.add(
                JobSkill(
                    job_id=job_id,
                    skill_key=skill["skill_key"],
                    label_en=skill["label_en"],
                    label_ar=skill["label_ar"],
                    weight=skill["weight"],
                    sort_order=order,
                )
            )
        db.add(HRJobAssignment(hr_user_id=hr_user.id, job_id=job_id))

        question_ids = {row["code"]: uuid.uuid4() for row in bank["questions"]}
        for row in bank["questions"]:
            db.add(
                QuestionBankItem(
                    id=question_ids[row["code"]],
                    job_id=job_id,
                    code=row["code"],
                    version=row.get("version", 1),
                    skill_key=row["skill_key"],
                    domain=row.get("domain", "general"),
                    level=row.get("level", "mid"),
                    difficulty=row["difficulty"],
                    kind=row["kind"],
                    lifecycle=row["lifecycle"],
                    text_en=row["text_en"],
                    text_ar=row["text_ar"],
                    rubric_anchors_json=row.get("rubric_anchors", []),
                    parent_question_id=question_ids.get(row.get("parent_code")),
                    missing_anchor_key=row.get("missing_anchor_key"),
                    approved_by=hr_user.id,
                )
            )

    db.flush()
    return hr_user
