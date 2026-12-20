"""Bounded text chunking and stable chunk identity, independent of Vault."""
import contextlib
import re
from dataclasses import dataclass, field
from typing import Any, Callable
from .retrieval import clean_retrieval_chunk_text, build_retrieval_chunk
from .vault_support import MAX_RETRIEVAL_CHUNK_TEXT_CHARS, MAX_RETRIEVAL_CHUNK_ESTIMATED_TOKENS


try:
    import tiktoken  # type: ignore[import-not-found]
except Exception:
    # An unusable optional installation also falls back to the local estimator.
    tiktoken = None

# Fallback weight is one per character plus one for non-ASCII, non-whitespace.
_EXTRA_TOKEN = re.compile(r"[^\x00-\x7f\s]")


@dataclass(frozen=True)
class ChunkingContext:
    split_text: Callable[[str], list[str]] | None = None
    clean_text: Callable[[str], str] | None = None
    build_chunk: Callable[..., dict[str, Any]] | None = None
    within_bounds: Callable[[str], bool] | None = None
    estimate_tokens: Callable[[str], int] | None = None
    split_long_paragraph: Callable[[str], list[str]] | None = None


@dataclass(frozen=True)
class ChunkingService:
    context: ChunkingContext = field(default_factory=ChunkingContext)

    def append(
        self,
        chunks: list[dict[str, Any]],
        page: dict[str, Any],
        ordinal: int,
        heading: str,
        text: str,
        identity_counts: dict[tuple[str, str], int],
    ) -> int:
        for chunk_text in (self.context.split_text or self.split_text)(text):
            identity_key = (heading, (self.context.clean_text or self.clean_text)(chunk_text))
            identity_ordinal = identity_counts.get(identity_key, 0)
            identity_counts[identity_key] = identity_ordinal + 1
            chunks.append((self.context.build_chunk or self.build_chunk)(page, ordinal, heading, chunk_text, identity_ordinal))
            ordinal += 1
        return ordinal


    def split_text(self, text: str) -> list[str]:
        clean_text = (self.context.clean_text or self.clean_text)(text)
        if (self.context.within_bounds or self.within_bounds)(clean_text):
            return [clean_text]

        chunks: list[str] = []
        current = ""
        for paragraph in clean_text.split("\n\n"):
            paragraph = paragraph.strip()
            if not paragraph:
                continue
            if not (self.context.within_bounds or self.within_bounds)(paragraph):
                if current:
                    chunks.append(current)
                    current = ""
                chunks.extend((self.context.split_long_paragraph or self.split_long_paragraph)(paragraph))
                continue
            candidate = paragraph if not current else f"{current}\n\n{paragraph}"
            if (self.context.within_bounds or self.within_bounds)(candidate):
                current = candidate
            else:
                chunks.append(current)
                current = paragraph
        if current:
            chunks.append(current)
        return chunks


    def within_bounds(self, text: str) -> bool:
        return (
            len(text) <= MAX_RETRIEVAL_CHUNK_TEXT_CHARS
            and (self.context.estimate_tokens or self.estimate_tokens)(text) <= MAX_RETRIEVAL_CHUNK_ESTIMATED_TOKENS
        )


    @staticmethod
    def estimate_tokens(text: str) -> int:
        if tiktoken is not None:
            with contextlib.suppress(Exception):
                return len(tiktoken.get_encoding("cl100k_base").encode(text))
        if text.isascii():
            return len(text)
        return len(text) + len(_EXTRA_TOKEN.findall(text))

    def split_long_paragraph(self, paragraph: str) -> list[str]:
        chunks: list[str] = []
        current = ""
        for word in paragraph.split():
            if not (self.context.within_bounds or self.within_bounds)(word):
                if current:
                    chunks.append(current)
                    current = ""
                chunk = ""
                chunk_tokens = 0
                for char in word:
                    char_tokens = (self.context.estimate_tokens or self.estimate_tokens)(char)
                    if (
                        chunk
                        and (
                            len(chunk) + 1 > MAX_RETRIEVAL_CHUNK_TEXT_CHARS
                            or chunk_tokens + char_tokens > MAX_RETRIEVAL_CHUNK_ESTIMATED_TOKENS
                        )
                    ):
                        chunks.append(chunk)
                        chunk = ""
                        chunk_tokens = 0
                    chunk += char
                    chunk_tokens += char_tokens
                if chunk:
                    chunks.append(chunk)
                continue
            candidate = word if not current else f"{current} {word}"
            if (self.context.within_bounds or self.within_bounds)(candidate):
                current = candidate
                continue
            if current:
                chunks.append(current)
            current = word
        if current:
            chunks.append(current)
        return chunks


    @staticmethod
    def clean_text(text: str) -> str:
        return clean_retrieval_chunk_text(text)


    @staticmethod
    def build_chunk(
        page: dict[str, Any],
        ordinal: int,
        heading: str,
        text: str,
        identity_ordinal: int = 0,
    ) -> dict[str, Any]:
        return build_retrieval_chunk(page, ordinal, heading, text, identity_ordinal)
