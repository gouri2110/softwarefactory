import copy

import pytest

from factory.config.loader import load_config
from factory.llm.providers.loader import build_providers
from factory.llm.providers.openai_compat import OpenAICompatProvider
from factory.llm.providers.openrouter import OpenRouterProvider
from factory.llm.registry import DEFAULT_CONTEXT, ModelRegistry, RegistryCache, sync_registry
from factory.llm.types import ModelInfo
from tests.conftest import MODELS, PROVIDERS, FakeProvider, write_config

pytestmark = pytest.mark.anyio


def test_override_beats_synced_beats_default(cfg, tmp_path):
    cache = RegistryCache(tmp_path / "cache.json")
    cache.store("prov_a", [ModelInfo(id="fam1/cheap-slow", context_length=999_999, price_in_per_mtok=9.0,
                                     price_out_per_mtok=9.0, structured_output="json_object"),
                           ModelInfo(id="fam3/big", context_length=200_000)])
    reg = ModelRegistry(cfg, cache)
    d = reg.get("prov_a:fam1/cheap-slow")
    assert d.context_length == 32000                 # override from models.yaml
    assert d.price_in_per_mtok == 0.1                 # override
    assert d.structured_output == "json_object"       # synced (no override)
    assert d.metadata_source == "synced"


def test_conservative_defaults_without_metadata(tmp_path):
    m = copy.deepcopy(MODELS)
    m["models"] = {}
    cfg = load_config(write_config(tmp_path, models=m))
    d = ModelRegistry(cfg, RegistryCache(tmp_path / "none.json")).get("prov_a:fam1/cheap-slow")
    assert d.context_length == DEFAULT_CONTEXT and d.family == "fam1" and d.structured_output == "json_schema"


def test_model_missing_from_provider_list_is_unavailable(cfg, tmp_path):
    cache = RegistryCache(tmp_path / "cache.json")
    cache.store("prov_a", [ModelInfo(id="fam1/cheap-slow")])     # fam3/big was removed by the provider
    reg = ModelRegistry(cfg, cache)
    assert reg.get("prov_a:fam1/cheap-slow").available
    big = reg.get("prov_a:fam3/big")
    assert not big.available and "model list" in big.unavailable_reason


def test_free_variant_gets_paid_reference_price(tmp_path):
    m = copy.deepcopy(MODELS)
    m["tiers"]["small"]["candidates"].append("prov_a:fam1/free-model:free")
    cfg = load_config(write_config(tmp_path, models=m))
    cache = RegistryCache(tmp_path / "cache.json")
    cache.store("prov_a", [ModelInfo(id="fam1/free-model:free", is_free=True, price_in_per_mtok=0, price_out_per_mtok=0),
                           ModelInfo(id="fam1/free-model", price_in_per_mtok=0.3, price_out_per_mtok=0.9),
                           ModelInfo(id="fam1/cheap-slow"), ModelInfo(id="fam3/big")])
    d = ModelRegistry(cfg, cache).get("prov_a:fam1/free-model:free")
    assert d.is_free and d.max_concurrency == 1
    assert (d.ref_price_in_per_mtok, d.ref_price_out_per_mtok) == (0.3, 0.9)


def test_unavailable_provider_marks_its_models(cfg, tmp_path):
    reg = ModelRegistry(cfg, RegistryCache(tmp_path / "c.json"), {"prov_b": "environment variable B_KEY is not set"})
    assert not reg.get("prov_b:fam2/pricey-fast").available
    assert "B_KEY" in reg.get("prov_b:fam2/pricey-fast").unavailable_reason


def test_zero_cost_provider_has_zero_prices(cfg, tmp_path):
    d = ModelRegistry(cfg, RegistryCache(tmp_path / "c.json")).get("local:llama")
    assert (d.price_in_per_mtok, d.price_out_per_mtok, d.cost_mode) == (0.0, 0.0, "zero")


async def test_sync_reports_per_provider_and_persists(cfg, tmp_path):
    class Lister(FakeProvider):
        async def list_models(self):
            return [ModelInfo(id="fam1/cheap-slow", context_length=1234)]

    class Broken(FakeProvider):
        async def list_models(self):
            raise RuntimeError("network down")

    cache = RegistryCache(tmp_path / "sync.json")
    res = await sync_registry(cfg, {"prov_a": Lister("prov_a"), "prov_b": Broken("prov_b"),
                                    "local": FakeProvider("local")}, cache)
    assert res["prov_a"] == "1 models synced" and "network down" in res["prov_b"]
    assert "static config" in res["local"]
    assert RegistryCache(tmp_path / "sync.json").models("prov_a")["fam1/cheap-slow"].context_length == 1234


# ----------------------------------------------------------------------------- provider loader
def test_build_providers_reports_missing_keys_and_disabled(cfg):
    ps = build_providers(cfg, env={"A_KEY": "x" * 10})
    assert set(ps.providers) == {"prov_a", "local"}            # local needs no key
    assert "B_KEY" in ps.unavailable["prov_b"]
    assert ps.disabled == ["off"]
    assert type(ps.providers["prov_a"]) is OpenAICompatProvider


def test_openrouter_extras_selects_subclass(tmp_path):
    p = copy.deepcopy(PROVIDERS)
    p["providers"]["prov_a"]["extras"] = "openrouter"
    cfg = load_config(write_config(tmp_path, providers=p))
    ps = build_providers(cfg, env={"A_KEY": "k" * 10, "B_KEY": "k" * 10})
    assert isinstance(ps.providers["prov_a"], OpenRouterProvider)


class CustomAdapter:
    def __init__(self, name, cfg, api_key, defaults):
        self.name, self.key = name, api_key


def test_custom_provider_class_loaded_from_config(tmp_path):
    p = copy.deepcopy(PROVIDERS)
    p["providers"]["mine"] = {"kind": "custom", "class": "tests.test_registry:CustomAdapter", "api_key_env": "A_KEY"}
    cfg = load_config(write_config(tmp_path, providers=p))
    ps = build_providers(cfg, env={"A_KEY": "k" * 10, "B_KEY": "k" * 10})
    assert isinstance(ps.providers["mine"], CustomAdapter) and ps.providers["mine"].key == "k" * 10
