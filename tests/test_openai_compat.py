import json

import httpx
import pytest
import respx

from factory.config.schemas import ProviderConfig, ProviderDefaults
from factory.llm.providers.openai_compat import OpenAICompatProvider
from factory.llm.types import (
    AuthError,
    BadResponseError,
    LLMRequest,
    Message,
    ModelNotFoundError,
    ProviderTimeoutError,
    RateLimitedError,
    ServerError,
)

pytestmark = pytest.mark.anyio
BASE = "http://p.test/v1"


def ok_body(content='{"a": 1}', usage=True, cost=None):
    body = {"id": "gen-42", "choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    if usage:
        body["usage"] = {"prompt_tokens": 120, "completion_tokens": 30,
                         "prompt_tokens_details": {"cached_tokens": 100}}
        if cost is not None:
            body["usage"]["cost"] = cost
    return body


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def provider(sleeps):
    async def fake_sleep(s):
        sleeps.append(s)
    cfg = ProviderConfig(kind="openai_compatible", base_url=BASE, api_key_env="X")
    return OpenAICompatProvider("p", cfg, "sk-very-secret-key", ProviderDefaults(max_retries=2, timeout_s=5),
                                sleep=fake_sleep)


def req(schema=None, mode=None):
    return LLMRequest(model="m1", messages=[Message(role="user", content="hi")], json_schema=schema,
                      structured_mode=mode)


@respx.mock
async def test_success_parses_content_usage_and_cost(provider):
    route = respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, json=ok_body(cost=0.0012)))
    r = await provider.complete(req({"type": "object"}, "json_schema"))
    assert r.content == '{"a": 1}'
    assert (r.usage.input_tokens, r.usage.output_tokens, r.usage.cached_tokens) == (120, 30, 100)
    assert r.usage.reported_cost_usd == 0.0012 and r.generation_id == "gen-42"
    sent = json.loads(route.calls[0].request.content)
    assert sent["response_format"]["type"] == "json_schema"
    assert route.calls[0].request.headers["authorization"] == "Bearer sk-very-secret-key"


@respx.mock
async def test_json_object_mode_and_no_format_for_prompt_only(provider):
    route = respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, json=ok_body()))
    await provider.complete(req({"type": "object"}, "json_object"))
    await provider.complete(req({"type": "object"}, "prompt_only"))
    assert json.loads(route.calls[0].request.content)["response_format"] == {"type": "json_object"}
    assert "response_format" not in json.loads(route.calls[1].request.content)


@respx.mock
async def test_rate_limit_honours_retry_after_then_succeeds(provider, sleeps):
    respx.post(f"{BASE}/chat/completions").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "2"}, json={"error": {"message": "slow down"}}),
        httpx.Response(200, json=ok_body()),
    ])
    r = await provider.complete(req())
    assert r.http_attempts == 2 and sleeps == [2.0]


@respx.mock
async def test_long_retry_after_fails_over_instead_of_waiting(provider, sleeps):
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "120"}, json={}))
    with pytest.raises(RateLimitedError) as e:
        await provider.complete(req())
    assert sleeps == [] and e.value.retry_after == 120


@respx.mock
async def test_server_errors_retry_then_raise(provider, sleeps):
    route = respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(503, text="busy"))
    with pytest.raises(ServerError) as e:
        await provider.complete(req())
    assert route.call_count == 3 and e.value.http_attempts == 3 and len(sleeps) == 2


@respx.mock
async def test_timeout_is_normalised(provider):
    respx.post(f"{BASE}/chat/completions").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ProviderTimeoutError):
        await provider.complete(req())


@respx.mock
async def test_auth_error_not_retried(provider):
    route = respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(401, json={"error": {"message": "bad key"}}))
    with pytest.raises(AuthError):
        await provider.complete(req())
    assert route.call_count == 1


@respx.mock
async def test_model_not_found(provider):
    respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(404, json={"error": {"message": "no such model"}}))
    with pytest.raises(ModelNotFoundError):
        await provider.complete(req())


@respx.mock
async def test_unsupported_response_format_degrades_to_prompt_only(provider):
    route = respx.post(f"{BASE}/chat/completions").mock(side_effect=[
        httpx.Response(400, json={"error": {"message": "response_format is not supported"}}),
        httpx.Response(200, json=ok_body()),
    ])
    r = await provider.complete(req({"type": "object"}, "json_schema"))
    assert "response_format" not in json.loads(route.calls[1].request.content)
    assert r.structured_mode_used == "prompt_only"


@respx.mock
async def test_error_inside_200_payload(provider):
    respx.post(f"{BASE}/chat/completions").mock(
        return_value=httpx.Response(200, json={"error": {"code": 429, "message": "upstream limited"}}))
    with pytest.raises(RateLimitedError):
        await provider.complete(req())


@respx.mock
async def test_non_json_body_is_bad_response(provider):
    respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, text="<html>oops"))
    with pytest.raises(BadResponseError):
        await provider.complete(req())


@respx.mock
async def test_missing_usage_gives_zero_tokens(provider):
    respx.post(f"{BASE}/chat/completions").mock(return_value=httpx.Response(200, json=ok_body(usage=False)))
    r = await provider.complete(req())
    assert r.usage.total_tokens == 0 and r.usage.reported_cost_usd is None


@respx.mock
async def test_list_models_generic(provider):
    respx.get(f"{BASE}/models").mock(return_value=httpx.Response(200, json={"data": [
        {"id": "m1", "context_length": 4096}, {"id": "m2:free"}]}))
    models = await provider.list_models()
    assert [m.id for m in models] == ["m1", "m2:free"]
    assert models[0].context_length == 4096 and models[1].is_free


def test_api_key_never_in_repr(provider):
    assert "sk-very-secret-key" not in repr(provider)
