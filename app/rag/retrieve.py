"""Audience-scoped Hybrid RAG retriever (PostgreSQL 'simple' FTS top-10 + pgvector cosine top-10 -> RRF k=60 -> rerank).

Hard security rule: `audience` and `lifecycle == 'published'` are enforced in SQL BEFORE ranking.
A candidate can NEVER retrieve `hr_internal` policy docs or `interview_bank` rubrics, even if asking by exact name.
"""

from __future__ import annotations

import math
import uuid
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.ai.embeddings.provider import EmbeddingProvider, get_embedding_provider
from app.db.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.rag.text import analyze_query, stems

MODES = ("vector", "hybrid", "hybrid_filter", "hybrid_filter_rerank")
RRF_K = 60
TOP_LEXICAL = 10
TOP_VECTOR = 10
W_FLAT = 0.08
W_OWN = 0.22
W_TITLE = 0.30
W_DOC = 0.12
DOC_MIN = 0.34


@dataclass
class Hit:
    chunk_id: uuid.UUID
    doc_name: str
    doc_type: str
    audience: str
    section: str
    content: str
    version: int
    page: int | None
    score: float
    vector_score: float = 0.0
    lexical_rank: int | None = None
    coverage: float = 0.0
    stems: set[str] = field(default_factory=set)


def _weighted_share(groups: list[set[str]], present: set[str], idf_of) -> float:
    if not groups:
        return 0.0
    weights = [max((idf_of(s) for s in g), default=0.0) for g in groups]
    total = sum(weights)
    if total <= 0:
        return 0.0
    return sum(w for g, w in zip(groups, weights, strict=False) if g & present) / total


def retrieve_scoped(
    db: Session,
    query: str,
    *,
    audience: str,
    doc_types: set[str] | None = None,
    job_id: str | None = None,
    mode: str = "hybrid_filter_rerank",
    k: int = 3,
    embedder: EmbeddingProvider | None = None,
) -> list[Hit]:
    """Retrieve published chunks strictly scoped to `audience` (and optional `doc_types`/`job_id`)."""
    if audience not in ("candidate_public", "hr_internal", "interview_bank"):
        raise ValueError(f"invalid audience: {audience}")
    if mode not in MODES:
        raise ValueError(f"unknown retrieval mode: {mode}")

    emb = embedder or get_embedding_provider()
    expanded, groups = analyze_query(query)
    q_vec = emb.embed_query(expanded)

    base_stmt = (
        select(
            KnowledgeChunk,
            KnowledgeDocument.version.label("doc_version"),
            (1.0 - KnowledgeChunk.embedding.cosine_distance(q_vec)).label("cos_sim"),
        )
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeChunk.audience == audience,
            KnowledgeDocument.audience == audience,
            KnowledgeDocument.lifecycle == "published",
        )
    )
    if doc_types:
        base_stmt = base_stmt.where(KnowledgeChunk.doc_type.in_(sorted(doc_types)))
    if job_id:
        base_stmt = base_stmt.where(KnowledgeChunk.job_id == job_id)

    vec_rows = db.execute(base_stmt.order_by(KnowledgeChunk.embedding.cosine_distance(q_vec).asc()).limit(TOP_VECTOR)).all()

    # PostgreSQL 'simple' FTS query over expanded terms (top 10)
    q_terms = list(dict.fromkeys(s for g in groups for s in sorted(g)))
    clean_terms = [t.replace("'", "") for t in q_terms if t.isalnum()]
    lex_rows = []
    if clean_terms and mode != "vector":
        tsq = func.to_tsquery("simple", " | ".join(clean_terms))
        lex_stmt = (
            select(KnowledgeChunk.id, func.ts_rank_cd(KnowledgeChunk.content_tsv, tsq).label("rank"))
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(
                KnowledgeChunk.audience == audience,
                KnowledgeDocument.audience == audience,
                KnowledgeDocument.lifecycle == "published",
                KnowledgeChunk.content_tsv.op("@@")(tsq),
            )
        )
        if doc_types:
            lex_stmt = lex_stmt.where(KnowledgeChunk.doc_type.in_(sorted(doc_types)))
        if job_id:
            lex_stmt = lex_stmt.where(KnowledgeChunk.job_id == job_id)
        lex_rows = db.execute(lex_stmt.order_by(func.ts_rank_cd(KnowledgeChunk.content_tsv, tsq).desc()).limit(TOP_LEXICAL)).all()

    # Fetch any lexical-only chunks missed by vector top-10
    chunks_by_id: dict[uuid.UUID, tuple[KnowledgeChunk, int, float]] = {
        row[0].id: (row[0], int(row[1]), float(row[2] or 0.0)) for row in vec_rows
    }
    missing_ids = [r[0] for r in lex_rows if r[0] not in chunks_by_id]
    if missing_ids:
        extra_rows = db.execute(
            select(KnowledgeChunk, KnowledgeDocument.version, (1.0 - KnowledgeChunk.embedding.cosine_distance(q_vec)))
            .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
            .where(
                KnowledgeChunk.id.in_(missing_ids),
                KnowledgeChunk.audience == audience,
                KnowledgeDocument.audience == audience,
                KnowledgeDocument.lifecycle == "published",
            )
        ).all()
        for row in extra_rows:
            chunks_by_id[row[0].id] = (row[0], int(row[1]), float(row[2] or 0.0))

    if not chunks_by_id:
        return []

    # RRF fusion (k=60)
    rrf: dict[uuid.UUID, float] = {}
    for rank, row in enumerate(vec_rows):
        cid = row[0].id
        rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)
    lex_rank_map: dict[uuid.UUID, int] = {}
    for rank, row in enumerate(lex_rows):
        cid = row[0]
        lex_rank_map[cid] = rank + 1
        rrf[cid] = rrf.get(cid, 0.0) + 1.0 / (RRF_K + rank + 1)

    # Corpus IDF across candidate pool for coverage & heading rerank
    chunk_items = list(chunks_by_id.values())
    n_docs = len(chunk_items)
    stems_map: dict[int, set[str]] = {}
    sec_stems_map: dict[int, set[str]] = {}
    df: dict[str, int] = {}
    doc_profiles: dict[str, set[str]] = {}

    for chunk, _, _ in chunk_items:
        cs = set(stems(f"{chunk.section} {chunk.content}", ascii_only=True))
        ss = set(stems(chunk.section, ascii_only=True))
        stems_map[chunk.id] = cs
        sec_stems_map[chunk.id] = ss
        for t in cs:
            df[t] = df.get(t, 0) + 1
        prof = doc_profiles.setdefault(chunk.doc_name, set())
        prof |= set(stems(f"{chunk.doc_name} {chunk.section}", ascii_only=True))

    def idf_of(term: str) -> float:
        return math.log(1.0 + n_docs / (1.0 + df.get(term, 0)))

    doc_scores = (
        {d: _weighted_share(groups, prof, idf_of) for d, prof in doc_profiles.items()}
        if mode == "hybrid_filter_rerank"
        else {}
    )
    if doc_scores and max(doc_scores.values()) < DOC_MIN:
        doc_scores = {}

    hits: list[Hit] = []
    for chunk, doc_ver, cos_sim in chunk_items:
        cs = stems_map[chunk.id]
        ss = sec_stems_map[chunk.id]
        cov = (sum(1 for g in groups if g & cs) / len(groups)) if groups else 0.0
        own_cov = _weighted_share(groups, cs, idf_of)
        title_cov = _weighted_share(groups, ss, idf_of)
        if mode == "vector":
            final = cos_sim
        elif mode == "hybrid_filter_rerank":
            final = rrf.get(chunk.id, 0.0) + W_FLAT * cov + W_OWN * own_cov + W_TITLE * title_cov + W_DOC * doc_scores.get(chunk.doc_name, 0.0)
        else:
            final = rrf.get(chunk.id, 0.0)
        hits.append(
            Hit(
                chunk_id=chunk.id,
                doc_name=chunk.doc_name,
                doc_type=chunk.doc_type,
                audience=chunk.audience,
                section=chunk.section,
                content=chunk.content,
                version=doc_ver,
                page=chunk.page,
                score=final,
                vector_score=cos_sim,
                lexical_rank=lex_rank_map.get(chunk.id),
                coverage=cov,
                stems=cs,
            )
        )
    hits.sort(key=lambda h: (-h.score, h.chunk_id))
    return hits[:k]


def collection_term_stats(db: Session, *, audience: str, doc_types: set[str] | None = None, job_id: str | None = None) -> tuple[set[str], dict[str, int]]:
    """Compute stem vocabulary and document frequency strictly within the caller's authorized audience."""
    stmt = (
        select(KnowledgeChunk.section, KnowledgeChunk.content)
        .join(KnowledgeDocument, KnowledgeDocument.id == KnowledgeChunk.document_id)
        .where(
            KnowledgeChunk.audience == audience,
            KnowledgeDocument.audience == audience,
            KnowledgeDocument.lifecycle == "published",
        )
    )
    if doc_types:
        stmt = stmt.where(KnowledgeChunk.doc_type.in_(sorted(doc_types)))
    if job_id:
        stmt = stmt.where(KnowledgeChunk.job_id == job_id)
    rows = db.execute(stmt).all()
    df: dict[str, int] = {}
    vocab: set[str] = set()
    for sec, content in rows:
        cs = set(stems(f"{sec} {content}", ascii_only=True))
        vocab |= cs
        for t in cs:
            df[t] = df.get(t, 0) + 1
    return vocab, df
