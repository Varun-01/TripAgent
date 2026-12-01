# TripAgent — notes for Claude Code

CLI travel assistant built on the Claude API. The full roadmap is in `PLAN.md`; read the section for the current week before starting work.

## Stack
- Python 3.12+, `uv` for dependencies (`pyproject.toml`, dev deps in `[dependency-groups]`)
- `anthropic` SDK, Pydantic v2, Typer + Rich, httpx
- pytest, ruff

## Layout
- `src/tripagent/` — package. `cli.py` is the Typer app (`tripagent` entry point).
- `src/tripagent/prompts/` — system prompts as `.md` files, not inline strings.
- `src/tripagent/tools/` — agent tools, one module per tool.
- `tests/` — unit tests; `tests/fixtures/` holds recorded API responses.
- `evals/` — eval cases and scoring scripts (these call the real API; not run in CI).

## Commands
```bash
uv sync                       # install
uv run tripagent --help       # run the CLI
uv run pytest                 # tests
uv run ruff check . && uv run ruff format .
```

## Rules
- All LLM input/output goes through Pydantic models; use structured outputs for extraction and planning.
- The research agent is a hand-written tool-use loop — no agent frameworks (LangChain, etc.).
- Model name comes from `config.py` (`TRIPAGENT_MODEL`), never hard-coded elsewhere.
- Tests must not make live API calls: mock the client or use fixtures.
- Never commit `.env` or print API keys.
- Before finishing a task: run `uv run pytest` and `uv run ruff check .`, and fix failures.
- Keep changes scoped to the current week's feature; note ideas in PLAN.md "Stretch goals" instead.
