from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from factory.config.loader import load_config
from factory.llm.types import LLMRequest, LLMResponse, ModelInfo, Usage
from factory.state.db import Store

PROVIDERS = {
    "providers": {
        "prov_a": {"kind": "openai_compatible", "base_url": "http://a.test/v1", "api_key_env": "A_KEY",
                   "cost": "reported", "structured_output": "json_schema"},
        "prov_b": {"kind": "openai_compatible", "base_url": "http://b.test/v1", "api_key_env": "B_KEY",
                   "cost": "price_table", "structured_output": "json_object"},
        "local": {"kind": "openai_compatible", "base_url": "http://localhost:1/v1", "api_key_env": None,
                  "cost": "zero"},
        "off": {"kind": "openai_compatible", "base_url": "http://off.test/v1", "enabled": False},
    },
    "defaults": {"timeout_s": 5, "max_retries": 2, "max_retry_wait_s": 30},
}

MODELS = {
    "tiers": {
        "small": {"candidates": ["prov_a:fam1/cheap-slow", "prov_b:fam2/pricey-fast"], "escalate_to": "big"},
        "big": {"candidates": ["prov_a:fam3/big", "prov_b:fam1/big-b"], "escalate_to": None},
        "local_tier": {"candidates": ["local:llama"], "escalate_to": None},
    },
    "models": {
        "prov_a:fam1/cheap-slow": {"family": "fam1", "coding": 3, "reasoning": 3, "context_length": 32000,
                                   "price_in_per_mtok": 0.1, "price_out_per_mtok": 0.2, "tokens_per_second": 20},
        "prov_b:fam2/pricey-fast": {"family": "fam2", "coding": 3, "reasoning": 3, "context_length": 32000,
                                    "price_in_per_mtok": 0.5, "price_out_per_mtok": 1.0, "tokens_per_second": 200},
        "prov_a:fam3/big": {"family": "fam3", "coding": 5, "reasoning": 5, "context_length": 128000,
                            "price_in_per_mtok": 1.0, "price_out_per_mtok": 4.0, "tokens_per_second": 40},
        "prov_b:fam1/big-b": {"family": "fam1", "coding": 5, "reasoning": 5, "context_length": 128000,
                              "price_in_per_mtok": 1.2, "price_out_per_mtok": 4.0, "tokens_per_second": 40},
        "local:llama": {"family": "llama", "context_length": 8192},
    },
}

AGENTS = {
    "agents": {
        "developer": {"model": {"by_task_complexity": {"trivial": {"tier": "small"}, "complex": {"tier": "big"}}}},
        "reviewer": {"model": {"tier": "big", "different_family_from": "developer"}},
    }
}

FACTORY = {
    "state_dir": "WILL_BE_REPLACED",
    "optimization": {
        "profile": "balanced",
        "profiles": {
            "economy": {"w_cost": 0.8, "w_time": 0.2},
            "balanced": {"w_cost": 0.5, "w_time": 0.5},
            "speed": {"w_cost": 0.2, "w_time": 0.8},
        },
    },
    "llm": {"max_repair_attempts": 1, "max_calls_per_request": 6, "circuit_breaker_failures": 2,
            "circuit_breaker_minutes": 1},
}


def write_config(d: Path, providers=None, models=None, agents=None, factory=None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    f = dict(factory or FACTORY)
    f["state_dir"] = str(d / "state")
    for name, data in (("providers", providers or PROVIDERS), ("models", models or MODELS),
                       ("agents", agents or AGENTS), ("factory", f)):
        (d / f"{name}.yaml").write_text(yaml.safe_dump(data))
    return d


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_STATE_DIR", raising=False)
    return load_config(write_config(tmp_path / "cfg"))


@pytest.fixture
def env():
    return {"A_KEY": "sk-a-secret-123456", "B_KEY": "sk-b-secret-654321"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    yield s
    s.close()


class FakeProvider:
    """Scripted provider: each call pops the next item (LLMResponse-content str or Exception)."""

    def __init__(self, name: str, script: list | None = None, usage: Usage | None = None):
        self.name = name
        self.script = list(script or [])
        self.usage = usage or Usage(input_tokens=100, output_tokens=20)
        self.requests: list[LLMRequest] = []

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        item = self.script.pop(0) if self.script else '{"answer": "default"}'
        if isinstance(item, Exception):
            raise item
        return LLMResponse(content=item, provider=self.name, model=req.model,
                           usage=self.usage.model_copy(), latency_ms=50, generation_id="gen-1")

    async def list_models(self) -> list[ModelInfo]:
        return []

    async def aclose(self) -> None:
        pass
