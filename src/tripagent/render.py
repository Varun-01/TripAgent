"""Step 5: show a finished plan in the terminal and save it as `trip.md` and `trip.json`.

No LLM here. The terminal view and the Markdown file share the helpers that word
flights, stays and costs, so the two cannot disagree. Text from Claude or the web is
never parsed as Rich markup, and only http(s) links are rendered.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from pathlib import Path

from pydantic import BaseModel, Field
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from tripagent.models import (
    CarRental,
    DayPart,
    Findings,
    FlightOption,
    Itinerary,
    ItineraryDay,
    Stay,
    TripRequest,
)
from tripagent.planner import (
    ADULTS_PER_ROOM,
    SHARING_CHILD_UNDER_AGE,
    SHARING_CHILDREN_PER_ROOM,
    CostEstimate,
    PlanResult,
)

MARKDOWN_FILE = "trip.md"
JSON_FILE = "trip.json"


class TripFile(BaseModel):
    """Contents of `trip.json`. Saved once after research, with no itinerary yet, so a
    failed planning step does not lose the research; then again with the full plan."""

    request: TripRequest
    itinerary: Itinerary | None = None
    flight: FlightOption | None = None
    stay: Stay | None = None
    car_rental: CarRental | None = None
    cost: CostEstimate | None = None
    findings: Findings = Field(default_factory=Findings)
    research_notes: str = ""


# --- Wording shared by both views --------------------------------------------


def _day(value: date) -> str:
    return f"{value:%a}, {value:%b} {value.day}"


def _time(value: str) -> str:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value
    return f"{_day(moment.date())} {moment:%H:%M}"


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _trip_line(request: TripRequest) -> str:
    kinds = [traveler.type for traveler in request.travelers]
    plurals = {"adult": "adults", "child": "children", "infant": "infants"}
    party = [
        f"{kinds.count(kind)} {kind if kinds.count(kind) == 1 else plural}"
        for kind, plural in plurals.items()
        if kind in kinds
    ]
    parts = [
        f"{request.origin} to {request.destination}",
        f"{_day(request.start_date)} to {_day(request.end_date)}, {request.end_date.year}",
        ", ".join(party),
        *request.diet_restrictions,
    ]
    return " · ".join(parts)


def _flight_details(flight: FlightOption) -> str:
    stops = "nonstop" if flight.stops == 0 else _count(flight.stops, "stop")
    if flight.layover_airports:
        stops += f" ({', '.join(flight.layover_airports)})"
    hours, minutes = divmod(flight.duration_minutes, 60)
    return (
        f"outbound {flight.departure_airport} {_time(flight.departure_time)} → "
        f"{flight.arrival_airport} {_time(flight.arrival_time)}, {hours}h {minutes:02d}m, {stops}"
    )


def _bookings(plan: PlanResult) -> list[tuple[str, str, str, str | None]]:
    """(kind, name, details, url) for each chosen option."""
    rows: list[tuple[str, str, str, str | None]] = []
    if flight := plan.flight:
        name = f"{', '.join(flight.airlines)} {' / '.join(flight.flight_numbers)}"
        rows.append(("Flight", name, _flight_details(flight), flight.booking_url))
    if stay := plan.stay:
        details = f"{stay.area}. {stay.why_it_fits}"
        if stay.price_note:
            details += f" Price: {stay.price_note}"
        rows.append(("Stay", stay.name, details, stay.url))
    if car := plan.car_rental:
        details = ", ".join(part for part in (car.car_class, car.pickup_location) if part)
        for extra in (car.price_note, car.notes):
            if extra:
                details += f". {extra}"
        rows.append(("Car", car.company, details, car.url))
    return rows


def _usd(amount: int | None) -> str:
    return "no price found" if amount is None else f"${amount:,}"


def _part_usd(cost: CostEstimate, part: str, amount: int | None) -> str:
    return f"at least {_usd(amount)}" if part in cost.starting_prices else _usd(amount)


def _cost_rows(plan: PlanResult) -> list[tuple[str, str]]:
    cost = plan.cost
    one_way = plan.flight and plan.flight.trip_type == "one_way"
    covers = "outbound only, return not included" if one_way else "round trip"
    rows = [(f"Flights ({covers}, whole party)", _usd(cost.flights))]
    stay_label = "Stay ("
    if plan.stay:
        unit = "apartment" if plan.stay.kind == "apartment" else "room"
        stay_label += f"{_count(cost.rooms, unit)}, "
    stay_label += _count(cost.nights, "night")
    if plan.stay and plan.stay.nightly_price_usd is not None:
        word = "from" if plan.stay.is_starting_price else "at about"
        stay_label += f" {word} ${plan.stay.nightly_price_usd:,}"
        stay_label += " each" if cost.rooms > 1 else ""
    rows.append((stay_label + ")", _part_usd(cost, "stay", cost.stay)))
    if plan.car_rental or "car rental" in cost.unpriced:
        car_label = "Car rental"
        if car := plan.car_rental:
            car_label += f" ({_count(cost.car_days, 'day')}"
            if car.daily_price_usd is not None:
                word = "from" if car.is_starting_price else "at about"
                car_label += f" {word} ${car.daily_price_usd:,} a day, before taxes and fees"
            car_label += ")"
        rows.append((car_label, _part_usd(cost, "car rental", cost.car_rental)))
    rows.append(("Food, tickets and local transport (rough estimate)", _usd(cost.daily_spend)))
    rows.append(("Total", f"{'at least' if cost.is_minimum else 'about'} ${cost.total:,}"))
    return rows


def _rooms_line(plan: PlanResult) -> str | None:
    """Say so when the number of rooms rests on our default, not on the listing."""
    if not plan.stay or plan.stay.sleeps:
        return None
    return (
        "The listing does not say how many people a room sleeps. This assumes at most "
        f"{ADULTS_PER_ROOM} adults per room, with up to {SHARING_CHILDREN_PER_ROOM} children "
        f"under {SHARING_CHILD_UNDER_AGE} sharing. Check the hotel's policy."
    )


def _budget_line(request: TripRequest, cost: CostEstimate) -> str | None:
    if request.budget_usd is None:
        return None
    left = request.budget_usd - cost.total
    budget = f"${request.budget_usd:,} budget"
    if left < 0:
        return f"Over your {budget} by {'at least' if cost.is_minimum else 'about'} ${-left:,}."
    if cost.is_minimum:
        gaps = []
        if cost.unpriced:
            gaps.append(f"no price was found for: {', '.join(cost.unpriced)}")
        if cost.starting_prices:
            gaps.append(f"only a starting price was found for: {', '.join(cost.starting_prices)}")
        return f"May not fit your {budget}: known costs leave ${left:,}, but {' and '.join(gaps)}."
    return f"Within your {budget}, with about ${left:,} to spare."


def _parts(day: ItineraryDay) -> list[tuple[str, DayPart]]:
    """Parts of the day that have something planned."""
    named = [("Morning", day.morning), ("Afternoon", day.afternoon), ("Evening", day.evening)]
    return [(name, part) for name, part in named if part.activities or part.meal]


def _safe_url(url: str | None) -> str | None:
    if not url or not url.startswith(("https://", "http://")):
        return None
    # Characters that would end a Markdown `<url>` early.
    return re.sub(r"[\s<>]", lambda match: f"%{ord(match[0]):02X}", url)


# --- Markdown ----------------------------------------------------------------


def _md(text: str) -> str:
    """Keep text on one line and stop it being read as a link, HTML or emphasis."""
    return re.sub(r"([\\`*_\[\]<>])", r"\\\1", " ".join(text.split()))


def _md_link(label: str, url: str | None) -> str:
    safe = _safe_url(url)
    return f"[{_md(label)}](<{safe}>)" if safe else _md(label)


def to_markdown(request: TripRequest, plan: PlanResult) -> str:
    trip = plan.itinerary
    lines = [f"# {_md(trip.title)}", "", _md(_trip_line(request)), "", _md(trip.summary), ""]

    if bookings := _bookings(plan):
        lines += ["## Flights and stay", ""]
        lines += [
            f"- **{kind}: {_md_link(name, url)}** — {_md(details)}"
            for kind, name, details, url in bookings
        ]
        lines += ["", _md(trip.choice_reason), ""]

    lines += ["## Day by day", ""]
    for number, day in enumerate(trip.days, start=1):
        lines += [f"### Day {number}: {_day(day.date)} — {_md(day.title)}", ""]
        parts = _parts(day)
        if not parts:
            lines += ["Nothing planned.", ""]
            continue
        for name, part in parts:
            lines.append(f"**{name}**")
            lines.append("")
            for item in part.activities:
                lines.append(f"- {_md_link(item.name, item.url)}: {_md(item.details)}")
            if meal := part.meal:
                note = f" ({_md(meal.diet_note)})" if meal.diet_note else ""
                lines.append(f"- Meal: {_md_link(meal.suggestion, meal.url)}{note}")
            lines.append("")
        lines += [f"Estimated spend: ${day.estimated_spend_usd:,}", ""]

    lines += ["## Estimated cost", "", "| | USD |", "|---|---:|"]
    lines += [f"| {label} | {amount} |" for label, amount in _cost_rows(plan)]
    lines.append("")
    if rooms := _rooms_line(plan):
        lines += [rooms, ""]
    if budget := _budget_line(request, plan.cost):
        lines += [budget, ""]
    lines += ["Prices are indicative, not quotes. Check them before booking.", ""]

    if trip.notes:
        lines += ["## Before you book", "", *(f"- {_md(note)}" for note in trip.notes), ""]
    return "\n".join(lines)


# --- Terminal ----------------------------------------------------------------


def _linked(label: str, url: str | None, style: str = "bold") -> Text:
    safe = _safe_url(url)
    return Text(label, style=f"{style} link {safe}" if safe else style)


def _part_text(part: DayPart) -> Text:
    entries = [
        _linked(item.name, item.url).append(f"\n{item.details}", style="not bold")
        for item in part.activities
    ]
    if meal := part.meal:
        entry = Text("Meal: ", style="green").append_text(_linked(meal.suggestion, meal.url, ""))
        if meal.diet_note:
            entry.append(f"\n{meal.diet_note}", style="dim")
        entries.append(entry)
    return Text("\n").join(entries)


def print_plan(console: Console, request: TripRequest, plan: PlanResult) -> None:
    trip = plan.itinerary
    console.print(
        Panel(
            Group(Text(_trip_line(request), style="dim"), Text(trip.summary)),
            title=Text(trip.title, style="bold"),
            border_style="cyan",
        )
    )

    if bookings := _bookings(plan):
        table = Table.grid(padding=(0, 2))
        table.add_column(style="cyan", no_wrap=True)
        table.add_column()
        for kind, name, details, url in bookings:
            table.add_row(kind, _linked(name, url).append(f"\n{details}", style="not bold"))
        console.print(table)
        console.print(Text(trip.choice_reason, style="italic"))
        console.print()

    for number, day in enumerate(trip.days, start=1):
        table = Table.grid(padding=(0, 2))
        table.add_column(style="cyan", no_wrap=True)
        table.add_column()
        for name, part in _parts(day):
            table.add_row(name, _part_text(part))
        console.print(
            Panel(
                table if table.row_count else Text("Nothing planned.", style="dim"),
                title=Text(f"Day {number} · {_day(day.date)} · {day.title}"),
                title_align="left",
                subtitle=Text(f"about ${day.estimated_spend_usd:,}", style="dim"),
                subtitle_align="right",
            )
        )

    costs = Table(title="Estimated cost", title_justify="left", show_header=False)
    costs.add_column()
    costs.add_column(justify="right")
    rows = _cost_rows(plan)
    for label, amount in rows:
        last = label == rows[-1][0]
        costs.add_row(label, amount, style="bold" if last else None)
    console.print(costs)
    if rooms := _rooms_line(plan):
        console.print(Text(rooms, style="dim"))
    if budget := _budget_line(request, plan.cost):
        fits = plan.cost.total <= request.budget_usd and not plan.cost.is_minimum
        console.print(Text(budget, style="green" if fits else "yellow"))

    if trip.notes:
        console.print(Text("\nBefore you book", style="bold"))
        for note in trip.notes:
            console.print(Text(f"• {note}"))


# --- Files -------------------------------------------------------------------


def default_output_dir(request: TripRequest, root: Path = Path("trips")) -> Path:
    """`trips/lisbon-2027-03-12`, numbered if that folder already holds a trip."""
    ascii_name = unicodedata.normalize("NFKD", request.destination).encode("ascii", "ignore")
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name.decode().lower()).strip("-") or "trip"
    base = f"{slug}-{request.start_date}"
    folder, number = root / base, 2
    while existing_files(folder):
        folder, number = root / f"{base}-{number}", number + 1
    return folder


def existing_files(folder: Path) -> list[Path]:
    return [path for name in (MARKDOWN_FILE, JSON_FILE) if (path := folder / name).exists()]


def save_research(
    folder: Path, request: TripRequest, findings: Findings, research_notes: str
) -> Path:
    content = TripFile(request=request, findings=findings, research_notes=research_notes)
    return _write(folder / JSON_FILE, content.model_dump_json(indent=2))


def save_plan(
    folder: Path,
    request: TripRequest,
    findings: Findings,
    research_notes: str,
    plan: PlanResult,
) -> tuple[Path, Path]:
    """Write `trip.md` and `trip.json`; return their paths."""
    content = TripFile(
        request=request,
        itinerary=plan.itinerary,
        flight=plan.flight,
        stay=plan.stay,
        car_rental=plan.car_rental,
        cost=plan.cost,
        findings=findings,
        research_notes=research_notes,
    )
    return (
        _write(folder / MARKDOWN_FILE, to_markdown(request, plan)),
        _write(folder / JSON_FILE, content.model_dump_json(indent=2)),
    )


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path
