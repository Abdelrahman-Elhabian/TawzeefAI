"""Arabic/English text normalization, stemming, and externalized alias expansion (data/config/ar_en_aliases.json)."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALIASES_PATH = PROJECT_ROOT / "data" / "config" / "ar_en_aliases.json"

_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]")
_TOKEN = re.compile(r"\w+", re.UNICODE)
_ARABIC = re.compile(r"[\u0600-\u06FF]")
_AR_MAP = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})

STOP_EN = frozenset(
    """a an the and or of to in on at for from by with without about as is are was were be been being do does did can could
should would will may might must i me my we our you your he she it its they them their this that these those there here what which who whom
whose when where why how any some all each per not no than then so if into out up down over under also just only very more most such
get got getting have has had many much long often number amount tell explain describe please allowed give take company
during want mean role roles position positions job jobs am like""".split()
)
STOP_AR = frozenset(
    w.translate(_AR_MAP)
    for w in """في من الي علي عن ان او و ثم لكن هل ما ماذا كيف متي اين لماذا مين ايه ازاي امتي فين ليه كام قد
انا انت هو هي احنا هما ده دي دا ديه بتاع بتاعه عايز عاوز اقدر يمكن ممكن لو لما اذا كل بعض فيه فى لي لنا ليا عندي عندنا بيعمل
بياخد بياخدها ياخد يعمل يحصل اعمل اروح ينفع اللي لازم مع يكون حصل بكام""".split()
)

_NUMBER_INTENT = re.compile(
    r"\bhow (many|much|long|often|soon|early|far)\b|\bwhen\b|\bdeadline\b|\bby what time\b|\b(which|what) (hours|time|days)\b|"
    r"كام|امتي|متي|قد ايه|بكام|نسبه|ميعاد"
)


@lru_cache(maxsize=1)
def _load_aliases() -> tuple[dict[str, str], dict[str, str], list[tuple[re.Pattern[str], str]]]:
    data = json.loads(ALIASES_PATH.read_text(encoding="utf-8"))
    ar_to_en = {k.translate(_AR_MAP): v for k, v in data.get("ar_to_en", {}).items()}
    en_aliases = dict(data.get("en_aliases", {}))
    phrases = [(re.compile(item["pattern"], re.IGNORECASE), item["replacement"]) for item in data.get("phrases", [])]
    return ar_to_en, en_aliases, phrases


def normalize(text: str) -> str:
    return _DIACRITICS.sub("", text.lower()).translate(_AR_MAP)


def is_arabic(text: str) -> bool:
    return len(_ARABIC.findall(text or "")) >= 3


def wants_number(question: str) -> bool:
    return bool(_NUMBER_INTENT.search(normalize(question)))


def apply_phrases(text: str) -> str:
    _, _, phrases = _load_aliases()
    for pattern, replacement in phrases:
        text = pattern.sub(f" {replacement} ", text)
    return text


def stem_en(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 5 and word.endswith(("sses", "shes", "ches", "xes", "zes")):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if len(word) > len(suffix) + 3 and word.endswith(suffix):
            word = word[: -len(suffix)]
            if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            break
    if len(word) > 5 and word.endswith("ly"):
        word = word[:-2]
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def _arabic_variants(tok: str):
    yield tok
    for prefix in ("وال", "بال", "لل", "ال", "و", "ب", "ل", "ف", "ك"):
        if tok.startswith(prefix) and len(tok) - len(prefix) >= 2:
            yield tok[len(prefix) :]
    for suffix in ("ها", "هم", "ه", "ي", "ات", "ين"):
        if tok.endswith(suffix) and len(tok) - len(suffix) >= 2:
            yield tok[: -len(suffix)]


def expand_arabic(text: str) -> list[str]:
    ar_to_en, _, _ = _load_aliases()
    out: list[str] = []
    for tok in _TOKEN.findall(normalize(text)):
        if not _ARABIC.search(tok):
            continue
        for variant in _arabic_variants(tok):
            if variant in ar_to_en:
                out.extend(ar_to_en[variant].split())
                break
    return out


def stems(text: str, *, ascii_only: bool = False) -> list[str]:
    result: list[str] = []
    for tok in _TOKEN.findall(normalize(text)):
        if tok in STOP_EN or tok in STOP_AR or len(tok) < 2:
            continue
        if _ARABIC.search(tok):
            if not ascii_only:
                result.append(tok)
            continue
        result.append(stem_en(tok))
    return result


def analyze_query(question: str) -> tuple[str, list[set[str]]]:
    """Return (expanded_text_for_embeddings, equivalence_groups_of_english_stems)."""
    _, en_aliases, _ = _load_aliases()
    groups: list[set[str]] = []
    extra_words: list[str] = []
    for tok in _TOKEN.findall(apply_phrases(normalize(question))):
        if tok in STOP_EN or tok in STOP_AR or len(tok) < 2:
            continue
        if _ARABIC.search(tok):
            english = expand_arabic(tok)
            if english:
                groups.append({stem_en(w) for w in english if w not in STOP_EN})
                extra_words.extend(english)
            else:
                groups.append({tok})
            continue
        words = [tok, *en_aliases.get(tok, "").split()]
        extra_words.extend(words[1:])
        groups.append({stem_en(w) for w in words if w not in STOP_EN})

    unique: list[set[str]] = []
    seen: set[frozenset[str]] = set()
    for grp in groups:
        key = frozenset(grp)
        if grp and key not in seen:
            seen.add(key)
            unique.append(grp)
    expanded = question if not extra_words else f"{question} {' '.join(extra_words)}"
    return expanded, unique
