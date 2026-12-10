import pytest
from pydantic import BaseModel

from factory.budget import BudgetGuardTripped, BudgetTracker
from factory.config.schemas import BudgetSettings
from factory.llm.costs import compute_cost, estimate_cost
from factory.llm.registry import ModelRegistry, RegistryCache
from factory.llm.structured import extract_json, parse_structured
from factory.llm.types import Usage


class Out(BaseModel):
    answer: str
    score: int


# ----------------------------------------------------------------------------- structured
@pytest.mark.parametrize("text", [
    '{"answer": "x", "score": 1}',
    '```json\n{"answer": "x", "score": 1}\n```',
    '<think>hmm {not json}</think>{"answer": "x", "score": 1}',
    'Sure! Here it is: {"answer": "x", "score": 1} hope that helps',
])
def test_extract_json_variants(text):
    assert extract_json(text) == {"answer": "x", "score": 1}


def test_braces_inside_strings():
    assert extract_json('prefix {"answer": "a } b {", "score": 2}')["answer"] == "a } b {"


def test_schema_mismatch_explains_problem():
    obj, err = parse_structured('{"answer": "x"}', Out)
    assert obj is None and "score" in err


def test_no_json_at_all():
    obj, err = parse_structured("I cannot do that", Out)
    assert obj is None and "no JSON" in err


# ----------------------------------------------------------------------------- costs
def _reg(cfg, tmp_path):
    return ModelRegistry(cfg, RegistryCache(tmp_path / "c.json"))


def test_reported_cost_used_when_present(cfg, tmp_path):
    dep = _reg(cfg, tmp_path).get("prov_a:fam1/cheap-slow")
    c = compute_cost(dep, Usage(input_tokens=1000, output_tokens=1000, reported_cost_usd=0.5))
    assert (c.actual_usd, c.actual_source) == (0.5, "reported")
    assert c.equivalent_usd == pytest.approx((1000 * 0.1 + 1000 * 0.2) / 1e6)


def test_reported_mode_falls_back_to_price_table(cfg, tmp_path):
    dep = _reg(cfg, tmp_path).get("prov_a:fam1/cheap-slow")
    c = compute_cost(dep, Usage(input_tokens=1_000_000, output_tokens=0))
    assert c.actual_source == "price_table_fallback" and c.actual_usd == pytest.approx(0.1)


def test_price_table_and_zero_modes(cfg, tmp_path):
    reg = _reg(cfg, tmp_path)
    c = compute_cost(reg.get("prov_b:fam2/pricey-fast"), Usage(input_tokens=2_000_000, output_tokens=1_000_000))
    assert c.actual_source == "price_table" and c.actual_usd == pytest.approx(2.0)
    z = compute_cost(reg.get("local:llama"), Usage(input_tokens=5000, output_tokens=5000))
    assert (z.actual_usd, z.actual_source) == (0.0, "zero")


def test_estimate_uses_conservative_price_when_unknown(cfg, tmp_path):
    dep = _reg(cfg, tmp_path).get("prov_a:fam1/cheap-slow")
    dep.price_in_per_mtok = None
    assert estimate_cost(dep, 1_000_000, 0, unknown_price_per_mtok=2.0) == pytest.approx(2.0)


# ----------------------------------------------------------------------------- budget
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_over_estimate_switches_to_economy_but_does_not_stop():
    b = BudgetTracker(BudgetSettings(), estimate_usd=0.10)
    b.add(0.15)
    assert b.profile_override() == "economy"
    b.check()      # no exception: overrun never stops the run


def test_runaway_guard_is_min_of_multiplier_and_ceiling():
    b = BudgetTracker(BudgetSettings(runaway_guard_multiplier=5, absolute_ceiling_usd=10), estimate_usd=0.10)
    assert b.guard_usd == pytest.approx(0.5)
    b.add(0.5)
    with pytest.raises(BudgetGuardTripped):
        b.check()
    big = BudgetTracker(BudgetSettings(absolute_ceiling_usd=10), estimate_usd=4.0)
    assert big.guard_usd == 10


def test_no_ceiling_and_no_estimate_means_no_guard():
    b = BudgetTracker(BudgetSettings(absolute_ceiling_usd=None))
    b.add(1000)
    b.check()


def test_time_guard():
    clock = Clock()
    b = BudgetTracker(BudgetSettings(time_guard_multiplier=3, time_guard_min_minutes=30), estimate_usd=1,
                      estimate_minutes=20, clock=clock)
    assert b.guard_minutes == 60
    clock.t += 59 * 60
    b.check()
    clock.t += 2 * 60
    with pytest.raises(BudgetGuardTripped, match="min"):
        b.check()
