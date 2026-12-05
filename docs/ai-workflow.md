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
