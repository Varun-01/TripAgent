# TripAgent

A command-line travel assistant powered by Claude. Give it a messy mix of trip details — dates, destination, who's travelling, kid-friendly or adults-only, diet restrictions, budget — and it extracts a structured request, researches flights, stays and car rentals, and writes a day-by-day itinerary.

> **Status:** in development (December 2026). See [PLAN.md](PLAN.md) for the roadmap.

## Quick start

```bash
uv sync
cp .env.example .env   # add your ANTHROPIC_API_KEY and SERPAPI_KEY
uv run tripagent --help
```

## Extract a trip request (week 1)

```bash
uv run tripagent extract "Family of 4, 2 kids under 8, Lisbon Mar 12–19 from SFO, one vegetarian, ~$6k budget"
uv run tripagent extract --file my_trip_notes.txt --origin OAK --diet vegetarian
uv run tripagent extract "Lisbon in March" > trip.json      # asks for anything missing
```

Text and notes files go through one Claude call with structured outputs, returning a validated `TripRequest`. Flags override extracted values. If origin, destination, dates or travelers are still missing, it asks for them (skip with `--no-ask`). JSON goes to stdout; questions and status go to stderr.

**Extraction eval** (prompt v3, 15 held-out cases written without looking at model output; the prompt has had small edits since, not yet evaluated):

| Model | All fields | Cases fully correct | Cost per case |
|---|---|---|---|
| Opus 5.5 | 117/119 (98.3%) | 13/15 | $0.0173 |
| Haiku 5.5 | 114/119 (95.8%) | 11/15 | $0.0005 |

On the earlier 20-case development set, prompt v2 scored 148/148 fields with both models, up from a baseline of 96.6% (Opus) and 95.3% (Haiku). Full results and failures: [evals/README.md](evals/README.md).

## Research flights, stays and car rentals (week 2)

```bash
uv run tripagent research trip.json                         # trip.json from `extract`
uv run tripagent research trip.json --save research.json    # also save the structured findings
```

A research agent on Claude: a hand-written tool-use loop, no agent framework. It uses three tools and decides which to call and when to stop:

| Tool | What it does |
|---|---|
| `search_flights` | Live Google Flights prices through SerpAPI, trimmed to airline, times, stops, price and link. Responses are cached on disk for 24 hours to save free-tier quota. |
| `web_search` | Anthropic's server-side web search, for places to stay, car rentals (only when the trip needs a car) and kid- or diet-friendly places. |
| `record_finding` | Saves the recommended options as validated `FlightOption`, `Stay` and `CarRental` objects, which the itinerary planner builds on. |

It prints a Markdown summary, and with `--save` writes the structured findings to JSON. Each run ends with turns, tool calls, web searches, tokens and an estimated cost. Flight prices are live; prices for stays and cars come from web pages, so treat them as rough figures, not bookable quotes.

**Cost per run:** a test run on Opus 5.5 took 3 turns, 2 tool calls and 2 web searches. It used 88,794 input and 4,289 output tokens and cost about **$0.46**. Input tokens make up about three quarters of that, mostly flight and web search results that are sent back to Claude on each turn. Prompt caching isn't on yet; it's planned for week 4.

Limits keep runs bounded: at most 15 agent turns (`TRIPAGENT_MAX_ITERATIONS`) and 3 web searches (`TRIPAGENT_MAX_WEB_SEARCHES`). Set `TRIPAGENT_MODEL=claude-haiku-5-5` for cheap development runs.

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
