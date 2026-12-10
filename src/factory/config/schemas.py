"""Typed schemas for the four configuration files.

config/providers.yaml  -> ProvidersFile   (which LLM providers exist and how to reach them)
config/models.yaml     -> ModelsFile      (deployments "provider:model", tiers, capability overrides)
config/agents.yaml     -> AgentsFile      (per-agent model/tier choice and activation rules)
config/factory.yaml    -> FactorySettings (optimisation profile, execution, budget, HITL, LLM limits)
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

StructuredMode = Literal["json_schema", "json_object", "prompt_only"]
CostMode = Literal["reported", "price_table", "zero"]
Complexity = Literal["trivial", "simple", "moderate", "complex"]
COMPLEXITY_ORDER: list[str] = ["trivial", "simple", "moderate", "complex"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- providers.yaml
class ProviderConfig(_Strict):
    kind: Literal["openai_compatible", "custom"] = "openai_compatible"
    base_url: str | None = None
    api_key_env: str | None = None          # name of the env var holding the key; None = no key
    headers: dict[str, str] = Field(default_factory=dict)
    extras: Literal["openrouter"] | None = None
    cost: CostMode = "price_table"
    enabled: bool = True
    timeout_s: float | None = None
    max_retries: int | None = None
    structured_output: StructuredMode = "json_object"   # default for this provider's models
    tool_calling: bool = True
    models_endpoint: bool = True            # provider exposes GET {base_url}/models
    max_concurrency: int = 4
    rate_limit_rpm: int | None = None
    test_model: str | None = None           # model used by `factory providers test`
    class_path: str | None = Field(default=None, alias="class")  # for kind=custom: "pkg.mod:Class"

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class ProviderDefaults(_Strict):
    timeout_s: float = 120.0
    max_retries: int = 3
    max_retry_wait_s: float = 30.0   # longer Retry-After => fail over instead of waiting


class ProvidersFile(_Strict):
    providers: dict[str, ProviderConfig]
    defaults: ProviderDefaults = Field(default_factory=ProviderDefaults)

    @field_validator("providers")
    @classmethod
    def _names(cls, v: dict[str, ProviderConfig]) -> dict[str, ProviderConfig]:
        for name in v:
            if ":" in name or not name:
                raise ValueError(f"provider name {name!r} must be non-empty and contain no ':'")
        return v


# --------------------------------------------------------------------------- models.yaml
class TierConfig(_Strict):
    candidates: list[str]                   # deployment ids "provider:model"
    escalate_to: str | None = None


class ModelOverride(_Strict):
    family: str | None = None
    coding: int | None = Field(default=None, ge=1, le=5)
    reasoning: int | None = Field(default=None, ge=1, le=5)
    context_length: int | None = None
    max_output_tokens: int | None = None
    structured_output: StructuredMode | None = None
    tool_calling: bool | None = None
    price_in_per_mtok: float | None = None
    price_out_per_mtok: float | None = None
    reference_price_in_per_mtok: float | None = None    # for model-equivalent cost of free models
    reference_price_out_per_mtok: float | None = None
    rate_limit_rpm: int | None = None
    max_concurrency: int | None = None
    tokens_per_second: float | None = None   # latency prior before history exists


class ModelsFile(_Strict):
    tiers: dict[str, TierConfig]
    models: dict[str, ModelOverride] = Field(default_factory=dict)


# --------------------------------------------------------------------------- agents.yaml
class TierRef(_Strict):
    tier: str


class AgentModelConfig(_Strict):
    tier: str | None = None
    prefer: list[str] = Field(default_factory=list)
    by_task_complexity: dict[Complexity, TierRef] | None = None
    different_family_from: str | None = None
    max_context_tokens: int | None = None


class ActivationRule(_Strict):
    min_complexity: Complexity | None = None
    or_flags: list[str] = Field(default_factory=list)


class AgentConfig(_Strict):
    enabled: bool = True
    activate: Literal["always", "never"] | ActivationRule = "always"
    model: AgentModelConfig
    max_output_tokens: int | None = None
    temperature: float | None = None
    max_attempts_per_task: int | None = None
    max_healing_iterations: int | None = None
    summarise_modules: Literal["lazy", "eager", "off"] | None = None


class AgentDefaults(_Strict):
    max_output_tokens: int = 2048
    temperature: float = 0.1


class AgentsFile(_Strict):
    defaults: AgentDefaults = Field(default_factory=AgentDefaults)
    agents: dict[str, AgentConfig]


# --------------------------------------------------------------------------- factory.yaml
class ProfileWeights(_Strict):
    w_cost: float = Field(ge=0, le=1)
    w_time: float = Field(ge=0, le=1)
    escalate_after: int | dict[Complexity, int] = 1
    speculative: bool = False
    max_parallel_dev_tasks: int = 1


class OptimizationSettings(_Strict):
    profile: str = "balanced"
    profiles: dict[str, ProfileWeights]
    background_w_time: float = 0.1
    stability_margin: float = 0.10      # keep the incumbent model unless a rival is >10% better
    context_budget_tokens: dict[Complexity, int] = Field(
        default_factory=lambda: {"trivial": 4000, "simple": 8000, "moderate": 16000, "complex": 24000}
    )


class ExecutionSettings(_Strict):
    mode: Literal["sequential", "adaptive", "parallel_max"] = "adaptive"
    max_parallel_dev_tasks: int = 3
    max_parallel_llm_calls: int = 4
    max_parallel_containers: int = 2
    min_task_seconds: int = 30
    background_env_setup: bool = True


class BudgetSettings(_Strict):
    mode: Literal["auto"] = "auto"
    on_exceed: Literal["continue_economy"] = "continue_economy"
    runaway_guard_multiplier: float = 5.0
    absolute_ceiling_usd: float | None = 10.0
    time_guard_multiplier: float = 3.0
    time_guard_min_minutes: float = 30.0


class HitlTriggers(_Strict):
    ambiguity_confidence_below: float = 0.55
    destructive_file_ops: bool = True
    new_dependency: bool = True
    db_schema_or_migration: bool = True
    security_sensitive_paths: list[str] = Field(default_factory=list)
    files_changed_exceeds: int = 25
    target_tests_unclear: bool = True     # ask when the problem-statement tests can't be identified


class HitlSettings(_Strict):
    mode: Literal["autonomous", "critical_only", "always_confirm_plan"] = "critical_only"
    channel: list[Literal["dashboard", "cli"]] = Field(default_factory=lambda: ["dashboard", "cli"])
    timeout_action: Literal["pause", "proceed_with_default", "abort"] = "pause"
    triggers: HitlTriggers = Field(default_factory=HitlTriggers)


class LLMSettings(_Strict):
    max_repair_attempts: int = 1
    max_calls_per_request: int = 8
    circuit_breaker_failures: int = 3
    circuit_breaker_minutes: float = 5.0
    unknown_price_per_mtok: float = 2.0    # conservative assumption when a price is unknown
    default_tokens_per_second: float = 40.0


class QualitySettings(_Strict):
    blocking_gates: list[str] = Field(
        default_factory=lambda: ["target_tests", "build", "new_tests", "existing_tests", "regression", "secrets"]
    )


class FactorySettings(_Strict):
    state_dir: str = "~/.factory"
    optimization: OptimizationSettings
    execution: ExecutionSettings = Field(default_factory=ExecutionSettings)
    budget: BudgetSettings = Field(default_factory=BudgetSettings)
    hitl: HitlSettings = Field(default_factory=HitlSettings)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    quality: QualitySettings = Field(default_factory=QualitySettings)
