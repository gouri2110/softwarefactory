import json

import httpx
import pytest
import respx

from factory.config.schemas import ProviderConfig, ProviderDefaults
from factory.llm.providers.openrouter import OpenRouterProvider
from factory.llm.types import LLMRequest, Message

pytestmark = pytest.mark.anyio
BASE = "http://or.test/api/v1"


@pytest.fixture
def prov():
    cfg = ProviderConfig(base_url=BASE, api_key_env="K", extras="openrouter", cost="reported")
    return OpenRouterProvider("openrouter", cfg, "key-123456789", ProviderDefaults(max_retries=0))


def _req():
    return LLMRequest(model="vendor/m", messages=[Message(role="user", content="x")])


@respx.mock
async def test_requests_usage_accounting_and_reads_cost(prov):
    route = respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, json={
        "id": "g1", "choices": [{"message": {"content": "hi"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.00042}}))
    r = await prov.complete(_req())
    assert json.loads(route.calls[0].request.content)["usage"] == {"include": True}
    assert r.usage.reported_cost_usd == 0.00042


@respx.mock
async def test_cost_fallback_to_generation_endpoint(prov):
    respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, json={
        "id": "g2", "choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}}))
    respx.get(f"{BASE}/generation").mock(return_value=httpx.Response(200, json={"data": {"total_cost": 0.0009}}))
    r = await prov.complete(_req())
    assert r.usage.reported_cost_usd == 0.0009


@respx.mock
async def test_cost_lookup_failure_is_harmless(prov):
    respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, json={
        "id": "g3", "choices": [{"message": {"content": "hi"}}]}))
    respx.get(f"{BASE}/generation").mock(return_value=httpx.Response(500))
    r = await prov.complete(_req())
    assert r.usage.reported_cost_usd is None


@respx.mock
async def test_model_metadata_parsing(prov):
    respx.get(f"{BASE}/models").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "a/coder", "context_length": 262144, "pricing": {"prompt": "0.0000003", "completion": "0.000001"},
         "supported_parameters": ["tools", "structured_outputs", "response_format"], "is_open_weight": True,
         "top_provider": {"max_completion_tokens": 65536}},
        {"id": "b/chat:free", "context_length": 32768, "pricing": {"prompt": "0", "completion": "0"},
         "supported_parameters": ["response_format"]},
        {"id": "c/plain", "pricing": {}, "supported_parameters": []},
    ]}))
    by_id = {m.id: m for m in await prov.list_models()}
    a = by_id["a/coder"]
    assert a.price_in_per_mtok == pytest.approx(0.3) and a.price_out_per_mtok == pytest.approx(1.0)
    assert a.structured_output == "json_schema" and a.supports_tools and a.max_output_tokens == 65536
    assert a.is_open_weight is True
    assert by_id["b/chat:free"].is_free and by_id["b/chat:free"].structured_output == "json_object"
    assert by_id["c/plain"].structured_output == "prompt_only"
