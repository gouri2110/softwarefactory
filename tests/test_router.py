import pytest

from factory.llm.registry import ModelRegistry, RegistryCache
from factory.llm.router import CircuitBreaker, ModelRouter, NoCandidateError, RouteRequest


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def router(cfg, store, tmp_path, clock):
    reg = ModelRegistry(cfg, RegistryCache(tmp_path / "c.json"))
    return ModelRouter(reg, store, cfg.settings, CircuitBreaker(2, 60, clock))


def rq(**kw):
    base = dict(task_type="implement", tier="small", est_input_tokens=2000, max_output_tokens=1000)
    base.update(kw)
    return RouteRequest(**base)


CHEAP, FAST = "prov_a:fam1/cheap-slow", "prov_b:fam2/pricey-fast"


def test_economy_prefers_cheap_speed_prefers_fast(router):
    assert router.select(rq(), profile="economy").deployment.id == CHEAP
    assert router.select(rq(), profile="speed").deployment.id == FAST


def test_balanced_weighs_both(router):
    sel = router.select(rq())
    assert sel.deployment.id == FAST          # 6x faster for 5x the (tiny) price
    assert "profile=balanced" in sel.reason and "next:" in sel.reason


def test_background_work_uses_low_time_weight(router):
    assert router.select(rq(background=True)).deployment.id == CHEAP


def test_context_too_small_moves_up_a_tier_with_reason(router):
    sel = router.select(rq(est_input_tokens=30000))
    assert sel.tier == "big" and sel.skipped_tiers == ["small"]
    assert "context 32,000 too small" in sel.reason and "moved up from small" in sel.reason


def test_family_exclusion_for_independent_review(router):
    sel = router.select(rq(tier="big", exclude_families={"fam1"}))
    assert sel.deployment.id == "prov_a:fam3/big"
    assert "same model family" in sel.rejected["prov_b:fam1/big-b"]


def test_nothing_left_raises_with_explanation(router):
    with pytest.raises(NoCandidateError, match="already failed"):
        router.select(rq(tier="big", exclude={"prov_a:fam3/big", "prov_b:fam1/big-b"}))


def test_pinned_model_wins(router):
    sel = router.select(rq(prefer=[FAST]), profile="economy")
    assert sel.deployment.id == FAST and "pinned" in sel.reason


def test_learning_from_failures_changes_choice(router, store):
    assert router.select(rq()).deployment.id == FAST
    for _ in range(6):
        store.record_outcome(FAST, "implement", success=False)
    assert router.select(rq()).deployment.id == CHEAP


def test_proven_model_kept_only_within_margin(router, store):
    store.record_outcome(CHEAP, "implement", success=True)
    assert router.select(rq(), profile="balanced").deployment.id == CHEAP     # close race: keep proven
    assert router.select(rq(), profile="speed").deployment.id == FAST         # clear winner: switch


def test_circuit_breaker_benches_then_half_opens(router, clock):
    router.breaker.record_failure(FAST)
    assert router.select(rq(), profile="speed").deployment.id == FAST          # 1 failure: still ok
    router.breaker.record_failure(FAST)
    sel = router.select(rq(), profile="speed")
    assert sel.deployment.id == CHEAP and "benched" in sel.rejected[FAST]
    clock.t += 61
    assert router.select(rq(), profile="speed").deployment.id == FAST


def test_unavailable_provider_explained(cfg, store, tmp_path):
    reg = ModelRegistry(cfg, RegistryCache(tmp_path / "c.json"), {"prov_b": "environment variable B_KEY is not set"})
    sel = ModelRouter(reg, store, cfg.settings).select(rq(), profile="speed")
    assert sel.deployment.id == CHEAP and "B_KEY" in sel.rejected[FAST]
