"""Live seeded retrieval. Fixtures are used only for questions and post-answer scoring."""
import json
from pathlib import Path

from sqlalchemy import select

from app.ai.embeddings.provider import get_embedding_provider
from app.db.models.knowledge import KnowledgeChunk
from app.db.session import SessionLocal
from app.rag.answer import answer_scoped_question

DATA = Path(__file__).parent / "data"


def normalize(value):
    return " ".join(value.casefold().split())


def score(case, reply):
    positive = case["answerable"]
    doc = (case.get("expected_doc") or case.get("doc") or "").removesuffix(".md")
    sections = case.get("sections") or [case.get("expected_section") or ""]
    facts = case.get("facts") or case.get("key_facts") or []
    missing = [fact for fact in facts if normalize(fact) not in normalize(reply.answer)]
    cited = any(s.doc == doc and any(any(h == normalize(t) or h.startswith(normalize(t) + " (") for h in normalize(s.section).split(" > ")) for t in sections)
                for s in reply.sources)
    passed = reply.found and cited and not missing if positive else not reply.found and not reply.sources
    return dict(id=case["id"], question=case["question"], expected=doc, sections=sections, facts=facts,
                answerable=positive, answer=reply.answer, gate=reply.refusal_gate, cited=cited,
                sources=[vars(s) for s in reply.sources], missing=missing, passed=passed)


def run():
    embedder = get_embedding_provider()
    result = {"model": embedder.model_id}
    with SessionLocal() as db:
        if not db.scalar(select(KnowledgeChunk.id).where(
            KnowledgeChunk.audience == "hr_internal", KnowledgeChunk.doc_type == "policy",
            KnowledgeChunk.embedding_model == embedder.model_id).limit(1)):
            raise RuntimeError("Seed policy documents with the configured embedding model first")
        for name in ("policy_questions", "policy_paraphrases"):
            cases = json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))
            if isinstance(cases, dict):
                cases = cases["questions"]
            rows = [score(case, answer_scoped_question(
                db, case["question"], audience="hr_internal", doc_types={"policy"}, use_llm=False, embedder=embedder
            )) for case in cases]
            positives = [r for r in rows if r["answerable"]]
            negatives = [r for r in rows if not r["answerable"]]
            result[name] = dict(total=len(rows), passed=sum(r["passed"] for r in rows),
                                unsupported=len(negatives), refused=sum(r["passed"] for r in negatives),
                                cited=sum(r["cited"] for r in positives),
                                fact_cases=sum(bool(r["facts"]) for r in positives),
                                all_facts=sum(bool(r["facts"]) and not r["missing"] and not r["gate"] for r in positives),
                                cases=rows)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0
