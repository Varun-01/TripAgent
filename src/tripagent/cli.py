"""Command-line entry point for TripAgent."""

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Annotated

import anthropic
import typer
from pydantic import ValidationError
from rich.console import Console
from rich.markdown import Markdown

from tripagent import __version__
from tripagent.agent import ResearchError
from tripagent.agent import research as research_trip
from tripagent.clarify import clarify, rich_ask
from tripagent.config import load_settings
from tripagent.extractor import ExtractionError, apply_overrides, extract_trip
from tripagent.models import TripRequest

app = typer.Typer(
    help="TripAgent: turn messy trip details into a researched itinerary.",
    no_args_is_help=True,
)
# Results go to stdout so they can be piped or redirected (`> trip.json`);
# status messages and questions go to stderr.
console = Console()
err = Console(stderr=True)


@app.command()
def version() -> None:
    """Show the TripAgent version."""
    console.print(f"tripagent {__version__}")


@app.command()
def config() -> None:
    """Show which settings are loaded (keys are never printed)."""
    settings = load_settings()
    console.print(f"model:                {settings.model}")
    console.print(f"max agent iterations: {settings.max_agent_iterations}")
    console.print(f"ANTHROPIC_API_KEY:    {'set' if settings.anthropic_api_key else 'missing'}")
    console.print(f"SERPAPI_KEY:          {'set' if settings.serpapi_key else 'missing'}")


def _parse_ages(value: str | None) -> list[int] | None:
    if value is None:
        return None
    try:
        return [int(part) for part in value.split(",") if part.strip()]
    except ValueError:
        raise typer.BadParameter("use comma-separated whole numbers, e.g. 5,9") from None


@app.command()
def extract(
    text: Annotated[str | None, typer.Argument(help="Free-text trip description.")] = None,
    file: Annotated[
        Path | None,
        typer.Option("--file", "-f", exists=True, dir_okay=False, help="Trip notes file."),
    ] = None,
    origin: Annotated[str | None, typer.Option(help="Departure city or airport.")] = None,
    destination: Annotated[str | None, typer.Option(help="Destination city or region.")] = None,
    start: Annotated[str | None, typer.Option(help="Departure date, YYYY-MM-DD.")] = None,
    end: Annotated[str | None, typer.Option(help="Return date, YYYY-MM-DD.")] = None,
    adults: Annotated[int | None, typer.Option(min=0, help="Number of adults.")] = None,
    children: Annotated[
        str | None, typer.Option(help="Children's ages, comma-separated, e.g. 5,9.")
    ] = None,
    kid_friendly: Annotated[bool, typer.Option("--kid-friendly", help="Plan for kids.")] = False,
    adults_only: Annotated[bool, typer.Option("--adults-only", help="Adults-only trip.")] = False,
    diet: Annotated[
        list[str] | None, typer.Option(help="Dietary restriction; repeat for several.")
    ] = None,
    budget: Annotated[int | None, typer.Option(min=0, help="Total budget in USD.")] = None,
    car: Annotated[
        bool | None, typer.Option("--car/--no-car", help="Rental car wanted or not.")
    ] = None,
    ask: Annotated[
        bool, typer.Option("--ask/--no-ask", help="Ask for missing required details.")
    ] = True,
) -> None:
    """Extract a structured trip request from text, a notes file and/or flags.

    Flags override anything found in the text. Prints the request as JSON.
    """
    if kid_friendly and adults_only:
        raise typer.BadParameter("choose at most one of --kid-friendly and --adults-only")
    try:
        start_date = date.fromisoformat(start) if start else None
        end_date = date.fromisoformat(end) if end else None
    except ValueError as exc:
        raise typer.BadParameter(f"dates must be YYYY-MM-DD ({exc})") from None

    parts = [file.read_text(encoding="utf-8")] if file else []
    if text:
        parts.append(text)
    description = "\n\n".join(part.strip() for part in parts if part.strip())

    settings = load_settings()
    request = TripRequest()
    if description:
        with err.status(f"Extracting trip details with {settings.model}…"):
            request = _run_extraction(description, settings)

    try:
        request = apply_overrides(
            request,
            origin=origin,
            destination=destination,
            start_date=start_date,
            end_date=end_date,
            adults=adults,
            child_ages=_parse_ages(children),
            trip_style="kid_friendly" if kid_friendly else "adults_only" if adults_only else None,
            diet=diet,
            budget_usd=budget,
            needs_car=car,
        )
    except ValidationError as exc:
        err.print(f"[red]Those flags conflict with the trip details:[/red] {exc}")
        raise typer.Exit(code=2) from None

    missing = request.missing_required_fields()
    if missing and ask and sys.stdin.isatty():
        err.print(f"[yellow]A few details are missing:[/yellow] {', '.join(missing)}")
        try:
            request = clarify(request, rich_ask(err))
        except ValueError as exc:
            err.print(f"[red]{exc}[/red]")
            raise typer.Exit(code=1) from None
    elif missing:
        err.print(f"[yellow]Still missing:[/yellow] {', '.join(missing)}")

    console.print_json(request.model_dump_json())


@contextmanager
def _api_errors() -> Iterator[None]:
    """Turn Claude API failures into a readable message and exit code 1."""
    try:
        yield
    except anthropic.AuthenticationError:
        err.print(
            "[red]Authentication failed.[/red] Run `ant auth login`, "
            "or set ANTHROPIC_API_KEY in .env."
        )
        raise typer.Exit(code=1) from None
    except anthropic.RateLimitError:
        err.print("[red]Rate limited by the API, even after retries. Try again shortly.[/red]")
        raise typer.Exit(code=1) from None
    except anthropic.APIStatusError as exc:
        err.print(f"[red]API error {exc.status_code}:[/red] {exc.message}")
        raise typer.Exit(code=1) from None
    except anthropic.APIConnectionError:
        err.print("[red]Could not reach the Claude API. Check your connection.[/red]")
        raise typer.Exit(code=1) from None


def _run_extraction(description: str, settings) -> TripRequest:
    try:
        with _api_errors():
            result = extract_trip(description, settings=settings)
    except ExtractionError as exc:
        err.print(f"[red]Extraction failed:[/red] {exc}")
        raise typer.Exit(code=1) from None
    err.print(
        f"[dim]{result.model}: {result.input_tokens} input / "
        f"{result.output_tokens} output tokens[/dim]"
    )
    return result.request


@app.command()
def research(
    trip_file: Annotated[
        Path,
        typer.Argument(exists=True, dir_okay=False, help="Trip request JSON from `extract`."),
    ],
    save: Annotated[
        Path | None,
        typer.Option(help="Write the recorded flights, stays and car rentals to this JSON file."),
    ] = None,
) -> None:
    """Research flights, stays and car rentals for a saved trip request.

    Create the file with: tripagent extract "..." > trip.json
    """
    try:
        request = TripRequest.model_validate_json(trip_file.read_text(encoding="utf-8"))
    except ValidationError as exc:
        err.print(f"[red]{trip_file} is not a valid trip request:[/red] {exc}")
        raise typer.Exit(code=2) from None
    if missing := request.missing_required_fields():
        err.print(f"[red]The trip request is missing:[/red] {', '.join(missing)}")
        raise typer.Exit(code=2)

    settings = load_settings()

    def show_call(name: str, tool_input: dict) -> None:
        args = ", ".join(f"{k}={v}" for k, v in tool_input.items())
        err.print(f"[dim]→ {name}({args})[/dim]")

    try:
        with _api_errors(), err.status(f"Researching with {settings.model}…"):
            result = research_trip(request, settings=settings, on_tool_call=show_call)
    except ResearchError as exc:
        err.print(f"[red]Research failed:[/red] {exc}")
        raise typer.Exit(code=1) from None

    if result.hit_iteration_cap:
        err.print(
            f"[yellow]Stopped after {result.iterations} turns (TRIPAGENT_MAX_ITERATIONS); "
            "results may be incomplete.[/yellow]"
        )
    console.print(Markdown(result.text or "_No answer returned._"))

    f = result.findings
    if f.is_empty:
        err.print("[yellow]The agent recorded no structured findings.[/yellow]")
    else:
        err.print(
            f"[dim]Recorded {len(f.flights)} flights, {len(f.stays)} stays, "
            f"{len(f.car_rentals)} car rentals.[/dim]"
        )
    if save:
        save.write_text(f.model_dump_json(indent=2), encoding="utf-8")
        err.print(f"[dim]Saved findings to {save}[/dim]")

    u = result.usage
    cost = f"${u.cost_usd:.4f}" if u.cost_complete else "unknown (model not in price table)"
    err.print(
        f"[dim]{result.iterations} turns, {len(result.tool_calls)} tool calls, "
        f"{u.web_search_requests} web searches · "
        f"{u.input_tokens:,} input / {u.output_tokens:,} output tokens "
        f"(cache: {u.cache_read_tokens:,} read, {u.cache_write_tokens:,} written) · "
        f"est. cost {cost}[/dim]"
    )


@app.command()
def plan(text: str = typer.Argument(..., help="Free-text trip description.")) -> None:
    """Research and plan a full trip. (Weeks 2–3)"""
    console.print("[yellow]Not implemented yet — coming in Weeks 2–3.[/yellow]")
    raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
