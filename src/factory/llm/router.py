"""Model router: picks the best deployment per call and explains why.

score = w_cost * exp_cost/ref_cost + w_time * exp_time/ref_time
  exp_cost = estimated call cost / p_success     (a retry pays again)
  exp_time = estimated latency   / p_success     (a retry waits again)
  p_success = Beta posterior from verified outcomes, prior from capability scores
"""

from __future__ import annotations

import statistics
import time
from dataclasses import dataclass, field

from factory.config.schemas import FactorySettings
from factory.llm.costs import estimate_cost
from factory.llm.registry import Deployment, ModelRegistry
from factory.llm.tokens import fits
from factory.state.db import DeploymentStats, Store

CODING_TASKS = {"implement", "code_edit", "write_tests", "fix_failure"}
PRIOR_STRENGTH = 4.0


@dataclass
class RouteRequest:
    task_type: str
    tier: str
    est_input_tokens: int
    max_output_tokens: int
    needs_structured: bool = False
    needs_tools: bool = False
    prefer: list[str] = field(default_factory=list)
    exclude: set[str] = field(default_factory=set)
    exclude_families: set[str] = field(default_factory=set)
    background: bool = False


@dataclass
class Candidate:
    dep: Deployment
    p_success: float
    samples: int
    est_cost: float
    est_time_s: float
    exp_cost: float
    exp_time_s: float
    score: float = 0.0


@dataclass
class Selection:
    deployment: Deployment
    tier: str
    profile: str
    reason: str
    ranked: list[Candidate]
    rejected: dict[str, str]
    skipped_tiers: list[str]


class NoCandidateError(Exception):
    pass


class CircuitBreaker:
    def __init__(self, failures_to_open: int, open_seconds: float, clock=time.time):
        self.n = failures_to_open
        self.open_seconds = open_seconds
        self.clock = clock
        self._consecutive: dict[str, int] = {}
        self._open_until: dict[str, float] = {}

    def record_failure(self, dep_id: str, hard: bool = False) -> None:
        c = self._consecutive.get(dep_id, 0) + 1
        self._consecutive[dep_id] = c
        if hard or c >= self.n:
            self._open_until[dep_id] = self.clock() + self.open_seconds

    def record_success(self, dep_id: str) -> None:
        self._consecutive.pop(dep_id, None)
        self._open_until.pop(dep_id, None)

    def is_open(self, dep_id: str) -> bool:
        until = self._open_until.get(dep_id)
        if until is None:
            return False
        if self.clock() >= until:        # half-open: allow a new try
            self._open_until.pop(dep_id, None)
            self._consecutive[dep_id] = self.n - 1
            return False
        return True

    def open_until(self, dep_id: str) -> float | None:
        return self._open_until.get(dep_id)


class ModelRouter:
    def __init__(self, registry: ModelRegistry, store: Store, settings: FactorySettings,
                 breaker: CircuitBreaker | None = None):
        self.registry = registry
        self.store = store
        self.settings = settings
        self.breaker = breaker or CircuitBreaker(settings.llm.circuit_breaker_failures,
                                                 settings.llm.circuit_breaker_minutes * 60)

    # ------------------------------------------------------------------ estimates
    def _p_success(self, dep: Deployment, task_type: str, st: DeploymentStats) -> float:
        cap = dep.coding if task_type in CODING_TASKS else dep.reasoning
        p0 = min(0.93, 0.35 + 0.12 * cap)
        p = (p0 * PRIOR_STRENGTH + st.successes) / (PRIOR_STRENGTH + st.attempts)
        if dep.is_free:   # free endpoints are often rate-limited or busy
            p *= max(0.3, 1 - st.rate_limited / st.calls) if st.calls else 0.85
        return max(0.05, min(p, 0.99))

    def _estimate(self, dep: Deployment, req: RouteRequest, st: DeploymentStats) -> tuple[float, float]:
        out_tok = st.avg_output_tokens if st.avg_output_tokens else req.max_output_tokens * 0.4
        cost = estimate_cost(dep, req.est_input_tokens, int(out_tok), self.settings.llm.unknown_price_per_mtok)
        if st.avg_latency_ms:
            t = st.avg_latency_ms / 1000
        else:
            tps = dep.tokens_per_second or self.settings.llm.default_tokens_per_second
            t = 1.0 + req.est_input_tokens / 5000 + out_tok / tps
        return cost, t

    # ------------------------------------------------------------------ filtering
    def _viable(self, tier: str, req: RouteRequest) -> tuple[list[Deployment], dict[str, str]]:
        ok: list[Deployment] = []
        rejected: dict[str, str] = {}
        need = int((req.est_input_tokens + req.max_output_tokens) * 1.1)
        for dep in self.registry.tier_candidates(tier):
            if not dep.available:
                rejected[dep.id] = dep.unavailable_reason
            elif dep.id in req.exclude:
                rejected[dep.id] = "already failed for this request"
            elif self.breaker.is_open(dep.id):
                until = self.breaker.open_until(dep.id) or 0
                rejected[dep.id] = f"benched after repeated failures until {time.strftime('%H:%M:%S', time.localtime(until))}"
            elif dep.family in req.exclude_families:
                rejected[dep.id] = f"same model family ({dep.family}) as the work being reviewed"
            elif req.needs_tools and not dep.tool_calling:
                rejected[dep.id] = "no tool-calling support"
            elif not fits(dep.context_length, req.est_input_tokens, req.max_output_tokens):
                rejected[dep.id] = f"context {dep.context_length:,} too small (needs ~{need:,})"
            else:
                ok.append(dep)
        return ok, rejected

    # ------------------------------------------------------------------ selection
    def select(self, req: RouteRequest, profile: str | None = None) -> Selection:
        opt = self.settings.optimization
        pname = profile or opt.profile
        weights = opt.profiles[pname]
        w_cost, w_time = weights.w_cost, weights.w_time
        if req.background:
            w_time = opt.background_w_time
            w_cost = 1 - w_time

        tier, skipped = req.tier, []
        all_rejected: dict[str, str] = {}
        while True:
            deps, rejected = self._viable(tier, req)
            all_rejected.update(rejected)
            if deps:
                break
            nxt = self.registry.next_tier(tier)
            if not nxt:
                detail = "; ".join(f"{k}: {v}" for k, v in all_rejected.items()) or "no candidates"
                raise NoCandidateError(f"no usable model in tier {req.tier!r} or above ({detail})")
            skipped.append(tier)
            tier = nxt

        cands: list[Candidate] = []
        for dep in deps:
            st = self.store.get_stats(dep.id, req.task_type)
            p = self._p_success(dep, req.task_type, st)
            cost, t = self._estimate(dep, req, st)
            cands.append(Candidate(dep, p, st.attempts, cost, t, cost / p, t / p))

        positive = [c.exp_cost for c in cands if c.exp_cost > 0]
        ref_cost = statistics.median(positive) if positive else 1.0
        ref_time = statistics.median([c.exp_time_s for c in cands]) or 1.0
        for c in cands:
            c.score = w_cost * c.exp_cost / ref_cost + w_time * c.exp_time_s / ref_time
        cands.sort(key=lambda c: c.score)

        note = ""
        pinned = [c for p in req.prefer for c in cands if c.dep.id == p]
        if pinned:
            first = pinned[0]
            cands.remove(first)
            cands.insert(0, first)
            note = "pinned in agents.yaml"
        else:
            inc = self.store.incumbent(req.task_type, [c.dep.id for c in cands])
            best = cands[0]
            if inc and inc != best.dep.id:
                ic = next(c for c in cands if c.dep.id == inc)
                if ic.score <= best.score * (1 + opt.stability_margin):
                    cands.remove(ic)
                    cands.insert(0, ic)
                    note = f"kept proven model (within {opt.stability_margin:.0%} of best score)"

        chosen = cands[0]
        reason = self._explain(chosen, cands, all_rejected, tier, req, pname, skipped, note)
        return Selection(chosen.dep, tier, pname, reason, cands, all_rejected, skipped)

    @staticmethod
    def _explain(chosen: Candidate, cands: list[Candidate], rejected: dict[str, str], tier: str,
                 req: RouteRequest, profile: str, skipped: list[str], note: str) -> str:
        def fmt(c: Candidate) -> str:
            return (f"{c.dep.id} (success≈{c.p_success:.0%} from {c.samples} runs, "
                    f"~${c.est_cost:.4f}, ~{c.est_time_s:.1f}s, score {c.score:.2f})")
        parts = [f"tier={tier} profile={profile}{' background' if req.background else ''}"]
        if skipped:
            parts.append(f"moved up from {', '.join(skipped)} (no usable model there)")
        parts.append(f"chose {fmt(chosen)}" + (f" [{note}]" if note else ""))
        others = [fmt(c) for c in cands[1:3]]
        if others:
            parts.append("next: " + "; ".join(others))
        if rejected:
            parts.append("excluded: " + "; ".join(f"{k}: {v}" for k, v in list(rejected.items())[:4]))
        return " | ".join(parts)
