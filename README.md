# TripAgent

A command-line travel assistant powered by Claude. Give it a messy mix of trip details — dates, destination, who's travelling, kid-friendly or adults-only, diet restrictions, budget — and it extracts a structured request, researches flights, stays and car rentals, and writes a day-by-day itinerary.

> **Status:** in development (December 2026). See [PLAN.md](PLAN.md) for the roadmap.

## Quick start

```bash
uv sync
cp .env.example .env   # add your ANTHROPIC_API_KEY and SERPAPI_KEY
uv run tripagent --help
```

## How it works

```
input → [1] extract (structured outputs) → [2] ask about missing details
      → [3] research agent (flights API + web search) → [4] itinerary → trip.md / trip.json
```

Details in [PLAN.md](PLAN.md#2-architecture).

## Development

```bash
uv run pytest
uv run ruff check .
```

How AI tools were used to build this: [docs/ai-workflow.md](docs/ai-workflow.md).
