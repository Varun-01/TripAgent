"""Run the extraction eval against the real Claude API and report per-field accuracy.

    uv run python evals/run_extraction_eval.py
    uv run python evals/run_extraction_eval.py --model claude-haiku-5-5
    uv run python evals/run_extraction_eval.py --case tokyo-next-month --show-all
    uv run python evals/run_extraction_eval.py --save evals/results/opus.json

This makes one API call per case (15 by default) and costs real money.
"""

from __future__ import annotations

import argparse
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from pathlib import Path

import anthropic
import yaml
from rich.console import Console
from rich.table import Table
from scoring import SCORED_FIELDS, score_case

from tripagent.config import load_settings
from tripagent.extractor import Extraction, ExtractionError, extract_trip

CASES_PATH = Path(__file__).with_name("extraction_cases_v3.yaml")
console = Console()


def load_cases(path: Path = CASES_PATH) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_case(case: dict, client: anthropic.Anthropic, settings) -> dict:
    try:
        result: Extraction = extract_trip(
            case["input"],
            client=client,
            settings=settings,
            today=date.fromisoformat(case["today"]),
        )
    except (ExtractionError, anthropic.APIError) as exc:
        scores = dict.fromkeys(case["expected"], False)
        return {"id": case["id"], "error": str(exc), "scores": scores}
    return {
        "id": case["id"],
        "scores": score_case(case["expected"], result.request),
        "actual": result.request.model_dump(mode="json"),
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
    }


def report(cases: list[dict], results: list[dict], model: str, show_all: bool) -> None:
    expected_by_id = {case["id"]: case["expected"] for case in cases}

    table = Table(title=f"Extraction accuracy — {model}")
    table.add_column("field")
    table.add_column("correct", justify="right")
    table.add_column("accuracy", justify="right")
    total_right = total_scored = 0
    for field in SCORED_FIELDS:
        marks = [r["scores"][field] for r in results if field in r["scores"]]
        if not marks:
            continue
        right = sum(marks)
        total_right += right
        total_scored += len(marks)
        table.add_row(field, f"{right}/{len(marks)}", f"{right / len(marks):.0%}")
    table.add_section()
    overall = total_right / total_scored if total_scored else 0.0
    table.add_row("[bold]all fields[/bold]", f"{total_right}/{total_scored}", f"{overall:.0%}")
    console.print(table)

    perfect = sum(all(r["scores"].values()) for r in results)
    tokens_in = sum(r.get("input_tokens", 0) for r in results)
    tokens_out = sum(r.get("output_tokens", 0) for r in results)
    console.print(f"Cases fully correct: {perfect}/{len(results)}")
    console.print(f"Tokens: {tokens_in:,} input / {tokens_out:,} output\n")

    for r in results:
        wrong = [field for field, ok in r["scores"].items() if not ok]
        if not wrong and not show_all:
            continue
        status = "[green]PASS[/green]" if not wrong else "[red]FAIL[/red]"
        console.print(f"{status} [bold]{r['id']}[/bold]")
        if "error" in r:
            console.print(f"  error: {r['error']}")
            continue
        for field in wrong:
            console.print(f"  {field}: expected {expected_by_id[r['id']][field]!r}")
            console.print(f"  {' ' * len(field)}  got      {r['actual'][field]!r}")
        if r["actual"].get("notes") and (wrong or show_all):
            console.print(f"  [dim]notes: {r['actual']['notes']}[/dim]")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--model", help="Override TRIPAGENT_MODEL for this run.")
    parser.add_argument("--case", action="append", help="Run only this case id (repeatable).")
    parser.add_argument("--workers", type=int, default=4, help="Parallel requests (default 4).")
    parser.add_argument("--show-all", action="store_true", help="Print passing cases too.")
    parser.add_argument("--save", type=Path, help="Write per-case results to this JSON file.")
    args = parser.parse_args()

    settings = load_settings()
    if args.model:
        settings = replace(settings, model=args.model)

    cases = load_cases()
    if args.case:
        cases = [case for case in cases if case["id"] in set(args.case)]
        if not cases:
            console.print(f"[red]No cases match {args.case}[/red]")
            return 2

    client = anthropic.Anthropic()
    with (
        console.status(f"Running {len(cases)} cases on {settings.model}…"),
        ThreadPoolExecutor(max_workers=args.workers) as pool,
    ):
        results = list(pool.map(lambda case: run_case(case, client, settings), cases))

    report(cases, results, settings.model, args.show_all)

    if args.save:
        args.save.parent.mkdir(parents=True, exist_ok=True)
        args.save.write_text(json.dumps({"model": settings.model, "results": results}, indent=2))
        console.print(f"Saved results to {args.save}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
