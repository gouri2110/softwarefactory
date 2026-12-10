import json
from pathlib import Path

import pytest
from pydantic import BaseModel

from factory.budget import BudgetGuardTripped, BudgetTracker
from factory.config.schemas import BudgetSettings
from factory.llm.gateway import LLMGateway, LLMGatewayError
from factory.llm.registry import ModelRegistry, RegistryCache
from factory.llm.router import ModelRouter
from factory.llm.types import AuthError, Message, ServerError
from factory.telemetry.recorder import CallRecorder, Redactor
from factory.telemetry.reports import usage_summary
from tests.conftest import FakeProvider

pytestmark = pytest.mark.anyio
FAST, CHEAP = "prov_b:fam2/pricey-fast", "prov_a:fam1/cheap-slow"


class Ans(BaseModel):
    answer: str


def make(cfg, store, tmp_path, a_script=None, b_script=None, budget=None):
    reg = ModelRegistry(cfg, RegistryCache(tmp_path / "c.json"))
    router = ModelRouter(reg, store, cfg.settings)
    provs = {"prov_a": FakeProvider("prov_a", a_script), "prov_b": FakeProvider("prov_b", b_script),
             "local": FakeProvider("local")}
    rec = CallRecorder(store, tmp_path / "blobs", Redactor(["sk-a-secret-123456"]))
    return LLMGateway(provs, reg, router, store, rec, cfg.settings, budget), provs


def calls(store):
    return [dict(r) for r in store.query("SELECT * FROM llm_calls ORDER BY rowid")]


MSG = [Message(role="user", content="question")]


async def test_success_is_validated_recorded_and_costed(cfg, store, tmp_path):
    gw, provs = make(cfg, store, tmp_path, b_script=['{"answer": "hi"}'])
    r = await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans,
                          run_id="r1")
    assert isinstance(r.output, Ans) and r.output.answer == "hi" and r.deployment == FAST
    (c,) = calls(store)
    assert c["status"] == "ok" and c["agent"] == "developer" and c["deployment"] == FAST
    assert (c["input_tokens"], c["output_tokens"], c["total_tokens"]) == (100, 20, 120)
    assert c["actual_cost_usd"] == pytest.approx((100 * 0.5 + 20 * 1.0) / 1e6)
    assert c["actual_cost_source"] == "price_table" and "chose" in c["selection_reason"]
    sent = provs["prov_b"].requests[0]
    assert sent.json_schema is not None and sent.structured_mode == "json_object"
    assert "SCHEMA" in sent.messages[0].content         # schema instruction injected
    assert store.get_stats(FAST, "implement").calls == 1


async def test_provider_failure_falls_back_to_next_deployment(cfg, store, tmp_path):
    gw, _ = make(cfg, store, tmp_path, a_script=['{"answer": "from a"}'],
                 b_script=[ServerError("boom", provider="prov_b", model="fam2/pricey-fast")])
    r = await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans)
    assert r.output.answer == "from a" and r.fallbacks == 1
    first, second = calls(store)
    assert first["status"] == "server_error" and second["is_fallback"] == 1 and second["deployment"] == CHEAP


async def test_auth_error_benches_whole_provider(cfg, store, tmp_path):
    gw, _ = make(cfg, store, tmp_path, a_script=['{"answer": "a"}'],
                 b_script=[AuthError("bad key", provider="prov_b")])
    await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans)
    assert gw.router.breaker.is_open("prov_b:fam1/big-b")       # other prov_b models benched too


async def test_invalid_json_gets_one_repair_on_same_model(cfg, store, tmp_path):
    gw, provs = make(cfg, store, tmp_path, b_script=["no json here", '{"answer": "fixed"}'])
    r = await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans)
    assert r.output.answer == "fixed" and r.repairs == 1 and r.escalations == 0
    first, second = calls(store)
    assert first["status"] == "invalid_output" and second["is_repair"] == 1
    assert second["deployment"] == first["deployment"]
    assert "could not be used" in provs["prov_b"].requests[1].messages[-1].content


async def test_repeated_invalid_output_escalates_and_is_learned(cfg, store, tmp_path):
    gw, _ = make(cfg, store, tmp_path, a_script=['{"answer": "big model"}'] * 3,
                 b_script=["bad", "still bad", '{"answer": "big model"}'])
    r = await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans)
    assert r.escalations == 1 and r.tier == "big" and r.output.answer == "big model"
    assert calls(store)[-1]["is_escalation"] == 1
    st = store.get_stats(FAST, "implement")
    assert (st.attempts, st.successes) == (1, 0)


async def test_everything_failing_raises_clear_error(cfg, store, tmp_path):
    err = lambda: ServerError("down", provider="x")  # noqa: E731
    gw, _ = make(cfg, store, tmp_path, a_script=[err() for _ in range(10)], b_script=[err() for _ in range(10)])
    with pytest.raises(LLMGatewayError, match="no usable model"):
        await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans)
    assert len(calls(store)) == 4                       # each of the 4 deployments tried exactly once


async def test_plain_text_without_schema(cfg, store, tmp_path):
    gw, _ = make(cfg, store, tmp_path, b_script=["just text"])
    r = await gw.complete(agent="cli", task_type="classification", tier="small", messages=MSG)
    assert r.output == "just text" and r.text == "just text"


async def test_over_budget_continues_in_economy_mode(cfg, store, tmp_path):
    budget = BudgetTracker(BudgetSettings(absolute_ceiling_usd=None, runaway_guard_multiplier=1e9),
                           estimate_usd=1e-9)
    gw, _ = make(cfg, store, tmp_path, a_script=['{"answer": "x"}'] * 2, b_script=['{"answer": "x"}'] * 2,
                 budget=budget)
    await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans, run_id="r")
    r2 = await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans, run_id="r")
    assert r2.output.answer == "x"                                   # the run keeps going, no pause
    assert calls(store)[0]["profile"] == "balanced"
    assert calls(store)[-1]["profile"] == "economy"                  # router now weighs cost at 80%
    assert "profile=economy" in calls(store)[-1]["selection_reason"]
    events = [dict(e) for e in store.query("SELECT * FROM events WHERE kind='budget_soft_exceeded'")]
    assert len(events) == 1 and "economy" in events[0]["message"]


async def test_runaway_guard_stops_before_calling(cfg, store, tmp_path):
    budget = BudgetTracker(BudgetSettings(runaway_guard_multiplier=5), estimate_usd=0.01)
    budget.add(0.06)
    gw, provs = make(cfg, store, tmp_path, budget=budget)
    with pytest.raises(BudgetGuardTripped):
        await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG)
    assert provs["prov_a"].requests == [] and provs["prov_b"].requests == []


async def test_secrets_redacted_from_blobs(cfg, store, tmp_path):
    gw, _ = make(cfg, store, tmp_path, b_script=['{"answer": "ok"}'])
    msgs = [Message(role="user", content="my key is sk-a-secret-123456 please ignore")]
    await gw.complete(agent="developer", task_type="implement", tier="small", messages=msgs, schema=Ans)
    blob = Path(calls(store)[0]["blob_path"]).read_text()
    assert "sk-a-secret-123456" not in blob and "REDACTED" in blob


async def test_usage_summary_includes_retry_overhead(cfg, store, tmp_path):
    gw, _ = make(cfg, store, tmp_path, b_script=["bad", '{"answer": "ok"}'])
    await gw.complete(agent="developer", task_type="implement", tier="small", messages=MSG, schema=Ans, run_id="r9")
    s = usage_summary(store, "r9")
    t = s["totals"]
    assert t["calls"] == 2 and t["repairs"] == 1 and t["total_tokens"] == 240
    assert t["retry_tokens"] == 240           # invalid call + its repair both count as retry overhead
    assert s["by_agent"][0]["k"] == "developer"
    json.dumps(s)                             # report is serialisable
