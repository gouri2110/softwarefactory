"""`factory` command line."""

from __future__ import annotations

import asyncio
import json
import time

import typer
from pydantic import BaseModel

from factory.config.loader import ConfigError, load_config
from factory.llm.costs import compute_cost
from factory.llm.gateway import LLMGatewayError
from factory.llm.registry import CACHE_FILE, RegistryCache, sync_registry
from factory.llm.router import NoCandidateError, RouteRequest
from factory.llm.structured import json_schema_of, parse_structured, schema_instruction
from factory.llm.types import LLMRequest, Message, ProviderError
from factory.runtime import build_runtime, load_env_files
from factory.telemetry.reports import usage_summary

app = typer.Typer(help="Autonomous Software Factory", no_args_is_help=True, add_completion=False)
providers_app = typer.Typer(help="LLM providers", no_args_is_help=True)
models_app = typer.Typer(help="Model registry", no_args_is_help=True)
config_app = typer.Typer(help="Configuration", no_args_is_help=True)
app.add_typer(providers_app, name="providers")
app.add_typer(models_app, name="models")
app.add_typer(config_app, name="config")


def _runtime():
    load_env_files()
    try:
        return build_runtime()
    except ConfigError as e:
        typer.secho(str(e), fg="red", err=True)
        raise typer.Exit(2) from e


def _usd(v) -> str:
    return "unknown" if v is None else f"${v:.6f}"


# ----------------------------------------------------------------------------- config
@config_app.command("check")
def config_check() -> None:
    """Validate all config files and show what is enabled."""
    load_env_files()
    try:
        cfg = load_config()
    except ConfigError as e:
        typer.secho(str(e), fg="red")
        raise typer.Exit(2) from e
    typer.secho(f"Config OK ({cfg.config_dir})", fg="green")
    for name, p in cfg.providers.providers.items():
        state = "enabled" if p.enabled else "disabled"
        typer.echo(f"  provider {name:14} {state:9} {p.base_url or p.class_path}")
    for tname, t in cfg.models.tiers.items():
        typer.echo(f"  tier {tname:18} -> {t.escalate_to or '-':18} {len(t.candidates)} candidates")
    typer.echo(f"  agents: {', '.join(a for a, c in cfg.agents.agents.items() if c.enabled)}")
    o = cfg.settings.optimization
    typer.echo(f"  profile={o.profile} execution={cfg.settings.execution.mode} hitl={cfg.settings.hitl.mode}")


# ----------------------------------------------------------------------------- providers
class _Check(BaseModel):
    ok: bool
    word: str


@providers_app.command("test")
def providers_test(name: str = typer.Option(None, help="Only test this provider")) -> None:
    """Check each enabled provider: key present, model list, a tiny structured call."""
    rt = _runtime()

    async def run() -> int:
        failures = 0
        for pname in rt.providers.disabled:
            if not name or name == pname:
                typer.echo(f"- {pname}: disabled in providers.yaml")
        for pname, reason in rt.providers.unavailable.items():
            if not name or name == pname:
                typer.secho(f"✗ {pname}: unavailable: {reason}", fg="red")
                failures += 1
        for pname, prov in rt.providers.providers.items():
            if name and name != pname:
                continue
            pc = rt.cfg.providers.providers[pname]
            typer.echo(f"• {pname} ({pc.base_url})")
            try:
                models = await prov.list_models()
                typer.echo(f"    model list: {len(models)} models" if models else "    model list: not offered")
            except ProviderError as e:
                typer.secho(f"    model list failed: {e}", fg="yellow")
            model = pc.test_model or next((d.model for d in rt.registry.deployments.values()
                                           if d.provider == pname), None)
            if not model:
                typer.secho("    no test model configured (set test_model)", fg="yellow")
                continue
            dep_id = f"{pname}:{model}"
            dep = rt.registry.deployments.get(dep_id)
            msgs = [Message(role="system", content=schema_instruction(_Check)),
                    Message(role="user", content='Return ok=true and word="ready".')]
            mode = dep.structured_output if dep else pc.structured_output
            req = LLMRequest(model=model, messages=msgs, max_tokens=200, temperature=0,
                             json_schema=json_schema_of(_Check), schema_name="Check", structured_mode=mode)
            try:
                resp = await prov.complete(req)
            except ProviderError as e:
                typer.secho(f"    ✗ call to {model} failed: {e}", fg="red")
                failures += 1
                continue
            obj, problem = parse_structured(resp.content, _Check)
            cost = compute_cost(dep, resp.usage) if dep else None
            if dep:
                rt.recorder.record(
                    run_id="providers-test", task_id=None, agent="cli", task_type="provider_check", dep=dep,
                    tier="-", reason="providers test", attempt=1, is_fallback=False, is_escalation=False,
                    is_repair=False, usage=resp.usage, cost=cost, estimated_cost=None,
                    latency_ms=resp.latency_ms, http_attempts=resp.http_attempts,
                    status="ok" if problem is None else "invalid_output", error=problem, messages=msgs,
                    response_text=resp.content, schema=req.json_schema, generation_id=resp.generation_id,
                    background=False, profile="-")
            mark = "✓" if problem is None else "✗"
            typer.secho(
                f"    {mark} {model}: {resp.latency_ms} ms, {resp.usage.input_tokens}+{resp.usage.output_tokens} "
                f"tokens, cost {_usd(cost.actual_usd if cost else resp.usage.reported_cost_usd)} "
                f"({cost.actual_source if cost else 'n/a'}), structured={mode} "
                f"{'valid' if problem is None else 'INVALID: ' + problem}",
                fg="green" if problem is None else "red")
            failures += problem is not None
        return failures

    try:
        failures = asyncio.run(run())
    finally:
        asyncio.run(rt.aclose())
    raise typer.Exit(1 if failures else 0)


# ----------------------------------------------------------------------------- models
@models_app.command("sync")
def models_sync() -> None:
    """Refresh model metadata (context size, prices, capabilities) from every enabled provider."""
    load_env_files()
    cfg = load_config()
    from factory.llm.providers.loader import build_providers
    import os
    # Model lists are usually public: sync even providers whose key is missing.
    env = dict(os.environ)
    for p in cfg.providers.providers.values():
        if p.enabled and p.api_key_env and not env.get(p.api_key_env):
            env[p.api_key_env] = "sync-without-key"
    ps = build_providers(cfg, env=env)

    async def run():
        try:
            return await sync_registry(cfg, ps.providers, RegistryCache(cfg.state_dir / CACHE_FILE))
        finally:
            await ps.aclose()

    for pname, result in asyncio.run(run()).items():
        typer.echo(f"  {pname}: {result}")
    rt = _runtime()
    missing = [d for d in rt.registry.deployments.values() if not d.available and d.provider not in rt.providers.disabled
               and d.provider not in rt.providers.unavailable]
    for d in missing:
        typer.secho(f"  ! {d.id}: {d.unavailable_reason}", fg="yellow")
    asyncio.run(rt.aclose())


@models_app.command("list")
def models_list(tier: str = typer.Option(None, help="Only this tier")) -> None:
    """Show configured deployments with their capabilities and prices."""
    rt = _runtime()
    tiers = [tier] if tier else list(rt.cfg.models.tiers)
    for t in tiers:
        typer.secho(f"[{t}] -> escalates to {rt.registry.next_tier(t) or '-'}", bold=True)
        for d in rt.registry.tier_candidates(t):
            price = (f"${d.price_in_per_mtok:.3f}/${d.price_out_per_mtok:.3f} per Mtok"
                     if d.price_known else "price unknown")
            status = "ok" if d.available else f"UNAVAILABLE ({d.unavailable_reason})"
            typer.echo(f"  {d.id:52} ctx={d.context_length:>9,} {price:28} code={d.coding} reason={d.reasoning} "
                       f"so={d.structured_output:11} open={d.is_open_weight} [{d.metadata_source}] {status}")
    asyncio.run(rt.aclose())


# ----------------------------------------------------------------------------- route (dry run)
@app.command("route")
def route(task_type: str = typer.Option("implement"), tier: str = typer.Option("code_small"),
          input_tokens: int = typer.Option(6000), max_output: int = typer.Option(2048),
          profile: str = typer.Option(None), background: bool = typer.Option(False)) -> None:
    """Dry run: which model would the router choose, and why? (no API call)"""
    rt = _runtime()
    try:
        sel = rt.router.select(RouteRequest(task_type=task_type, tier=tier, est_input_tokens=input_tokens,
                                            max_output_tokens=max_output, background=background), profile=profile)
        typer.echo(sel.deployment.id)
        for part in sel.reason.split(" | "):
            typer.echo(f"  {part}")
    except NoCandidateError as e:
        typer.secho(str(e), fg="red")
        raise typer.Exit(1) from e
    finally:
        asyncio.run(rt.aclose())


# ----------------------------------------------------------------------------- ask (smoke test)
@app.command("ask")
def ask(prompt: str, tier: str = typer.Option("fast"), task_type: str = typer.Option("classification"),
        max_tokens: int = typer.Option(512)) -> None:
    """Send one prompt through the full gateway (routing, fallback, recording)."""
    rt = _runtime()

    async def run():
        try:
            return await rt.gateway.complete(agent="cli", task_type=task_type, tier=tier,
                                             messages=[Message(role="user", content=prompt)],
                                             max_tokens=max_tokens, run_id="cli-ask")
        finally:
            await rt.aclose()

    t0 = time.monotonic()
    try:
        r = asyncio.run(run())
    except LLMGatewayError as e:
        typer.secho(str(e), fg="red")
        raise typer.Exit(1) from e
    typer.echo(r.text)
    typer.secho(f"\n[{r.deployment}] {r.total_tokens} tokens, cost ${r.cost_usd:.6f} "
                f"(paid-equivalent ${r.equivalent_cost_usd:.6f}), {time.monotonic() - t0:.1f}s, "
                f"fallbacks={r.fallbacks} escalations={r.escalations}", fg="cyan")
    typer.secho(f"why: {r.selection_reason}", fg="cyan")


# ----------------------------------------------------------------------------- usage
@app.command("usage")
def usage(run: str = typer.Option(None, help="Run id (default: all)"),
          as_json: bool = typer.Option(False, "--json")) -> None:
    """Token, cost and time report from recorded calls."""
    rt = _runtime()
    s = usage_summary(rt.store, run)
    asyncio.run(rt.aclose())
    if as_json:
        typer.echo(json.dumps(s, indent=2, default=str))
        return
    t = s["totals"]
    typer.secho("Totals", bold=True)
    typer.echo(f"  calls {t['calls']} (ok {t['ok_calls']}), tokens {t['total_tokens']:,} "
               f"(in {t['input_tokens']:,} / out {t['output_tokens']:,})")
    typer.echo(f"  actual cost ${t['actual_cost_usd']:.6f}, paid-equivalent ${t['equivalent_cost_usd']:.6f}, "
               f"LLM time {t['llm_latency_ms'] / 1000:.1f}s")
    typer.echo(f"  retry overhead: {t['retry_tokens']:,} tokens, ${t['retry_cost_usd']:.6f}, "
               f"{t['retry_latency_ms'] / 1000:.1f}s (fallbacks {t['fallbacks']}, escalations {t['escalations']}, "
               f"repairs {t['repairs']})")
    for group in ("by_agent", "by_model", "by_provider"):
        typer.secho(group.replace("_", " ").title(), bold=True)
        for g in s[group]:
            typer.echo(f"  {str(g['k']):52} calls {g['calls']:>4}  tokens {g['total_tokens'] or 0:>9,}  "
                       f"${g['actual_cost_usd']:.6f}  {(g['latency_ms'] or 0) / 1000:7.1f}s")


if __name__ == "__main__":
    app()
