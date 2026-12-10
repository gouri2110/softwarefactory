"""One adapter for every OpenAI-compatible chat-completions API (cloud or local)."""

from __future__ import annotations

import asyncio
import json
import random
import time
from collections.abc import Awaitable, Callable

import httpx

from factory.config.schemas import ProviderConfig, ProviderDefaults
from factory.llm.types import (
    AuthError,
    BadRequestError,
    BadResponseError,
    ConnectionFailedError,
    LLMRequest,
    LLMResponse,
    ModelInfo,
    ModelNotFoundError,
    ProviderError,
    ProviderTimeoutError,
    RateLimitedError,
    ServerError,
    Usage,
)

Sleep = Callable[[float], Awaitable[None]]


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


class OpenAICompatProvider:
    """Talks to `{base_url}/chat/completions` and `{base_url}/models`."""

    def __init__(
        self,
        name: str,
        cfg: ProviderConfig,
        api_key: str | None,
        defaults: ProviderDefaults | None = None,
        client: httpx.AsyncClient | None = None,
        sleep: Sleep = asyncio.sleep,
    ):
        self.name = name
        self.cfg = cfg
        self._api_key = api_key           # never logged or exposed
        d = defaults or ProviderDefaults()
        self.timeout_s = cfg.timeout_s or d.timeout_s
        self.max_retries = cfg.max_retries if cfg.max_retries is not None else d.max_retries
        self.max_retry_wait_s = d.max_retry_wait_s
        self.base_url = (cfg.base_url or "").rstrip("/")
        self._client = client or httpx.AsyncClient()
        self._owns_client = client is None
        self._sleep = sleep

    def __repr__(self) -> str:  # keep the key out of any repr/log
        return f"<{type(self).__name__} {self.name} {self.base_url}>"

    # ------------------------------------------------------------------ hooks for subclasses
    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json", **self.cfg.headers}
        if self._api_key:
            h["Authorization"] = f"Bearer {self._api_key}"
        return h

    def _extra_body(self) -> dict:
        return {}

    async def _post_process(self, resp: LLMResponse) -> LLMResponse:
        return resp

    # ------------------------------------------------------------------ request building
    def _body(self, req: LLMRequest, mode: str | None) -> dict:
        body: dict = {
            "model": req.model,
            "messages": [m.model_dump() for m in req.messages],
            "max_tokens": req.max_tokens,
            "temperature": req.temperature,
        }
        if req.json_schema is not None:
            if mode == "json_schema":
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": req.schema_name, "schema": req.json_schema, "strict": False},
                }
            elif mode == "json_object":
                body["response_format"] = {"type": "json_object"}
        body.update(self._extra_body())
        return body

    @staticmethod
    def _backoff(attempt: int, retry_after: float | None) -> float:
        if retry_after is not None:
            return retry_after
        return min(20.0, 1.0 * 2 ** (attempt - 1)) + random.uniform(0, 0.5)

    def _error_from_response(self, r: httpx.Response, model: str) -> ProviderError:
        try:
            payload = r.json()
            msg = payload.get("error", {}).get("message") if isinstance(payload, dict) else None
        except ValueError:
            msg = None
        msg = (msg or r.text or "")[:500]
        kw = dict(provider=self.name, model=model, status=r.status_code)
        if r.status_code == 429:
            return RateLimitedError(msg, retry_after=_parse_retry_after(r.headers.get("retry-after")), **kw)
        if r.status_code in (401, 403):
            return AuthError(msg or "authentication failed", **kw)
        if r.status_code == 404:
            return ModelNotFoundError(msg or "model not found", **kw)
        if r.status_code in (400, 422):
            return BadRequestError(msg, **kw)
        if r.status_code == 408:
            return ProviderTimeoutError(msg, **kw)
        return ServerError(msg, **kw)

    def _parse_success(self, data: dict, model: str) -> tuple[str, Usage, str | None, str | None]:
        if not isinstance(data, dict) or "choices" not in data:
            err = data.get("error") if isinstance(data, dict) else None
            if err:
                code = err.get("code") if isinstance(err, dict) else None
                message = err.get("message", str(err)) if isinstance(err, dict) else str(err)
                if code == 429:
                    raise RateLimitedError(message, provider=self.name, model=model, status=429)
                raise ServerError(message, provider=self.name, model=model, status=code if isinstance(code, int) else None)
            raise BadResponseError("response has no 'choices'", provider=self.name, model=model)
        choices = data.get("choices") or []
        if not choices:
            raise BadResponseError("empty 'choices'", provider=self.name, model=model)
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):   # some providers return content parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        u = data.get("usage") or {}
        details = u.get("prompt_tokens_details") or {}
        cost = u.get("cost")
        usage = Usage(
            input_tokens=int(u.get("prompt_tokens") or 0),
            output_tokens=int(u.get("completion_tokens") or 0),
            cached_tokens=int(details.get("cached_tokens") or 0),
            reported_cost_usd=float(cost) if cost is not None else None,
        )
        return content, usage, data.get("id"), choices[0].get("finish_reason")

    # ------------------------------------------------------------------ public API
    async def complete(self, req: LLMRequest) -> LLMResponse:
        url = f"{self.base_url}/chat/completions"
        mode = req.structured_mode if req.json_schema is not None else None
        degraded = False
        attempt = 0
        t_start = time.monotonic()
        while True:
            attempt += 1
            t0 = time.monotonic()
            err: ProviderError
            try:
                r = await self._client.post(url, json=self._body(req, mode), headers=self._headers(),
                                            timeout=self.timeout_s)
            except httpx.TimeoutException as e:
                err = ProviderTimeoutError(f"timed out after {self.timeout_s}s: {type(e).__name__}",
                                           provider=self.name, model=req.model)
            except httpx.TransportError as e:
                err = ConnectionFailedError(f"{type(e).__name__}: {e}", provider=self.name, model=req.model)
            else:
                if r.status_code == 200:
                    try:
                        data = r.json()
                        content, usage, gen_id, finish = self._parse_success(data, req.model)
                    except ValueError:
                        err = BadResponseError("response is not valid JSON", provider=self.name, model=req.model)
                    except ProviderError as e:
                        err = e
                    else:
                        resp = LLMResponse(
                            content=content, provider=self.name, model=req.model, usage=usage,
                            latency_ms=int((time.monotonic() - t0) * 1000), http_attempts=attempt,
                            generation_id=gen_id, finish_reason=finish, structured_mode_used=mode,
                        )
                        return await self._post_process(resp)
                else:
                    err = self._error_from_response(r, req.model)
                    # Provider rejected our response_format: degrade once to prompt-only JSON.
                    if (isinstance(err, BadRequestError) and mode in ("json_schema", "json_object")
                            and not degraded and "response_format" in str(err).lower()):
                        degraded, mode = True, "prompt_only"
                        attempt -= 1
                        continue

            err.http_attempts = attempt
            err.latency_ms = int((time.monotonic() - t_start) * 1000)
            if not err.retryable or attempt > self.max_retries:
                raise err
            if err.retry_after is not None and err.retry_after > self.max_retry_wait_s:
                raise err      # don't sit idle: let the router fail over to another deployment
            await self._sleep(self._backoff(attempt, err.retry_after))

    async def list_models(self) -> list[ModelInfo]:
        if not self.cfg.models_endpoint:
            return []
        try:
            r = await self._client.get(f"{self.base_url}/models", headers=self._headers(), timeout=self.timeout_s)
        except httpx.HTTPError as e:
            raise ConnectionFailedError(f"model list: {e}", provider=self.name) from e
        if r.status_code != 200:
            raise self._error_from_response(r, "")
        try:
            data = r.json()
        except ValueError as e:
            raise BadResponseError("model list is not JSON", provider=self.name) from e
        items = data.get("data", data.get("models", [])) if isinstance(data, dict) else data
        return [self._model_info(m) for m in items if isinstance(m, dict) and m.get("id")]

    def _model_info(self, m: dict) -> ModelInfo:
        ctx = m.get("context_length") or m.get("context_window")
        return ModelInfo(id=m["id"], context_length=int(ctx) if ctx else None,
                         is_free=str(m["id"]).endswith(":free"))

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def dumps_compact(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)
