"""Audience-scoped Hybrid RAG package."""

from app.rag.answer import GroundedReply, SourceRef, answer_scoped_question
from app.rag.corpus import RawChunk, chunk_markdown, index_all_knowledge
from app.rag.retrieve import Hit, collection_term_stats, retrieve_scoped
from app.rag.text import analyze_query, is_arabic, normalize, stems

__all__ = [
    "GroundedReply",
    "Hit",
    "RawChunk",
    "SourceRef",
    "analyze_query",
    "answer_scoped_question",
    "chunk_markdown",
    "collection_term_stats",
    "index_all_knowledge",
    "is_arabic",
    "normalize",
    "retrieve_scoped",
    "stems",
]
