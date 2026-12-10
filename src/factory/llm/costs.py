"""Actual vs model-equivalent cost.

actual      = what was (or will be) billed. Source depends on the provider's `cost` mode.
equivalent  = tokens x paid list price (for free models: the paid variant's / reference price),
              i.e. "what this would have cost on a paid tier".
"""

from __future__ import annotations

from dataclasses import dataclass

from factory.llm.registry import Deployment
from factory.llm.types import Usage


@dataclass(frozen=True)
class CallCost:
    actual_usd: float | None
    actual_source: str          # reported | price_table | price_table_fallback | zero | free | unknown
    equivalent_usd: float | None


def _price(tokens_in: int, tokens_out: int, pin: float | None, pout: float | None) -> float | None:
    if pin is None or pout is None:
        return None
    return (tokens_in * pin + tokens_out * pout) / 1_000_000


def compute_cost(dep: Deployment, usage: Usage) -> CallCost:
    tin, tout = usage.input_tokens, usage.output_tokens
    equivalent = _price(tin, tout, dep.ref_price_in_per_mtok, dep.ref_price_out_per_mtok)
    if dep.cost_mode == "zero":
        return CallCost(0.0, "zero", equivalent)
    if dep.cost_mode == "reported" and usage.reported_cost_usd is not None:
        return CallCost(usage.reported_cost_usd, "reported", equivalent)
    if dep.is_free:
        return CallCost(0.0, "free", equivalent)
    computed = _price(tin, tout, dep.price_in_per_mtok, dep.price_out_per_mtok)
    if computed is None:
        return CallCost(None, "unknown", equivalent)
    source = "price_table" if dep.cost_mode == "price_table" else "price_table_fallback"
    return CallCost(computed, source, equivalent)


def estimate_cost(dep: Deployment, tokens_in: int, tokens_out: int, unknown_price_per_mtok: float) -> float:
    """Pre-call estimate used by the router and budget (never None)."""
    if dep.cost_mode == "zero" or dep.is_free:
        return 0.0
    pin = dep.price_in_per_mtok if dep.price_in_per_mtok is not None else unknown_price_per_mtok
    pout = dep.price_out_per_mtok if dep.price_out_per_mtok is not None else unknown_price_per_mtok
    return (tokens_in * pin + tokens_out * pout) / 1_000_000
