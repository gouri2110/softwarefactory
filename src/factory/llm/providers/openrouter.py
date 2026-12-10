"""OpenRouter = OpenAI-compatible + real per-call cost + rich model metadata.

Enabled in providers.yaml with `extras: openrouter`. Nothing else in the factory
knows about OpenRouter.
"""

from __future__ import annotations

import httpx

from factory.llm.providers.openai_compat import OpenAICompatProvider
from factory.llm.types import LLMResponse, ModelInfo


def _per_mtok(v) -> float | None:
    try:
        return float(v) * 1_000_000 if v is not None else None
    except (TypeError, ValueError):
        return None


class OpenRouterProvider(OpenAICompatProvider):
    def _headers(self) -> dict[str, str]:
        h = super()._headers()
        h.setdefault("X-Title", "Autonomous Software Factory")
        return h

    def _extra_body(self) -> dict:
        return {"usage": {"include": True}}   # ask for real cost in the response

    async def _post_process(self, resp: LLMResponse) -> LLMResponse:
        if resp.usage.reported_cost_usd is None and resp.generation_id:
            cost = await self.generation_cost(resp.generation_id)
            if cost is not None:
                resp.usage.reported_cost_usd = cost
        return resp

    async def generation_cost(self, generation_id: str) -> float | None:
        """Fallback cost lookup. Best effort: never raises."""
        try:
            r = await self._client.get(f"{self.base_url}/generation", params={"id": generation_id},
                                       headers=self._headers(), timeout=15)
            if r.status_code != 200:
                return None
            data = r.json().get("data") or {}
            c = data.get("total_cost")
            return float(c) if c is not None else None
        except (httpx.HTTPError, ValueError, AttributeError, TypeError):
            return None

    def _model_info(self, m: dict) -> ModelInfo:
        pricing = m.get("pricing") or {}
        params = set(m.get("supported_parameters") or [])
        top = m.get("top_provider") or {}
        if "structured_outputs" in params:
            so = "json_schema"
        elif "response_format" in params:
            so = "json_object"
        else:
            so = "prompt_only"
        pin, pout = _per_mtok(pricing.get("prompt")), _per_mtok(pricing.get("completion"))
        mid = str(m["id"])
        return ModelInfo(
            id=mid,
            context_length=m.get("context_length"),
            max_output_tokens=top.get("max_completion_tokens"),
            price_in_per_mtok=pin,
            price_out_per_mtok=pout,
            supports_tools="tools" in params,
            structured_output=so,
            is_free=mid.endswith(":free") or (pin == 0 and pout == 0),
            is_open_weight=m.get("is_open_weight"),
        )
