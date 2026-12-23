"""Deterministic rule-first bilingual CV parser (AR/EN) + anomaly detector.

Runs FIRST on every CV so PII is extracted locally and masked BEFORE any optional external LLM call.
"""

from __future__ import annotations

import json
import re
from datetime import date
from functools import lru_cache
from pathlib import Path

from app.ingest.injection import detect_injection
from app.schemas.contracts import Education, Experience, ParsedCV

PROJECT_ROOT = Path(__file__).resolve().parents[2]
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
PHONE = re.compile(r"(?<!\d)(?:\+?20\s*)?0?1[0-25]\d{8}(?!\d)")
JOB_LINE = re.compile(
    r"^(?P<title>[^|]+?)\s*\|\s*(?P<company>[^|]+?)\s*\|\s*(?P<start>\d{4})(?:\s*-\s*(?P<end>\d{4}|Present|حتى الآن))?\s*$"
)
DEGREE_WORDS = (
    ("Ph.D", ("ph.d", "phd", "دكتوراه")),
    ("Master", ("master", "m.sc", "msc", "ماجستير")),
    ("Bachelor", ("bachelor", "b.sc", "bsc", "بكالوريوس", "ليسانس")),
    ("Diploma", ("diploma", "دبلوم")),
)
INSTITUTION_HINT = re.compile(r"university|college|institute|academy|جامعة|كلية|معهد|أكاديمية|اكاديمية", re.IGNORECASE)
YEAR4 = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
GPA = re.compile(r"\(?\s*gpa[^)]*\)?", re.IGNORECASE)
SEGMENT = re.compile(r"\s*[,،]\s*")
LABELS = {
    "governorate": r"(?:Governorate|المحافظة)",
    "date_of_birth": r"(?:Date of birth|تاريخ الميلاد)",
    "marital_status": r"(?:Marital status|الحالة الاجتماعية)",
    "military_status": r"(?:Military service|Military status|الموقف من التجنيد)",
    "nationality": r"(?:Nationality|الجنسية)",
    "religion": r"(?:Religion|الديانة)",
    "gender": r"(?:Gender|Sex|النوع|الجنس)",
}
SECTION = re.compile(
    r"^(projects|المشاريع|skills|المهارات|education|التعليم|لتعليم|languages|اللغات|experience|الخبرات|summary|نبذة|"
    r"personal information|البيانات الشخصية|interests|الهوايات)$",
    re.IGNORECASE,
)
PROJECT_HEAD = re.compile(r"^(?:projects|المشاريع)$", re.IGNORECASE)


def _degree_of(line: str) -> tuple[str, str] | None:
    for label, words in DEGREE_WORDS:
        for word in words:
            m = re.search(rf"(?<![A-Za-z\u0600-\u06FF]){re.escape(word)}(?![A-Za-z\u0600-\u06FF])", line, re.IGNORECASE)
            if m:
                rest = re.sub(r"^\s*(?:of|in|في)\s+", "", line[m.end() :], flags=re.IGNORECASE)
                return label, rest
    return None


def _parse_education(text: str) -> list[Education]:
    education: list[Education] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        found = _degree_of(stripped)
        if not found and not INSTITUTION_HINT.search(stripped):
            continue
        cleaned = GPA.sub(" ", stripped)
        segments = [seg.strip() for seg in SEGMENT.split(cleaned) if seg.strip()]
        institution = next((seg for seg in segments if INSTITUTION_HINT.search(seg)), "")
        institution = YEAR4.sub("", institution).strip(" .,:;-()")
        year_m = YEAR4.search(cleaned)
        degree, field_raw = found if found else ("", "")
        field_val = SEGMENT.split(field_raw)[0].strip(" .,:;-()") if field_raw else ""
        if not degree and not field_val:
            continue
        education.append(
            Education(
                degree=degree,
                field=field_val,
                institution=institution or None,
                year=int(year_m.group(0)) if year_m else None,
            )
        )
    return education


def _parse_projects(lines: list[str]) -> list[str]:
    projects: list[str] = []
    collecting, current = False, []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if SECTION.match(line):
            if current:
                projects.append(" ".join(current))
                current = []
            collecting = bool(PROJECT_HEAD.match(line))
            continue
        if not collecting:
            continue
        if line.startswith(("•", "-", "*")):
            if current:
                projects.append(" ".join(current))
            current = [line.lstrip("•-* ").strip()]
        elif current:
            current.append(line)
    if current:
        projects.append(" ".join(current))
    return [p for p in projects if p]


@lru_cache(maxsize=1)
def _skill_vocabulary() -> list[str]:
    terms: set[str] = set()
    spec_paths = list((PROJECT_ROOT / "data" / "pilot_jobs").glob("*/spec.json"))
    spec_paths += list((PROJECT_ROOT / "data" / "catalogue_jobs").glob("*.json"))
    for path in spec_paths:
        spec = json.loads(path.read_text(encoding="utf-8"))
        for skill in spec.get("must_have", []) + spec.get("nice_to_have", []):
            terms.add(skill["skill"])
            terms.update(skill.get("aliases", []))
    return sorted(terms, key=len, reverse=True)


def _extract_skills(text: str) -> list[str]:
    flat = re.sub(r"\s+", " ", text)
    found: list[str] = []
    for term in _skill_vocabulary():
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(term)}(?![A-Za-z0-9_])", flat, re.IGNORECASE):
            found.append(term)
    return list(dict.fromkeys(found))


def _label(text: str, pattern: str) -> str | None:
    m = re.search(rf"{pattern}\s*[:：\-]\s*(.+?)(?=\n|$)", text, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _parse_experience(lines: list[str]) -> list[Experience]:
    out: list[Experience] = []
    current: Experience | None = None
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if SECTION.match(line):
            if current is not None:
                out.append(current)
                current = None
            continue
        m = JOB_LINE.match(line)
        if m:
            if current is not None:
                out.append(current)
            start = int(m.group("start"))
            end_raw = m.group("end")
            end = None if not end_raw or end_raw.lower() == "present" or "الآن" in end_raw else int(end_raw)
            years = max(0.0, float((end or date.today().year) - start))
            current = Experience(
                title=m.group("title").strip(),
                company=m.group("company").strip(),
                start_year=start,
                end_year=end,
                years=years,
                bullets=[],
            )
        elif current is not None and line.startswith(("•", "-", "*")):
            current.bullets.append(line.lstrip("•-* ").strip())
    if current is not None:
        out.append(current)
    return out


def parse_cv_rules(text: str) -> ParsedCV:
    """Deterministic local rule-first CV parse (used_llm=False, zero PII leaves host)."""
    lines = text.splitlines()
    first = next((ln.strip() for ln in lines if ln.strip()), "")
    name_guess = None
    if first and "@" not in first and not re.search(r"\d", first):
        seg = re.split(r"\s*[|•·–—]\s*", first, maxsplit=1)[0].strip()
        if 1 <= len(seg.split()) <= 5 and len(seg) <= 50:
            name_guess = seg

    email_m = EMAIL.search(text)
    phone_m = PHONE.search(text)
    flags = ["possible_injection"] if detect_injection(text) else []

    parsed = ParsedCV(
        name=name_guess,
        email=email_m.group(0) if email_m else None,
        phone=phone_m.group(0) if phone_m else None,
        governorate=_label(text, LABELS["governorate"]),
        date_of_birth=_label(text, LABELS["date_of_birth"]),
        marital_status=_label(text, LABELS["marital_status"]),
        military_status=_label(text, LABELS["military_status"]),
        nationality=_label(text, LABELS["nationality"]),
        religion=_label(text, LABELS["religion"]),
        gender=_label(text, LABELS["gender"]),
        skills=_extract_skills(text),
        experience=_parse_experience(lines),
        education=_parse_education(text),
        projects=_parse_projects(lines),
        languages=[ln for ln in ("Arabic", "English") if re.search(rf"\b{ln}\b", text, re.IGNORECASE)],
        raw_text=text,
        flags=flags,
    )
    return parsed


def detect_fake_cv_signals(text: str, parsed: ParsedCV) -> list[str]:
    flags: list[str] = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) >= 6 and len(set(lines)) / len(lines) < 0.5:
        flags.append("repeated_content")
    words = re.findall(r"\w+", text)
    if len(words) > 20 and len({w.lower() for w in words}) / len(words) < 0.25:
        flags.append("low_content_diversity")
    if not parsed.skills and not parsed.experience:
        flags.append("incomplete_cv")
    return flags
