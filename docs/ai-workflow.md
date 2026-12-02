# Building TripAgent with AI tools

A weekly log of how Claude Code was used: what was asked, what came out, what had to be corrected.

## Week 0 — Setup (Dec 1–3)
- **Asked for:** project scaffold (package layout, Typer CLI, ruff, pytest, CLAUDE.md, .env handling).
- **Got:** working `tripagent` CLI with placeholder `extract` / `plan` commands, a `config` command that reports keys without printing them, and 3 tests.
- **Corrections / notes:** Completed the base scaffolding for the project and got the libraries downloaded for the local project runs. Triaged a few issues with mac specific setup caused due to icloud syncs causing module errors with uv. Ended with a working week 0 base prototype that runs on the CLI. When debugging with claude it is always better to ask for triaging steps rather than to paste errors and ask claude to fix it. Saves quite a lot of time.
