"""Build provider adapters from providers.yaml."""

from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from dataclasses import dataclass, field

import httpx

from factory.config.loader import ConfigError, FactoryConfig
from factory.llm.providers.base import LLMProvider
from factory.llm.providers.openai_compat import OpenAICompatProvider
from factory.llm.providers.openrouter import OpenRouterProvider

EXTRAS = {"openrouter": OpenRouterProvider}


@dataclass
class ProviderSet:
    providers: dict[str, LLMProvider] = field(default_factory=dict)
    unavailable: dict[str, str] = field(default_factory=dict)   # name -> plain-language reason
    disabled: list[str] = field(default_factory=list)

    async def aclose(self) -> None:
        for p in self.providers.values():
            await p.aclose()


def _import_class(path: str):
    if ":" not in path:
        raise ConfigError(f"custom provider class {path!r} must look like 'module:Class'")
    mod, cls = path.split(":", 1)
    try:
        return getattr(importlib.import_module(mod), cls)
    except (ImportError, AttributeError) as e:
        raise ConfigError(f"cannot load custom provider class {path!r}: {e}") from e


def build_providers(cfg: FactoryConfig, env: Mapping[str, str] | None = None,
                    client: httpx.AsyncClient | None = None) -> ProviderSet:
    env = os.environ if env is None else env
    out = ProviderSet()
    defaults = cfg.providers.defaults
    for name, pc in cfg.providers.providers.items():
        if not pc.enabled:
            out.disabled.append(name)
            continue
        key = None
        if pc.api_key_env:
            key = env.get(pc.api_key_env)
            if not key:
                out.unavailable[name] = f"environment variable {pc.api_key_env} is not set"
                continue
        if pc.kind == "custom":
            cls = _import_class(pc.class_path or "")
            out.providers[name] = cls(name=name, cfg=pc, api_key=key, defaults=defaults)
        else:
            cls = EXTRAS.get(pc.extras or "", OpenAICompatProvider)
            out.providers[name] = cls(name, pc, key, defaults=defaults, client=client)
    return out
