"""Usage / cost / time summaries from recorded LLM calls."""

from __future__ import annotations

from factory.state.db import Store


def _group(store: Store, key: str, where: str, params: tuple) -> list[dict]:
    rows = store.query(
        f"""SELECT {key} AS k, COUNT(*) AS calls,
                   SUM(status='ok') AS ok_calls,
                   SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                   SUM(total_tokens) AS total_tokens,
                   SUM(COALESCE(actual_cost_usd, 0)) AS actual_cost_usd,
                   SUM(actual_cost_usd IS NULL AND status='ok') AS unknown_cost_calls,
                   SUM(COALESCE(estimated_cost_usd, 0)) AS equivalent_cost_usd,
                   SUM(latency_ms) AS latency_ms
            FROM llm_calls {where} GROUP BY {key} ORDER BY actual_cost_usd DESC""", params)
    return [dict(r) for r in rows]


def usage_summary(store: Store, run_id: str | None = None) -> dict:
    where, params = ("WHERE run_id = ?", (run_id,)) if run_id else ("", ())
    tot = store.query(
        f"""SELECT COUNT(*) AS calls, SUM(status='ok') AS ok_calls,
                   SUM(total_tokens) AS total_tokens, SUM(input_tokens) AS input_tokens,
                   SUM(output_tokens) AS output_tokens,
                   SUM(COALESCE(actual_cost_usd,0)) AS actual_cost_usd,
                   SUM(COALESCE(estimated_cost_usd,0)) AS equivalent_cost_usd,
                   SUM(latency_ms) AS llm_latency_ms,
                   SUM(is_fallback) AS fallbacks, SUM(is_escalation) AS escalations, SUM(is_repair) AS repairs,
                   SUM(CASE WHEN is_fallback=1 OR is_escalation=1 OR is_repair=1 OR status!='ok'
                            THEN total_tokens ELSE 0 END) AS retry_tokens,
                   SUM(CASE WHEN is_fallback=1 OR is_escalation=1 OR is_repair=1 OR status!='ok'
                            THEN COALESCE(actual_cost_usd,0) ELSE 0 END) AS retry_cost_usd,
                   SUM(CASE WHEN is_fallback=1 OR is_escalation=1 OR is_repair=1 OR status!='ok'
                            THEN latency_ms ELSE 0 END) AS retry_latency_ms
            FROM llm_calls {where}""", params)[0]
    return {
        "totals": {k: (tot[k] or 0) for k in tot.keys()},
        "by_agent": _group(store, "agent", where, params),
        "by_model": _group(store, "deployment", where, params),
        "by_provider": _group(store, "provider", where, params),
        "by_task_type": _group(store, "task_type", where, params),
    }
