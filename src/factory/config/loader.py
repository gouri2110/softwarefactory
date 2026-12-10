"""Load and cross-validate the configuration directory."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import ValidationError

from factory.config.schemas import (
    AgentsFile,
    FactorySettings,
    ModelsFile,
    ProvidersFile,
)

CONFIG_FILES = ("providers.yaml", "models.yaml", "agents.yaml", "factory.yaml")


class ConfigError(Exception):
    """Raised when configuration is missing or inconsistent. Message is user-facing."""


def split_deployment(dep_id: str) -> tuple[str, str]:
    """'myprovider:vendor/model-x:free' -> ('myprovider', 'vendor/model-x:free')."""
    if ":" not in dep_id:
        raise ConfigError(f"deployment id {dep_id!r} must look like 'provider:model'")
    provider, model = dep_id.split(":", 1)
    if not provider or not model:
        raise ConfigError(f"deployment id {dep_id!r} must look like 'provider:model'")
    return provider, model


@dataclass(frozen=True)
class FactoryConfig:
    providers: ProvidersFile
    models: ModelsFile
    agents: AgentsFile
    settings: FactorySettings
    config_dir: Path

    @property
    def state_dir(self) -> Path:
        return Path(os.path.expanduser(self.settings.state_dir))


def default_config_dir() -> Path:
    env = os.environ.get("FACTORY_CONFIG_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[3] / "config"


def _read_yaml(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"missing config file: {path}")
    try:
        data = yaml.safe_load(path.read_text()) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"{path.name}: invalid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: top level must be a mapping")
    return data


def _parse(model_cls, data: dict, fname: str):
    try:
        return model_cls.model_validate(data)
    except ValidationError as e:
        raise ConfigError(f"{fname}: {e}") from e


def load_config(config_dir: Path | str | None = None) -> FactoryConfig:
    cdir = Path(config_dir) if config_dir else default_config_dir()
    providers = _parse(ProvidersFile, _read_yaml(cdir / "providers.yaml"), "providers.yaml")
    models = _parse(ModelsFile, _read_yaml(cdir / "models.yaml"), "models.yaml")
    agents = _parse(AgentsFile, _read_yaml(cdir / "agents.yaml"), "agents.yaml")
    settings = _parse(FactorySettings, _read_yaml(cdir / "factory.yaml"), "factory.yaml")
    if state_override := os.environ.get("FACTORY_STATE_DIR"):
        settings = settings.model_copy(update={"state_dir": state_override})
    cfg = FactoryConfig(providers, models, agents, settings, cdir)
    validate_config(cfg)
    return cfg


def validate_config(cfg: FactoryConfig) -> None:
    """Cross-file consistency checks. Collects all problems before raising."""
    errors: list[str] = []
    pnames = set(cfg.providers.providers)

    for name, p in cfg.providers.providers.items():
        if p.kind == "openai_compatible" and not p.base_url:
            errors.append(f"providers.yaml: provider {name!r} needs base_url")
        if p.kind == "custom" and not p.class_path:
            errors.append(f"providers.yaml: custom provider {name!r} needs 'class: module:Class'")

    def check_dep(dep: str, where: str) -> None:
        try:
            prov, _ = split_deployment(dep)
        except ConfigError as e:
            errors.append(f"{where}: {e}")
            return
        if prov not in pnames:
            errors.append(f"{where}: {dep!r} refers to unknown provider {prov!r}")

    tiers = cfg.models.tiers
    for tname, tier in tiers.items():
        if not tier.candidates:
            errors.append(f"models.yaml: tier {tname!r} has no candidates")
        for dep in tier.candidates:
            check_dep(dep, f"models.yaml tier {tname!r}")
        if tier.escalate_to and tier.escalate_to not in tiers:
            errors.append(f"models.yaml: tier {tname!r} escalates to unknown tier {tier.escalate_to!r}")
    for dep in cfg.models.models:
        check_dep(dep, "models.yaml models")

    # escalation chains must terminate
    for tname in tiers:
        seen, cur = set(), tname
        while cur:
            if cur in seen:
                errors.append(f"models.yaml: escalation loop involving tier {tname!r}")
                break
            seen.add(cur)
            cur = tiers[cur].escalate_to if cur in tiers else None

    for aname, agent in cfg.agents.agents.items():
        m = agent.model
        used_tiers = [m.tier] if m.tier else []
        if m.by_task_complexity:
            used_tiers += [t.tier for t in m.by_task_complexity.values()]
        if not used_tiers:
            errors.append(f"agents.yaml: agent {aname!r} needs model.tier or model.by_task_complexity")
        for t in used_tiers:
            if t not in tiers:
                errors.append(f"agents.yaml: agent {aname!r} uses unknown tier {t!r}")
        for dep in m.prefer:
            check_dep(dep, f"agents.yaml agent {aname!r} prefer")
        if m.different_family_from and m.different_family_from not in cfg.agents.agents:
            errors.append(
                f"agents.yaml: agent {aname!r} different_family_from unknown agent {m.different_family_from!r}"
            )

    opt = cfg.settings.optimization
    if opt.profile not in opt.profiles:
        errors.append(f"factory.yaml: optimization.profile {opt.profile!r} not in profiles")
    if "economy" not in opt.profiles:
        errors.append("factory.yaml: an 'economy' profile is required (used after budget overrun)")

    if errors:
        raise ConfigError("Configuration problems:\n  - " + "\n  - ".join(errors))
