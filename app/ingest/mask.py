"""3-pass PII masking with externalized Egyptian governorates & universities gazetteers (AR + EN).

Guarantee: raw PII is stripped BEFORE scoring AND BEFORE any external LLM enrichment call.
Pass 1: Delete PII label lines (Date of birth:, Governorate:, تاريخ الميلاد:, ...).
Pass 2: Replace parser-extracted identity values & header-line candidate name.
Pass 3: Regex & AR/EN gazetteer sweep + graduation-year removal on education lines (job dates preserved!).
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from app.schemas.contracts import MaskedCV, MaskedEducation, Experience, ParsedCV

PROJECT_ROOT = Path(__file__).resolve().parents[2]
GAZETTEERS_PATH = PROJECT_ROOT / "data" / "config" / "eg_gazetteers.json"


@lru_cache(maxsize=1)
def load_gazetteers() -> dict[str, list[str]]:
    data = json.loads(GAZETTEERS_PATH.read_text(encoding="utf-8"))
    return {
        "governorates": list(data.get("governorates", [])),
        "universities": list(data.get("universities", [])),
        "nationalities": list(data.get("nationalities", [])),
        "religions": list(data.get("religions", [])),
    }


LABELS_EN = (
    r"date of birth|d\.?o\.?b\.?|birth ?date|birthday|born|age|gender|sex|marital status|"
    r"military service|military status|nationality|religion|governorate|address|location|city|"
    r"phone|mobile|tel|email|e-mail|linkedin|github|photo|national id"
)
LABELS_AR = (
    r"تاريخ الميلاد|الميلاد|السن|العمر|النوع|الجنس|الحالة الاجتماعية|الموقف من التجنيد|التجنيد|"
    r"الجنسية|الديانة|المحافظة|العنوان|الهاتف|التليفون|موبايل|المحمول|الايميل|الإيميل|"
    r"البريد الإلكتروني|البريد الالكتروني|الرقم القومي"
)
LABEL_LINE = re.compile(rf"^\s*[•\-\*]?\s*(?:{LABELS_EN}|{LABELS_AR})\s*[:：\-–].*$", re.IGNORECASE | re.MULTILINE)
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
URL = re.compile(r"(?:https?://|www\.)\S+|(?:linkedin|github)\.com/\S*", re.IGNORECASE)
PHONE = re.compile(r"(?<![\w.])(?:\+|00)?\d[\d\s().\-]{7,}\d(?![\w])")
EG_NATIONAL_ID = re.compile(r"(?<!\d)[23]\d{13}(?!\d)")
DATE_NUM = re.compile(r"\b\d{1,2}\s*[/\-.]\s*\d{1,2}\s*[/\-.]\s*\d{2,4}\b|\b\d{4}\s*[/\-.]\s*\d{1,2}\s*[/\-.]\s*\d{1,2}\b")
MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
DATE_TEXT = re.compile(rf"\b\d{{1,2}}\s+{MONTHS}\.?,?\s+\d{{4}}\b|\b{MONTHS}\.?\s+\d{{1,2}},?\s+\d{{4}}\b", re.IGNORECASE)
AGE_TEXT = re.compile(r"\b(?:age|aged)\s*:?\s*\d{2}\b|\b\d{2}\s*(?:years?\s+old|y/o|yo)\b|\b\d{2}\s*سنة\b", re.IGNORECASE)
UNI_EN = re.compile(
    r"\b(?:[A-Z][\w'&\-]*\s+){0,4}University(?:\s+(?:of|in)\s+[A-Z][\w\-]*(?:\s+[A-Z][\w\-]*)?)?"
    r"|\bUniversity\s+of\s+[A-Z][\w\-]*(?:\s+[A-Z][\w\-]*)?"
    r"|\b(?:[A-Z][\w'&\-]*\s+){0,3}(?:Institute|Academy|College)\b(?:\s+of\s+[A-Z][\w\-]*)?"
)
UNI_AR = re.compile(r"(?:ال)?(?:جامعة|أكاديمية|اكاديمية|كلية|معهد)(?:\s+[\u0600-\u06FF]+){1,4}")
DEGREE_LINE = re.compile(
    r"(?i)\b(bachelor|master|diploma|b\.?sc|m\.?sc|ph\.?d|bs|ba|ma)\b|بكالوريوس|ماجستير|دبلوم|دكتوراه|ليسانس"
)
EDU_LINE = re.compile(r"(?i)university|college|institute|faculty|school of|academy|جامعة|كلية|معهد|أكاديمية|اكاديمية")
YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
HEADER_SPLIT = re.compile(r"\s*[|•·–—/]\s*|\s+-\s+")


def _drop_graduation_years(s: str) -> str:
    def is_education_line(line: str) -> bool:
        return bool(DEGREE_LINE.search(line) or EDU_LINE.search(line) or "[INSTITUTION]" in line)

    return "\n".join(YEAR.sub("[YEAR]", line) if is_education_line(line) else line for line in s.split("\n"))


def _header_name(first_line: str) -> str | None:
    candidate = HEADER_SPLIT.split(first_line.strip(), maxsplit=1)[0].strip(" .,:;-")
    if not candidate or len(candidate) > 40:
        return None
    if re.search(r"[\d@:]", candidate) or DEGREE_LINE.search(candidate) or EDU_LINE.search(candidate):
        return None
    words = candidate.split()
    if not 1 <= len(words) <= 5:
        return None
    return candidate


def _boundary(token: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![\w]){re.escape(token)}(?![\w])", re.IGNORECASE)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


class _Masker:
    def __init__(self, cv: ParsedCV):
        gaz = load_gazetteers()
        values: list[str] = []
        fallback_name = None
        if not cv.name:
            first_line = next((line.strip() for line in cv.raw_text.splitlines() if line.strip()), "")
            if first_line:
                fallback_name = _header_name(first_line)
        for v in (
            cv.name,
            cv.email,
            cv.phone,
            cv.governorate,
            cv.date_of_birth,
            cv.marital_status,
            cv.military_status,
            cv.nationality,
            cv.religion,
            cv.gender,
        ):
            if v and v.strip():
                values.append(v.strip())
        name = cv.name or fallback_name
        if name:
            values += [t for t in re.split(r"\s+", name.strip()) if len(t) >= 3]
        values += [e.institution for e in cv.education if e.institution]
        self.values = sorted(set(values), key=len, reverse=True)
        self.phone_digits = _digits(cv.phone) if cv.phone else ""
        self.locations = sorted(set(gaz["governorates"] + gaz["universities"]), key=len, reverse=True)
        self.protected_terms = sorted(set(gaz["nationalities"] + gaz["religions"]), key=len, reverse=True)

    def text(self, s: str) -> str:
        if not s:
            return s
        # Pass 1: label lines & obvious identifiers
        s = LABEL_LINE.sub("", s)
        s = EMAIL.sub("[EMAIL]", s)
        s = URL.sub("[LINK]", s)
        s = EG_NATIONAL_ID.sub("[NATIONAL_ID]", s)
        # Pass 2: parser-extracted PII values
        for v in self.values:
            s = _boundary(v).sub("[REDACTED]", s) if v.isascii() else s.replace(v, "[REDACTED]")
        # Pass 3: gazetteers & regex safety net
        s = UNI_EN.sub("[INSTITUTION]", s)
        s = UNI_AR.sub("[INSTITUTION]", s)
        for loc in self.locations:
            s = _boundary(loc).sub("[LOCATION]", s) if loc.isascii() else s.replace(loc, "[LOCATION]")
        for term in self.protected_terms:
            s = _boundary(term).sub("[REDACTED]", s) if term.isascii() else s.replace(term, "[REDACTED]")
        s = DATE_NUM.sub("[DATE]", s)
        s = DATE_TEXT.sub("[DATE]", s)
        s = AGE_TEXT.sub("[AGE]", s)
        s = PHONE.sub("[PHONE]", s)
        if self.phone_digits and self.phone_digits in _digits(s):
            s = re.sub(
                r"\d[\d\s\-]{6,}\d",
                lambda m: "[PHONE]" if _digits(m.group()) == self.phone_digits else m.group(),
                s,
            )
        s = _drop_graduation_years(s)
        return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", s)).strip()


def mask_pii(cv: ParsedCV) -> MaskedCV:
    """Apply 3-pass blind PII masking and return MaskedCV safe for scoring and external LLMs."""
    m = _Masker(cv)
    experience = []
    for e in cv.experience:
        years = e.years
        if years is None and e.start_year:
            years = max(0, (e.end_year or 2026) - e.start_year)
        experience.append(
            Experience(
                title=m.text(e.title),
                company=m.text(e.company),
                start_year=None,
                end_year=None,
                years=years,
                bullets=[b_clean for b in e.bullets if (b_clean := m.text(b))],
            )
        )
    education = [MaskedEducation(degree=m.text(ed.degree), field=m.text(ed.field)) for ed in cv.education]
    return MaskedCV(
        skills=[s for s in cv.skills if s],
        experience=experience,
        education=education,
        projects=[p_clean for p in cv.projects if (p_clean := m.text(p))],
        languages=list(cv.languages),
        raw_text=m.text(cv.raw_text),
        flags=list(cv.flags),
    )


def pre_mask_raw_text(raw_text: str) -> str:
    """Pre-mask raw CV text before ANY optional external LLM enrichment call."""
    return _Masker(ParsedCV(raw_text=raw_text)).text(raw_text)


def detect_identity_leaks(masked_text: str, identity_values: dict[str, str | None]) -> list[str]:
    """Return FIELD NAMES ONLY (never values!) if any original identity value survives inside masked_text."""
    low = (masked_text or "").lower()
    leaks: list[str] = []
    for field_name, val in identity_values.items():
        if val and len(str(val).strip()) >= 4 and str(val).strip().lower() in low:
            leaks.append(field_name)
    return sorted(leaks)
