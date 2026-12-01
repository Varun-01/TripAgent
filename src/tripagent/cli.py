"""Command-line entry point for TripAgent."""

import typer
from rich.console import Console

from tripagent import __version__
from tripagent.config import load_settings

app = typer.Typer(
    help="TripAgent: turn messy trip details into a researched itinerary.",
    no_args_is_help=True,
)
console = Console()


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


@app.command()
def extract(text: str = typer.Argument(..., help="Free-text trip description.")) -> None:
    """Extract a structured trip request from text. (Week 1)"""
    console.print("[yellow]Not implemented yet — coming in Week 1.[/yellow]")
    raise typer.Exit(code=1)


@app.command()
def plan(text: str = typer.Argument(..., help="Free-text trip description.")) -> None:
    """Research and plan a full trip. (Weeks 2–3)"""
    console.print("[yellow]Not implemented yet — coming in Weeks 2–3.[/yellow]")
    raise typer.Exit(code=1)


if __name__ == "__main__":
    app()
