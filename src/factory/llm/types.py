"""Provider-independent request/response types and normalised errors."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from factory.config.schemas import StructuredMode


class Message(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    model: str
    messages: list[Message]
    max_tokens: int = 2048
    temperature: float = 0.1
    json_schema: dict | None = None
    schema_name: str = "output"
    structured_mode: StructuredMode | None = None


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    reported_cost_usd: float | None = None   # cost as reported by the provider, if any

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class LLMResponse(BaseModel):
    content: str
    provider: str
    model: str
    usage: Usage
    latency_ms: int
    http_attempts: int = 1
    generation_id: str | None = None
    finish_reason: str | None = None
    structured_mode_used: StructuredMode | None = None


class ModelInfo(BaseModel):
    """Metadata a provider reports about one of its models."""

    id: str
    context_length: int | None = None
    max_output_tokens: int | None = None
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    supports_tools: bool | None = None
    structured_output: StructuredMode | None = None
    is_free: bool = False
    is_open_weight: bool | None = None
    extra: dict = Field(default_factory=dict)


# --------------------------------------------------------------------------- errors
ErrorKind = Literal[
    "rate_limited", "timeout", "server_error", "connection", "auth", "not_found",
    "bad_request", "bad_response", "unavailable",
]


class ProviderError(Exception):
    kind: ErrorKind = "server_error"
    retryable: bool = True

    def __init__(self, message: str, *, provider: str = "", model: str = "",
                 status: int | None = None, retry_after: float | None = None,
                 http_attempts: int = 1, latency_ms: int = 0):
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.status = status
        self.retry_after = retry_after
        self.http_attempts = http_attempts
        self.latency_ms = latency_ms

    def __str__(self) -> str:
        base = super().__str__()
        where = f"{self.provider}:{self.model}" if self.provider else ""
        return f"[{self.kind}{' ' + str(self.status) if self.status else ''}] {where} {base}".strip()


class RateLimitedError(ProviderError):
    kind = "rate_limited"


class ProviderTimeoutError(ProviderError):
    kind = "timeout"


class ServerError(ProviderError):
    kind = "server_error"


class ConnectionFailedError(ProviderError):
    kind = "connection"


class BadResponseError(ProviderError):
    kind = "bad_response"


class AuthError(ProviderError):
    kind = "auth"
    retryable = False


class ModelNotFoundError(ProviderError):
    kind = "not_found"
    retryable = False


class BadRequestError(ProviderError):
    kind = "bad_request"
    retryable = False


class ProviderUnavailableError(ProviderError):
    """Provider can't be used at all (e.g. API key env var not set)."""

    kind = "unavailable"
    retryable = False
