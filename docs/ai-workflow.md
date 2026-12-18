# Building TripAgent with AI tools

A weekly log of how Claude Code was used: what was asked, what came out, what had to be corrected.

## Week 0 — Setup (Dec 1–3)
- **Asked for:** project scaffold (package layout, Typer CLI, ruff, pytest, CLAUDE.md, .env handling).
- **Got:** working `tripagent` CLI with placeholder `extract` / `plan` commands, a `config` command that reports keys without printing them, and 3 tests.
- **Corrections / notes:** Completed the base scaffolding for the project and got the libraries downloaded for the local project runs. Triaged a few issues with mac specific setup caused due to icloud syncs causing module errors with uv. Ended with a working week 0 base prototype that runs on the CLI. When debugging with claude it is always better to ask for triaging steps rather than to paste errors and ask claude to fix it. Saves quite a lot of time.

## Week 1 — Extraction (Dec 4–10)
- **Asked for:** the week 1 items from PLAN.md in one session: extractor with structured outputs, flag merging, clarify step, `tripagent extract`, 15 eval cases and a per-field accuracy script.
- **Got:** `extractor.py` (`client.beta.messages.parse` with the `TripRequest` model, prompt in `prompts/extractor.md`), `apply_overrides` (flags win), `clarify.py` (Rich prompts, re-validation), `tripagent extract` with text / `--file` / flags, `evals/extraction_cases_v1-2.yaml` + `extraction_cases_v3.yaml` + `run_extraction_eval.py` + `scoring.py`, and tests with a mocked client (57 passing).
- **Eval score:** prompt v3 on 15 held-out cases written without looking at model output:

  | Model | All fields | Cases fully correct | Cost per case |
  |---|---|---|---|
  | Opus 5.5 | 117/119 (98.3%) | 13/15 | $0.0173 |
  | Haiku 5.5 | 114/119 (95.8%) | 11/15 | $0.0005 |

  On the earlier 20-case development set, prompt v2 scored 148/148 fields with both models, up from a baseline of 96.6% (Opus) and 95.3% (Haiku). The prompt has had small edits since v3 that haven't been evaluated yet. Full results and failures: [evals/README.md](../evals/README.md).
- **Corrections / notes:**
  1. Reviewed the first version of the `TripRequest` model and flagged fields that couldn't hold multiple values.
  2. Reviewed `extractor.py` and the extractor prompt before running any evals, then ran the evals against three versions of 15–20 handwritten test cases covering different input scenarios, to check the accuracy of the extracted data.
  3. During testing, pushed back on the test case format and had them restructured into YAML for readability. Asked for several rounds of prompt updates to handle edge cases and vague inputs, and to infer details that aren't stated directly.
  4. Updated the structure of `scoring.py` and the `TripRequest` model as more useful fields, and better structures for existing fields, came up during testing.

## Week 2 — Research agent (Dec 11–17)
- **Asked for:** the research agent from PLAN.md week 2, one piece at a time: the flights tool and agent loop first, then `web_search`, then `record_finding`.
- **Got (first commit):**
  - Research agent (`agent.py`): hand-written tool-use loop that runs tool calls in parallel, reports tool failures back as `is_error`, and caps iterations.
  - Tool registry (`tools/registry.py`) so Claude can discover and invoke tools.
  - `search_flights` tool (`tools/flights.py`) backed by SerpAPI Google Flights; results parsed into a new `FlightOption` model.
  - Research system prompt (`prompts/research.md`) and per-model pricing in `config.py` for cost estimates.
  - Standalone `extract` and `research` CLI commands for testing.
  - Tests for the agent, registry, flights (with a recorded SerpAPI fixture) and the new CLI commands.
  - Return-flight lookup noted as a stretch goal in PLAN.md.
- **Got (second commit):**
  - `web_search` tool (`tools/web_search.py`): Anthropic's server-side web search for stays, car rentals and kid- or diet-friendly places, capped at 3 searches per run (`TRIPAGENT_MAX_WEB_SEARCHES`). The registry now accepts server tools, which Anthropic runs, so they have no local handler.
  - Agent loop shows each web search in the CLI, passes back the container that search-result filtering runs in, and adds search fees ($10 per 1,000) to the cost estimate.
  - `record_finding` tool (`tools/record_finding.py`): the agent saves the options it recommends as validated `FlightOption`, `Stay` and `CarRental` objects (new models in `models.py`), returned on the research result for the week 3 planner.
  - Research prompt extended to stays, car rentals (searched only when `needs_car` is true) and recording findings; the answer now has Flights, Where to stay, Car rental and Good to know sections.
  - `research --save research.json` writes the findings to a file; the CLI warns when the agent records nothing.
  - Tests for both tools, the registry, the agent loop and the CLI (113 passing).
- **Corrections / notes:**
  1. Decided to build week 2 piece by piece instead of asking for all of it at once. The tasks depend on each other, and I wanted to test each piece before starting the next.
  2. Reviewed the SerpAPI documentation and did trial runs to design the best API request for the likely use cases. Worked out how return flights are fetched (a second call with the outbound flight's `departure_token`) and parked that as a stretch goal.
  3. Added the `extract` and `research` commands as standalone CLI steps, so each step can be tested on its own later and development runs cost less.
  4. Implemented, reviewed and tested the `web_search` tool, checking that the trip's interests are used in the search for stays and that car rental needs are inferred when the trip details don't state them.
  5. Verified the accuracy of the structured data from `record_finding` against the search results, checking for mistyped details and for skipped tool calls.

## Week 3 — Itinerary + end to end (Dec 18–24, started Dec 16)
- **Asked for:** the week 3 items from PLAN.md, one piece at a time: the planner first, then the renderer and `tripagent plan`, then fixes for problems found in live testing.
- **Got:**
  - Planner (`planner.py`, `prompts/planner.md`): one structured-output call that returns a validated `Itinerary`. Claude picks options by ID; code looks up the records, checks dates and room counts, removes links that weren't in the research, and does the cost maths.
  - Renderer (`render.py`): terminal view, `trip.md` and `trip.json`, with a separate folder per trip.
  - `tripagent plan`: runs every step from one sentence and reports the cost of each step.
  - 69 new tests (182 passing).
- **Corrections / notes:**
  1. Had the planner favor options with known prices when there's a budget. Then compared three versions of the research prompt on Opus before choosing one: stays with a price went from 0 of 3 to 3 of 3, at about the same cost ($0.60–$0.61 per run).
  2. Asked whether the fixes were overfitting to the one Lisbon test trip. Testing Tokyo, Denver and Cancun trips exposed four problems that Lisbon had hidden.
  3. Hotel costs assumed one room for any party. Chose to have research record room capacity, the planner pick the number of rooms, and code check it. Added a default for when capacity isn't listed: 2 adults per room, with young children sharing.
  4. Flight totals were too low on one trip. Triaging and reviewing SERP APIs docs helped trace it to false "no results" responses that were being cached for 24 hours. Empty results are now retried and never cached.
  5. Decided against fetching return flights, since the tool hands over a link for booking and the extra searches weren't worth it.
  6. "From" prices made trips look cheaper than they were, so those totals now say "at least".
  7. Car rental prices were not handling daily prices. So updates had to be made. Divided the task into 3 steps Researcher stores the daily price for a car rental now, planner calculated the number of days the car is going to be needed for, and lastly the code handles the math to keep costs minimized.
- **Stretch goal:** some foreign-currency hotel prices are dropped.
