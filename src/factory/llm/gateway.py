"""LLMGateway: the ONLY way agents talk to models.

Per logical request it: picks a deployment (router) -> calls the provider -> records the call
-> validates structured output (one repair) -> falls back on provider failure -> escalates a
tier on evidence -> enforces the runaway guard and the economy switch.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from factory.budget import BudgetTracker
from factory.config.schemas import FactorySettings
from factory.llm.costs import compute_cost, estimate_cost
from factory.llm.providers.base import LLMProvider
from factory.llm.registry import ModelRegistry
from factory.llm.router import ModelRouter, NoCandidateError, RouteRequest
from factory.llm.structured import json_schema_of, parse_structured, repair_prompt, schema_instruction
from factory.llm.tokens import estimate_messages
from factory.llm.types import (
    AuthError,
    LLMRequest,
    Message,
    ModelNotFoundError,
    ProviderError,
    ProviderUnavailableError,
    RateLimitedError,
)
from factory.state.db import Store
from factory.telemetry.recorder import CallRecorder


class LLMGatewayError(Exception):
    """The request could not be completed by any allowed model. Message is user-facing."""


@dataclass
class GatewayResult:
    output: Any                      # validated pydantic object, or str when no schema
    text: str
    deployment: str
    tier: str
    selection_reason: str
    call_ids: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
    equivalent_cost_usd: float = 0.0
    total_tokens: int = 0
    latency_ms: int = 0
    fallbacks: int = 0
    escalations: int = 0
    repairs: int = 0


def _with_schema(messages: list[Message], instruction: str) -> list[Message]:
    msgs = list(messages)
    if msgs and msgs[0].role == "system":
        msgs[0] = Message(role="system", content=msgs[0].content + "\n\n" + instruction)
    else:
        msgs.insert(0, Message(role="system", content=instruction))
    return msgs


class LLMGateway:
    def __init__(self, providers: dict[str, LLMProvider], registry: ModelRegistry, router: ModelRouter,
                 store: Store, recorder: CallRecorder, settings: FactorySettings,
                 budget: BudgetTracker | None = None):
        self.providers = providers
        self.registry = registry
        self.router = router
        self.store = store
        self.recorder = recorder
        self.settings = settings
        self.budget = budget
        self._economy_announced = False

    def _profile(self, run_id: str | None) -> str | None:
        if self.budget is None:
            return None
        override = self.budget.profile_override()
        if override and not self._economy_announced:
            self._economy_announced = True
            self.store.event(run_id, "budget_soft_exceeded",
                             f"Spent ${self.budget.spent_usd:.4f}, above the estimate "
                             f"${self.budget.estimate_usd:.4f}. Continuing in economy mode.")
        return override

    async def complete(self, *, agent: str, task_type: str, tier: str, messages: list[Message],
                       schema: type[BaseModel] | None = None, max_tokens: int = 2048,
                       temperature: float = 0.1, prefer: list[str] | None = None,
                       exclude_families: set[str] | None = None, background: bool = False,
                       run_id: str | None = None, task_id: str | None = None) -> GatewayResult:
        json_schema = json_schema_of(schema) if schema else None
        base = _with_schema(messages, schema_instruction(schema)) if schema else list(messages)
        work = base
        cur_tier = tier
        tried: set[str] = set()
        pinned = list(prefer or [])
        is_fallback = is_escalation = is_repair = False
        repairs_left = self.settings.llm.max_repair_attempts
        res = GatewayResult(output=None, text="", deployment="", tier=tier, selection_reason="")
        last_error = ""

        for attempt in range(1, self.settings.llm.max_calls_per_request + 1):
            if self.budget:
                self.budget.check()          # raises BudgetGuardTripped only at the runaway guard
            profile = self._profile(run_id)
            est_in = estimate_messages(work)
            try:
                sel = self.router.select(RouteRequest(
                    task_type=task_type, tier=cur_tier, est_input_tokens=est_in, max_output_tokens=max_tokens,
                    needs_structured=schema is not None, prefer=pinned, exclude=tried,
                    exclude_families=set(exclude_families or ()), background=background), profile=profile)
            except NoCandidateError as e:
                raise LLMGatewayError(f"{agent}/{task_type}: {e}. Last error: {last_error or 'none'}") from e
            dep = sel.deployment
            prov = self.providers.get(dep.provider)
            res.selection_reason, res.tier = sel.reason, sel.tier
            out_cap = min(max_tokens, dep.max_output_tokens) if dep.max_output_tokens else max_tokens
            req = LLMRequest(model=dep.model, messages=work, max_tokens=out_cap, temperature=temperature,
                             json_schema=json_schema, schema_name=(schema.__name__ if schema else "output"),
                             structured_mode=dep.structured_output if schema else None)
            est_cost = estimate_cost(dep, est_in, out_cap // 2, self.settings.llm.unknown_price_per_mtok)
            common = dict(run_id=run_id, task_id=task_id, agent=agent, task_type=task_type, dep=dep,
                          tier=sel.tier, reason=sel.reason, attempt=attempt, is_fallback=is_fallback,
                          is_escalation=is_escalation, is_repair=is_repair, messages=work, schema=json_schema,
                          background=background, profile=sel.profile)
            try:
                if prov is None:
                    raise ProviderUnavailableError("provider not loaded", provider=dep.provider, model=dep.model)
                resp = await prov.complete(req)
            except ProviderError as e:
                last_error = str(e)
                status = "rate_limited" if isinstance(e, RateLimitedError) else e.kind
                res.call_ids.append(self.recorder.record(
                    **common, usage=None, cost=None, estimated_cost=est_cost, latency_ms=e.latency_ms,
                    http_attempts=e.http_attempts, status=status, error=str(e), response_text=None,
                    generation_id=None))
                self.store.record_call_stats(dep.id, task_type, ok=False,
                                             rate_limited=isinstance(e, RateLimitedError),
                                             latency_ms=e.latency_ms, input_tokens=0, output_tokens=0, cost=0)
                if isinstance(e, (AuthError, ProviderUnavailableError)):
                    for d in self.registry.deployments.values():   # whole provider is unusable
                        if d.provider == dep.provider:
                            self.router.breaker.record_failure(d.id, hard=True)
                            tried.add(d.id)
                else:
                    self.router.breaker.record_failure(dep.id, hard=isinstance(e, ModelNotFoundError))
                tried.add(dep.id)
                pinned = [p for p in pinned if p not in tried]
                is_fallback, is_repair, is_escalation = True, False, False
                res.fallbacks += 1
                work = base
                continue

            self.router.breaker.record_success(dep.id)
            cost = compute_cost(dep, resp.usage)
            spend = cost.actual_usd if cost.actual_usd is not None else est_cost
            if self.budget:
                self.budget.add(spend)
            res.cost_usd += spend
            res.equivalent_cost_usd += cost.equivalent_usd or 0.0
            res.total_tokens += resp.usage.total_tokens
            res.latency_ms += resp.latency_ms
            self.store.record_call_stats(dep.id, task_type, ok=True, rate_limited=False,
                                         latency_ms=resp.latency_ms, input_tokens=resp.usage.input_tokens,
                                         output_tokens=resp.usage.output_tokens, cost=spend)

            obj, problem = (parse_structured(resp.content, schema) if schema else (resp.content, None))
            res.call_ids.append(self.recorder.record(
                **common, usage=resp.usage, cost=cost, estimated_cost=est_cost, latency_ms=resp.latency_ms,
                http_attempts=resp.http_attempts, status="ok" if problem is None else "invalid_output",
                error=problem, response_text=resp.content, generation_id=resp.generation_id))

            if problem is None:
                res.output, res.text, res.deployment = obj, resp.content, dep.id
                return res

            last_error = f"{dep.id}: {problem}"
            if repairs_left > 0:                       # 1) ask the same model to fix its JSON
                repairs_left -= 1
                res.repairs += 1
                work = base + [Message(role="assistant", content=resp.content[:4000]),
                               Message(role="user", content=repair_prompt(problem))]
                pinned = [dep.id]
                is_repair, is_fallback, is_escalation = True, False, False
                continue
            # 2) evidence of failure -> learn, then escalate one tier
            self.store.record_outcome(dep.id, task_type, success=False)
            tried.add(dep.id)
            nxt = self.registry.next_tier(cur_tier)
            if nxt:
                cur_tier = nxt
                res.escalations += 1
            work, pinned = base, []
            repairs_left = self.settings.llm.max_repair_attempts
            is_escalation, is_repair, is_fallback = True, False, False

        raise LLMGatewayError(
            f"{agent}/{task_type}: no valid answer after {self.settings.llm.max_calls_per_request} calls. "
            f"Last error: {last_error}")
