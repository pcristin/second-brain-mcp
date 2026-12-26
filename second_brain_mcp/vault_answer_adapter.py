"""Vault compatibility hooks composing read-only answer services."""
from typing import Any
from . import answer_context as answer_helpers
from .answer_service import AnswerService
from .answer_service_context import AnswerContext, AnswerEvidenceContext
from .answer_evidence import AnswerEvidenceService, has_answer_support, relevance_score


def answer_service(vault):
    return AnswerService(AnswerContext(
        verification=vault.verification, recall_context=vault.recall_context,
        answer_citation=vault._answer_citation, has_answer_support=vault._has_answer_support,
        relevance_score=vault._answer_relevance_score, weak_candidate_paths=vault._weak_answer_candidate_paths,
        synthesize=vault._synthesize_answer_from_citations,
        openai=vault._openai if vault.openai_enabled else None))


def evidence_service(vault):
    return AnswerEvidenceService(AnswerEvidenceContext(
        read_page=vault.read_page, search_terms=vault._search_terms,
        clean_evidence=vault._clean_answer_evidence, clean_page=vault._clean_answer_page_text,
        sentences=vault._evidence_sentences, is_qualifier=vault._is_answer_qualifier_sentence,
        bound_evidence=vault._bound_answer_evidence))


def verify_answer(self, query, evidence_paths, claims=None, as_of="", *, complete_answer=False):
    if complete_answer:
        from .complete_answer import verify_complete
        return verify_complete(answer_service(self).context, query, evidence_paths, claims, as_of)
    from .read_verification import verify
    return verify(self.verification, query=query, evidence_paths=evidence_paths, claims=claims, as_of=as_of)


def answer_context(
    self,
    query: str,
    page_types: list[str] | None = None,
    limit: int = 5,
    *, as_of=None, category=None, tags=None, tag_match="and", scope=None, project=None,
) -> dict[str, Any]:
    from .taxonomy_filters import TaxonomyFilter
    selected = TaxonomyFilter.parse(category, tags, tag_match)
    service=answer_service(self)
    constraints = {k: v for k, v in (("scope", scope), ("project", project)) if v is not None}
    if constraints:
        from dataclasses import replace
        from functools import partial
        # Keep expanded and weak fallback queries inside the requested domain.
        service=AnswerService(replace(service.context,
            recall_context=partial(service.context.recall_context, **constraints),
            weak_candidate_paths=lambda *_: []))
    result=service.answer_context(query, page_types, limit, as_of=as_of, project=project, **selected.kwargs)
    if constraints and result.get("local_review"):
        result["local_review"]["arguments"].update(constraints)
    return result


def _has_answer_support(item: dict[str, Any]) -> bool:
    return has_answer_support(item)


def _answer_citation(self, item: dict[str, Any], rank: int, query: str, *, page_text=None) -> dict[str, Any]:
    if page_text is not None:
        return evidence_service(self).citation(item, rank, query, page_text=page_text)
    return evidence_service(self).citation(item, rank, query, page_evidence=self._answer_page_evidence)


def _answer_relevance_score(cls, query: str, citation: dict[str, Any]) -> int:
    return relevance_score(query, citation, cls._search_terms)


def _answer_page_evidence(self, path: str, title: str, query: str, fallback: str) -> str:
    return evidence_service(self).page_evidence(path, title, query, fallback)


def _is_answer_qualifier_sentence(sentence: str) -> bool:
    return answer_helpers.is_answer_qualifier_sentence(sentence)


def _clean_answer_page_text(cls, page_text: str, title: str) -> str:
    return answer_helpers.clean_answer_page_text(page_text, title)


def _clean_answer_evidence(snippet: str, title: str) -> str:
    return answer_helpers.clean_answer_evidence(snippet, title)


def _bound_answer_evidence(evidence: str) -> str:
    return answer_helpers.bound_answer_evidence(evidence)


def _weak_answer_candidate_paths(
    self,
    query: str,
    page_types: list[str] | None,
    limit: int,
) -> list[str]:
    return answer_service(self).weak_candidate_paths(query, page_types, limit)


def _synthesize_answer_from_citations(cls, query: str, citations: list[dict[str, Any]]) -> str:
    return answer_helpers.synthesize_answer_from_citations(query, citations, search_terms=cls._search_terms)


def _evidence_sentences(evidence: str) -> list[str]:
    return answer_helpers.evidence_sentences(evidence)


def _is_answer_control_instruction_sentence(sentence: str) -> bool:
    return answer_helpers.is_answer_control_instruction_sentence(sentence)
