"""Real provider calls. Opt-in:  uv run pytest -m live
Needs OPENROUTER_API_KEY (in env or .env). Spends a fraction of a cent."""

import os

import pytest
from pydantic import BaseModel

from factory.llm.types import Message
from factory.runtime import build_runtime, load_env_files

pytestmark = [pytest.mark.live, pytest.mark.anyio]


class Capital(BaseModel):
    country: str
    capital: str


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    load_env_files()
    if not os.environ.get("OPENROUTER_API_KEY"):
        pytest.skip("OPENROUTER_API_KEY not set")
    monkeypatch.setenv("FACTORY_STATE_DIR", str(tmp_path))
    return build_runtime()


async def test_live_sync_structured_call_cost_and_latency(runtime):
    from factory.llm.registry import sync_registry
    res = await sync_registry(runtime.cfg, runtime.providers.providers, runtime.registry.cache)
    assert "synced" in res["openrouter"]
    runtime.registry.__init__(runtime.cfg, runtime.registry.cache, runtime.providers.unavailable)
    r = await runtime.gateway.complete(
        agent="live_test", task_type="classification", tier="fast", schema=Capital, max_tokens=300,
        messages=[Message(role="user", content="Country: France. Give its capital.")], run_id="live")
    assert r.output.capital.lower() == "paris"
    row = dict(runtime.store.query("SELECT * FROM llm_calls WHERE run_id='live' AND status='ok'")[0])
    assert row["input_tokens"] > 0 and row["output_tokens"] > 0 and row["latency_ms"] > 0
    assert row["actual_cost_source"] in ("reported", "price_table_fallback")
    assert row["actual_cost_usd"] is not None and row["actual_cost_usd"] < 0.01
    await runtime.aclose()
