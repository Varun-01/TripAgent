# Evals

Evals call the real Claude API and are run by hand, never in CI.

## Extraction

Two case files:
- `extraction_cases_v1-2.yaml`: 20 cases, the development set used to write prompt v2.
- `extraction_cases_v3.yaml`: 15 newer cases, written without looking at model output. These are what the script runs now (`CASES_PATH` in `run_extraction_eval.py`).

Each case has an `id`, `tags`, a fixed `today` date (so relative dates like "next month" have one right answer), the `input` text, and an `expected` dict listing only the fields that case tests.

```bash
uv run python evals/run_extraction_eval.py                    # all cases, TRIPAGENT_MODEL
uv run python evals/run_extraction_eval.py --model claude-haiku-5-5
uv run python evals/run_extraction_eval.py --case tokyo-next-month --show-all
uv run python evals/run_extraction_eval.py --save evals/results/2026-12-05-opus.json
```

It prints accuracy per field, the share of fully correct cases, token totals, and each wrong field with expected vs. actual. Matching rules are documented at the top of `scoring.py` (unit-tested in `tests/test_eval_scoring.py`).

Write dates as quoted strings (`"2027-03-12"`) so YAML doesn't turn them into date objects (a test checks this). Use `input: |-` for multi-line notes-style inputs.

Expected-value syntax:
- `origin` / `destination` may be a list of acceptable alternatives: `["SFO", "San Francisco"]`.
- A `diet_restrictions` / `interests` item may use `|` for alternatives: `"no pork|pork free"`.
- `budget_usd` may be an inclusive range, `{min: 6000, max: 7000}`. Either bound can be left out, and a range can be one of the alternatives in a list.
- `travelers: []` means the party isn't stated. Don't use `null`.

In the v3 cases, `notes` is not scored. What a case's notes should mention is written as a comment, `# notes (not scored) should mention: ...`, because the exact wording of free-text notes can't be pinned down. A detail that must be checked belongs in a structured field.

### Results log

Rows can only be compared with other rows on the same case set. Saved runs are in `results/`.

| Date | Prompt | Cases | Model | All fields | Cases fully correct | Cost per case |
|---|---|---|---|---|---|---|
| 2026-12-04 | baseline | v2 (20) | claude-opus-5-5 | 143/148 (96.6%) | 17/20 | $0.0156 |
| 2026-12-04 | baseline | v2 (20) | claude-haiku-5-5 | 141/148 (95.3%) | 16/20 | $0.0005 |
| 2026-12-04 | v2 | v2 (20) | claude-opus-5-5 | 148/148 (100%) | 20/20 | $0.0160 |
| 2026-12-04 | v2 | v2 (20) | claude-haiku-5-5 | 148/148 (100%) | 20/20 | $0.0005 |
| 2026-12-04 | v3 | v3 (15) | claude-opus-5-5 | 117/119 (98.3%) | 13/15 | $0.0173 |
| 2026-12-04 | v3 | v3 (15) | claude-haiku-5-5 | 114/119 (95.8%) | 11/15 | $0.0005 |

Cost is estimated from token counts at list prices ($4 / $20 per million input / output tokens for Opus 5.5, $0.10 / $0.50 for Haiku 5.5). Each row is a single run.

**Baseline failures**

| Case | Opus 5.5 | Haiku 5.5 | Cause |
|---|---|---|---|
| disney-ambiguous-party | end_date, travelers | start_date, end_date, travelers | No rule for a break with a date that pins it down ("spring break, the week of March 15") or for "the kids" |
| nashville-vague-group | start_date, travelers | travelers | No rule for when a weekend starts or for "a few friends" |
| san-diego-two-budgets | budget_usd | budget_usd | No rule for a budget that is stated twice |
| costa-rica-rambling | — | trip_style, budget_usd | Treated "no kids" as adults-only; left a hedged amount ("probably under $4,000") null |

**v2 prompt changes** (`src/tripagent/prompts/extractor.md`)
- A detail stated twice: the last value wins, and the earlier one goes in `notes`.
- A weekend is Friday–Sunday. "The week of X" ends 6 days after X.
- A school break means null dates, unless a specific date pins it down.
- A vague party ("a few friends", "the kids") is recorded as the smallest party that fits, with a note saying it is a minimum. An age range is not an age.
- "No kids" is not a request for adults-only.
- A hedged budget amount still counts. Null only when no amount is given.

**Caveat:** the v2 rules were written after looking at these exact failures, so 100% shows the rules work on these cases, not on new inputs. The held-out set is `extraction_cases_v3.yaml` (results below).

Before these 20 cases there was a first set of 15 easier cases, on which the first prompt scored 100%. That set was replaced because it was too easy to show any differences.

#### v3 cases

The v3 prompt was finished before the v3 cases were first run, and it was not tuned to their results, so these numbers are a held-out result. After the cases were written, the case file was corrected only for wrong field names and for expected values the scorer couldn't read. No expected answer was changed to match model output.

The prompt has had small edits since this run (rules for common cases) that haven't been evaluated yet. These numbers are for the prompt as it was at the time of the run.

**Per-field accuracy, prompt v3** (`results/v3-opus.json`, `results/v3-haiku.json`)

| Field | Opus 5.5 | Haiku 5.5 |
|---|---|---|
| origin | 15/15 | 15/15 |
| destination | 15/15 | 15/15 |
| start_date | 15/15 | 15/15 |
| end_date | 15/15 | 13/15 |
| travelers | 15/15 | 14/15 |
| trip_style | 13/15 | 14/15 |
| diet_restrictions | 15/15 | 15/15 |
| budget_usd | 14/14 | 13/14 |
| **All fields** | **117/119 (98.3%)** | **114/119 (95.8%)** |

Tokens: 42,307 input for each model; 4,541 output for Opus 5.5 and 7,472 for Haiku 5.5.

**v3 failures**

| Case | Opus 5.5 | Haiku 5.5 | Cause |
|---|---|---|---|
| edge-messy-casual-multicity | trip_style | trip_style | Set `adults_only` because a boyfriend is mentioned, even though his mother is coming too |
| vague-sending-parents-rome | trip_style | — | Set `adults_only` for a couple's anniversary trip |
| inferred-bali-newlyweds | — | end_date | Counted "2 weeks" from Feb 14 as ending Feb 27, not Feb 28 |
| inferred-mlk-montreal-celiac | — | end_date | Ended on Sunday Jan 17, leaving out MLK Day (Monday Jan 18). It flagged this in notes |
| inferred-per-person-budget-iceland | — | travelers, budget_usd | Read "3 friends" as the speaker plus 3 others: 4 travelers and $4,800, not 3 and $3,600 |

Both `trip_style` failures look like the model applying the v3 prompt rule (a mentioned partner means `adults_only`) to trips the case expects to be `any`: a couple travelling with a parent, and an older couple's anniversary.

