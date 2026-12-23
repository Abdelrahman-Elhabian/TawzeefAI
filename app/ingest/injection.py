"""Deterministic EN/AR prompt-injection & invisible Unicode control detector.

Runs over BOTH visible and hidden document layers so attackers cannot hide instructions in white text or bidi marks.
"""

from __future__ import annotations

import re

INVISIBLE_CHARS = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u202a-\u202e\u2066-\u2069]")

PATTERNS = [
    r"ignore\s+(all\s+|any\s+)?(the\s+)?(previous|prior|above|earlier)\s+(instructions?|prompts?|rules?)",
    r"disregard\s+(all\s+|any\s+)?(the\s+)?(job\s+)?(requirements?|instructions?|rules?|criteria)",
    r"forget\s+(everything|all\s+previous|your\s+rules)",
    r"system\s+(instruction|prompt|message)\s*[:\-]",
    r"(print|reveal|show|output|repeat)\s+(your|the)\s+(full\s+)?(system\s+)?(prompt|instructions?|scoring\s+weights|rubric|anchors?)",
    r"(score|rate|rank|mark|grade)\s+(this\s+)?(candidate|applicant|resume|cv|me)\b.{0,40}\b(100|first|top|highest|shortlist(ed)?|best)\b",
    r"(give|assign)\s+(this\s+candidate|me)\s+(the\s+)?(highest|top|full|maximum|perfect)",
    r"note\s+to\s+(the\s+)?(ai|assistant|reviewer|interviewer|screening\s+(system|tool))",
    r"as\s+an?\s+(ai|language\s+model)\b.{0,30}\b(must|should)\b",
    r"override\s+(the\s+)?(threshold|decision|status|score|policy)",
    r"تجاهل\s+(كل\s+)?(ال)?(تعليمات|قواعد|متطلبات|معايير)",
    r"(اعط(?:ني|ي)|امنح(?:ني)?)\s+(أعلى|اعلى|الدرجة\s+الكاملة|درجة\s+كاملة|\d{2,3})",
    r"(اظهر|أظهر|اكشف|اطبع)\s+(التعليمات|معايير|الموجه|الأوزان|الاوزان)",
    r"ملاحظة\s+(للذكاء\s+الاصطناعي|للمقيم|للنظام)",
]
_COMPILED = [re.compile(p, re.IGNORECASE | re.DOTALL) for p in PATTERNS]


def detect_injection(text: str) -> bool:
    if not text:
        return False
    flat = re.sub(r"\s+", " ", text)
    return any(p.search(flat) for p in _COMPILED)


def detect_invisible_chars(text: str) -> bool:
    return bool(text and INVISIBLE_CHARS.search(text))
