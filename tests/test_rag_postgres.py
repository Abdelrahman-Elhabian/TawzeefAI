from __future__ import annotations

import hashlib
import uuid

from app.db.models.knowledge import KnowledgeChunk, KnowledgeDocument
from app.rag.retrieve import retrieve_scoped


class FixedEmbedder:
    model_id = "hashed_bow_384"

    def embed_query(self, _text: str) -> list[float]:
        return [1.0, *([0.0] * 383)]


def test_hybrid_retrieval_fetches_lexical_only_uuid_chunks(postgres_session):
    doc_id = uuid.uuid4()
    document = KnowledgeDocument(
        id=doc_id,
        doc_key=f"test-policy-{doc_id}",
        title="Synthetic policy for retrieval test",
        doc_type="policy",
        audience="hr_internal",
        version=1,
        lifecycle="published",
        content_sha256=hashlib.sha256(b"synthetic policy").hexdigest(),
    )
    postgres_session.add(document)
    distractors = [
        KnowledgeChunk(
            document_id=doc_id,
            doc_type="policy",
            audience="hr_internal",
            doc_name="Synthetic policy for retrieval test",
            section=f"Unrelated section {index}",
            content=f"Unrelated filler content for vector ranking test {index}.",
            embedding=[1.0, *([0.0] * 383)],
        )
        for index in range(11)
    ]
    target = KnowledgeChunk(
        document_id=doc_id,
        doc_type="policy",
        audience="hr_internal",
        doc_name="Synthetic policy for retrieval test",
        section="Annual leave",
        content="Annual leave requests must be approved by a manager before time away.",
        embedding=[0.0, 1.0, *([0.0] * 382)],
    )
    postgres_session.add_all([*distractors, target])
    postgres_session.flush()

    hits = retrieve_scoped(
        postgres_session,
        "annual leave requests",
        audience="hr_internal",
        doc_types={"policy"},
        mode="hybrid",
        k=20,
        embedder=FixedEmbedder(),
    )

    assert any(hit.chunk_id == target.id for hit in hits)


def test_wrapped_paragraph_and_table():
    from app.rag.corpus import chunk_markdown

    chunks = chunk_markdown("# Travel\nA wrapped\nrule.\n\n| City | Rate |\n|---|---|\n| A | 10 |\n| B | 20 |",
                            doc_title="Expenses", max_chars=40)
    assert chunks[0].content == "A wrapped rule."
    assert all(c.content.startswith("| City | Rate |") for c in chunks[1:])
    assert chunks[-1].content.endswith("| B | 20 |")
