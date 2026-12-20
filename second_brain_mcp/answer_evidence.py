"""Source passage selection with explicit readers and pure text operations."""
from typing import Any, Callable
from .answer_service_context import AnswerEvidenceContext


def has_answer_support(item: dict[str, Any]) -> bool:
    return "lexical" in set(item.get("rank_signals", []))


def relevance_score(query: str, citation: dict[str, Any], search_terms: Callable[[str], list[str]]) -> int:
    haystack = f"{citation.get('title', '')} {citation.get('evidence', '')}".lower()
    return sum(1 for term in search_terms(query) if term in haystack)


class AnswerEvidenceService:
    def __init__(self, context: AnswerEvidenceContext):
        self.context = context

    def citation(self, item: dict[str, Any], rank: int, query: str, *,
                 page_text: str | None = None,
                 page_evidence: Callable[[str, str, str, str], str] | None = None) -> dict[str, Any]:
        title = str(item.get("title", ""))
        fallback = self.context.clean_evidence(str(item.get("snippet", "")), title)
        if page_text is None:
            snippet = (page_evidence or self.page_evidence)(item["path"], title, query, fallback)
        else:
            snippet = self.text_evidence(page_text, title, query, "")
        return {
            "path": item["path"], "title": item["title"], "rank": rank,
            "snippet": snippet, "evidence": snippet,
            "rank_signals": item.get("rank_signals", []), "score": item.get("score", 0.0),
        }

    def page_evidence(self, path: str, title: str, query: str, fallback: str) -> str:
        try:
            page_text = self.context.read_page(path)
        except (OSError, ValueError):
            return fallback
        return self.text_evidence(page_text, title, query, fallback)

    def text_evidence(self, page_text, title, query, fallback):
        page_evidence = self.context.clean_page(page_text, title)
        sentences = self.context.sentences(page_evidence)
        query_terms = set(self.context.search_terms(query))
        if not sentences or not query_terms:
            return fallback

        scored = [
            (sum(1 for term in query_terms if term in sentence.lower()), index)
            for index, sentence in enumerate(sentences)
        ]
        best_score, best_index = max(scored, key=lambda item: (item[0], -item[1]))
        if best_score <= 0:
            return fallback

        selected = []
        previous_sentence = sentences[best_index - 1] if best_index > 0 else ""
        next_sentence = sentences[best_index + 1] if best_index + 1 < len(sentences) else ""
        if previous_sentence and self.context.is_qualifier(previous_sentence):
            selected.append(previous_sentence)
        selected.append(sentences[best_index])
        if next_sentence and self.context.is_qualifier(next_sentence):
            selected.append(next_sentence)
        elif len(selected) == 1:
            if next_sentence:
                selected.append(next_sentence)
            elif previous_sentence:
                selected.insert(0, previous_sentence)
        return self.context.bound_evidence(" ".join(selected))
