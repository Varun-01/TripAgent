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
from rich.text import Text

from tripagent import __version__
from tripagent.agent import ResearchError, ResearchResult, Usage
from tripagent.agent import research as research_trip
from tripagent.clarify import clarify, rich_ask
from tripagent.config import Settings, load_settings
from tripagent.extractor import ExtractionError, apply_overrides, extract_trip
from tripagent.models import TripRequest
from tripagent.planner import PlanningError, plan_trip
from tripagent.render import (
    default_output_dir,
    existing_files,
    print_plan,
    save_plan,
    save_research,
)
from tripagent.tools.record_finding import TOOL_NAME as RECORD_FINDING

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


# Trip details accepted by both `extract` and `plan`.
TextArg = Annotated[str | None, typer.Argument(help="Free-text trip description.")]
FileOpt = Annotated[
    Path | None,
    typer.Option("--file", "-f", exists=True, dir_okay=False, help="Trip notes file."),
]
OriginOpt = Annotated[str | None, typer.Option(help="Departure city or airport.")]
DestinationOpt = Annotated[str | None, typer.Option(help="Destination city or region.")]
StartOpt = Annotated[str | None, typer.Option(help="Departure date, YYYY-MM-DD.")]
EndOpt = Annotated[str | None, typer.Option(help="Return date, YYYY-MM-DD.")]
AdultsOpt = Annotated[int | None, typer.Option(min=0, help="Number of adults.")]
ChildrenOpt = Annotated[
    str | None, typer.Option(help="Children's ages, comma-separated, e.g. 5,9.")
]
KidFriendlyOpt = Annotated[bool, typer.Option("--kid-friendly", help="Plan for kids.")]
AdultsOnlyOpt = Annotated[bool, typer.Option("--adults-only", help="Adults-only trip.")]
DietOpt = Annotated[list[str] | None, typer.Option(help="Dietary restriction; repeat for several.")]
BudgetOpt = Annotated[int | None, typer.Option(min=0, help="Total budget in USD.")]
CarOpt = Annotated[bool | None, typer.Option("--car/--no-car", help="Rental car wanted or not.")]
AskOpt = Annotated[bool, typer.Option("--ask/--no-ask", help="Ask for missing required details.")]


def _read_request(
    settings: Settings,
    *,
    text: str | None,
    file: Path | None,
    origin: str | None,
    destination: str | None,
    start: str | None,
    end: str | None,
    adults: int | None,
    children: str | None,
    kid_friendly: bool,
    adults_only: bool,
    diet: list[str] | None,
    budget: int | None,
    car: bool | None,
    ask: bool,
) -> tuple[TripRequest, Usage]:
    """Steps 1 and 2: extract, apply flags, ask for gaps. May still be incomplete."""
    if kid_friendly and adults_only:
        raise typer.BadParameter("choose at most one of --kid-friendly and --adults-only")
    try:
        start_date = date.fromisoformat(start) if start else None
        end_date = date.fromisoformat(end) if end else None
    except ValueError as exc:
        raise typer.BadParameter(f"dates must be YYYY-MM-DD ({exc})") from None
    child_ages = _parse_ages(children)

    parts = [file.read_text(encoding="utf-8")] if file else []
    if text:
        parts.append(text)
    description = "\n\n".join(part.strip() for part in parts if part.strip())

    request, usage = TripRequest(), Usage()
    if description:
        with err.status(f"Extracting trip details with {settings.model}…"):
            request, usage = _run_extraction(description, settings)

    try:
        request = apply_overrides(
            request,
            origin=origin,
            destination=destination,
            start_date=start_date,
            end_date=end_date,
            adults=adults,
            child_ages=child_ages,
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
    return request, usage


@app.command()
def extract(
    text: TextArg = None,
    file: FileOpt = None,
    origin: OriginOpt = None,
    destination: DestinationOpt = None,
    start: StartOpt = None,
    end: EndOpt = None,
    adults: AdultsOpt = None,
    children: ChildrenOpt = None,
    kid_friendly: KidFriendlyOpt = False,
    adults_only: AdultsOnlyOpt = False,
    diet: DietOpt = None,
    budget: BudgetOpt = None,
    car: CarOpt = None,
    ask: AskOpt = True,
) -> None:
    """Extract a structured trip request from text, a notes file and/or flags.

    Flags override anything found in the text. Prints the request as JSON.
    """
    request, _ = _read_request(
        load_settings(),
        text=text,
        file=file,
        origin=origin,
        destination=destination,
        start=start,
        end=end,
        adults=adults,
        children=children,
        kid_friendly=kid_friendly,
        adults_only=adults_only,
        diet=diet,
        budget=budget,
        car=car,
        ask=ask,
    )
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


def _run_extraction(description: str, settings: Settings) -> tuple[TripRequest, Usage]:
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
    usage = Usage()
    usage.add(result.model, result)  # an Extraction carries the same token fields
    return result.request, usage


def _run_research(request: TripRequest, settings: Settings) -> ResearchResult:
    def show_call(name: str, tool_input: dict) -> None:
        args = ", ".join(f"{k}={v}" for k, v in tool_input.items())
        # Findings are long; the counts are printed at the end instead.
        err.print(Text(f"→ {name}({'…' if name == RECORD_FINDING else args})", style="dim"))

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
    return result


def _report_findings(result: ResearchResult) -> None:
    f = result.findings
    if f.is_empty:
        err.print("[yellow]The agent recorded no structured findings.[/yellow]")
    else:
        err.print(
            f"[dim]Recorded {len(f.flights)} flights, {len(f.stays)} stays, "
            f"{len(f.car_rentals)} car rentals.[/dim]"
        )


def _cost(usage: Usage) -> str:
    if not usage.cost_complete:
        return "unknown (model not in price table)"
    return f"${usage.cost_usd:.4f}"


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

    result = _run_research(request, load_settings())
    console.print(Markdown(result.text or "_No answer returned._"))

    _report_findings(result)
    if save:
        save.write_text(result.findings.model_dump_json(indent=2), encoding="utf-8")
        err.print(f"[dim]Saved findings to {save}[/dim]")

    u = result.usage
    err.print(
        f"[dim]{result.iterations} turns, {len(result.tool_calls)} tool calls, "
        f"{u.web_search_requests} web searches · "
        f"{u.input_tokens:,} input / {u.output_tokens:,} output tokens "
        f"(cache: {u.cache_read_tokens:,} read, {u.cache_write_tokens:,} written) · "
        f"est. cost {_cost(u)}[/dim]"
    )


@app.command()
def plan(
    text: TextArg = None,
    file: FileOpt = None,
    origin: OriginOpt = None,
    destination: DestinationOpt = None,
    start: StartOpt = None,
    end: EndOpt = None,
    adults: AdultsOpt = None,
    children: ChildrenOpt = None,
    kid_friendly: KidFriendlyOpt = False,
    adults_only: AdultsOnlyOpt = False,
    diet: DietOpt = None,
    budget: BudgetOpt = None,
    car: CarOpt = None,
    ask: AskOpt = True,
    out: Annotated[
        Path | None,
        typer.Option(
            file_okay=False,
            help="Folder for trip.md and trip.json. Default: trips/<destination>-<start date>.",
        ),
    ] = None,
) -> None:
    """Research and plan a full trip, from a description to a saved itinerary.

    Takes the same details as `extract`. Saves trip.md and trip.json.
    """
    # Checked first, so a run that cannot be saved costs nothing.
    if out and (existing := existing_files(out)):
        err.print(
            f"[red]Not overwriting[/red] {', '.join(map(str, existing))}. "
            "Choose another --out folder."
        )
        raise typer.Exit(code=2)

    settings = load_settings()
    request, extract_usage = _read_request(
        settings,
        text=text,
        file=file,
        origin=origin,
        destination=destination,
        start=start,
        end=end,
        adults=adults,
        children=children,
        kid_friendly=kid_friendly,
        adults_only=adults_only,
        diet=diet,
        budget=budget,
        car=car,
        ask=ask,
    )
    if not request.is_complete:  # _read_request has already said what is missing
        raise typer.Exit(code=2)

    folder = out or default_output_dir(request)
    folder.mkdir(parents=True, exist_ok=True)

    researched = _run_research(request, settings)
    _report_findings(researched)
    findings, notes = researched.findings, researched.text
    research_path = save_research(folder, request, findings, notes)

    try:
        with _api_errors(), err.status(f"Writing the itinerary with {settings.model}…"):
            result = plan_trip(request, findings, research_notes=notes, settings=settings)
    except (PlanningError, typer.Exit) as exc:
        if isinstance(exc, PlanningError):
            err.print(Text(f"Planning failed: {exc}", style="red"))
        err.print(f"[yellow]The research is saved in {research_path}[/yellow]")
        raise typer.Exit(code=1) from None

    md_path, json_path = save_plan(folder, request, findings, notes, result)
    print_plan(console, request, result)

    if result.removed_links:
        err.print(
            f"[yellow]Removed {len(result.removed_links)} link(s) that were not in the "
            "research.[/yellow]"
        )
    err.print(f"Saved {md_path} and {json_path}")

    total = Usage()
    for step in (extract_usage, researched.usage, result.usage):
        total.merge(step)
    err.print(
        f"[dim]{total.input_tokens:,} input / {total.output_tokens:,} output tokens, "
        f"{total.web_search_requests} web searches · est. cost {_cost(total)} "
        f"(extract {_cost(extract_usage)}, research {_cost(researched.usage)}, "
        f"plan {_cost(result.usage)})[/dim]"
    )


if __name__ == "__main__":
    app()
