from pathlib import Path
import hashlib
import os
import sqlite3
import sys
import tempfile
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class FakeOpenAIClient:
    def __init__(self):
        self.embedding_calls = []

    def embed_text(self, text, model, dimensions):
        self.embedding_calls.append((text, model, dimensions))
        lower = text.lower()
        if "alpha" in lower:
            base = [1.0, 0.0, 0.0]
            return (base + [0.0] * dimensions)[:dimensions]
        if "beta" in lower:
            base = [0.0, 1.0, 0.0]
            return (base + [0.0] * dimensions)[:dimensions]
        base = [0.5, 0.5, 0.0]
        return (base + [0.0] * dimensions)[:dimensions]

    def draft_concepts(self, content):
        return {
            "concepts": [{"title": "Drafted Concept", "summary": "Generated draft"}],
            "facts": ["Generated fact"],
            "links": ["[[Wiki Index]]"],
        }

    def draft_memory(self, content, intent=""):
        return {
            "title": "Autonomous Alpha Memory",
            "page_type": "project",
            "status": "active",
            "confidence": "high",
            "summary": "Alpha summary",
            "body": "Alpha durable body.",
            "suggested_links": ["[[Wiki Index]]"],
            "decision_reason": "Project context should be durable.",
            "warnings": [],
        }


class RerankingOpenAIClient(FakeOpenAIClient):
    def __init__(self, scores_by_path):
        super().__init__()
        self.scores_by_path = scores_by_path
        self.rerank_calls = []

    def rerank_results(self, query, candidates, model):
        self.rerank_calls.append((query, candidates, model))
        return [
            {"path": candidate["path"], "score": self.scores_by_path.get(candidate["path"], 0.0)}
            for candidate in candidates
        ]


class MalformedRerankingOpenAIClient(FakeOpenAIClient):
    def rerank_results(self, query, candidates, model):
        return [{"path": candidates[0]["path"], "score": "not-a-number"}]


class IncompleteRerankingOpenAIClient(FakeOpenAIClient):
    def rerank_results(self, query, candidates, model):
        return [{"path": candidates[0]["path"], "score": 1.0}]


class FallbackRerankingOpenAIClient(FakeOpenAIClient):
    def __init__(self):
        super().__init__()
        self.rerank_models = []

    def rerank_results(self, query, candidates, model):
        self.rerank_models.append(model)
        if model == "gpt-5.4-mini":
            raise RuntimeError("primary reranker unavailable")
        return [
            {"path": candidate["path"], "score": 1.0 if candidate["path"].endswith("beta.md") else 0.0}
            for candidate in candidates
        ]


class FailingEmbeddingOpenAIClient(FakeOpenAIClient):
    def embed_text(self, text, model, dimensions):
        raise RuntimeError("embedding service unavailable")


class FailOnceEmbeddingOpenAIClient(FakeOpenAIClient):
    def __init__(self):
        super().__init__()
        self.failures_by_text = {}

    def embed_text(self, text, model, dimensions):
        if self.failures_by_text.get(text, 0) == 0:
            self.failures_by_text[text] = 1
            raise RuntimeError("temporary embedding outage")
        return super().embed_text(text, model, dimensions)


class FailingBetaEmbeddingOpenAIClient(FakeOpenAIClient):
    def embed_text(self, text, model, dimensions):
        if "Beta" in text:
            self.embedding_calls.append((text, model, dimensions))
            raise RuntimeError("permanent beta embedding failure with private details")
        return super().embed_text(text, model, dimensions)


class LengthCheckingOpenAIClient(FakeOpenAIClient):
    def __init__(self, max_length: int):
        super().__init__()
        self.max_length = max_length

    def embed_text(self, text, model, dimensions):
        if len(text) > self.max_length:
            raise RuntimeError(f"embedding input too long: {len(text)} > {self.max_length}")
        return super().embed_text(text, model, dimensions)


class TokenCheckingOpenAIClient(FakeOpenAIClient):
    def __init__(self, max_token_cost: int):
        super().__init__()
        self.max_token_cost = max_token_cost

    def embed_text(self, text, model, dimensions):
        token_cost = sum(2 if ord(char) > 127 else 1 for char in text)
        if token_cost > self.max_token_cost:
            raise RuntimeError(f"embedding input token cost too high: {token_cost} > {self.max_token_cost}")
        return super().embed_text(text, model, dimensions)


class LowConfidenceOpenAIClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        draft = super().draft_memory(content, intent=intent)
        draft["confidence"] = "low"
        draft["warnings"] = ["Needs later human review."]
        return draft


class FlakyOpenAIClient(FakeOpenAIClient):
    def __init__(self):
        super().__init__()
        self.memory_calls = 0
        self.memory_contents = []

    def draft_memory(self, content, intent=""):
        self.memory_calls += 1
        self.memory_contents.append(content)
        if self.memory_calls == 1:
            raise ValueError("malformed JSON")
        return super().draft_memory(content, intent=intent)


class SequentialOpenAIClient(FakeOpenAIClient):
    def __init__(self):
        super().__init__()
        self.memory_calls = 0

    def draft_memory(self, content, intent=""):
        self.memory_calls += 1
        draft = super().draft_memory(content, intent=intent)
        draft["body"] = f"Alpha durable body version {self.memory_calls}."
        return draft


class DifferentTitleOpenAIClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        draft = super().draft_memory(content, intent=intent)
        draft["title"] = "Autonomous Alpha Follow Up"
        draft["body"] = "Alpha durable body with follow-up detail."
        return draft


class EmptyDraftOpenAIClient(FakeOpenAIClient):
    def __init__(self):
        super().__init__()
        self.memory_calls = 0

    def draft_memory(self, content, intent=""):
        self.memory_calls += 1
        return {}


class MissingListFieldsOpenAIClient(FakeOpenAIClient):
    def __init__(self):
        super().__init__()
        self.memory_calls = 0

    def draft_memory(self, content, intent=""):
        self.memory_calls += 1
        draft = super().draft_memory(content, intent=intent)
        draft.pop("suggested_links")
        draft.pop("warnings")
        return draft


class MetadataVariantOpenAIClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        draft = super().draft_memory(content, intent=intent)
        draft["status"] = "completed"
        draft["confidence"] = 0.92
        return draft


class SensitiveShouldNotDraftOpenAIClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        raise AssertionError("sensitive captures must route before OpenAI drafting")


class ContradictoryOpenAIClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        draft = super().draft_memory(content, intent=intent)
        draft["title"] = "Alpha Deployment Target Update"
        draft["page_type"] = "decision"
        draft["summary"] = "Alpha deployment target changed."
        draft["body"] = "Alpha deployment target is staging."
        draft["decision_reason"] = "This appears to update the deployment target."
        return draft


class NegatedContradictoryOpenAIClient(FakeOpenAIClient):
    def draft_memory(self, content, intent=""):
        draft = super().draft_memory(content, intent=intent)
        draft["title"] = "Alpha Integration Transport"
        draft["page_type"] = "decision"
        draft["summary"] = "Alpha integration transport changed."
        draft["body"] = "Alpha integration does not use JSON."
        draft["decision_reason"] = "This appears to update the integration transport."
        return draft


class VaultTestCase(unittest.TestCase):
    def make_root(self) -> tuple[tempfile.TemporaryDirectory, Path]:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        root = Path(temp_dir.name) / "vault"
        (root / "wiki").mkdir(parents=True)
        (root / "wiki" / "index.md").write_text("# Wiki Index\n", encoding="utf-8")
        (root / "wiki" / "log.md").write_text("# Log\n", encoding="utf-8")
        return temp_dir, root

__all__ = [name for name in globals() if not name.startswith("__")]
