"""Named read-only dependencies for answering; no Vault proxy."""
from dataclasses import dataclass
from typing import Any, Callable
from .verification_context import VerificationContext


@dataclass(frozen=True)
class VerifiedAnswerContext:
    verification: VerificationContext
    recall_context: Callable[..., dict[str, Any]]
    answer_citation: Callable[[dict[str, Any], int, str], dict[str, Any]]
    has_answer_support: Callable[[dict[str, Any]], bool]


@dataclass(frozen=True)
class AnswerContext(VerifiedAnswerContext):
    relevance_score: Callable[[str, dict[str, Any]], int]
    weak_candidate_paths: Callable[[str, list[str] | None, int], list[str]]
    synthesize: Callable[[str, list[dict[str, Any]]], str]
    openai: Callable[[], Any] | None = None


@dataclass(frozen=True)
class AnswerEvidenceContext:
    read_page: Callable[[str], str]
    search_terms: Callable[[str], list[str]]
    clean_evidence: Callable[[str, str], str]
    clean_page: Callable[[str, str], str]
    sentences: Callable[[str], list[str]]
    is_qualifier: Callable[[str], bool]
    bound_evidence: Callable[[str], str]
