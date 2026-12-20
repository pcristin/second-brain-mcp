"""Provider authorization, client acquisition and embedding-call execution."""
from dataclasses import dataclass
import inspect
import os
from typing import Any, Callable
from .embeddings import OpenAIHttpClient
from .embedding_retry import classify_failure
from .vault_support import LOCAL_EMBEDDING_MODEL


@dataclass(frozen=True)
class ProviderContext:
    enabled: bool
    configured_client: Any
    model: Callable[[], str]
    dimensions: Callable[[], int]
    schedule: Callable[..., Any]
    require_provider: Callable[[], None] | None = None
    client: Callable[[], Any] | None = None
    retry: Callable[..., list[float]] | None = None


@dataclass(frozen=True)
class ProviderService:
    context: ProviderContext

    def require(self) -> None:
        if not self.context.enabled:
            raise ValueError("OpenAI tools are disabled; start server with --enable-openai")
        if self.context.configured_client is None and not os.environ.get("OPENAI_API_KEY"):
            raise ValueError("OPENAI_API_KEY is required for OpenAI-backed tools")


    def client(self) -> Any:
        if self.context.configured_client is not None:
            return self.context.configured_client
        return OpenAIHttpClient(os.environ.get("OPENAI_API_KEY", ""))


    def embed_text_with_retry(self, client: Any, text: str, model: str, dimensions: int) -> list[float]:
        last_exc = None
        for _attempt in range(2):
            try:
                return client.embed_text(text, model, dimensions)
            except Exception as exc:
                last_exc = exc
                failure = classify_failure(exc)
                if failure.code != "unknown":
                    break
        assert last_exc is not None
        raise last_exc


    def embed_text(self, client: Any | None, text: str, model: str, dimensions: int) -> list[float]:
        if model == LOCAL_EMBEDDING_MODEL:
            raise ValueError("local embedding backend has been removed; use OpenAI embeddings")
        return (self.context.retry or self.embed_text_with_retry)(client, text, model, dimensions)


    @staticmethod
    def failure_record(chunk_id: str, rel_path: str, heading: str, exc: Exception) -> dict[str, Any]:
        return {
            "chunk_id": chunk_id,
            "path": rel_path,
            "heading": heading,
            "error": f"embedding failure: {type(exc).__name__}",
            "failure_code": classify_failure(exc).code,
            "retryable": classify_failure(exc).retryable,
            "retry_after_seconds": classify_failure(exc).retry_after_seconds,
        }


    def embed_query(
        self,
        query: str,
        timeout_seconds: float,
    ) -> list[float]:
        (self.context.require_provider or self.require)()
        client = (self.context.client or self.client)()
        embed = getattr(client, "embed_text")
        parameters = inspect.signature(embed).parameters

        def invoke_with_budget(remaining_seconds: float) -> list[float]:
            arguments = (
                query,
                self.context.model(),
                self.context.dimensions(),
            )
            if "timeout_seconds" in parameters:
                return embed(*arguments, timeout_seconds=remaining_seconds)
            return embed(*arguments)

        return self.context.schedule(
            invoke_with_budget,
            timeout_seconds=timeout_seconds,
            diagnostic_kind="embedding",
        )
