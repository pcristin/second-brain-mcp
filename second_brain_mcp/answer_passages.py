"""Choose a complete passage for Jev to check against the original sources."""

from time import monotonic

from . import local_reranker
from .answer_context import clean_answer_page_text, evidence_sentences, is_answer_qualifier_sentence
from .retrieval import search_terms
from .triage_evidence import sensitive_text


def _options(text, title, query):
    sentences = evidence_sentences(clean_answer_page_text(text, title))
    terms = search_terms(query)
    ranked = sorted(
        range(len(sentences)),
        key=lambda i: -sum(term in sentences[i].lower() for term in terms),
    )
    options = []
    for i in ranked:
        start = i - 1 if i and is_answer_qualifier_sentence(sentences[i - 1]) else i
        following = i + 1 < len(sentences) and is_answer_qualifier_sentence(sentences[i + 1])
        quote = " ".join(sentences[start:i + 1 + int(following)])
        if quote and quote not in options:
            options.append(quote)
            if len(options) == 10:
                break
    return [{"path": str(i), "snippet": q, "title": title} for i, q in enumerate(options)]


class AnswerPassages:
    """Share one bounded local inference budget across both verification attempts."""

    def __init__(self, query):
        self.query = query
        self.enabled = bool(local_reranker.directory()) and not sensitive_text(query)
        self.remaining = 0.8
        self.cache = {}

    def choose(self, citation, document):
        if (not self.enabled or citation["rank"] > 2 or not citation["evidence"]
                or len(document["text"]) < 600):
            return citation
        key = (document["path"], document["sha256"])
        if key not in self.cache and self.remaining > 0:
            self.cache[key] = self._select(document["text"], citation["title"])
        quote = self.cache.get(key)
        return {**citation, "evidence": quote, "snippet": quote} if quote else citation

    def _select(self, text, title):
        items = _options(text, title, self.query)
        if len(items) < 2:
            return None
        started = monotonic()
        result = local_reranker.score(self.query, items, timeout_seconds=self.remaining)
        self.remaining -= monotonic() - started
        if result.status != "succeeded" or set(result.scores) != {i["path"] for i in items}:
            return None
        quote = max(items, key=lambda i: result.scores[i["path"]])["snippet"]
        # Never turn a cut-off qualifier into a different proposed answer.
        return quote if len(quote) <= 360 else None
