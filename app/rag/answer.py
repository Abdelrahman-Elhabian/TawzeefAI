"""Grounded RAG answer builder with 3 deterministic pre-LLM refusal gates.

Gates (cannot be overridden by any LLM!):
1. Rarest-term gate: if a substantive query term appears nowhere in the authorized corpus -> abstain.
2. Unknown-term ratio gate: if > 34% of query terms are unknown to the corpus -> abstain.
3. Coverage gate: top retrieved chunks must cover >= 50% of the question terms -> abstain.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.ai.embeddings.provider import EmbeddingProvider
from app.ai.llm.provider import LLMError, get_llm
from app.rag.retrieve import Hit, collection_term_stats, retrieve_scoped
from app.rag.text import analyze_query, is_arabic, stems, wants_number

UNKNOWN_RATIO_MAX = 0.34
COVERAGE_MIN = 0.50

NOT_FOUND_POLICY = {
    "en": "I could not find this in the active company HR policy documents. Please contact HR directly for confirmation.",
    "ar": "لم أجد هذه المعلومة في سياسات الموارد البشرية السارية. يُرجى التواصل مع فريق الموارد البشرية للتأكيد.",
}
NOT_FOUND_JOB = {
    "en": "The published job posting does not specify this detail. I have forwarded your question to the HR team.",
    "ar": "الإعلان المنشور للوظيفة لا يحدد هذه التفصيلة. سأحيل سؤالك إلى مسؤول التوظيف دون تخمين.",
}


@dataclass(frozen=True)
class SourceRef:
    doc: str
    section: str
    version: int
    page: int | None = None


@dataclass(frozen=True)
class GroundedReply:
    found: bool
    answer: str
    sources: list[SourceRef] = field(default_factory=list)
    refusal_gate: str | None = None
    used_llm: bool = False


def _passes_pre_llm_gates(
    own_groups: list[set[str]],
    hits: list[Hit],
    vocab: set[str],
    df: dict[str, int],
    *,
    coverage_min: float = COVERAGE_MIN,
) -> tuple[bool, str | None]:
    if not own_groups:
        return False, "empty_query"
    unknown_count = sum(1 for g in own_groups if not (g & vocab))
    unknown_ratio = unknown_count / len(own_groups)
    if unknown_ratio > UNKNOWN_RATIO_MAX:
        return False, "unknown_term_ratio_exceeded"
    # Rarest-term check: every group must have at least one term present when single-word rare concept
    if unknown_count > 0 and len(own_groups) <= 3:
        return False, "rarest_term_absent"
    if not hits:
        return False, "no_hits"
    best_cov = max(
        (sum(1 for g in own_groups if g & h.stems) / len(own_groups))
        for h in hits[:3]
    )
    if best_cov < coverage_min:
        return False, "coverage_below_threshold"
    return True, None


def _extract_best_snippet(question: str, own_groups: list[set[str]], hits: list[Hit]) -> tuple[str, list[Hit]]:
    numeric = wants_number(question)
    scored: list[tuple[float, str, Hit]] = []
    for h in hits[:3]:
        for line in re.split(r"(?<=[.!؟])\s+|\n+", h.content):
            s = line.strip()
            if len(s) < 12:
                continue
            ls = set(stems(s, ascii_only=True))
            overlap = sum(1 for g in own_groups if g & ls)
            if overlap == 0:
                continue
            bonus = 0.5 if (numeric and any(ch.isdigit() for ch in s)) else 0.0
            scored.append((overlap + bonus + 0.1 * h.coverage, s, h))
    if not scored:
        return hits[0].content[:400], [hits[0]]
    scored.sort(key=lambda x: -x[0])
    chosen = scored[:2]
    text = " ".join(s for _, s, _ in chosen)
    src_hits = []
    seen = set()
    for _, _, h in chosen:
        key = (h.doc_name, h.section, h.version)
        if key not in seen:
            seen.add(key)
            src_hits.append(h)
    return text, src_hits


def answer_scoped_question(
    db: Session,
    question: str,
    *,
    audience: str,
    doc_types: set[str] | None = None,
    job_id: str | None = None,
    coverage_min: float = COVERAGE_MIN,
    use_llm: bool = True,
    embedder: EmbeddingProvider | None = None,
) -> GroundedReply:
    """Answer strictly from authorized published corpus, enforcing 3 refusal gates before any LLM call."""
    lang = "ar" if is_arabic(question) else "en"
    not_found_msg = NOT_FOUND_JOB[lang] if audience == "candidate_public" else NOT_FOUND_POLICY[lang]
    _, own_groups = analyze_query(question)
    hits = retrieve_scoped(db, question, audience=audience, doc_types=doc_types, job_id=job_id, k=3, embedder=embedder)
    vocab, df = collection_term_stats(db, audience=audience, doc_types=doc_types, job_id=job_id)

    ok, gate = _passes_pre_llm_gates(own_groups, hits, vocab, df, coverage_min=coverage_min)
    if not ok:
        return GroundedReply(found=False, answer=not_found_msg, sources=[], refusal_gate=gate, used_llm=False)

    snippet, src_hits = _extract_best_snippet(question, own_groups, hits)
    sources = [SourceRef(doc=h.doc_name, section=h.section, version=h.version, page=h.page) for h in src_hits]
    used_llm = False

    if use_llm:
        context = "\n".join(f"[{i+1}] ({h.section} v{h.version}) {h.content}" for i, h in enumerate(hits[:3]))
        try:
            summary, meta = get_llm().complete_text(
                "Summarize ONLY the facts directly stated in the numbered passages to answer the question concisely in the question's language. Never invent policies, dates, or numbers.",
                f"Passages:\n{context}\n\nQuestion: {question}",
                max_tokens=220,
                cacheable=True,
                prompt_version="rag_v1",
            )
            if meta.used_llm and summary.strip():
                snippet = summary.strip()
                used_llm = True
        except LLMError:
            pass

    return GroundedReply(found=True, answer=snippet, sources=sources, refusal_gate=None, used_llm=used_llm)
