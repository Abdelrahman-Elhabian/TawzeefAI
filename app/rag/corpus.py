"""Heading-path-preserving paragraph/table chunker (max 700 chars) and audience-tagged corpus loader."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.ai.embeddings.provider import EmbeddingProvider, get_embedding_provider
from app.db.models.knowledge import KnowledgeChunk, KnowledgeDocument

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MAX_CHUNK_CHARS = 700


@dataclass(frozen=True)
class RawChunk:
    section: str
    content: str
    page: int | None = None


def chunk_markdown(text: str, *, doc_title: str, max_chars: int = MAX_CHUNK_CHARS) -> list[RawChunk]:
    """Chunk markdown by paragraph/table block while preserving heading path, never splitting mid-sentence."""
    heading_stack: list[tuple[int, str]] = [(0, doc_title)]
    blocks: list[tuple[str, str]] = []
    buffer: list[str] = []

    def current_path() -> str:
        return " > ".join(title for _, title in heading_stack if title)

    def flush() -> None:
        if buffer:
            separator = "\n" if any(line.startswith(("|", "- ")) for line in buffer) else " "
            joined = separator.join(line.strip() for line in buffer).strip()
            if joined:
                blocks.append((current_path(), joined))
            buffer.clear()

    editorial = False
    for line in text.splitlines():
        editorial = line.startswith("> Fictional demo employer.") or (editorial and line.startswith(">"))
        if editorial:
            continue
        hm = re.match(r"^(#{1,4})\s+(.+?)\s*$", line)
        if hm:
            flush()
            level = len(hm.group(1))
            title = hm.group(2).strip()
            heading_stack = [(lvl, t) for lvl, t in heading_stack if lvl < level]
            heading_stack.append((level, title))
            continue
        if not line.strip():
            flush()
            continue
        buffer.append(line.rstrip())
    flush()

    chunks: list[RawChunk] = []
    for section, block in blocks:
        if len(block) <= max_chars:
            chunks.append(RawChunk(section=section, content=block))
            continue
        # Split oversized block on sentence or table-row boundaries
        pieces = block.splitlines() if "|" in block else re.split(r"(?<=[.!?؟])\s+", block)
        acc = ""
        for piece in pieces:
            candidate = f"{acc}\n{piece}".strip() if "|" in block else f"{acc} {piece}".strip()
            if acc and len(candidate) > max_chars:
                chunks.append(RawChunk(section=section, content=acc))
                header = block.splitlines()[:2]
                acc = "\n".join([*header, piece.strip()]) if block.startswith("|") else piece.strip()
            else:
                acc = candidate
        if acc:
            chunks.append(RawChunk(section=section, content=acc))
    return chunks


def _upsert_document_chunks(
    db: Session,
    *,
    doc_key: str,
    title: str,
    doc_type: str,
    audience: str,
    job_id: str | None,
    raw_text: str,
    chunks: list[RawChunk],
    embedder: EmbeddingProvider,
    version: int = 1,
    lifecycle: str = "published",
) -> int:
    digest = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    doc = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.doc_key == doc_key))
    if doc is None:
        doc = KnowledgeDocument(
            doc_key=doc_key,
            title=title,
            doc_type=doc_type,
            audience=audience,
            job_id=job_id,
            version=version,
            lifecycle=lifecycle,
            content_sha256=digest,
        )
        db.add(doc)
        db.flush()
    else:
        doc.title = title
        doc.doc_type = doc_type
        doc.audience = audience
        doc.job_id = job_id
        doc.version = version
        doc.lifecycle = lifecycle
        doc.content_sha256 = digest
        db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))

    vectors = embedder.embed_passages([f"{c.section}\n{c.content}" for c in chunks]) if chunks else []
    for chunk, vec in zip(chunks, vectors, strict=False):
        db.add(
            KnowledgeChunk(
                document_id=doc.id,
                doc_type=doc_type,
                audience=audience,
                doc_name=title,
                job_id=job_id,
                version=version,
                page=chunk.page,
                section=chunk.section[:512],
                content=chunk.content,
                embedding=vec,
                embedding_model=embedder.model_id,
            )
        )
    db.flush()
    return len(chunks)


def index_all_knowledge(db: Session, *, embedder: EmbeddingProvider | None = None) -> dict[str, int]:
    """Index 12 internal HR policy docs (hr_internal) + pilot public job descriptions & FAQs (candidate_public)."""
    emb = embedder or get_embedding_provider()
    counts = {"policy_docs": 0, "policy_chunks": 0, "public_docs": 0, "public_chunks": 0}

    policy_dir = PROJECT_ROOT / "data" / "knowledge" / "policy"
    for path in sorted(policy_dir.glob("*.md")):
        raw = path.read_text(encoding="utf-8")
        title = path.stem
        chunks = chunk_markdown(raw, doc_title=title)
        n = _upsert_document_chunks(
            db,
            doc_key=f"policy:{path.stem}",
            title=title,
            doc_type="policy",
            audience="hr_internal",
            job_id=None,
            raw_text=raw,
            chunks=chunks,
            embedder=emb,
        )
        counts["policy_docs"] += 1
        counts["policy_chunks"] += n

    # Pilot jobs ONLY (active public job descriptions & FAQs -> candidate_public)
    pilot_dir = PROJECT_ROOT / "data" / "pilot_jobs"
    for job_dir in sorted(p for p in pilot_dir.iterdir() if p.is_dir()):
        spec_path = job_dir / "spec.json"
        if not spec_path.is_file():
            continue
        spec = json.loads(spec_path.read_text(encoding="utf-8"))
        job_id = spec["job_id"]
        jd_text = (
            f"# {spec['title']} ({spec.get('title_ar', '')})\n\n"
            f"{spec.get('description_text', '')}\n\n"
            f"## Requirements\n"
            + "\n".join(f"- {s['skill']} ({'mandatory' if s.get('mandatory') else 'preferred'})" for s in spec.get("must_have", []))
            + "\n\n## Responsibilities\n"
            + "\n".join(f"- {r}" for r in spec.get("responsibilities", []))
        )
        jd_chunks = chunk_markdown(jd_text, doc_title=f"job:{job_id}")
        n = _upsert_document_chunks(
            db,
            doc_key=f"job_desc:{job_id}",
            title=spec["title"],
            doc_type="job_description",
            audience="candidate_public",
            job_id=job_id,
            raw_text=jd_text,
            chunks=jd_chunks,
            embedder=emb,
        )
        counts["public_docs"] += 1
        counts["public_chunks"] += n

        faq_path = job_dir / "public_faq.json"
        if faq_path.is_file():
            faqs = json.loads(faq_path.read_text(encoding="utf-8"))
            faq_chunks = [
                RawChunk(
                    section=f"{spec['title']} > FAQ > {item.get('topic', item.get('id', 'faq'))}",
                    content=f"Q: {item['question_en']}\nس: {item['question_ar']}\nA: {item['answer_en']}\nج: {item['answer_ar']}",
                )
                for item in faqs
            ]
            n2 = _upsert_document_chunks(
                db,
                doc_key=f"public_faq:{job_id}",
                title=f"{spec['title']} Public FAQ",
                doc_type="public_faq",
                audience="candidate_public",
                job_id=job_id,
                raw_text=json.dumps(faqs, ensure_ascii=False),
                chunks=faq_chunks,
                embedder=emb,
            )
            counts["public_docs"] += 1
            counts["public_chunks"] += n2

    db.commit()
    return counts
