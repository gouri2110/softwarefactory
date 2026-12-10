# Autonomous Software Factory — Requirements Specification

| | |
|---|---|
| Version | 1.1 |
| Date | 2026-12-09 |
| Status | **Approved by owner on 2026-12-09** ("if requirements are done then proceed"). Phase 2 started. |
| Companion document | [DESIGN.md](DESIGN.md): *how* the system is built. This document states *what* it must do. |

---

## How to read this document

- Each requirement has an **ID** (e.g. `FR-RT-03`) so it can be referenced in code, tests and reports.
- **Priority** uses MoSCoW:
  - **M** = Must have in version 1
  - **S** = Should have in version 1 if time allows
  - **C** = Could have later
  - **W** = Won't have in version 1, recorded for the future
- Each requirement group ends with **acceptance checks**: how we will prove the requirement is met.
- Section 2 lists the decisions you have already made. Section 13 lists what is still open.

---

## 1. Purpose and scope

### 1.1 Purpose
Build an **Autonomous Software Factory**: a system that takes an existing Git repository and a software change request, and on its own:
1. understands the codebase
2. plans the change
3. edits the code
4. runs tests
5. fixes failures
6. delivers a verified result with full reports on cost, tokens and time

It uses AI models through **any configurable LLM provider**. OpenRouter is the first one configured, and open-source models are preferred. **No single provider or vendor is required at runtime.** In particular, Claude must not be a runtime dependency.

### 1.2 Primary objective
Deliver the **highest implementation quality** while keeping **token usage, cost and execution time balanced and low**. Correctness has the highest priority, because a failed attempt wastes both tokens and time.

### 1.3 In scope (version 1)
- Repositories written in **Python** and **JavaScript/TypeScript**.
- A single user on the owner's local machine (Linux).
- Command-line interface plus a local web dashboard.
- Any configurable LLM provider: OpenAI-compatible cloud APIs and local model servers (OpenRouter configured first).
- Delivery to a **local Git branch** with local reports.

### 1.4 Out of scope (version 1)
See §12.

---

## 2. Decisions already made by the owner

| # | Decision | Date |
|---|---|---|
| D1 | Execution is **adaptive**: sequential by default, parallel only where safe and where it saves time | 2026-12-09 |
| D2 | **Time and tokens are equally important.** Default optimisation profile is `balanced`. | 2026-12-09 |
| D3 | **Human input only for critical decisions.** Everything else is autonomous. | 2026-12-09 |
| D4 | Cost insight is required: estimate before the run, live view, and breakdown reports | 2026-12-09 |
| D5 | All per-agent model settings live in **one config file**. Agents run only if the change request needs them. | 2026-12-09 |
| D6 | Version 1 supports **Python + JavaScript/TypeScript** repositories | 2026-12-09 |
| D7 | The owner has an **OpenRouter key with credits**, so OpenRouter is the first configured provider. Paid open-source models are allowed; free models are used where suitable. | 2026-12-09 |
| D8 | **Budget is automatic, based on the task.** The run must **not get stuck** when it goes over. It continues, switches to cheaper settings and warns. Only a runaway safety guard (default 5× the estimate) stops it. | 2026-12-09 |
| D9 | **Delivery: local only for now.** Commit to a local branch and **do not push**. The GitHub PR flow will be decided by the owner later. | 2026-12-09 |
| D10 | Report delivery (where and how reports are sent) **will be specified later** by the owner. Until then, reports are stored locally. | 2026-12-09 |
| D11 | **Single user**, local machine, dashboard reachable only from this computer, no login | 2026-12-09 |
| D12 | Target Git host for the future PR flow: **GitHub** | 2026-12-09 |
| D13 | **The LLM provider is fully configurable.** OpenRouter is just the first one. Any provider, cloud or local, can be added, switched or combined through configuration, with no code changes for OpenAI-compatible APIs. | 2026-12-09 |
| D14 | **Quality bar = the problem-statement tests pass.** The target repo will contain tests for the problem statement ("target tests"). A run is `succeeded` when **all target tests pass** without being modified, the build works, and there are **no failures introduced** in the repo's other tests. Pre-existing failures don't block but are reported. Lint, AI review and requirement coverage are advisory. *(Replaces the earlier "100% of acceptance criteria" bar, at the owner's request.)* | 2026-12-09 |

---

## 3. Users and usage scenarios

### 3.1 User
**Owner/operator** (one person): starts runs, watches the dashboard, answers the occasional critical question, reviews the resulting branch and reports. No deep knowledge of AI agents is assumed, so the system must explain its decisions in plain language.

### 3.2 Main scenarios
| ID | Scenario |
|---|---|
| UC-1 | **New change request.** The owner gives a repo (URL or local path) and a change request. The factory delivers a local branch with the change and reports. |
| UC-2 | **Follow-up change request.** The owner sends another request on the same repo. The factory reuses earlier analysis and delivers only the incremental change. |
| UC-3 | **Critical decision.** The factory hits something risky or ambiguous. It pauses, asks one clear question with options and a recommended answer, then continues. |
| UC-4 | **Resume.** The machine or process stops mid-run. The owner resumes, and the run continues from its last checkpoint without paying again for completed work. |
| UC-5 | **Cost and time review.** The owner compares runs (e.g. different profiles or models) on tokens, cost and time. |
| UC-6 | **Model change.** The owner changes which model an agent uses by editing one config file. No code change is needed. |
| UC-7 | **Provider change.** The owner adds a new provider (e.g. a local model server or another cloud API) or switches agents to it by editing config only. |

---

## 4. Functional requirements

### 4.1 Input — FR-IN
| ID | Requirement | Pri |
|---|---|---|
| FR-IN-01 | Accept a Git repository as a remote URL (HTTPS/SSH) or a local path. | M |
| FR-IN-02 | Accept a change request (free text, or a text/markdown file). | M |
| FR-IN-03 | Accept optional acceptance criteria and optional engineering standards (text or file). | M |
| FR-IN-04 | Accept an optional base branch or commit (default: repo's default branch / current HEAD). | M |
| FR-IN-05 | Read each provider's API key from the environment variable named in `providers.yaml`, or from a local `.env` file **outside** the target repo. Never accept it as a CLI argument, because CLI arguments end up in shell history. | M |
| FR-IN-06 | Accept per-run overrides: optimisation profile, execution mode, retry limits, budget guard multiplier. | M |
| FR-IN-07 | Validate inputs before starting (repo reachable, key present, Docker available) and fail fast with a clear message. | M |
| FR-IN-08 | Never assume the repo is empty, clean or passing its tests. | M |
| FR-IN-09 | Accept an optional list of **target tests**: file paths, glob patterns or test ids for the problem-statement tests in the repo. | M |

### 4.2 Model providers (configurable) — FR-LLM
| ID | Requirement | Pri |
|---|---|---|
| FR-LLM-01 | All model access goes through one provider-independent interface. No agent calls a provider API directly. | M |
| FR-LLM-02 | Providers are **declared in configuration** (`config/providers.yaml`): connection type, base URL, API-key variable name, headers, model-list source, cost source, capabilities and rate limits. Several can be active at once. OpenRouter is the first one configured. | M |
| FR-LLM-03 | No model name is hard-coded in source code. All model ids come from configuration. | M |
| FR-LLM-04 | Extract token usage (input, output, cached) and **actual cost** for every call, using the provider's configured cost source: reported by the provider (e.g. OpenRouter, with a fallback lookup), computed from a price table, or zero for local models. | M |
| FR-LLM-05 | Measure the latency of every call. | M |
| FR-LLM-06 | Retry transient errors (5xx, timeouts, connection errors) with exponential backoff and jitter. | M |
| FR-LLM-07 | Handle rate limits (429), respecting `Retry-After` when present. | M |
| FR-LLM-08 | Apply a per-call timeout (configurable). | M |
| FR-LLM-09 | Fall back to another suitable model when one fails or is unavailable, and record that a fallback happened. | M |
| FR-LLM-10 | Validate structured (JSON) outputs against a schema. On failure, make one repair attempt, then escalate. | M |
| FR-LLM-11 | Check that each prompt fits the model's context window before sending, and trim lower-priority context if needed. | M |
| FR-LLM-12 | Maintain capability metadata per model: coding, reasoning, context size, tool calling, structured output, availability, pricing, rate limits. Sync it from each provider's model list where available, with local overrides. | M |
| FR-LLM-13 | Support free model variants through configuration, without assuming they are always available. | M |
| FR-LLM-14 | **One generic adapter for OpenAI-compatible APIs** covers most providers: OpenRouter, OpenAI, Groq, Together, Fireworks, DeepInfra, Mistral, DeepSeek, and local servers such as Ollama, vLLM and LM Studio. Adding one of these is a **configuration-only** change. | M |
| FR-LLM-15 | Providers with a different API are added by writing one small adapter class behind the same interface and referencing it from config. No agent or router code changes. | M |
| FR-LLM-16 | Models are identified as `provider:model`. The same model offered by several providers counts as separate options, so the router can choose between them and **fall back across providers**. | M |
| FR-LLM-17 | `factory providers test` checks each enabled provider (reachability, auth, latency, structured-output support) before use. | M |
| FR-LLM-18 | Native adapters for the Anthropic and Google Gemini APIs (optional providers, never required). | C |

**Acceptance checks:** simulated tests for 200, 429, 5xx, timeout, malformed JSON and missing usage all behave as specified. A live call to one paid model and one free model records tokens, actual cost and latency. A code search finds no model ids, provider names or provider URLs in agent or router code. Moving a task to a second provider (e.g. a local OpenAI-compatible server) needs only a config change.

### 4.3 Model router — FR-RT
| ID | Requirement | Pri |
|---|---|---|
| FR-RT-01 | Select a model per call based on task type, complexity, required capabilities, context size, availability, remaining budget, historical success, latency and cost. | M |
| FR-RT-02 | Score candidates on **both expected cost and expected time**, adjusted for the chance of a retry. The weights come from the optimisation profile (`economy`, `balanced` (default) or `speed`). | M |
| FR-RT-03 | Prefer the cheapest model that can reliably do the task. Never use the strongest model for everything. Never use a weak model for complex design decisions. | M |
| FR-RT-04 | Escalate to a stronger model only on evidence: failed attempt, invalid output after repair, low confidence, or repeated identical failure. | M |
| FR-RT-05 | Do not switch models without evidence. A model that keeps succeeding stays selected. | M |
| FR-RT-06 | Record the **reason** for every model selection, fallback and escalation in plain language. | M |
| FR-RT-07 | Learn from verified outcomes (after tests, not merely after a successful API response) and use them in future selection. | M |
| FR-RT-08 | Temporarily exclude failing models (circuit breaker) and retry them later. | M |
| FR-RT-09 | Use a different model family for the Reviewer than the one used by the Developer, for independent verification. | S |

**Acceptance checks:** router unit tests cover selection, fallback, escalation and no-evidence stability. Every recorded call has a non-empty selection reason. After 20+ runs, the model statistics show updated success rates.

### 4.4 Repository intelligence — FR-RI
| ID | Requirement | Pri |
|---|---|---|
| FR-RI-01 | **Discovery without any LLM:** languages, package managers, README and config, entry points, build/test/lint commands, CI workflows, Git status, existing tests. | M |
| FR-RI-02 | Exclude generated, vendored and dependency directories, and respect `.gitignore` plus repo-specific exclusion rules. | M |
| FR-RI-03 | Build a structured **repository map**: modules, services, APIs/routes, data models, database access, dependencies, important config, test conventions, architectural boundaries. Use AST parsing for Python and JS/TS. | M |
| FR-RI-04 | Build an import/reference graph and rank files by importance. | M |
| FR-RI-05 | Given a change request, retrieve only the relevant files, symbols, tests and docs, using search, symbols, the import graph and related implementations. | M |
| FR-RI-06 | Build a **context package** per task, limited to that task's needs: description, relevant requirements and acceptance criteria, file paths, code excerpts at function/class level, related tests, standards, constraints. Each package has a token budget that scales with task complexity. | M |
| FR-RI-07 | Never send the entire repository, or the full repo map, to every agent. | M |
| FR-RI-08 | Cache analysis per repository, keyed by file content hash. When files change, re-analyse only the changed files and update only the affected summaries. | M |
| FR-RI-09 | Generate LLM summaries of modules only when they are relevant to the request (lazy), and reuse them until the files change. | M |
| FR-RI-10 | Best-effort text-based handling for other languages found in the repo (search only, no AST). | S |
| FR-RI-11 | Full AST support for Java and Go. | C |

**Acceptance checks:** golden tests on fixture repos match the expected discovery and map output. After one file is edited, a re-run re-parses only that file. Recorded prompts show no full-repo dumps.

### 4.5 Agents — FR-AG
| ID | Requirement | Pri |
|---|---|---|
| FR-AG-01 | Provide these roles: **Coordinator, Repository Analyst, Requirements Analyst, Architect, Task Planner, Developer, QA & Debugging, Reviewer.** | M |
| FR-AG-02 | The **Coordinator is deterministic code**, not an LLM. It manages workflow, state, task assignment, router calls, retries, budgets and recovery. | M |
| FR-AG-03 | Each agent has a typed input and output (a schema) and receives only the context its task needs. Agents exchange documents, not chat conversations. | M |
| FR-AG-04 | **One configuration file** (`config/agents.yaml`) sets, for every agent: enabled/disabled, model or model tier, activation rule, output limits and retry limits. | M |
| FR-AG-05 | **Agent activation:** based on the change request's assessed complexity and characteristics, the system decides which optional agents (Architect, Task Planner, Reviewer) are needed, and records why. | M |
| FR-AG-06 | Repository Analyst: produce the repository map, mostly deterministically. | M |
| FR-AG-07 | Requirements Analyst: extract requirements, constraints and acceptance criteria; map them to modules; assess complexity; flag ambiguities. | M |
| FR-AG-08 | Architect: design minimal, maintainable changes; list affected components; avoid unnecessary refactoring. | M |
| FR-AG-09 | Task Planner: split the design into small tasks with dependencies and order, marking which tasks are independent. | M |
| FR-AG-10 | Developer: implement one task at a time following the repo's conventions, and write or update tests. Edits are small, targeted changes, not whole-file rewrites, unless the file is small or new. | M |
| FR-AG-11 | QA & Debugging: run tests, analyse failures, identify regressions, apply and verify fixes. | M |
| FR-AG-12 | Reviewer: check requirement coverage, standards, code quality and test evidence against the final diff. | M |
| FR-AG-13 | Prompts are versioned templates stored in the repo. Repository content in prompts is clearly marked as data, not instructions. | M |

**Acceptance checks:** a trivial request runs without Architect, Planner or Reviewer, and the activation reason is logged. A complex request activates all of them. Changing a model in `agents.yaml` changes the model used, with no code change.

### 4.6 Pipeline, scheduling and resumption — FR-PL
| ID | Requirement | Pri |
|---|---|---|
| FR-PL-01 | Run the end-to-end pipeline: intake → isolated workspace → discovery → map → environment setup → baseline tests → requirements → (design) → (plan) → implement → targeted tests → self-heal → regression → quality gates → report. | M |
| FR-PL-02 | Work in an **isolated copy** of the repository, on a new branch `factory/<run-id>`. Never modify the original working copy. | M |
| FR-PL-03 | **Adaptive scheduling:** run steps sequentially by default. Run them in parallel only when they are independent (no dependency, no shared files, no import link), big enough to benefit, within budget and within provider rate limits. Record the reason for each decision. | M |
| FR-PL-04 | Allowed parallel lanes: environment setup and baseline tests during planning; relevant module summaries; independent development tasks (each in its own Git worktree, merged in plan order); independent test suites; reviewer during regression tests. | M |
| FR-PL-05 | Never parallelise: tasks touching the same files or linked modules, the self-healing loop, merges/commits/checkpoints, or anything during a pending human decision. | M |
| FR-PL-06 | Execution mode is configurable: `sequential`, `adaptive` (default) or `parallel_max`. | M |
| FR-PL-07 | Commit each completed task to the run branch with a descriptive message. | M |
| FR-PL-08 | **Checkpoint** after every stage and every task. `resume` continues from the last checkpoint. | M |
| FR-PL-09 | Never pay twice: completed LLM outputs are stored and reused on resume. | M |
| FR-PL-10 | A run ends in a clear final state: `succeeded`, `completed_with_issues`, `failed`, `stopped_by_guard` or `cancelled`. | M |
| FR-PL-11 | The owner can cancel a running run safely. | M |

**Acceptance checks:**
- A forced kill followed by resume completes the run with no duplicate LLM calls.
- The same request in `sequential` and `adaptive` mode produces the same final diff. Adaptive mode is faster and uses roughly the same tokens.

### 4.7 Human-in-the-loop (critical decisions only) — FR-HITL
| ID | Requirement | Pri |
|---|---|---|
| FR-HITL-01 | Default mode `critical_only`: the run pauses only on configured critical triggers. | M |
| FR-HITL-02 | Default critical triggers: requirements too ambiguous to proceed safely; deleting or renaming existing files; adding new dependencies; database schema changes or migrations; edits in security-sensitive paths (auth, secrets, CI workflows); more files changed than a configured limit. | M |
| FR-HITL-03 | **Cost overruns are not a trigger** (decision D8). Neither are failures the system cannot fix: those are reported as remaining issues, and the run finishes as `completed_with_issues`. | M |
| FR-HITL-04 | Each pause asks **one clear question** in plain language, with options, a recommended option and the relevant context. | M |
| FR-HITL-05 | The owner answers from the dashboard or CLI, and the run continues from its checkpoint. | M |
| FR-HITL-06 | Other modes are available in configuration: `autonomous` (never pause; use the recommended option) and `always_confirm_plan`. | S |
| FR-HITL-07 | Every question and answer is recorded in the run history. | M |

### 4.8 Budget, time and optimisation — FR-BD
| ID | Requirement | Pri |
|---|---|---|
| FR-BD-01 | After requirements analysis, **estimate** the run's LLM calls, tokens, cost and duration from the task complexity, repo size and history. Show it to the owner (non-blocking). | M |
| FR-BD-02 | **Automatic budget:** each run's expected budget comes from that estimate. No fixed dollar amount is required from the owner. | M |
| FR-BD-03 | **When the budget is exceeded, do not stop or pause.** Log a warning, show it on the dashboard, and switch the remaining work to the `economy` profile. Model escalation that correctness requires is still allowed. | M |
| FR-BD-04 | **Runaway guard:** if spend reaches a safety multiple of the estimate (default **5×**, configurable, with an optional absolute ceiling), stop making LLM calls, checkpoint, report the partial work, and end as `stopped_by_guard`. The run can be resumed with a raised guard. | M |
| FR-BD-05 | Equivalent soft limit and runaway guard for **wall-clock time** (defaults configurable). | M |
| FR-BD-06 | Optimisation profile (`economy`, `balanced` (default) or `speed`) controls the cost/time weighting in model choice, escalation speed, context size, parallel lanes and speculative calls. | M |
| FR-BD-07 | Use deterministic tools instead of an LLM whenever possible: discovery, mapping, test running, output parsing, lint autofix, flaky-test reruns, reporting. | M |
| FR-BD-08 | Calls are stateless with purpose-built context. Retries send only what changed, not a growing conversation history. | M |

**Acceptance checks:**
- A test run with an artificially low estimate continues past the budget, switches to economy, warns, and completes.
- A simulated infinite loop is stopped by the runaway guard and can be resumed.

### 4.9 Testing — FR-TS
| ID | Requirement | Pri |
|---|---|---|
| FR-TS-01 | Discover existing unit, integration and end-to-end tests, build scripts, lint commands and CI workflows. Support pytest, unittest, jest, vitest and mocha, and npm/yarn/pnpm scripts. | M |
| FR-TS-02 | **Baseline:** run the relevant existing tests before changing anything, and record pre-existing failures. | M |
| FR-TS-03 | **Targeted:** after each task and after implementation, run tests related to the changed modules plus the new tests. | M |
| FR-TS-04 | **Regression:** run the broader suite once at the end and compare it with the baseline. | M |
| FR-TS-05 | Classify each test result as `pre_existing` failure, `introduced`, `fixed`, `flaky` or `new`. | M |
| FR-TS-06 | Derive new tests from the acceptance criteria using the repo's existing test style. | M |
| FR-TS-07 | If no test suite exists, use the available build or validation steps, bootstrap tests where feasible, and clearly report the coverage limitations. | M |
| FR-TS-08 | Never mark a feature complete just because code was generated. Completion needs test evidence, or an explicit INCONCLUSIVE note. | M |
| FR-TS-09 | Capture the exact command, exit code, duration and output of every test run. | M |
| FR-TS-10 | **Target tests.** The repo will contain tests for the problem statement. They are the **primary acceptance tests**: the change is complete when they all pass. | M |
| FR-TS-11 | **Finding the target tests.** Use the owner's list when given (FR-IN-09); this is the preferred route. Otherwise detect them automatically from (a) tests named or referenced in the problem statement, and (b) tests that fail at baseline and relate to the requested change. The detected list and the reasoning are recorded in the report. If they can't be identified with confidence, **ask the owner** (HITL trigger), because the success bar depends on it. | M |
| FR-TS-12 | **Target tests are read-only.** The factory must never modify, delete, skip, mark as expected-failure, or weaken target tests, or change test configuration so they are excluded, to make them pass. This is enforced deterministically: any change touching a target test file, or excluding it, fails the `target_tests` gate. | M |
| FR-TS-13 | Run target tests at baseline (normally failing before the change), after each relevant task, and at the end. Report each target test as before → after (e.g. FAIL → PASS). | M |

### 4.10 Self-healing — FR-SH
| ID | Requirement | Pri |
|---|---|---|
| FR-SH-01 | For each introduced failure: capture the command and output, classify the failure, decide whether it is pre-existing or introduced, gather relevant context, find the root cause, apply the smallest fix, re-run the failed test, then run related tests. | M |
| FR-SH-02 | Try deterministic fixes first (e.g. lint autofix, flaky re-run, edit re-application) before calling an LLM. | M |
| FR-SH-03 | Configurable retry limits per failure and per run. | M |
| FR-SH-04 | Never apply the same fix twice for the same failure, and stop when no progress is made (prevents infinite loops). | M |
| FR-SH-05 | Escalate model strength step by step, only when the previous attempt failed. | M |
| FR-SH-06 | If a fix breaks something else, revert it. | M |
| FR-SH-07 | When healing is exhausted, record the failure as a remaining issue with the evidence. Don't pause (FR-HITL-03). | M |

**Acceptance checks:** injected-bug scenarios get fixed. A repeated identical fix is rejected. A non-fixable failure ends as `completed_with_issues` with evidence.

### 4.11 Quality gates — FR-QG
| ID | Requirement | Pri |
|---|---|---|
| FR-QG-01 | Gates: requirement coverage, build, existing tests, new tests, regression, lint/code quality, security checks, engineering standards, diff scope review. | M |
| FR-QG-02 | Each gate reports **PASS, FAIL, SKIPPED or INCONCLUSIVE**, with evidence. | M |
| FR-QG-03 | A deterministic gate failure can **never** be overridden by an AI review. | M |
| FR-QG-04 | Security gate: secrets in the diff, dangerous code patterns in changed lines, dependency changes. | M |
| FR-QG-05 | Diff scope gate: changes stay within the planned files, or extra files are justified; no unrelated reformatting. | M |
| FR-QG-06 | **Blocking vs advisory gates.** *Blocking* (decide success): **target tests**, build, new tests, existing tests (no introduced failures), regression, and secrets-in-diff. *Advisory* (reported, never block): lint, code quality/standards, AI review, requirement coverage, diff scope. Which gates block is configurable. | M |
| FR-QG-07 | Where the problem statement has acceptance criteria not covered by the target tests, the factory adds **supplementary tests** in the repo's style. These must pass too, but they never replace or edit the target tests. | M |
| FR-QG-08 | A **traceability matrix** (requirement → task → change → test → result) is included in every run report as information. | S |
| FR-QG-09 | The Reviewer uses a different model family from the Developer and cites evidence for its findings (advisory). | S |
| FR-QG-10 | **Ambiguity is never guessed.** A requirement that can be read in conflicting ways is resolved by asking the owner (HITL trigger), because tests written from a wrong guess would pass while the feature is wrong. | M |

### 4.12 Continuous change requests — FR-CR
| ID | Requirement | Pri |
|---|---|---|
| FR-CR-01 | Accept a follow-up change request on a repo the factory already processed. | M |
| FR-CR-02 | Reuse repository metadata and cached analysis. Re-analyse only changed files. | M |
| FR-CR-03 | Work out the delta between earlier and new requirements, and plan only incremental tasks. | M |
| FR-CR-04 | Run targeted and regression tests for the follow-up. | M |
| FR-CR-05 | Each follow-up is a separate run with its own record, linked to the earlier run. | M |
| FR-CR-06 | Where the follow-up is built (on top of the previous run branch, or on the base branch) will be decided with the PR flow (§13, OI-2). **Default for now: on top of the previous run's local branch.** | M |

**Acceptance check:** a second change request on the same repo uses noticeably fewer tokens for analysis than the first, and the records show cache hits.

### 4.13 Observability and cost insight — FR-OB
| ID | Requirement | Pri |
|---|---|---|
| FR-OB-01 | Record every LLM call: run, task, agent, model, provider, input/output/total tokens, **actual cost**, **estimated model-equivalent cost**, latency, retry count, fallback/escalation flags, errors, status, selection reason. | M |
| FR-OB-02 | Record every tool or command execution separately from LLM time: command, duration, exit code, timeout. | M |
| FR-OB-03 | Report totals and breakdowns: tokens; actual cost; cost per agent, model, stage, completed task and successful feature; total time; time split into analysis, development, testing and healing; **retry overhead in tokens, cost and time**; fallback frequency; time saved by parallel lanes. | M |
| FR-OB-04 | **Efficiency summary** per run: tokens, cost and minutes per passed acceptance criterion. | M |
| FR-OB-05 | Compare two or more runs side by side. | M |
| FR-OB-06 | Never write the API key or other secrets to any log, prompt or report. | M |

### 4.14 Dashboard — FR-DB
| ID | Requirement | Pri |
|---|---|---|
| FR-DB-01 | Local web dashboard, reachable only from this computer, with no login (D11). | M |
| FR-DB-02 | **Live view:** status, current stage, active agent, active model and provider, task progress, parallel lanes, token and cost meter vs estimate, elapsed time. Updates without a page reload. | M |
| FR-DB-03 | **Run detail:** repo info, requirements, design, plan, LLM-call table with selection reasons, test results (baseline, targeted, regression), quality gates, retry and healing history, failure logs, final diff. | M |
| FR-DB-04 | Answer pending critical questions from the dashboard. | M |
| FR-DB-05 | Run history per repository, including chains of follow-up requests, plus a run comparison view. | M |
| FR-DB-06 | Plain-language explanations next to key decisions (why this model, why parallel or sequential, why an agent was skipped). | S |

### 4.15 Deliverables and delivery — FR-DL
| ID | Requirement | Pri |
|---|---|---|
| FR-DL-01 | Every run produces: repository map, requirements document, technical design (if made), task plan, implementation summary, modified file list, test execution report, evaluation (gates) report, Git diff, token and cost report, execution time report, remaining issues. | M |
| FR-DL-02 | Reports are saved locally in Markdown and JSON in the run folder, and viewable in the dashboard. | M |
| FR-DL-03 | **Code delivery: commits on a local branch `factory/<run-id>` only. The factory never pushes** (D9). | M |
| FR-DL-04 | Provide a local patch file (`.diff`) of the full change. | M |
| FR-DL-05 | Push the branch and open a GitHub PR, with the reports as the PR description. Built only after the owner specifies the flow (OI-2). Disabled until then. | W (v1) / C |
| FR-DL-06 | Send reports to an external destination. Built only after the owner specifies it (OI-1). | W (v1) / C |

### 4.16 Security and isolation — FR-SEC
| ID | Requirement | Pri |
|---|---|---|
| FR-SEC-01 | Run all repository code (installs, builds, tests) inside **Docker containers**, with only the run's workspace mounted. | M |
| FR-SEC-02 | Containers run as non-root, with CPU, memory, process and time limits. | M |
| FR-SEC-03 | Network is **off** in containers, except during dependency installation (configurable). | M |
| FR-SEC-04 | No secrets or host environment variables enter containers. The API key stays in the factory process only. | M |
| FR-SEC-05 | Commands are checked against allow and deny rules (e.g. block `git push`, `sudo`, `curl … | sh`, writes outside the workspace). | M |
| FR-SEC-06 | All file edits must resolve inside the workspace. Edits to `.git/` are blocked. | M |
| FR-SEC-07 | Repository content and tool output are treated as **untrusted data**, never as instructions. | M |
| FR-SEC-08 | The factory **never pushes or deploys** (until the PR flow is approved, and even then, never to protected branches). | M |
| FR-SEC-09 | A clearly flagged, off-by-default "unsafe local" execution mode exists only for development. | S |

---

## 5. Non-functional requirements — NFR

| ID | Category | Requirement | Pri |
|---|---|---|---|
| NFR-01 | Quality | **Problem-statement tests are the bar (D14).** A run is `succeeded` only if: all target tests pass *unmodified*; the build passes (or none exists); new or supplementary tests pass; other existing and regression tests have **zero introduced failures** versus the baseline; and no secrets are in the diff. Otherwise it is `completed_with_issues`, with the failing tests listed. The factory never reports success while a target test fails. | M |
| NFR-02 | Efficiency | The deterministic stages (discovery, mapping, testing, reporting) make **zero** LLM calls. | M |
| NFR-03 | Efficiency | A trivial change completes with **≤ 3 LLM calls** when nothing fails (target). | S |
| NFR-04 | Efficiency | A follow-up request on an unchanged repo spends **≥ 50% fewer analysis tokens** than the first request (target, measured in Phase 8). | S |
| NFR-05 | Time | Factory overhead (excluding the repo's own install and test time, and LLM latency) is **under 60 s** per run on the owner's machine (target). | S |
| NFR-06 | Reliability | Provider failures (timeouts, 429, 5xx, model removed) never crash a run. They lead to retry, fallback or a clean `failed` state with a reason. | M |
| NFR-07 | Resumability | Any run can resume after a crash or restart with no lost completed work and no duplicate paid calls. | M |
| NFR-08 | Observability | 100% of LLM calls and tool executions are recorded with the fields in FR-OB-01/02. | M |
| NFR-09 | Configurability | Models, agents, budgets, profiles, execution mode, HITL triggers and limits are all changed through config files, never code. | M |
| NFR-10 | Portability | Runs on Linux with Python 3.12 (via uv) and Docker. No Claude or any other single vendor is required at runtime. | M |
| NFR-11 | Maintainability | Modular code with clear boundaries (provider, router, repo intel, agents, coordinator, testing, gates, dashboard). Factory test coverage of at least 80% on core logic (router, edits, scheduler, budget, parsers). | S |
| NFR-12 | Usability | Every decision the factory makes (model, parallel/sequential, agent skipped, escalation, pause) has a plain-language reason a first-time user can follow. | M |
| NFR-13 | Security | See FR-SEC. No secrets in logs, prompts, reports or the workspace. | M |
| NFR-14 | Resource use | Respect the machine's limits: by default at most 2 test containers and 3 parallel development tasks at a time, with old workspaces and images cleaned up. | M |

*Targets marked "target" are checked in Phase 8 and may be recalibrated with evidence.*

---

## 6. Constraints

| ID | Constraint |
|---|---|
| C-01 | Models are accessed only through **configured providers**. No provider is hard-wired. Version 1 ships with OpenRouter configured, and open-source models are preferred. |
| C-02 | **Claude must not be a runtime dependency.** It is used only to help develop the factory. |
| C-03 | Runs on the owner's Linux machine (8 cores, 30 GB RAM, Docker available, about 94 GB free disk). |
| C-04 | Implementation language: Python 3.12, managed with uv. |
| C-05 | Development follows the phased plan in DESIGN.md §14. No phase is marked complete without execution evidence. |

---

## 7. External interfaces

### 7.1 Command line (indicative)
```
factory run      --repo <url|path> --request <text|file> [--criteria <file>] [--standards <file>]
                 [--target-tests <paths|patterns|test-ids>]     # problem-statement tests in the repo
                 [--profile economy|balanced|speed] [--mode sequential|adaptive|parallel_max]
factory change   --run <previous-run-id> --request <text|file>      # follow-up request
factory status   [<run-id>]
factory approve  <run-id> --option <n> | --answer <text>             # answer a critical question
factory resume   <run-id> [--raise-guard <multiplier>]
factory cancel   <run-id>
factory report   <run-id>
factory compare  <run-id> <run-id> [...]
factory models sync                                                 # refresh model metadata from providers
factory providers test                                              # check every enabled provider
factory dashboard                                                   # start local dashboard
```

### 7.2 Configuration files
| File | Purpose |
|---|---|
| `config/agents.yaml` | **The single place** to configure agents: on/off, model or tier, activation rule, limits |
| `config/providers.yaml` | **Which LLM providers to use**: type, base URL, API-key variable name, cost source, capabilities. OpenRouter is the first entry; any can be added. |
| `config/models.yaml` | Model registry: `provider:model` ids, tiers, candidates, capability overrides, prices, free variants |
| `config/factory.yaml` | Execution mode, optimisation profile, budget guard, HITL triggers, retry limits, sandbox limits, test settings |
| `.env` (outside target repos) | API keys, one variable per provider (e.g. `OPENROUTER_API_KEY`) |

### 7.3 External services
| Service | Use |
|---|---|
| Configured LLM providers (OpenRouter first) | Chat completions, model lists, cost lookup where offered |
| Git remotes | Clone/fetch only. **No push** in version 1. |
| Docker daemon (local) | Sandboxed execution |
| Package registries (PyPI, npm) | Only during the dependency-install step inside the container |

---

## 8. Data requirements

| ID | Requirement |
|---|---|
| DR-01 | Persist repositories, runs, checkpoints, tasks, LLM calls, tool executions, test runs/results, fix attempts, quality gates, context cache, model statistics and approvals (schema in DESIGN.md §4). |
| DR-02 | Store large content (prompts, responses, raw logs) as files under the run folder, referenced from the database. |
| DR-03 | Keep run history indefinitely by default. Workspaces older than a configurable age are cleaned up, while reports and records are kept. |
| DR-04 | All stored data stays on the local machine. |

---

## 9. System-level acceptance criteria (definition of done for version 1)

The factory is accepted when, with execution evidence:

| ID | Criterion |
|---|---|
| AC-01 | It successfully delivers change requests on **at least two sample repositories**: one Python (e.g. FastAPI + pytest) and one JS/TS (e.g. Express + jest). |
| AC-02 | Each sample repository includes **problem-statement (target) tests**. It is tested with change requests of **three complexities**: trivial, moderate and complex. For each, all target tests go from failing to passing without being modified, and all blocking gates pass. |
| AC-03 | **Intentional failures** are handled: an injected bug is self-healed; an unfixable failure is reported and the run finishes as `completed_with_issues`. |
| AC-04 | **Provider failures** are handled: simulated timeouts, 429s, 5xx errors and an unavailable model lead to retry or fallback, without crashing the run. |
| AC-05 | A **follow-up change request** reuses cached analysis (meeting NFR-04) and produces a separate linked record. |
| AC-06 | **Resume** after a forced kill completes without duplicate paid calls. |
| AC-07 | **Budget behaviour** matches D8: an overrun continues in economy mode, and the runaway guard stops and resumes correctly. |
| AC-08 | A **critical trigger** (e.g. a request that requires a new dependency) pauses with a clear question and resumes after the answer. |
| AC-09 | Tokens, actual cost, model-equivalent cost and time are reported per run, agent, model and stage, and two runs can be compared in the dashboard. |
| AC-10 | Nothing was pushed to any remote, and no secret appears in any log or report (verified by scanning). |
| AC-11 | **Provider independence:** the same change request completes with OpenRouter and with at least one other configured provider (e.g. a local OpenAI-compatible server or another cloud API), switched by config only. |

---

## 10. Traceability

| Requirement group | Design section (DESIGN.md) | Build phase |
|---|---|---|
| FR-LLM, FR-RT | §7 | Phase 2 |
| FR-RI | §1, §2, §8 | Phase 3 |
| FR-AG, FR-PL, FR-HITL, FR-SEC | §5, §6, §13 | Phase 4 |
| FR-TS, FR-SH, FR-QG | §9, §10 | Phase 5 |
| FR-CR | §11 | Phase 6 |
| FR-OB, FR-DB, FR-DL, FR-BD | §8.1, §12 | Phases 2 (recording), 7 (dashboard/reports) |
| AC-01 … AC-10 | §9.3 | Phase 8 |

---

## 11. Assumptions

| ID | Assumption | Impact if wrong |
|---|---|---|
| A-01 | Target repos can install their dependencies inside a standard Docker image (Python 3.x / Node LTS). | The repo needs a custom image or setup command, configurable per run. |
| A-02 | Target repos have tests, or at least a build/lint step, that can be run non-interactively. | Gates are reported as INCONCLUSIVE, and the coverage limitation is reported. |
| A-03 | Suitable coding and reasoning models remain available from at least one configured provider. | The router falls back to others; the owner may need to update `models.yaml`. |
| A-04 | Typical target repos have up to ~2,000 source files. | Larger repos still work but analysis is slower; to be measured. |
| A-05 | Private repos can be cloned using the owner's existing Git credentials on this machine (read only). | The owner must configure access. |

---

## 12. Out of scope for version 1 (Won't have)

- Pushing branches, opening PRs or deploying anything (pending OI-2).
- Sending reports to external destinations (pending OI-1).
- Multi-user use, login, or running on a shared server.
- Full AST support for languages other than Python and JS/TS (Java/Go are planned later).
- Native (non-OpenAI-compatible) adapters such as Anthropic or Gemini. Every OpenAI-compatible provider is supported in version 1, and native adapters can be added later.
- Fine-tuning or hosting models locally.
- UI test automation (browser end-to-end tests) beyond running suites the repo already has.

---

## 13. Open items (to be decided by the owner later)

| ID | Item | Current default until decided |
|---|---|---|
| OI-1 | **Report delivery**: where and how reports should be sent (e.g. PR description, email, Slack, shared doc) | Saved locally and shown in the dashboard |
| OI-2 | **PR flow**: when to push and open a GitHub PR, one PR per request vs one per feature thread, branch naming, reviewers | No push. Local branch `factory/<run-id>` plus a `.diff` file. |
| OI-3 | Exact default runaway-guard values (multiplier, absolute $ ceiling, max wall-clock) | 5× the estimate; absolute ceiling $10; time guard 3× the estimated time (minimum 30 min) |
| OI-4 | Choice of sample repositories for final validation | Two small fixture repos built for testing, plus optionally a public repo the owner chooses |
| OI-5 | Which providers and models to start with (OpenRouter configured first) | Picked in Phase 2 from the live model list by price, context size and capability, and recorded in `models.yaml` for owner review |

---

## 14. Approval

| Role | Name | Decision | Date |
|---|---|---|---|
| Owner | (owner) | ☑ Approved | 2026-12-09 |
