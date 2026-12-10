"""The provider interface every adapter implements."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from factory.llm.types import LLMRequest, LLMResponse, ModelInfo


@runtime_checkable
class LLMProvider(Protocol):
    name: str

    async def complete(self, req: LLMRequest) -> LLMResponse:
        """Send one chat completion. Raises a ProviderError subclass on failure."""
        ...

    async def list_models(self) -> list[ModelInfo]:
        """Return the provider's model catalogue (may be empty if unsupported)."""
        ...

    async def aclose(self) -> None:
        ...
