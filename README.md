# Autonomous Software Factory

Takes an existing Git repository plus a change request, and autonomously analyses, plans, implements, tests, fixes and reports the change. It works with **any configurable LLM provider** (OpenRouter is the first one configured).

- What it must do: [docs/REQUIREMENTS.md](docs/REQUIREMENTS.md)
- How it is built: [docs/DESIGN.md](docs/DESIGN.md)
- Build status and evidence: [docs/PROGRESS.md](docs/PROGRESS.md)

## Setup

```bash
uv sync                         # installs Python 3.12 deps into .venv
cp .env.example .env            # then put your OPENROUTER_API_KEY in .env
uv run factory config check     # validate configuration
uv run factory models sync      # pull live model prices / context sizes
uv run factory providers test   # check every enabled provider with a tiny call
```

## Everyday commands (available now)

| Command | What it does |
|---|---|
| `factory models list` | Models per tier with price, context size, capabilities |
| `factory route --tier code_strong --profile economy` | Dry run: which model would be chosen and **why** (no API call) |
| `factory ask "question" --tier fast` | One real call through the full routing/fallback/recording path |
| `factory usage` | Tokens, actual cost, paid-equivalent cost, time, retry overhead; per agent / model / provider |

## Configuration (no code changes needed)

| File | You change it to… |
|---|---|
| `config/providers.yaml` | add/enable providers (any OpenAI-compatible API, local Ollama, …) |
| `config/models.yaml` | choose which models sit in which tier |
| `config/agents.yaml` | choose which tier/model each agent uses and when optional agents run |
| `config/factory.yaml` | profile (economy / balanced / speed), budget guard, execution mode, pause rules |

## Tests

```bash
uv run pytest            # offline suite (simulated providers)
uv run pytest -m live    # real provider calls; needs a key; costs a fraction of a cent
```
# softwarefactory
