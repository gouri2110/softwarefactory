"""Model registry: every usable deployment ("provider:model") with merged capability metadata.

Precedence for each field: models.yaml override > synced provider metadata > provider defaults
> conservative built-in default.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path

from factory.config.loader import FactoryConfig, split_deployment
from factory.config.schemas import CostMode, StructuredMode
from factory.llm.types import ModelInfo

DEFAULT_CONTEXT = 8192          # assumed when nothing is known (conservative)
CACHE_FILE = "registry_cache.json"


@dataclass
class Deployment:
    id: str
    provider: str
    model: str
    family: str
    coding: int
    reasoning: int
    context_length: int
    max_output_tokens: int | None
    structured_output: StructuredMode
    tool_calling: bool
    price_in_per_mtok: float | None
    price_out_per_mtok: float | None
    ref_price_in_per_mtok: float | None
    ref_price_out_per_mtok: float | None
    is_free: bool
    is_open_weight: bool | None
    cost_mode: CostMode
    rate_limit_rpm: int | None
    max_concurrency: int
    tokens_per_second: float | None
    available: bool = True
    unavailable_reason: str = ""
    metadata_source: str = "config"

    @property
    def price_known(self) -> bool:
        return self.price_in_per_mtok is not None and self.price_out_per_mtok is not None


def default_family(model: str) -> str:
    base = model.split(":")[0]
    return base.split("/")[0] if "/" in base else base.split("-")[0]


class RegistryCache:
    """Synced provider catalogues, persisted in the state dir."""

    def __init__(self, path: Path):
        self.path = path
        self.data: dict[str, dict] = {}
        if path.exists():
            try:
                self.data = json.loads(path.read_text())
            except (OSError, ValueError):
                self.data = {}

    def models(self, provider: str) -> dict[str, ModelInfo] | None:
        entry = self.data.get(provider)
        if not entry:
            return None
        return {k: ModelInfo.model_validate(v) for k, v in entry.get("models", {}).items()}

    def synced_at(self, provider: str) -> float | None:
        return (self.data.get(provider) or {}).get("synced_at")

    def store(self, provider: str, infos: list[ModelInfo]) -> None:
        self.data[provider] = {
            "synced_at": time.time(),
            "models": {i.id: i.model_dump() for i in infos},
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data))
        tmp.replace(self.path)


class ModelRegistry:
    def __init__(self, cfg: FactoryConfig, cache: RegistryCache | None = None,
                 unavailable_providers: dict[str, str] | None = None):
        self.cfg = cfg
        self.cache = cache or RegistryCache(cfg.state_dir / CACHE_FILE)
        self.unavailable_providers = unavailable_providers or {}
        self.deployments: dict[str, Deployment] = {}
        self._build()

    # ------------------------------------------------------------------ construction
    def referenced_ids(self) -> list[str]:
        ids: list[str] = []
        for tier in self.cfg.models.tiers.values():
            ids += tier.candidates
        ids += list(self.cfg.models.models)
        for agent in self.cfg.agents.agents.values():
            ids += agent.model.prefer
        return list(dict.fromkeys(ids))   # de-dup, keep order

    def _build(self) -> None:
        catalogues: dict[str, dict[str, ModelInfo] | None] = {}
        for dep_id in self.referenced_ids():
            prov, model = split_deployment(dep_id)
            if prov not in catalogues:
                catalogues[prov] = self.cache.models(prov)
            self.deployments[dep_id] = self._make(dep_id, prov, model, catalogues[prov])

    def _make(self, dep_id: str, prov: str, model: str,
              catalogue: dict[str, ModelInfo] | None) -> Deployment:
        pc = self.cfg.providers.providers[prov]
        ov = self.cfg.models.models.get(dep_id)
        info = catalogue.get(model) if catalogue else None

        def pick(field: str, synced=None, default=None):
            v = getattr(ov, field, None) if ov else None
            if v is not None:
                return v
            return synced if synced is not None else default

        free = model.endswith(":free") or bool(info and info.is_free)
        price_in = pick("price_in_per_mtok", info.price_in_per_mtok if info else None)
        price_out = pick("price_out_per_mtok", info.price_out_per_mtok if info else None)
        if pc.cost == "zero":
            price_in, price_out = 0.0, 0.0
        ref_in = pick("reference_price_in_per_mtok")
        ref_out = pick("reference_price_out_per_mtok")
        if free and ref_in is None and catalogue:
            paid = catalogue.get(model.removesuffix(":free"))
            if paid:
                ref_in, ref_out = paid.price_in_per_mtok, paid.price_out_per_mtok

        dep = Deployment(
            id=dep_id, provider=prov, model=model,
            family=pick("family", default=default_family(model)),
            coding=pick("coding", default=3), reasoning=pick("reasoning", default=3),
            context_length=pick("context_length", info.context_length if info else None, DEFAULT_CONTEXT),
            max_output_tokens=pick("max_output_tokens", info.max_output_tokens if info else None),
            structured_output=pick("structured_output", info.structured_output if info else None,
                                   pc.structured_output),
            tool_calling=pick("tool_calling", info.supports_tools if info else None, pc.tool_calling),
            price_in_per_mtok=price_in, price_out_per_mtok=price_out,
            ref_price_in_per_mtok=ref_in if ref_in is not None else (None if free else price_in),
            ref_price_out_per_mtok=ref_out if ref_out is not None else (None if free else price_out),
            is_free=free, is_open_weight=info.is_open_weight if info else None,
            cost_mode=pc.cost,
            rate_limit_rpm=pick("rate_limit_rpm", default=pc.rate_limit_rpm),
            max_concurrency=pick("max_concurrency", default=1 if free else pc.max_concurrency),
            tokens_per_second=pick("tokens_per_second"),
            metadata_source="synced" if info else "config",
        )
        if not pc.enabled:
            dep.available, dep.unavailable_reason = False, f"provider {prov!r} is disabled"
        elif prov in self.unavailable_providers:
            dep.available, dep.unavailable_reason = False, self.unavailable_providers[prov]
        elif catalogue is not None and info is None:
            dep.available, dep.unavailable_reason = False, "not in the provider's current model list"
        return dep

    # ------------------------------------------------------------------ queries
    def get(self, dep_id: str) -> Deployment:
        return self.deployments[dep_id]

    def tier_candidates(self, tier: str) -> list[Deployment]:
        return [self.deployments[d] for d in self.cfg.models.tiers[tier].candidates]

    def next_tier(self, tier: str) -> str | None:
        return self.cfg.models.tiers[tier].escalate_to


async def sync_registry(cfg: FactoryConfig, providers: dict, cache: RegistryCache | None = None) -> dict[str, str]:
    """Pull model lists from every enabled provider. Returns provider -> plain-language result."""
    cache = cache or RegistryCache(cfg.state_dir / CACHE_FILE)
    results: dict[str, str] = {}
    for name, prov in providers.items():
        try:
            infos = await prov.list_models()
        except Exception as e:  # noqa: BLE001 - report, never crash a sync
            results[name] = f"failed: {e}"
            continue
        if not infos:
            results[name] = "no model list available (static config used)"
            continue
        cache.store(name, infos)
        results[name] = f"{len(infos)} models synced"
    return results
