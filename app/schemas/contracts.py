"""Strict Pydantic v2 data contracts (extra='forbid' on untrusted/AI boundaries)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Experience(StrictModel):
    title: str = ""
    company: str = ""
    start_year: int | None = None
    end_year: int | None = None
    years: float | None = None
    bullets: list[str] = Field(default_factory=list)


class Education(StrictModel):
    degree: str = ""
    field: str = ""
    institution: str | None = None
    year: int | None = None


class MaskedEducation(StrictModel):
    """Strips institution and graduation year to prevent age/prestige bias."""

    degree: str = ""
    field: str = ""


class ParsedCV(StrictModel):
    name: str | None = None
    email: str | None = None
    phone: str | None = None
    governorate: str | None = None
    date_of_birth: str | None = None
    marital_status: str | None = None
    military_status: str | None = None
    gender: str | None = None
    nationality: str | None = None
    religion: str | None = None
    skills: list[str] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    education: list[Education] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    raw_text: str = ""
    flags: list[str] = Field(default_factory=list)


class MaskedCV(StrictModel):
    skills: list[str] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    education: list[MaskedEducation] = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    raw_text: str = ""
    flags: list[str] = Field(default_factory=list)


class EvidenceItem(StrictModel):
    criterion: str
    skill: str | None = None
    quote: str
    in_evidence: bool = True


class ScoreResult(StrictModel):
    total: float = Field(ge=0.0, le=100.0)
    breakdown: dict[str, float]
    evidence: list[EvidenceItem] = Field(default_factory=list)
    flags: list[str] = Field(default_factory=list)
    config_version: int = 5
    rubric_hash: str = ""


# --- 6-Agent strict output contracts (never allow 'reject') ---
class ParserOutput(StrictModel):
    summary: str = Field(description="One or two plain sentences about the professional profile, zero PII.")
    skills: list[str] = Field(default_factory=list)
    years_experience: float = Field(default=0.0, ge=0, le=60)
    seniority: Literal["junior", "mid", "senior", "unknown"] = "unknown"
    profile_complete: bool = True
    missing_sections: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class ScreeningOutput(StrictModel):
    verdict: Literal["clean", "suspicious"]
    signals: list[str] = Field(default_factory=list)
    explanation: str = ""
    needs_human: bool = False


class RankingOutput(StrictModel):
    fit: Literal["strong", "medium", "weak"]
    recommendation: Literal["shortlist", "hr_review"]
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)


class BiasAuditOutput(StrictModel):
    risk: Literal["low", "medium", "high"]
    attributes_considered: list[str] = Field(default_factory=list)
    score_is_job_related: bool = True
    concerns: list[str] = Field(default_factory=list)
    recommendation: Literal["proceed", "human_review"]


class PolicyCheckOutput(StrictModel):
    checked: bool
    compliant: bool = True
    notes: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)


# --- Interview evidence extraction output ---
class ExtractedAnchorClaim(StrictModel):
    anchor_key: str
    anchor_met: bool
    quote_text: str = ""
    reasoning: str = ""


class SkillEvidenceExtraction(StrictModel):
    skill_key: str
    anchors: list[ExtractedAnchorClaim] = Field(default_factory=list)
    practical_recommendation: str = ""


# --- Auth & API DTOs ---
class UserPublicOut(StrictModel):
    id: str
    email: str
    full_name: str
    role: str
    pseudonym: str
    totp_enabled: bool
    is_active: bool
    created_at: datetime


class FileValidationError(ValueError):
    """Typed upload validation failure matching the 7 standardized codes."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")
