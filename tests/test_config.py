import copy

import pytest

from factory.config.loader import ConfigError, load_config, split_deployment
from tests.conftest import AGENTS, FACTORY, MODELS, write_config


def test_project_config_is_valid():
    cfg = load_config()       # the real config/ directory
    assert "openrouter" in cfg.providers.providers
    assert cfg.settings.optimization.profile == "balanced"
    assert set(cfg.agents.agents) == {"repo_analyst", "requirements_analyst", "architect", "task_planner",
                                      "developer", "qa", "reviewer"}
    assert cfg.settings.quality.blocking_gates[0] == "target_tests"
    assert cfg.settings.hitl.triggers.target_tests_unclear is True


def test_split_deployment_keeps_variant_suffix():
    assert split_deployment("openrouter:qwen/qwen3-coder:free") == ("openrouter", "qwen/qwen3-coder:free")
    with pytest.raises(ConfigError):
        split_deployment("no-provider-here")


def test_unknown_provider_in_tier_is_reported(tmp_path):
    m = copy.deepcopy(MODELS)
    m["tiers"]["small"]["candidates"].append("ghost:some-model")
    with pytest.raises(ConfigError, match="unknown provider 'ghost'"):
        load_config(write_config(tmp_path, models=m))


def test_escalation_loop_detected(tmp_path):
    m = copy.deepcopy(MODELS)
    m["tiers"]["big"]["escalate_to"] = "small"
    with pytest.raises(ConfigError, match="escalation loop"):
        load_config(write_config(tmp_path, models=m))


def test_agent_with_unknown_tier(tmp_path):
    a = copy.deepcopy(AGENTS)
    a["agents"]["reviewer"]["model"]["tier"] = "nope"
    with pytest.raises(ConfigError, match="unknown tier 'nope'"):
        load_config(write_config(tmp_path, agents=a))


def test_economy_profile_required(tmp_path):
    f = copy.deepcopy(FACTORY)
    del f["optimization"]["profiles"]["economy"]
    with pytest.raises(ConfigError, match="economy"):
        load_config(write_config(tmp_path, factory=f))


def test_all_problems_reported_together(tmp_path):
    m = copy.deepcopy(MODELS)
    m["tiers"]["small"]["candidates"].append("ghost:x")
    m["tiers"]["big"]["escalate_to"] = "missing"
    with pytest.raises(ConfigError) as e:
        load_config(write_config(tmp_path, models=m))
    assert "ghost" in str(e.value) and "missing" in str(e.value)


def test_unknown_keys_rejected(tmp_path):
    f = copy.deepcopy(FACTORY)
    f["optimization"]["profle_typo"] = "x"
    with pytest.raises(ConfigError, match="profle_typo"):
        load_config(write_config(tmp_path, factory=f))


def test_state_dir_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_STATE_DIR", str(tmp_path / "elsewhere"))
    cfg = load_config(write_config(tmp_path / "c"))
    assert cfg.state_dir == tmp_path / "elsewhere"
