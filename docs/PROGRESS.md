# Build Progress

A phase is marked complete only with execution evidence.

| Phase | Status |
|---|---|
| 1. Analyse & design | ✅ Complete: [DESIGN.md](DESIGN.md), [REQUIREMENTS.md](REQUIREMENTS.md) (approved 2026-12-09) |
| 2. Model infrastructure | 🟡 **Code complete, offline-verified. Live API check pending (needs `OPENROUTER_API_KEY`).** |
| 3–8 | Not started |

---

## Phase 2: Model infrastructure (2026-12-09)

### Delivered
| Item | Where | Requirements |
|---|---|---|
| Project skeleton (uv, Python 3.12, git repo) | `pyproject.toml` | C-04 |
| 4 config files, typed + cross-validated (all problems reported at once; typos rejected) | `config/*.yaml`, `src/factory/config/` | NFR-09, FR-AG-04 |
| Provider interface + **one adapter for any OpenAI-compatible API** + OpenRouter extras + custom adapters via config | `src/factory/llm/providers/` | FR-LLM-01/02/14/15, D13 |
| Retries with backoff, `Retry-After`, timeouts, error normalisation, fail over instead of waiting on long rate limits, `response_format` downgrade | `openai_compat.py` | FR-LLM-06/07/08 |
| Model registry: `provider:model` deployments; merge of config overrides > live metadata > defaults; free-variant reference prices; removed models detected | `registry.py` | FR-LLM-12/13/16 |
| Router: cost **and** time score, retry-adjusted; profiles; background weighting; context/capability/family filters; auto tier climb; pinning; stability margin; learning from verified outcomes; circuit breaker; plain-language reason | `router.py` | FR-RT-01…09, D2 |
| Structured output: schema instruction, tolerant JSON extraction, validation, one repair, then escalation | `structured.py`, `gateway.py` | FR-LLM-10 |
| Gateway: the single entry point for agents; fallback across providers; budget soft-limit → economy; runaway guard | `gateway.py`, `budget.py` | FR-BD-03/04/05, D8 |
| Actual vs paid-equivalent cost (reported / price table / zero / free) | `costs.py` | FR-LLM-04, FR-OB-01 |
| SQLite schema for **all** phases; call recording with redacted prompt/response blobs; usage report with retry overhead | `state/db.py`, `telemetry/` | FR-OB-01/03/06, DR-01/02 |
| CLI: `config check`, `providers test`, `models sync/list`, `route` (dry run), `ask`, `usage` | `cli.py` | FR-LLM-17 |

### Evidence
- **Offline test suite: 78 passed** (`uv run pytest`, 1.4 s). Coverage includes:
  - Provider behaviour (simulated HTTP): success, 429 with Retry-After, long Retry-After → fail over, 5xx retry, timeout, 401, 404, response_format downgrade, error inside a 200, non-JSON, missing usage, key never in repr.
  - OpenRouter: usage accounting requested, cost read, generation-endpoint fallback, metadata parsing.
  - Registry precedence, removed models, free reference price, custom adapter loaded from config.
  - Router:
    - profiles change the choice (economy → cheap, speed → fast)
    - context too small → climbs a tier with a reason
    - family exclusion for independent review
    - pinning
    - learning from failures
    - stability margin
    - circuit breaker opens, then half-opens
  - Gateway: fallback, provider-wide auth bench, repair, escalation recorded and learned, exhaustion error, economy switch, runaway guard stops before calling, secret redaction.
  - Budget maths, time guard, DB schema/stats.
  - **Hygiene check:** no provider URL, provider name or model id in core code. On its first run it caught and fixed a real violation.
- **Live model sync** (public endpoint, no key needed): `475 models synced`. All 15 configured deployments resolved with real context sizes and prices, and all are open-weight.
- **Router dry run** on real prices (`factory route --tier code_strong`) produces explained choices under each profile.

### Pending to close Phase 2
1. Owner adds `OPENROUTER_API_KEY` to `.env`.
2. Run `uv run factory providers test` and `uv run pytest -m live`. Record tokens, actual cost and latency here.
3. Prove a provider switch by config only (FR-LLM-14 / AC-11): add a second OpenAI-compatible endpoint (local Ollama or another cloud key) and route a call to it.

### Notes and decisions made during Phase 2
- Token estimation uses a conservative character heuristic instead of tiktoken (DESIGN §3 updated). Real counts always come from the provider.
- Several starting models (e.g. the GLM family) have **mandatory reasoning at maximum effort**. Reasoning tokens are billed as output, so real latency and cost may exceed the router's initial guesses. The router replaces guesses with measured averages after the first calls. Live tests will show whether tier membership needs adjusting.
- Owner decisions folded into the docs during this phase:
  - D13: provider configurable.
  - D14: success = the **problem-statement tests provided in the repo** pass unmodified, with no failures introduced. They are read-only (FR-TS-10…13), and `target_tests` is now the first blocking gate in `config/factory.yaml`.
