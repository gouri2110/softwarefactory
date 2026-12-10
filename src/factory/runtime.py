"""Wires config -> providers -> registry -> router -> recorder -> gateway."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx
from dotenv import load_dotenv

from factory.budget import BudgetTracker
from factory.config.loader import FactoryConfig, load_config
from factory.llm.gateway import LLMGateway
from factory.llm.providers.loader import ProviderSet, build_providers
from factory.llm.registry import CACHE_FILE, ModelRegistry, RegistryCache
from factory.llm.router import ModelRouter
from factory.state.db import Store
from factory.telemetry.recorder import CallRecorder, Redactor

FACTORY_ROOT = Path(__file__).resolve().parents[2]


def load_env_files() -> None:
    """Load API keys from .env files. Existing environment variables always win."""
    for p in (FACTORY_ROOT / ".env", Path.home() / ".factory" / ".env"):
        if p.exists():
            load_dotenv(p, override=False)


@dataclass
class LLMRuntime:
    cfg: FactoryConfig
    store: Store
    providers: ProviderSet
    registry: ModelRegistry
    router: ModelRouter
    recorder: CallRecorder
    gateway: LLMGateway

    async def aclose(self) -> None:
        await self.providers.aclose()
        self.store.close()


def secrets_from_env(cfg: FactoryConfig, env: Mapping[str, str]) -> list[str]:
    return [env[p.api_key_env] for p in cfg.providers.providers.values()
            if p.api_key_env and env.get(p.api_key_env)]


def build_runtime(cfg: FactoryConfig | None = None, env: Mapping[str, str] | None = None,
                  client: httpx.AsyncClient | None = None, budget: BudgetTracker | None = None,
                  store: Store | None = None) -> LLMRuntime:
    cfg = cfg or load_config()
    env = os.environ if env is None else env
    state = cfg.state_dir
    store = store or Store(state / "factory.db")
    providers = build_providers(cfg, env=env, client=client)
    registry = ModelRegistry(cfg, RegistryCache(state / CACHE_FILE), providers.unavailable)
    router = ModelRouter(registry, store, cfg.settings)
    recorder = CallRecorder(store, state, Redactor(secrets_from_env(cfg, env)))
    gateway = LLMGateway(providers.providers, registry, router, store, recorder, cfg.settings, budget)
    return LLMRuntime(cfg, store, providers, registry, router, recorder, gateway)
