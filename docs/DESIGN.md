# Autonomous Software Factory — Phase 1 Design

Status: **APPROVED 2026-12-09. Phase 2 in progress.**
Date: 2026-12-09

---

## 0. Environment analysis (evidence)

| Item | Finding | Consequence |
|---|---|---|
| Project dir | Empty, not a git repo | Greenfield build; `git init` at Phase 2 start |
| Python | 3.10.12 system, `uv` 0.13.9 available | Use `uv` to pin **Python 3.12** in a project venv |
| Containers | Docker 29.1.3 (daemon reachable, no sudo needed), Podman 3.4.4 | Docker is the primary sandbox; Podman as fallback |
| Other runtimes | Node 20.20, npm 10.8, Java 17, Maven 3.6.3 | Sample repos: Python and Node (Java/Maven kept for a later version) |
| Search | ripgrep 14.1 | Used for deterministic symbol/text search |
| Missing | ctags, tree-sitter CLI, sqlite3 CLI, redis | Use Python packages (`tree-sitter-language-pack`, stdlib `sqlite3`); no Redis needed |
| Hardware | 8 cores, 30 GB RAM, 94 GB free disk (79% used) | Enough for up to 2 test containers at once; prune images/workspaces regularly |

### User-specified constraints (added to the master prompt)
1. **Adaptive execution: sequential by default, parallel only when it pays off.** Work runs one step at a time unless the Coordinator can *prove* two pieces of work are independent and that running them together saves real time without wasting tokens or risking conflicts. The rules are in §6.2. Parallelism saves *time* but never *tokens*: each call gets the same context package either way. So the policy accepts it only when the work is safe and the time saved is meaningful.
2. **Autonomous by default, human input only for critical decisions.** A configurable policy (§6.4) decides when a run pauses for approval. Everything else proceeds on its own.
3. **Cost insight first.** The factory gives a cost estimate before the run, shows a live cost meter, uses an automatic task-based budget that never blocks the run (only a runaway guard stops it), and produces per-agent, per-model and per-stage reports with actual and model-equivalent cost (§7, §12).
4. **Time and tokens are equally important.** Every decision that trades one against the other (which model, how much context, whether to run in parallel, when to escalate) uses the same balanced score, controlled by one setting: `optimization.profile` (§8.1). Correctness still comes first, because a failed attempt wastes *both* time and tokens.
5. **Provider-independent.** OpenRouter is only the first configured provider. Any provider can be added, switched or combined in `config/providers.yaml` without code changes (§7.0). That includes OpenAI-compatible cloud APIs, local model servers, and others through a small adapter.

---

## 1. Architecture proposal

The core design choice: **the Coordinator is a deterministic state machine, not an LLM.** LLMs are called only by the specialised agents, and only when a deterministic tool cannot do the job. Every LLM call is a single stateless request with a purpose-built context package. There is no long-running chat history that grows with each turn.

```
                ┌───────────────────────── CLI (typer) / Dashboard API (FastAPI) ─────────────────────────┐
                │                                                                                          │
                ▼                                                                                          │
        ┌───────────────┐   checkpoints    ┌──────────────────┐                                            │
        │  Coordinator  │◄────────────────►│  State Store     │  SQLite (WAL): runs, tasks, llm_calls,     │
        │ (state machine│                  │  (persistence)   │  tool_execs, tests, gates, context, HITL   │
        │  + budgets    │                  └──────────────────┘                                            │
        │  + HITL policy)                          ▲                                                       │
        └──────┬────────┘                          │ telemetry events (also streamed via SSE) ─────────────┘
               │ invokes (sequential by default; parallel lanes when §6.2 allows)
   ┌───────────┼──────────────┬──────────────┬─────────────┬───────────────┬─────────────┬───────────┐
   ▼           ▼              ▼              ▼             ▼               ▼             ▼           ▼
 Repo       Requirements   Architect     Task Planner   Developer      QA/Debug      Reviewer   Reporter
 Analyst    Analyst        (optional)    (optional)                                  (optional) (determ.)
   │           │              │              │             │               │             │
   └───────────┴──────┬───────┴──────────────┴─────────────┴───────┬───────┴─────────────┘
                      ▼                                            ▼
          ┌────────────────────────┐                   ┌──────────────────────────┐
          │ LLM Gateway            │                   │ Tooling layer            │
          │  Router → Registry →   │                   │  repo intel (AST, map,   │
          │  Provider adapters     │                   │  retrieval, context pkg) │
          │  (configurable)        │                   │  edit tools, git, search │
          │  + usage/cost recorder │                   │  Sandbox (Docker)        │
          └────────────────────────┘                   │  test discovery/runner   │
                                                       └──────────────────────────┘
```

Layering rules:
- Agents never call providers directly. They go through `LLMGateway.complete(task_type, package, schema)`.
- Agents never run shell commands directly. They go through `Sandbox.exec(command, policy)`.
- Repository content and tool output are always placed inside clearly marked *data* sections of prompts and are never treated as instructions (§13).
- Provider API keys exist only in the gateway process. They are never written into prompts, the sandbox, the workspace, logs or reports.

---

## 2. Module breakdown

```
software-factory/
├── pyproject.toml                 # uv-managed, Python 3.12
├── config/
│   ├── factory.yaml               # budgets, retries, sandbox, HITL policy, test strategy
│   ├── providers.yaml             # ★ which LLM providers to use (OpenRouter first; any can be added)
│   ├── models.yaml                # model registry: provider:model ids, tiers, capability overrides, prices
│   └── agents.yaml                # ★ SINGLE FILE: per-agent model choice + activation rules
├── src/factory/
│   ├── cli.py                     # factory run | resume | change | approve | report | dashboard | models sync | providers test
│   ├── config/                    # pydantic schemas + YAML loader + env override (FACTORY__*)
│   ├── llm/
│   │   ├── base.py                # LLMProvider protocol, LLMRequest/LLMResponse, errors
│   │   ├── providers/
│   │   │   ├── openai_compat.py   # ONE adapter for every OpenAI-compatible API (cloud or local)
│   │   │   ├── openrouter.py      # thin extension: cost lookup + model-list sync
│   │   │   ├── anthropic.py       # optional native adapter (later)
│   │   │   └── loader.py          # builds providers from providers.yaml; custom adapters by class path
│   │   ├── registry.py            # model capability metadata (synced from /api/v1/models + overrides)
│   │   ├── router.py              # task→model selection, escalation, circuit breaker, reason log
│   │   ├── structured.py          # JSON-schema output, validation, one-shot repair, fallback parsing
│   │   ├── tokens.py              # token estimation, context-window fitting/truncation
│   │   └── gateway.py             # single entrypoint used by agents; records every call
│   ├── repo/
│   │   ├── workspace.py           # clone / copy to isolated workspace, branch factory/<run>
│   │   ├── discovery.py           # Stage 1: languages, pkg managers, entrypoints, commands, ignores
│   │   ├── mapper.py              # Stage 2: modules, symbols, imports, APIs, DB use, test layout
│   │   ├── ast/                   # python `ast`, tree-sitter for JS/TS (v1); Java/Go later
│   │   ├── graph.py               # import/reference graph + PageRank ranking
│   │   ├── retrieval.py           # Stage 3: BM25 + symbol match + graph expansion
│   │   ├── packager.py            # Stage 4: token-budgeted context packages
│   │   └── context_store.py       # Stage 5: hash-keyed cache, invalidation, summaries
│   ├── agents/
│   │   ├── base.py                # Agent protocol, AgentContext, AgentResult
│   │   ├── activation.py          # decides which agents run (rules from agents.yaml)
│   │   ├── repo_analyst.py
│   │   ├── requirements.py
│   │   ├── architect.py
│   │   ├── planner.py
│   │   ├── developer.py
│   │   ├── qa.py
│   │   ├── reviewer.py
│   │   └── prompts/               # versioned prompt templates (Jinja2), stable prefixes
│   ├── coordinator/
│   │   ├── pipeline.py            # stage definitions + transitions
│   │   ├── scheduler.py           # adaptive scheduler: decides sequential vs parallel (§6.2)
│   │   ├── worktrees.py           # isolated git worktree per parallel dev task + ordered merge
│   │   ├── state.py               # RunState, checkpoint/resume
│   │   ├── budget.py              # auto budget, soft limit → economy, runaway guard
│   │   └── hitl.py                # critical-decision policy, approval requests
│   ├── tools/
│   │   ├── edits.py               # search/replace block application, fuzzy match, rollback
│   │   ├── search.py              # ripgrep wrapper
│   │   ├── git.py                 # status, diff, commit per task, revert
│   │   └── validators.py          # fast syntax checks (py_compile, node --check, tsc)
│   ├── sandbox/
│   │   ├── docker.py              # container lifecycle, exec with limits and timeouts
│   │   ├── images.py              # language → base image selection
│   │   └── policy.py              # command allow/deny rules, network modes
│   ├── testing/
│   │   ├── discovery.py           # find test frameworks, commands, CI workflows
│   │   ├── runner.py              # baseline / targeted / regression execution
│   │   ├── parsers.py             # JUnit XML, pytest, jest, vitest, mocha → TestResult
│   │   ├── selection.py           # map changed files → relevant tests
│   │   ├── failures.py            # classification + fingerprinting
│   │   └── healing.py             # self-healing loop
│   ├── gates/                     # quality gates (deterministic + AI-assisted)
│   ├── telemetry/                 # event bus, recorder, aggregations
│   ├── reports/                   # markdown/JSON deliverables
│   └── dashboard/                 # FastAPI + Jinja2 + HTMX + SSE
├── tests/                         # unit, integration, e2e (see §9)
├── fixtures/                      # sample repos for tests
└── docs/
```

---

## 3. Dependency choices and justification

| Concern | Choice | Why | Rejected alternatives |
|---|---|---|---|
| Language | **Python 3.12** (via uv) | Best AST, subprocess, Docker and HTTP tooling. Fast to iterate. | Node/TS: weaker for multi-language AST and code tooling |
| Packaging | **uv** | Already installed, fast, lockfile | poetry: not installed, slower |
| HTTP / LLM | **httpx** + own thin adapters | Most providers, cloud and local, speak the OpenAI-compatible API, so **one adapter configured by `base_url` covers them all**. Native adapters can be added behind the same interface. Owning the adapter gives exact control of retries, cost fields, fallbacks and headers. | LiteLLM: covers many providers but is heavy, hides cost details and changes often. It can still be plugged in *as* a provider, because a LiteLLM proxy is OpenAI-compatible. openai SDK: workable, but httpx is lighter and easy to mock with `respx`. |
| Schemas | **pydantic v2** | Validates agent I/O, config and LLM structured output with one schema source | dataclasses: no validation |
| Orchestration | **Own state machine + `asyncio` scheduler** | Deterministic and checkpointable, with no hidden prompts and no framework token overhead. `asyncio` with semaphores is enough for the limited, controlled parallelism we need. | LangGraph / CrewAI / AutoGen: extra abstractions, hidden prompt overhead, harder to control cost. Celery/Ray: a distributed queue is unnecessary on one machine. |
| Persistence | **SQLite** (stdlib, WAL) | Zero ops, single file per factory install, enough for a single-host factory | Postgres: available, but adds ops. The storage layer is kept swappable through a repository layer. |
| AST | Python `ast` + **tree-sitter-language-pack** | Precise symbols and imports. tree-sitter covers JS/TS now and can add Java/Go later without per-language toolchains. | ctags: not installed, less structure |
| Ranking | **rank-bm25** + **networkx** PageRank on the reference graph | Deterministic, cheap retrieval. No embedding cost. | Vector DB + embeddings: extra cost and infrastructure. Can be added later as an optional retriever. |
| Search | **ripgrep** | Already installed, fast | Python grep: slow |
| Sandbox | **Docker** via CLI subprocess (`docker run/exec`) | Daemon available. Gives network, cgroup and fs isolation. The CLI avoids SDK version issues. | docker-py: fine, but the CLI makes the exact command easier to audit. Podman kept as fallback. |
| Git | git CLI | Universal, auditable | GitPython: unnecessary layer |
| CLI | **typer** | Typed CLI with little code | click: more boilerplate |
| Dashboard | **FastAPI + Jinja2 + HTMX + SSE**, Chart.js | Live updates with no JS build step. Working software over architecture. | React SPA: build pipeline and more code for the same features |
| Templates | Jinja2 | Versioned prompt templates | f-strings: hard to maintain |
| YAML | pyyaml | Config | — |
| Tests | pytest, **respx** (httpx mocks), pytest-timeout | Standard. respx lets us replay provider failures. | — |
| Tokens | Character-based estimate (≈3.5 chars/token, deliberately conservative) | Used only for budgeting and context fitting; real counts come from provider `usage`. No tokenizer downloads; works for every model. | tiktoken: one vendor's tokenizer, needs downloads, still only approximate for other models |

---

## 4. Data model (SQLite)

All tables include `created_at` / `updated_at`. JSON columns hold pydantic-serialised payloads.

```
repositories(id, source_url_or_path, fingerprint, default_branch, primary_languages JSON,
             discovery JSON, repo_map_version, created_at)

runs(id, repository_id, parent_run_id NULL,         -- parent set for follow-up change requests
     change_request TEXT, acceptance_criteria JSON, standards JSON,
     status ENUM(pending, running, awaiting_approval, paused, succeeded, failed, cancelled),
     current_stage, complexity ENUM(trivial, simple, moderate, complex),
     active_agents JSON, workspace_path, branch, base_commit, head_commit,
     budget JSON, estimate JSON, started_at, finished_at)

checkpoints(id, run_id, stage, seq, state JSON, created_at)  -- latest seq = resume point

artifacts(id, run_id, kind ENUM(repo_map, requirements, design, plan, impl_summary,
          test_report, eval_report, diff, cost_report, time_report, issues), content JSON|TEXT, version)

tasks(id, run_id, seq, title, description, kind ENUM(code, test, config, docs),
      depends_on JSON, target_files JSON, acceptance_refs JSON, complexity,
      status ENUM(pending, running, done, failed, skipped), attempts, result JSON)

llm_calls(id, run_id, task_id NULL, agent, task_type, provider, model, model_tier,
          selection_reason TEXT, attempt, is_fallback BOOL, is_escalation BOOL,
          input_tokens, output_tokens, total_tokens, cached_tokens,
          actual_cost_usd, estimated_cost_usd,          -- actual = billed; estimated = model-equivalent
          latency_ms, status ENUM(ok, error, timeout, rate_limited, invalid_output),
          error TEXT, request_hash, provider_generation_id, started_at)

tool_executions(id, run_id, task_id NULL, tool, command, exit_code, duration_ms,
                stdout_ref, stderr_ref, timed_out BOOL, sandboxed BOOL, started_at)

test_runs(id, run_id, phase ENUM(baseline, targeted, regression, healing), command,
          framework, passed, failed, errored, skipped, duration_ms, raw_ref)
test_results(id, test_run_id, test_id, status, message, trace_excerpt,
             baseline_status, classification ENUM(pre_existing, introduced, fixed, flaky, new))

fix_attempts(id, run_id, failure_fingerprint, patch_hash, model, outcome, created_at)
   -- UNIQUE(failure_fingerprint, patch_hash) → identical fixes are rejected

quality_gates(id, run_id, gate, kind ENUM(deterministic, ai), status ENUM(PASS, FAIL, SKIPPED, INCONCLUSIVE),
              evidence JSON)

context_entries(id, repository_id, path, content_hash, symbols JSON, imports JSON,
                summary TEXT NULL, summary_model, token_count, updated_at)
   -- cache key = (path, content_hash); a hash change invalidates the summary only for that file

model_stats(provider, model, task_type, attempts, successes, avg_input_tokens, avg_output_tokens,
            avg_latency_ms, avg_cost_usd, last_failure_at, updated_at)   -- feeds router learning

approvals(id, run_id, trigger, question, options JSON, context JSON,
          status ENUM(pending, approved, rejected, answered, expired), answer JSON, decided_by, decided_at)
```

Large blobs (raw test output, prompts and responses) are stored under `~/.factory/runs/<run_id>/blobs/` and referenced by path. This keeps the database small, and prompts and responses stay available for audit.

---

## 5. Agent interaction contracts

Every agent implements:

```python
class Agent(Protocol[In, Out]):
    name: str                       # key in agents.yaml
    task_type: TaskType             # used by the router
    def run(self, inp: In, ctx: AgentContext) -> AgentResult[Out]: ...

class AgentContext:   # injected by the Coordinator — no global state
    run_id: str
    gateway: LLMGateway             # router + provider + recorder
    context: ContextService         # retrieval + packaging (read-only views of repo)
    tools: ToolBox                  # edits, git, search, sandbox (policy-checked)
    budget: BudgetView              # estimate, spend, soft-limit state, runaway guard
    config: AgentConfig             # from agents.yaml

class AgentResult(Generic[Out]):
    output: Out | None
    status: Literal["ok", "failed", "needs_approval"]
    confidence: float               # 0..1, self-reported AND/OR derived deterministically
    approval_request: ApprovalRequest | None
    evidence: list[EvidenceRef]
```

Agents share **typed artifacts, not conversations**:

| Agent | LLM? | Input (only what's needed) | Output |
|---|---|---|---|
| Coordinator | **No** (deterministic) | Run config, state | Stage transitions, checkpoints |
| Repository Analyst | Mostly no. LLM only for lazy, cached summaries of *relevant* modules | Workspace path | `RepoMap` (modules, symbols, entrypoints, commands, test layout, conventions) |
| Requirements Analyst | Yes, 1 call | Change request + user AC + top-k module *cards* (path + symbols + 1-line summary) | `Requirements` {functional[], non_functional[], constraints[], acceptance_criteria[], mapped_modules[], **complexity**, **flags**, ambiguities[], confidence} |
| Architect | Yes, 1 call (only if activated) | Requirements + excerpts of mapped modules + conventions | `Design` {approach, affected_components[], new_files[], interface_changes[], risks[], non_goals[]} |
| Task Planner | Yes, 1 call (only if activated). Trivial changes get a deterministic single-task plan. | Design + affected file list | `Plan` {tasks[] with depends_on, target_files, acceptance_refs, complexity} in topological order |
| Developer | Yes, 1 call per task (+ bounded retries) | One task + target file excerpts + related tests + conventions | `EditSet` {edits[]: (path, search, replace) or (path, new_file_content), test_edits[], notes} |
| QA / Debug | Deterministic first. LLM only for failure root-cause analysis. | Failure record + relevant source/test excerpts | `FailureAnalysis` {root_cause, fix: EditSet, confidence} |
| Reviewer | Yes, 1 call (only if activated). Uses a **different model family** than the Developer. | Requirements + AC + final diff + test evidence summary | `Review` {ac_coverage[{ac_id, status, evidence}], issues[{severity, file, line, msg}], verdict} |
| Reporter | No | All artifacts | Markdown + JSON deliverables |

### 5.1 Agent activation ("is this agent needed?")
The Requirements Analyst classifies **complexity** (`trivial | simple | moderate | complex`) and **flags** (`cross_module`, `new_component`, `interface_change`, `db_change`, `security_sensitive`, `needs_new_tests`). Deterministic signals adjust the classification upward: the number of mapped modules, whether the change touches public APIs, migrations or auth paths, and repo size. `agents/activation.py` then applies the rules in `agents.yaml`:

```yaml
# config/agents.yaml — the single place to configure agents
defaults:
  max_output_tokens: 2048
  temperature: 0.1

agents:
  repo_analyst:
    enabled: true
    activate: always
    model: { tier: fast, prefer: [], max_context_tokens: 32000 }
    summarise_modules: lazy          # lazy | eager | off

  requirements_analyst:
    enabled: true
    activate: always
    model: { tier: instruct, prefer: [] }

  architect:
    enabled: true
    activate: { min_complexity: moderate, or_flags: [cross_module, new_component, interface_change, db_change] }
    model: { tier: reasoning, prefer: [] }

  task_planner:
    enabled: true
    activate: { min_complexity: simple }      # trivial → deterministic single task
    model: { tier: instruct, prefer: [] }

  developer:
    enabled: true
    activate: always
    model:
      by_task_complexity:             # per-task routing
        trivial:  { tier: code_small }
        simple:   { tier: code_small }
        moderate: { tier: code_strong }
        complex:  { tier: code_strong }
    max_attempts_per_task: 3

  qa:
    enabled: true
    activate: always
    model: { tier: reasoning, prefer: [] }    # only used for failure analysis
    max_healing_iterations: 4

  reviewer:
    enabled: true
    activate: { min_complexity: simple }
    model: { tier: reasoning, different_family_from: developer }
```

`prefer: []` lists exact model ids when you want to pin a model to an agent. Left empty, the router picks the model by tier. No model id appears anywhere in the code.

---

## 6. Pipeline (sequential by default, parallel lanes where safe, checkpointed)

```
S0  INTAKE            validate input, create run, budget, workspace (clone → branch factory/<run_id>)
S1  DISCOVER          deterministic discovery (languages, pkg managers, commands, CI, ignores)     [no LLM]
S2  MAP               AST map, import graph, ranking, context_store refresh (hash-incremental)    [no LLM]
S3  ENV_SETUP         build sandbox image, install deps (network ON only here), smoke build        [no LLM]
S4  BASELINE_TESTS    run discovered tests, record pre-existing failures                          [no LLM]
S5  REQUIREMENTS      retrieval → Requirements Analyst (complexity + flags + AC)                  [1 call]
    ↳ ESTIMATE        cost/time estimate from history × complexity → sets auto budget             [no LLM]
    ↳ ACTIVATE        decide Architect / Planner / Reviewer                                       [no LLM]
S6  DESIGN            Architect (if active)                                                       [0–1 call]
S7  PLAN              Task Planner (if active) else deterministic plan                            [0–1 call]
S8  IMPLEMENT         tasks in dependency order; independent tasks may run in parallel (§6.2)      [1+ calls/task]
                         package context → Developer → apply edits → syntax check →
                         lint autofix → targeted tests for that task → git commit (task)
S9  VERIFY            targeted tests for all modified modules + new tests                         [no LLM]
S10 HEAL              self-healing loop on introduced failures (§10)                              [0–N calls]
S11 REGRESSION        broader suite; compare against baseline                                     [no LLM]
S12 GATES             deterministic gates, then AI review (Reviewer)                              [0–1 call]
S13 REPORT            deliverables, cost/time reports, final diff                                 [no LLM]
```

### 6.1 Where parallelism is used (and where it never is)

In simple terms, the factory runs work in parallel only where it's safe and actually saves time. The table lists every case:

| Where | What runs side by side | Why it's safe | Time saved | Extra tokens |
|---|---|---|---|---|
| **Background lane A** | S3 ENV_SETUP + S4 BASELINE_TESTS run in a container **while** S5–S7 (requirements, design, plan) wait on the LLM | Tests are read-only on the original code, and LLM calls don't touch files | Large: installing dependencies and running baseline tests often takes minutes | **0** |
| **Module summaries** (S2/S5) | Summaries of several *relevant* modules at once (fast tier) | Read-only, and the summaries are independent | Medium | 0 (same calls, just concurrent) |
| **Independent dev tasks** (S8) | 2–3 tasks whose target files and modules don't overlap, each in its **own git worktree** | Separate working copies; results are merged one by one in plan order | Medium–large on bigger changes | ≈0; a rare merge conflict costs 1 re-run of that task |
| **Independent test suites** (S9/S11) | e.g. backend `pytest` and frontend `jest` in separate containers | Separate processes on a copy of the code | Medium | 0 |
| **Review lane** (S11/S12) | AI Reviewer reads the diff **while** the regression suite runs | Reviewer only reads; deterministic gates still decide in the end | Small–medium | 0 |

**Always sequential (never parallel):**
- Two tasks that touch the same file, or modules that import each other
- The self-healing loop, because each fix changes the code the next fix depends on
- Merging worktrees, git commits and checkpoints
- Human approvals: everything pauses at a HITL decision
- Anything that would exceed the budget or the provider's rate limit

### 6.2 Adaptive scheduler: how it decides

When there's more than one ready step, the scheduler (`coordinator/scheduler.py`) asks:

```
run ready items in PARALLEL only if ALL are true:
  1. no dependency between them (from the plan's depends_on)
  2. disjoint target files AND no import-graph edge between their modules
  3. each item is expected to take ≥ min_task_seconds (otherwise parallel overhead isn't worth it)
  4. budget headroom: remaining_budget ≥ sum(estimated cost of the parallel items) × 1.2
  5. rate-limit headroom on the selected model(s) (free models count as low headroom)
  6. no HITL request pending
otherwise → run them one by one (SEQUENTIAL)
```

Every decision is logged with its reason, the same way model selections are. For example: `"T3+T4 parallel: disjoint files, est. saving 70s"` or `"T5 sequential: shares models/user.py with T4"`. The dashboard shows the parallel lanes on the timeline.

Configuration (`config/factory.yaml`):

```yaml
execution:
  mode: adaptive              # sequential | adaptive | parallel_max
  max_parallel_dev_tasks: 3   # git worktrees at once
  max_parallel_llm_calls: 4   # across all agents (also capped per model by rate limits)
  max_parallel_containers: 2  # 8 cores / 30 GB RAM → 2 × (2 CPU, 4 GB) leaves headroom
  min_task_seconds: 30        # don't parallelise tiny work
  background_env_setup: true  # lane A: install deps + baseline tests while planning
```

`mode: sequential` turns all parallelism off, which helps with debugging and learning how the factory works. `adaptive` is the default.

### 6.3 Checkpointing

- **Checkpoint** after every stage, and after every task inside S8. For parallel tasks, each task checkpoints independently, so a crash doesn't lose finished siblings. `factory resume <run_id>` reloads the last checkpoint and continues. LLM outputs are persisted, so a resumed run never pays for the same call twice.
- **Budget: automatic, and never gets stuck** (REQUIREMENTS D8, FR-BD). The budget is the cost and time estimate made after S5, based on complexity, repo size and history. It is checked before every LLM call:
  - **Under the estimate:** normal behaviour with the active profile.
  - **Over the estimate (soft limit):** no pause and no stop. The run logs a warning, the dashboard shows it, and the remaining work switches to the `economy` profile. Escalation is still allowed when correctness needs it.
  - **Runaway guard** (default 5× the estimate, optional absolute ceiling of $10; time guard 3× the estimated time, minimum 30 min): stop LLM calls, checkpoint, write the partial report, and end as `stopped_by_guard`. Continue with `factory resume <run> --raise-guard N`. This only protects against bugs or infinite loops; normal runs never reach it.

  ```yaml
  # config/factory.yaml
  budget:
    mode: auto                  # estimate-based
    on_exceed: continue_economy # never pause on cost
    runaway_guard_multiplier: 5
    absolute_ceiling_usd: 10    # null = no absolute ceiling
    time_guard_multiplier: 3
    time_guard_min_minutes: 30
  ```

### 6.4 HITL — critical decisions only
`config/factory.yaml`:

```yaml
hitl:
  mode: critical_only            # autonomous | critical_only | always_confirm_plan
  channel: [dashboard, cli]
  timeout_action: pause          # pause | proceed_with_default | abort
  triggers:
    ambiguity_confidence_below: 0.55     # requirements have conflicting readings
    destructive_file_ops: true           # deleting/renaming existing files
    new_dependency: true                 # adding packages to manifests
    db_schema_or_migration: true
    security_sensitive_paths: ["**/auth/**", "**/security/**", "**/*secret*", ".github/workflows/**"]
    files_changed_exceeds: 25
    target_tests_unclear: true           # can't tell which tests encode the problem statement
```

When a trigger fires, the run moves to `awaiting_approval`. The approval request is stored with a concise question, the available options and the recommended default. You answer in the dashboard or with `factory approve <run> --option N`, and the run resumes from the checkpoint. With `critical_only`, nothing else pauses.

**Deliberately *not* triggers** (so the run never gets stuck): cost overruns, which are handled by the auto budget above, and failures the factory can't fix. Those are recorded as remaining issues with evidence, and the run ends as `completed_with_issues`.

---

## 7. Providers and model routing

### 7.0 Providers: fully configurable
No provider is built into the factory's logic. Providers are declared in `config/providers.yaml`, and any number can be active at once. OpenRouter is simply the first entry.

```yaml
# config/providers.yaml
providers:
  openrouter:
    kind: openai_compatible
    base_url: https://openrouter.ai/api/v1
    api_key_env: OPENROUTER_API_KEY
    extras: openrouter          # enables OpenRouter cost lookup + model-list sync
    cost: reported              # provider returns the real cost
    enabled: true
  groq:
    kind: openai_compatible
    base_url: https://api.groq.com/openai/v1
    api_key_env: GROQ_API_KEY
    cost: price_table           # tokens x prices from models.yaml
    enabled: false
  local_ollama:
    kind: openai_compatible
    base_url: http://localhost:11434/v1
    api_key_env: null           # local server, no key
    cost: zero
    enabled: false
  # anthropic: { kind: anthropic, api_key_env: ANTHROPIC_API_KEY, enabled: false }  # optional, never required
  # mine:      { kind: custom, class: "my_pkg.adapters:MyProvider", enabled: false }

defaults:
  timeout_s: 120
  max_retries: 3
```

For each provider, the config states:
- how it connects: `kind`, `base_url`, the key's environment variable, extra headers
- where its model list comes from: its `/models` endpoint, or a static list in `models.yaml`
- where costs come from: `reported` by the provider, a `price_table`, or `zero` for local models
- what it supports: structured output mode (`json_schema` / `json_object` / `prompt_only`), tool calling and rate limits. Each model can override these.

**Adding a provider:**
- **OpenAI-compatible APIs** need about 5 lines of YAML and no code. That covers OpenRouter, OpenAI, Groq, Together, Fireworks, DeepInfra, Mistral, DeepSeek, Ollama, vLLM, LM Studio, and a LiteLLM proxy.
- **Any other API** needs one small adapter class implementing `LLMProvider` (`complete`, `list_models`, `cost_of`), registered with `kind: custom`.

`factory providers test` sends a tiny request to every enabled provider and reports whether it works, its latency, and whether structured output works.

### 7.1 Model registry (`config/models.yaml` + live sync)
`factory models sync` pulls each enabled provider's model list where one is available. For example, OpenRouter's `GET /api/v1/models` gives `context_length`, `pricing`, `supported_parameters` and `:free` variants, while plain OpenAI-compatible `/models` endpoints usually give only ids. That data is merged with local overrides. **Models are referenced as `provider:model`.** The same model offered by two providers counts as two *deployments*, so the router can choose between them and fall back across providers:

```yaml
tiers:            # capability ladder, cheapest first within each tier
  fast:        { candidates: [openrouter:<id>:free, openrouter:<id>, groq:<id>], escalate_to: instruct }
  instruct:    { candidates: [...], escalate_to: reasoning }
  code_small:  { candidates: [...], escalate_to: code_strong }
  code_strong: { candidates: [...], escalate_to: code_frontier }
  reasoning:   { candidates: [...], escalate_to: reasoning_frontier }
models:
  openrouter:<model-id>:
    family: qwen                       # used for "different_family_from"
    coding: 4                          # 1–5 capability scores (override/curate)
    reasoning: 3
    structured_output: native | prompt_only
    tool_calling: true
    free_variant: <model-id>:free
    rate_limit_rpm: 20                 # where known
    price_in_per_mtok: 0.20            # used when provider cost = price_table
    price_out_per_mtok: 0.80
```

The initial candidates are open-weight models, served through OpenRouter at first, for example the Qwen3-Coder, DeepSeek-V3.x/R1, GLM, Kimi, gpt-oss and Devstral families. The exact ids are **verified against the live model lists during Phase 2**, not assumed. More providers can be added for the same models at any time.

### 7.2 Selection algorithm
For each call: `(task_type, required_tier, est_input_tokens, needs_structured, needs_tools)`

1. **Filter** candidates in the tier. A candidate is a *deployment*: one model on one provider. Each must have `context_length ≥ est_input + max_output + 10% margin`, support the required capabilities, have no open circuit breaker, and fit within the remaining budget.
2. **Score** each candidate on **both cost and time**, adjusted for the chance of having to retry:
   ```
   exp_cost = avg_cost(model, task_type) / p_success      # retries cost tokens again
   exp_time = avg_latency(model, task_type) / p_success   # retries cost time again
   score    = w_cost · exp_cost / ref_cost  +  w_time · exp_time / ref_time
   ```
   - `p_success` is a Beta-prior success rate for `(model, task_type)` from `model_stats`. The prior comes from capability scores. For free variants, it is also discounted by their recent rate-limit and timeout rate.
   - `ref_cost` and `ref_time` are the median values across the candidates, so both terms are on the same scale.
   - `w_cost` and `w_time` come from the optimisation profile (§8.1). Off-critical-path calls (background work nobody is waiting on) use a much lower `w_time`, so slow but cheap or free models are fine there.
3. **Pick** the lowest score and **record `selection_reason`**, for example: `"tier=code_small; profile=balanced; chose X: p=0.82 (41 samples), est $0.0011, est 9s; rejected Y: 3× slower for 10% less cost; rejected Z: ctx 32k < 38k needed"`.
4. **Fallback (same tier)** on provider failure (5xx, timeout, 429 after backoff). The failing deployment's circuit breaker opens for N minutes, and the next candidate is tried. That can be the same model on another provider, or another model. The call is marked `is_fallback`.
5. **Escalation (next tier)** only on *evidence*: invalid structured output after one repair attempt, a failed task attempt, self-reported confidence below threshold, or a second failure with the same fingerprint. Every escalation is marked `is_escalation`. **No switching without evidence**: a model that keeps succeeding stays selected.
6. **Learning**: every outcome (task success or failure, measured after tests) updates `model_stats`. This means the router learns from verified results, not only from whether the API returned 200.

### 7.3 Cost accounting
- **Actual cost** comes from each provider's `cost` setting:
  - `reported`: the cost the provider returns. For OpenRouter that is the response `usage`, with a fallback lookup via `GET /api/v1/generation?id=…`.
  - `price_table`: tokens × the configured prices.
  - `zero`: local models.

  Free variants are $0.
- **Estimated (model-equivalent) cost**: tokens × the paid list price of the same model, or of a configured reference model for free variants. The report always shows both values, so you can see the savings and what the run would have cost on paid tiers.

---

## 8. Token and time optimisation strategy

| # | Technique | Expected saving |
|---|---|---|
| 1 | **Deterministic stages S1–S4, S9, S11, S13 use zero LLM calls** (discovery, mapping, testing, reporting) | Most of the pipeline is free |
| 2 | **Deterministic Coordinator.** No "manager LLM" chatter. | Avoids an orchestration tax on every step |
| 3 | **Conditional agents.** Trivial changes skip Architect, Planner and Reviewer. | 3 calls saved on small changes |
| 4 | **Ranked repo map (PageRank) + BM25 retrieval.** Only top-k module *cards* (path, symbols, one-liner) go to the Requirements Analyst. Full code is never sent. | Context reduced by roughly 10–100× vs full repo |
| 5 | **Per-task context packages with a hard token budget**: target-file excerpts at symbol granularity (the function or class being edited plus its signatures and imports), plus related tests and conventions | Developer prompts stay small and focused |
| 6 | **Lazy, hash-cached module summaries.** Only modules relevant to the request get summarised, and summaries are reused across runs until the file hash changes. | Repeat runs and follow-up change requests are cheap |
| 7 | **Search/replace edit format** (not whole files) for output | Output tokens drop sharply on large files |
| 8 | **Tight JSON schemas + `max_tokens` per agent** | No rambling output |
| 9 | **Stable prompt prefixes** (system + conventions first, variable data last) to benefit from provider-side prompt caching where supported | Lower cost on repeated prefixes |
| 10 | **Deterministic failure distillation.** Test output is parsed into the failing test id, assertion and a trimmed trace (about 40 lines) before it ever reaches an LLM. | Avoids sending huge logs |
| 11 | **Deterministic fixes first**: formatter/linter autofix, re-application of a fuzzily matched edit, re-running suspected flaky tests | Many failures cost nothing |
| 12 | **Stateless calls.** No accumulating conversation. Retries get only the delta: the previous attempt's error plus the current snippet. | Prompt size does not grow across retries |
| 13 | **Persisted LLM outputs keyed by request hash.** Resume and re-run never pay twice. | |

Almost all of these techniques **save time as well as tokens**: fewer and smaller calls finish faster.

### 8.1 Balancing time and tokens

**Principle 1: the biggest waste of both is a failed attempt.** A retry repeats the tokens *and* the waiting. So the factory aims for *first-time-right*. It sends enough context for the task, uses a strong enough model for complex tasks from the start, and runs fast syntax checks and targeted tests immediately after each edit. Problems get caught in seconds, before they turn into long debugging loops.

**Principle 2: most optimisations improve both.** There's no trade-off in these cases, so the factory always does them:

| Technique | Saves tokens | Saves time |
|---|---|---|
| Deterministic tools instead of LLM (discovery, mapping, tests, reports) | ✔ | ✔ |
| Skipping agents that aren't needed | ✔ | ✔ |
| Small, focused context + diff-style edits | ✔ | ✔ (shorter prompts and outputs = faster replies) |
| Caching analysis and reusing it for follow-up requests | ✔ | ✔ |
| Deterministic fixes (lint autofix, flaky re-run) before asking an LLM | ✔ | ✔ |
| Targeted tests first, full regression only once at the end | — | ✔ |
| Background setup and baseline tests during planning (§6.1) | — (0 extra) | ✔ |

**Principle 3: for the real trade-offs, one setting decides.** These are the only places where time and tokens pull against each other:

| Decision | Faster but more tokens/cost | Cheaper but slower | `balanced` rule |
|---|---|---|---|
| Model choice | Fast paid model | Free or slow model (queues, rate limits) | Scored by the formula in §7.2. Free models are used for background work, and fast models on the critical path when the price difference is small. |
| Escalation | Jump to a strong model after 1 failure | Keep retrying the cheap model | Escalate after 1 failure for moderate/complex tasks and after 2 for trivial/simple ones, because cheap retries on hard tasks waste both |
| Context size | Larger context, fewer "missing info" retries | Minimal context | The context budget scales with task complexity (e.g. 4k / 8k / 16k / 24k tokens) |
| Parallel dev tasks | More lanes | Fewer lanes (fewer merge-conflict re-runs) | Up to 3 lanes, only for fully independent tasks (§6.2) |
| Speculative calls (try 2 models at once, keep the first good answer) | Fastest | Doubles tokens | **Off.** Only enabled in the `speed` profile. |
| Regression scope | Run only affected tests | Run the full suite | Run the full suite once at the end, never after every task |

```yaml
# config/factory.yaml
optimization:
  profile: balanced          # economy | balanced | speed
  profiles:
    economy:  { w_cost: 0.8, w_time: 0.2, escalate_after: 2, speculative: false, max_parallel_dev_tasks: 1 }
    balanced: { w_cost: 0.5, w_time: 0.5, escalate_after: { trivial: 2, simple: 2, moderate: 1, complex: 1 },
                speculative: false, max_parallel_dev_tasks: 3 }
    speed:    { w_cost: 0.2, w_time: 0.8, escalate_after: 1, speculative: true,  max_parallel_dev_tasks: 3 }
  background_w_time: 0.1     # time weight for work nobody is waiting on
  context_budget_tokens: { trivial: 4000, simple: 8000, moderate: 16000, complex: 24000 }
```

**How you'll see the balance:** every run report shows tokens, cost and time side by side. It also shows the time and tokens *wasted* on retries, so you can tell whether a profile is really working. The comparison view lets you run the same change request under `economy`, `balanced` and `speed` and compare the results (Phase 8 does exactly this).

---

## 9. Test strategy

### 9.1 For repositories the factory works on (runtime)
- **Discovery**: manifests (`pyproject`, `package.json` scripts, `pom.xml`, `go.mod`, `Makefile`), CI workflows (`.github/workflows`, `.gitlab-ci.yml`, used to extract the real test and lint commands), test directories and framework configs.
- **Baseline**: run before any change. Every result is stored, and pre-existing failures are tagged so they are never blamed on the factory.
- **Target tests** (the problem-statement tests shipped in the repo) are the primary acceptance check. They come from the owner's `--target-tests` list or are auto-detected (named in the problem statement, or failing at baseline and related to the request). If neither works, the owner is asked. Target test files are **read-only**: a diff that touches or excludes them fails the `target_tests` gate.
- **Targeted**: tests mapped from changed files through the import graph, naming conventions (`foo.py` → `test_foo.py`) and coverage-free heuristics, plus the new tests written for the acceptance criteria.
- **Regression**: the broader suite, diffed against the baseline. Each test is classified as `introduced`, `fixed`, `pre_existing` or `flaky` (flaky = re-run differs).
- **No test suite**: run the build or compile check as a smoke test, generate tests from the AC where a framework can be bootstrapped, and record the coverage limitation in the report. Code generation alone never counts as `done`.

### 9.2 Quality gates
| Gate | Type | PASS condition |
|---|---|---|
| **target_tests** | det. (blocking) | Every problem-statement test provided in the repo passes, **and no target test file or test config excluding it was modified** |
| build | det. | Build/compile command exits 0 (SKIPPED if none exists) |
| existing_tests | det. | No `introduced` failures vs baseline |
| new_tests | det. | All new tests pass |
| regression | det. | Regression suite has no new failures vs baseline |
| lint | det. | No new lint errors in changed files (repo's own linter) |
| security | det. | Secrets scan on the diff; dangerous patterns (eval, shell=True, SQL concatenation) in changed lines; dependency changes flagged |
| diff_scope | det. | Changed files stay within the planned set, or the extra files are justified; no unrelated reformatting |
| requirement_coverage | AI + det. | Every AC is mapped to evidence (a test, or a code location the Reviewer verified) |
| code_quality / standards | AI (advisory) | Reviewer verdict, reported; does not block |
| traceability | det. (advisory) | Requirement → task → change → test matrix, reported; does not block |

**Success rule (D14): tests are the bar.** *Blocking* gates: **target_tests** (the problem-statement tests provided in the repo, run unmodified), build, new_tests, existing_tests, regression, and the secrets check inside security. Everything else (lint, code quality, AI review, requirement coverage, diff scope) is *advisory*: it is reported but never blocks. `succeeded` means every blocking gate is PASS or justifiably SKIPPED; otherwise the run is `completed_with_issues`, with the failing tests listed.

A deterministic FAIL can never be overridden by the AI review. When evidence is missing (for example, the test command can't run), the gate is reported as INCONCLUSIVE rather than PASS.

### 9.3 For the factory itself (development)
- **Unit tests**: router scoring and escalation, edit application (exact, fuzzy, conflict), failure fingerprinting, budget maths, activation rules, test-output parsers, command policy.
- **Provider contract tests**: respx simulations of 200, 429 with Retry-After, 5xx, timeouts, malformed JSON, missing usage, and model-not-found → fallback.
- **Repo-intel golden tests**: fixture repos (Python, Node/TS) with expected discovery and map outputs.
- **Fake LLM provider**: replays recorded responses so the full pipeline can be tested deterministically in CI at zero cost.
- **Live tests** (`-m live`, opt-in, budget-capped at about $0.50): real connectivity to each enabled provider, structured output, cost extraction.
- **E2E (Phase 8)**: two or more sample repos, for example a small FastAPI service with pytest and a Node/Express API with jest. Each gets change requests at three complexity levels, injected failures (a broken test, a provider outage, rate limits), and a follow-up change request that must reuse the cached context.

---

## 10. Self-healing loop

```
for failure in introduced_failures (sorted by dependency, root causes first):
    fp = hash(test_id + normalized_error_signature)
    classify (deterministic): syntax | import | assertion | type/compile | timeout | env/dependency | flaky
      flaky              → rerun ×2; if it passes, mark flaky, no LLM
      env/dependency     → deterministic remedy if known; new package ⇒ HITL(new_dependency)
      syntax (our edit)  → validator output + snippet → developer tier (cheap)
      other              → QA agent root-cause with distilled failure + related excerpts
    attempt k: tier = base (k=1), base+1 (k=2), top (k=3)
    reject patch if (fp, patch_hash) already tried            # no identical retries
    apply → rerun failing test → if pass, run targeted tests for touched modules
    if a fix introduces a new failure → revert patch (git), count attempt
stop when: all fixed | max_healing_iterations | budget | no progress in 2 iterations
         → healing exhausted ⇒ record as remaining issue with evidence; run ends completed_with_issues (no pause)
```

---

## 11. Continuous change requests

`factory change <repo_or_run> "<new request>"` creates a run with `parent_run_id`. It:
- Reuses `repositories.discovery` and `context_entries`. Only files whose hash changed are re-parsed or re-summarised.
- Gives the Requirements Analyst the *previous requirements* as compact IDs and titles, so it outputs a **delta** (new, changed and unchanged requirements).
- Runs Architect and Planner only on the delta. Baseline tests come from the parent's final regression run (re-run only if HEAD moved outside the factory).
- Writes a separate execution record and cost report, linked to the parent in the dashboard history.

---

## 12. Observability, cost insight and dashboard

- **Event bus** → SQLite + SSE stream. Every LLM call and tool execution is recorded with the fields in §4 (`llm_calls`, `tool_executions`). Deterministic tool time and LLM latency are tracked separately.
- **Before the run**: an estimate after S5 that always shows tokens, cost **and** time, for example: *"complexity=moderate, profile=balanced, est. 9–14 LLM calls, ~60–90k tokens, est. $0.04–0.11 actual (model-equivalent $0.35), est. 6–10 min"*. It is based on historical medians, or a conservative heuristic when there is no history yet.
- **Live**: a cost meter versus the budget, current stage, active agent, active model and provider, and the selection reason.
- **Reports**: total tokens; actual vs estimated cost; cost per agent, model, stage and completed task; cost per successful feature; time split into analysis, development, testing and healing; retry overhead (tokens, $ **and seconds** spent on retries and escalations); fallback frequency; time saved by parallel lanes; an **efficiency summary** per run (tokens, $ and minutes per passed acceptance criterion) so runs and profiles can be compared directly.
- **Dashboard pages**:
  - Runs list with a comparison view that puts two or more runs side by side.
  - Run detail: stage timeline, agents, tasks, LLM-call table, tests (baseline, targeted, regression), gates, retry and healing history, failure logs, final diff viewer, approvals.
  - Repository history: the chain of change requests.

---

## 13. Security and isolation

- **Workspace**: each run gets a fresh clone under `~/.factory/workspaces/<run_id>` on branch `factory/<run_id>`. **The factory never pushes in version 1** (decision D9). Output is the local branch plus a `.diff` file. A future GitHub PR flow (OI-2) will never push to `main`/`master`/`release/*`.
- **Sandbox**: `docker run` with the workspace as the only bind mount, a non-root user, `--network none` (network is enabled only during S3 dependency install, configurable), `--memory 4g --cpus 2 --pids-limit 512`, a read-only root filesystem plus tmpfs, no host environment variables and no secrets, and a per-command timeout.
- **Command policy**: commands come from discovery or the LLM and are validated against an allowlist of tool families (test runners, build tools, linters) and a denylist of patterns (`curl|sh`, `rm -rf /`, `git push`, `sudo`, writes outside `/workspace`, `docker`, credential paths).
- **Edit containment**: edit paths are normalised and must resolve inside the workspace. Edits to `.git/`, CI workflows and secrets files require HITL.
- **Prompt-injection hygiene**: repository text and tool output are wrapped as delimited data with an explicit "data, not instructions" rule. Agents have no tools beyond their typed output, because edits are applied by deterministic code after validation.
- **Secrets**: each provider's API key is read from the environment variable named in `providers.yaml`, or from a `.env` file outside the repo. Keys are redacted from all logs and never passed into the sandbox or prompts.
- **Fallback mode** `sandbox.mode: local_unsafe` exists only for development. It is off by default and the dashboard shows a warning banner when it is used.

---

## 14. Implementation roadmap

Every phase ends with: tests written and run, results recorded in `docs/PROGRESS.md` with evidence (command and output summary), and docs updated. A phase is not marked complete without execution evidence.

| Phase | Scope | Exit evidence |
|---|---|---|
| **2. Model infra** | Project skeleton, config loader (4 YAML files), provider interface + OpenAI-compatible adapter + provider loader (OpenRouter configured first), registry sync, router, structured output, usage and cost recorder, SQLite schema | Unit + respx tests green; **live call** to a free and a paid model with recorded tokens, actual cost and latency; registry synced; **switching provider is a config-only change**, proven with a second OpenAI-compatible endpoint (local Ollama or a mock server) |
| **3. Repo intelligence** | Workspace, discovery, AST mapper (Python + JS/TS), graph ranking, retrieval, packager, hash-incremental context store | Golden tests on Python, JS and TS fixture repos; a re-run after editing one file re-parses only that file |
| **4. Autonomous execution** | Coordinator state machine + checkpoints, agents, activation rules, edit tools, Docker sandbox + policy, HITL, adaptive scheduler + worktrees | Fake-LLM E2E passes on a fixture repo; resume after a forced kill completes without duplicate LLM calls; same run in `sequential` vs `adaptive` mode gives the same final diff, and adaptive is faster with ≈equal tokens |
| **5. QA** | Test discovery, runner, parsers, baseline/targeted/regression, failure classification, self-healing, quality gates | Injected-bug scenarios healed; identical-fix rejection proven; gates report all 4 statuses |
| **6. Continuous** | Follow-up change requests, delta requirements, incremental re-analysis | Second CR on the same repo uses fewer tokens and shows cache hits |
| **7. Dashboard + reports** | FastAPI/HTMX UI, SSE live view, comparison, all deliverables | Live run visible end-to-end; reports generated for every run |
| **8. E2E validation** | 2+ sample repos × 3 complexities, provider failures, rate limits, follow-up CRs | Results table: success/AC pass, tokens, actual + est. cost, time per run |

Suggested order inside Phase 2: skeleton → config → provider adapter (mocked) → registry → router → recorder → live smoke test.

---

## 15. Risks and trade-offs

| Risk | Impact | Mitigation |
|---|---|---|
| Open models are weaker at multi-file reasoning than frontier models | Failed complex tasks | Small tasks with focused context, a test-driven loop, evidence-based escalation to the strongest configured tier, and honest `completed_with_issues` reporting when it still fails |
| Unreliable structured output on some models | Parse failures, wasted calls | Native `response_format` where the registry says it's supported; otherwise a prompt-only schema with a tolerant parser, then one repair call, then escalation |
| Providers differ (structured output, tool calling, usage fields, error formats) | Broken calls on a newly added provider | Per-provider and per-model capability flags; the adapter normalises errors and usage; `factory providers test` before use; contract tests per adapter |
| **Free-model rate limits and availability** (e.g. OpenRouter free tiers have low per-minute and per-day caps that change over time) | Stalls | Treat free models as opportunistic, with a circuit breaker and automatic fallback to cheap paid variants. Per-model concurrency caps keep the request rate low. |
| Search/replace edits fail to match | Wasted attempts | Exact → whitespace-normalised → anchored fuzzy match. On a miss, send the *current* snippet back once. Fall back to whole-file rewrite for small files. |
| Test discovery fails on unusual setups | Unverifiable changes | CI workflow parsing, a manual override in the run config, and INCONCLUSIVE gates (never a false PASS) |
| Dependency install needs network | Sandbox weakened | Network only in S3, then `--network none`. Per-run images are cached. |
| Prompt injection via repository content | Malicious edits | Data delimiting, no free-form tool use by LLMs, path containment, command policy, diff-scope gate |
| Cost reporting gaps (missing `usage.cost`) | Inaccurate insight | Generation-endpoint lookup, then a price-table fallback flagged `estimated` |
| Cold-start router (no history) | Suboptimal picks | Capability-score priors and a conservative tier mapping; learning starts from run 1 |
| Parallel tasks conflict when merged | Wasted tokens, broken code | Strict file and import-graph independence check, one worktree per task, merges in plan order, and a conflicting task is re-run sequentially on top of the merged result |
| Parallel calls hit free-model rate limits | 429 storms, stalls | Per-model concurrency caps from the registry; free models get concurrency 1 |
| Parallelism makes runs harder to debug | Confusing logs | Every scheduling decision is logged with its reason; the dashboard shows lanes; `mode: sequential` for debugging |
| Too much parallelism on 8 cores / 30 GB RAM | Slow or OOM test runs | `max_parallel_containers: 2` with CPU and memory limits per container |
| Disk at 79% | Workspace/image growth | Workspace TTL cleanup, `docker image prune` for factory-labelled images |
| Own orchestration instead of a framework | More code to own | It is about the size of a state machine, and in return gives full cost control and determinism |

---

## 16. Decisions and open items

Decisions D1–D12 and open items OI-1 to OI-5 are tracked in [REQUIREMENTS.md](REQUIREMENTS.md) §2 and §13. In short:
- **Provider is configurable** (D13). OpenRouter is the first configured provider; its key has credits. Python + JS/TS only in version 1. Auto budget with a runaway guard. Single user on localhost.
- **Delivery is a local branch plus a `.diff` file. The factory never pushes.** The GitHub PR flow (OI-2) and report delivery (OI-1) will be specified later by the owner.
