"""Database schema, stats, and code-hygiene rules (no hard-coded providers/models)."""

import re
from pathlib import Path

from typer.testing import CliRunner

from factory.cli import app
from factory.config.loader import load_config
from factory.state.db import Store

SRC = Path(__file__).resolve().parents[1] / "src" / "factory"

EXPECTED_TABLES = {"repositories", "runs", "checkpoints", "artifacts", "tasks", "llm_calls", "tool_executions",
                   "test_runs", "test_results", "fix_attempts", "quality_gates", "context_entries",
                   "model_stats", "approvals", "events", "meta"}


def test_schema_has_all_tables(tmp_path):
    s = Store(tmp_path / "x.db")
    names = {r["name"] for r in s.query("SELECT name FROM sqlite_master WHERE type='table'")}
    assert EXPECTED_TABLES <= names
    assert s.query("PRAGMA journal_mode")[0][0] == "wal"
    s.close()


def test_stats_averages_and_incumbent(store):
    store.record_call_stats("p:m", "t", ok=True, rate_limited=False, latency_ms=1000, input_tokens=100,
                            output_tokens=50, cost=0.01)
    store.record_call_stats("p:m", "t", ok=True, rate_limited=False, latency_ms=3000, input_tokens=300,
                            output_tokens=150, cost=0.03)
    store.record_call_stats("p:m", "t", ok=False, rate_limited=True, latency_ms=0, input_tokens=0,
                            output_tokens=0, cost=0)
    st = store.get_stats("p:m", "t")
    assert (st.calls, st.errors, st.rate_limited) == (3, 1, 1)
    assert st.avg_latency_ms == 2000 and st.avg_output_tokens == 100
    assert store.incumbent("t", ["p:m"]) is None
    store.record_outcome("p:m", "t", success=True)
    assert store.incumbent("t", ["p:m", "p:other"]) == "p:m"


def test_no_provider_or_model_hardcoded_in_core_code():
    """FR-LLM-03: model ids and provider URLs/names live only in config (and the opt-in extras adapter)."""
    cfg = load_config()
    model_ids = {d.split(":", 1)[1] for t in cfg.models.tiers.values() for d in t.candidates}
    urls = {p.base_url for p in cfg.providers.providers.values() if p.base_url}
    allowed_provider_mentions = {"llm/providers/openrouter.py", "llm/providers/loader.py",
                                 "llm/providers/__init__.py", "config/schemas.py"}
    offenders = []
    for f in SRC.rglob("*.py"):
        rel = f.relative_to(SRC).as_posix()
        text = f.read_text()
        offenders += [f"{rel}: model id {m}" for m in model_ids if m in text]
        offenders += [f"{rel}: url {u}" for u in urls if u in text]
        if rel not in allowed_provider_mentions and re.search(r"openrouter", text, re.I):
            offenders.append(f"{rel}: mentions a specific provider")
    assert offenders == []


def test_cli_config_check_and_route(tmp_path, monkeypatch):
    monkeypatch.setenv("FACTORY_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real-0000")
    runner = CliRunner()
    r = runner.invoke(app, ["config", "check"])
    assert r.exit_code == 0 and "Config OK" in r.output
    r = runner.invoke(app, ["route", "--tier", "code_small", "--input-tokens", "1000", "--max-output", "500"])
    assert r.exit_code == 0, r.output
    assert "chose" in r.output and "profile=balanced" in r.output
