# TripAgent — Development Plan

A command-line travel assistant powered by Claude. You give it a messy mix of structured and unstructured trip details; it extracts a clean trip request, researches flights, stays and car rentals, and writes a day-by-day itinerary.

**Timeline:** December 2026 (one month), CLI only.
**Purpose:** a GitHub portfolio project that shows (1) building agentic LLM apps and (2) directing AI coding tools to build them.

---

## 1. Goal and definition of done (Dec 31)

```bash
tripagent plan "Family of 4, 2 kids under 8, Lisbon Mar 12–19 from SFO, one vegetarian, ~$6k budget"
tripagent plan --file my_trip_notes.txt --kid-friendly --diet vegetarian
```

Done means:

- [ ] Accepts free text, a notes file, and/or CLI flags (dates, destination, origin, travelers, kid-friendly / adults-only, diet, budget).
- [ ] Extracts a validated `TripRequest` and asks follow-up questions for anything missing.
- [ ] Researches flight options (live prices from a real API), plus hotel and car-rental suggestions with links.
- [ ] Produces a day-by-day itinerary that respects constraints (kids, diet, budget).
- [ ] Prints a nice terminal view and saves `trip.md` and `trip.json`.
- [ ] Repo has a README with a demo GIF, passing tests in CI, and an extraction eval with a score.

Anything not on this list goes to **Stretch goals** (section 7).

---

## 2. Architecture

A simple pipeline where only the research step is a true agent.

```
input (text / file / flags)
   │
   ▼
[1] Extractor ── one Claude call, structured outputs ──► TripRequest (Pydantic)
   │
   ▼
[2] Gap check ── plain code finds missing required fields ──► ask user (Rich prompts)
   │
   ▼
[3] Research agent ── hand-written tool-use loop on Claude
   │     tools:
   │       • search_flights   custom tool → SerpAPI Google Flights
   │       • web_search       Anthropic server tool → hotels, car rentals, kid/diet-friendly spots
   │       • record_finding   custom tool → saves FlightOption / Stay / CarRental objects
   ▼
[4] Planner ── Claude, structured output ──► Itinerary
   │
   ▼
output: Rich terminal view + trip.md + trip.json
```

**Why this shape:** steps 1, 2 and 4 are ordinary workflow steps — cheap, deterministic, easy to test. Only research needs the model to decide which tools to call and when to stop. Knowing when *not* to use an agent is a point worth making in interviews.

### Tech stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Project / deps | `uv` |
| LLM | `anthropic` SDK, model `claude-opus-5-5` (configurable via env; a cheaper model for dev runs) |
| Data models | Pydantic v2 |
| CLI / UI | Typer + Rich |
| HTTP | httpx |
| Flights | SerpAPI Google Flights engine (free tier) |
| Hotels / cars / activities | Claude `web_search` server tool |
| Tests / lint | pytest, ruff |
| CI | GitHub Actions |

Secrets live in `.env` (`ANTHROPIC_API_KEY`, `SERPAPI_KEY`) and are never committed; ship a `.env.example`.

### Repository layout

```
TripAgent/
  PLAN.md  README.md  CLAUDE.md  pyproject.toml  .env.example  .gitignore
  src/tripagent/
    cli.py          # Typer commands: plan, extract (debug), version
    config.py       # env loading, model name, limits
    models.py       # TripRequest, Traveler, FlightOption, Stay, CarRental, Itinerary
    extractor.py    # step 1
    clarify.py      # step 2
    agent.py        # step 3: tool-use loop, iteration cap, token/cost tracking
    tools/
      flights.py    # SerpAPI client + tool schema
      registry.py   # tool name → handler
    planner.py      # step 4
    render.py       # Rich + Markdown + JSON output
    prompts/        # system prompts as .md files, versioned in git
  tests/
    fixtures/       # recorded API responses — no live calls in CI
  evals/
    results/
      v1-haiku.json
      v1-opus.json
      v2-haiku.json
      v2-opus.json
      v3-haiku.json
      v3-opus.json
    extraction_cases_v1-2.yaml
    extraction_cases_v3.yaml
    README.md
    run_extraction_eval.py
    scoring.py
  docs/
    ai-workflow.md  # how AI tools were used to build this
    architecture.md
```

### Core data model (starting point)

```python
class Traveler(BaseModel):
    type: Literal["adult", "child", "infant"]
    age: int | None = None


class TripRequest(BaseModel):
    origin: str | None
    destination: str | None
    start_date: date | None
    end_date: date | None
    travelers: list[Traveler]
    trip_style: Literal["kid_friendly", "adults_only", "any"] = "any"
    diet_restrictions: list[str] = []
    budget_usd: int | None = None
    interests: list[str] = []
    needs_car: bool | None = None
    notes: str = ""  # anything that didn't fit a field
```

Required for research: `origin`, `destination`, `start_date`, `end_date`, at least one traveler. Everything else is optional.

---

## 3. Week-by-week schedule

Each week ends with a commit, a working demo command, and an entry in `docs/ai-workflow.md`.

### Week 0 — Dec 1–3: Setup
- `uv init`, package layout, Typer entry point, ruff + pytest config, `.gitignore`, `.env.example`.
- Write `CLAUDE.md` (stack, conventions, commands).
- Create the GitHub repo and push.
- **Demo:** `uv run tripagent --help`

### Week 1 — Dec 4–10: Extraction
- `models.py` with `TripRequest` and friends.
- `extractor.py`: one Claude call using structured outputs (`client.messages.parse` with the Pydantic model). Merge CLI flags over extracted values (flags win).
- `clarify.py`: list missing required fields, ask with Rich prompts, re-validate.
- `tripagent extract "..."` prints the parsed JSON.
- **Eval:** 15 hand-written cases in `evals/extraction_cases.jsonl` (input → expected fields), script prints per-field accuracy. Include tricky ones: relative dates ("next spring break"), "2 kids, 5 and 9", "no pork", "honeymoon".
- **Demo:** `tripagent extract "..."` + eval score in README.

### Week 2 — Dec 11–17: Research agent
- `tools/flights.py`: SerpAPI Google Flights call, trimmed to the fields that matter (airline, times, stops, price, link). Cache responses to disk to save free-tier quota.
- `agent.py`: manual tool-use loop — send request, run tool calls (return all results in one message, `is_error: true` on failure), repeat until `end_turn`. Hard iteration cap (e.g. 15).
- Add Claude's `web_search` server tool for hotels, car rentals, kid- and diet-friendly places.
- `record_finding` tool so the agent returns structured options rather than prose.
- Print tokens used and estimated cost at the end of each run.
- **Demo:** `tripagent research trip.json` lists flights, stays and cars.

### Week 3 — Dec 18–24: Itinerary + end to end
- `planner.py`: Claude turns `TripRequest` + findings into a structured `Itinerary` (days → morning/afternoon/evening, with meal suggestions that fit diet restrictions and pacing that fits kids).
- `render.py`: Rich terminal output, `trip.md`, `trip.json`.
- Wire `tripagent plan` through all four steps.
- **Demo:** full run from one sentence to a saved itinerary.

### Week 4 — Dec 25–31: Polish for recruiters
- README: the problem, architecture diagram, demo GIF (record with `vhs`), sample output, eval score, cost per run, "how I built this with AI" section.
- Tests green in GitHub Actions using recorded fixtures.
- Prompt caching on the agent loop's system prompt and tools; note the cost difference.
- Optional short write-up (blog / LinkedIn post) linking to the repo.

**Buffer rule:** if you are behind at the end of week 2, drop car rentals and ship flights + stays. If behind at the end of week 3, skip the GIF and caching; a working, tested CLI matters more.

---

## 4. Working with AI coding tools

The point is to show you can direct AI well, so make the process visible.

1. **`CLAUDE.md` first.** Stack, folder layout, "use Pydantic models for all LLM I/O", "run `uv run pytest` and `uv run ruff check` before finishing", "never commit `.env`".
2. **One feature per session.** Start in plan mode, review the plan, push back, then let it implement. Review the diff before committing.
3. **Tests as the contract.** Ask for tests alongside each feature; for LLM calls, use recorded fixtures so tests are deterministic.
4. **Keep a log** in `docs/ai-workflow.md` — per week: what you asked for, what came out, where it went wrong, how you fixed it. Interviewers ask about this.

### Starter prompts

- *Week 0:* "Set up a Python 3.12 project with uv in this folder: Typer CLI entry point `tripagent`, ruff, pytest, the layout in PLAN.md section 2. Write a CLAUDE.md for it."
- *Week 1:* "Implement the extractor from PLAN.md week 1 using Claude structured outputs with the `TripRequest` model. Add `tripagent extract`, a clarify step for missing required fields, and unit tests with a mocked client."
- *Week 1 eval:* "Create 15 extraction eval cases covering relative dates, child ages, diet phrasing and missing info, plus a script that reports per-field accuracy."
- *Week 2:* "Implement the research agent from PLAN.md week 2 as a manual tool-use loop. Tools: search_flights (SerpAPI, disk-cached), Anthropic web_search, record_finding. Add an iteration cap and token/cost reporting."
- *Week 3:* "Implement the planner and renderer from PLAN.md week 3 and wire `tripagent plan` end to end."
- *Week 4:* "Write the README for a recruiter audience and add a GitHub Actions workflow that runs ruff and pytest."

---

## 5. What makes this stand out

Talking points for the README and interviews:

- **Structured outputs + Pydantic** — LLM output is validated data, not parsed prose.
- **Hand-written agent loop** — no framework hiding the logic; iteration cap, error handling, parallel tool calls.
- **Right tool for each step** — workflow where possible, agent only where needed.
- **Evals** — a measured extraction accuracy, and a record of how prompt changes moved it.
- **Cost awareness** — tokens and dollars per run, prompt caching.
- **Engineering hygiene** — tests with fixtures, CI, typed code, secrets handled properly.
- **AI-assisted development, documented** — `CLAUDE.md` and `docs/ai-workflow.md`.

---

## 6. Risks and mitigations

| Risk | Mitigation |
|---|---|
| API cost during development | Iteration cap; cheaper model via env var for dev; cache tool results |
| SerpAPI free-tier limits | Disk cache; fixtures for tests |
| Web search results are links, not bookable prices | Present them as suggestions with links; be upfront in the README |
| Scope creep | Anything new goes to Stretch goals until Dec 31 is done |
| Falling behind | Buffer rule in section 3 |

---

## 7. Stretch goals (only after the Dec 31 definition of done)

- Return-flight details: once the user picks an outbound flight, call SerpAPI again with its `departure_token` to list return options. (`search_flights` currently stops at outbound options; the price shown is already the round-trip total, confirmed against Google Flights.)
- A real hotel API alongside web search.
- `tripagent refine trip.json "less walking, add a beach day"` — multi-turn edits.
- Expose the tools as an MCP server so other agents can use them.
- A small Streamlit or web UI on top of the same pipeline.
- Expand evals to itinerary quality (LLM-as-judge with a rubric).
