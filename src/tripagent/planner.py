"""Step 4: turn a `TripRequest` and the research findings into a day-by-day `Itinerary`.

One structured-output call, not an agent: everything the planner needs is already in
the prompt. Structured outputs guarantee the shape of the reply but not that it makes
sense, so plain code handles what code can check:

- Claude picks flights, stays and cars by ID; we look the records up, so prices and
  times always come from the research.
- Wrong dates or unknown IDs are sent back to Claude once to fix.
- Links that were not in the research are removed.
- Totals are added up here, not by the model.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import anthropic
from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field

from tripagent.agent import Usage
from tripagent.config import (
    SERVER_FALLBACK_BETA,
    SERVER_FALLBACK_MODELS,
    Settings,
    load_settings,
)
from tripagent.extractor import load_prompt
from tripagent.models import (
    Activity,
    CarRental,
    Findings,
    FlightOption,
    Itinerary,
    Meal,
    Stay,
    TripRequest,
)

# Long trips need far more output than extraction, so the call is streamed: the SDK
# refuses non-streaming requests this large because they could hit HTTP timeouts.
MAX_TOKENS = 64_000
MAX_ATTEMPTS = 2  # the first plan plus one chance to fix what `find_problems` reports


# Used only when a listing does not say how many guests a room sleeps. Hotels often let
# young children share the adults' room, but the age limit and number vary by property.
ADULTS_PER_ROOM = 2
SHARING_CHILDREN_PER_ROOM = 2
SHARING_CHILD_UNDER_AGE = 10


class PlanningError(RuntimeError):
    """The model did not return a usable itinerary."""


class CostEstimate(BaseModel):
    """Trip cost in USD. A part is None when the research has no price for it."""

    model_config = ConfigDict(frozen=True)

    flights: int | None
    stay: int | None
    car_rental: int | None
    daily_spend: int  # Claude's estimate of food, tickets and local transport
    nights: int
    rooms: int | None = None  # None when no stay was chosen
    car_days: int | None = None  # None when no car was chosen
    unpriced: list[str] = Field(default_factory=list)  # parts missing from `total`
    starting_prices: list[str] = Field(default_factory=list)  # parts known only as "from $X"

    @computed_field
    @property
    def total(self) -> int:
        """Sum of the known parts. See `is_minimum` before calling it the trip's cost."""
        return (self.flights or 0) + (self.stay or 0) + (self.car_rental or 0) + self.daily_spend

    @computed_field
    @property
    def is_minimum(self) -> bool:
        """True when the real total is probably higher: a part is unpriced or "from $X"."""
        return bool(self.unpriced or self.starting_prices)


@dataclass
class PlanResult:
    itinerary: Itinerary
    flight: FlightOption | None
    stay: Stay | None
    car_rental: CarRental | None
    cost: CostEstimate
    usage: Usage
    attempts: int
    removed_links: list[str] = field(default_factory=list)


def _with_ids(prefix: str, options: Sequence[BaseModel]) -> dict[str, BaseModel]:
    return {f"{prefix}-{n}": option for n, option in enumerate(options, start=1)}


def min_rooms(request: TripRequest, stay: Stay) -> int:
    """Fewest rooms that hold the party. Infants are assumed to need no bed of their own.

    This is a floor, so a child of unknown age counts as young enough to share; Claude
    sees the request's notes and can choose more rooms.
    """
    guests = [traveler for traveler in request.travelers if traveler.type != "infant"]
    if stay.sleeps:
        return max(math.ceil(len(guests) / stay.sleeps), 1)
    sharing = sum(
        guest.type == "child" and (guest.age is None or guest.age < SHARING_CHILD_UNDER_AGE)
        for guest in guests
    )
    return max(
        math.ceil((len(guests) - sharing) / ADULTS_PER_ROOM),
        math.ceil(sharing / SHARING_CHILDREN_PER_ROOM),
        1,
    )


def build_user_message(request: TripRequest, findings: Findings, research_notes: str = "") -> str:
    options = {
        kind: [
            {"id": option_id, **option.model_dump(mode="json")}
            for option_id, option in _with_ids(prefix, items).items()
        ]
        for kind, prefix, items in (
            ("flights", "flight", findings.flights),
            ("stays", "stay", findings.stays),
            ("car_rentals", "car", findings.car_rentals),
        )
    }
    # Worked out here so the plan's text agrees with `estimate_cost`.
    for entry, flight in zip(options["flights"], findings.flights, strict=True):
        entry["hotel_nights"] = _nights(request, flight)
    for entry, stay in zip(options["stays"], findings.stays, strict=True):
        entry["min_rooms"] = rooms = min_rooms(request, stay)
        price = stay.nightly_price_usd
        entry["party_nightly_usd"] = None if price is None else price * rooms
    message = (
        f"<trip_request>\n{request.model_dump_json(indent=2)}\n</trip_request>\n\n"
        f"<options>\n{json.dumps(options, indent=2, ensure_ascii=False)}\n</options>"
    )
    if research_notes.strip():
        message += f"\n\n<research_notes>\n{research_notes.strip()}\n</research_notes>"
    return message


def find_problems(itinerary: Itinerary, request: TripRequest, findings: Findings) -> list[str]:
    """Mistakes the schema cannot rule out, worded so Claude can fix them."""
    problems: list[str] = []

    trip_length = (request.end_date - request.start_date).days + 1
    expected = [request.start_date + timedelta(days=n) for n in range(trip_length)]
    actual = [day.date for day in itinerary.days]
    if actual != expected:
        problems.append(
            f"`days` must have exactly one entry for each of these dates, in order: "
            f"{', '.join(map(str, expected))}. You returned: {', '.join(map(str, actual))}."
        )

    for name, chosen, prefix, options, required in (
        ("flight_id", itinerary.flight_id, "flight", findings.flights, True),
        ("stay_id", itinerary.stay_id, "stay", findings.stays, True),
        ("car_rental_id", itinerary.car_rental_id, "car", findings.car_rentals, False),
    ):
        valid = list(_with_ids(prefix, options))
        if chosen is None:
            if required and valid:
                problems.append(f"`{name}` is null; choose one of: {', '.join(valid)}.")
        elif chosen not in valid:
            allowed = f"one of: {', '.join(valid)}" if valid else "null, as none are listed"
            problems.append(f"`{name}` is {chosen!r}, but it must be {allowed}.")

    rental_days = itinerary.car_rental_days
    if itinerary.car_rental_id and rental_days is not None:
        flight = _with_ids("flight", findings.flights).get(itinerary.flight_id)
        most = max_car_days(request, flight)
        if not 1 <= rental_days <= most:
            problems.append(
                f"`car_rental_days` is {rental_days}, but it must be between 1 and {most} (the "
                "whole trip), or null for the whole trip."
            )

    if stay := _with_ids("stay", findings.stays).get(itinerary.stay_id):
        fewest, most = min_rooms(request, stay), len(request.travelers)
        if itinerary.rooms is None or not fewest <= itinerary.rooms <= most:
            problems.append(
                f"`rooms` is {itinerary.rooms}, but {itinerary.stay_id} needs at least {fewest} "
                f"for this party, and no more than {most}."
            )
    return problems


def _linked_items(itinerary: Itinerary) -> Iterator[Activity | Meal]:
    for day in itinerary.days:
        for part in (day.morning, day.afternoon, day.evening):
            yield from part.activities
            if part.meal:
                yield part.meal


def remove_unknown_links(itinerary: Itinerary, source: str) -> list[str]:
    """Clear every link that does not appear in `source`; return the ones removed."""
    removed: list[str] = []
    for item in _linked_items(itinerary):
        if item.url is not None and (not item.url.strip() or item.url not in source):
            removed.append(item.url)
            item.url = None
    return removed


def _nights(request: TripRequest, flight: FlightOption | None) -> int:
    """Hotel nights, counted from landing: an overnight flight needs no bed on day one."""
    check_in = request.start_date
    if flight:
        with suppress(ValueError):  # unreadable time from the API: keep the trip dates
            check_in = max(check_in, datetime.fromisoformat(flight.arrival_time).date())
    return max((request.end_date - check_in).days, 0)


def max_car_days(request: TripRequest, flight: FlightOption | None) -> int:
    """Rental days for the whole trip: picked up on landing, returned on departure."""
    return max(_nights(request, flight), 1)


def car_days(itinerary: Itinerary, request: TripRequest, flight: FlightOption | None) -> int:
    """Days the chosen car is rented; the whole trip when the planner left it open."""
    most = max_car_days(request, flight)
    return min(itinerary.car_rental_days or most, most)


def estimate_cost(
    itinerary: Itinerary,
    request: TripRequest,
    flight: FlightOption | None,
    stay: Stay | None,
    car_rental: CarRental | None,
) -> CostEstimate:
    nights = _nights(request, flight)
    flight_cost = flight.price_usd if flight else None
    rooms = (itinerary.rooms or min_rooms(request, stay)) if stay else None
    nightly = stay.nightly_price_usd if stay else None
    stay_cost = nightly * rooms * nights if nightly is not None else None
    days = car_days(itinerary, request, flight) if car_rental else None
    daily = car_rental.daily_price_usd if car_rental else None
    car_cost = daily * days if daily is not None else None

    unpriced = []
    if flight_cost is None:
        unpriced.append("flights")
    elif flight.trip_type == "one_way":  # every trip has an end date, so a return is needed
        unpriced.append("return flight")
    if stay_cost is None and nights:
        unpriced.append("stay")
    # No car is only a gap in the estimate when the traveler asked for one.
    if car_cost is None and (car_rental or request.needs_car):
        unpriced.append("car rental")

    starting_prices = []
    if stay_cost and stay.is_starting_price:
        starting_prices.append("stay")
    if car_cost and car_rental.is_starting_price:
        starting_prices.append("car rental")

    return CostEstimate(
        flights=flight_cost,
        stay=stay_cost,
        car_rental=car_cost,
        daily_spend=sum(day.estimated_spend_usd for day in itinerary.days),
        nights=nights,
        rooms=rooms,
        car_days=days,
        unpriced=unpriced,
        starting_prices=starting_prices,
    )


def _request_itinerary(
    client: anthropic.Anthropic, settings: Settings, messages: list[dict[str, Any]]
) -> Any:
    """One API call; returns the response once it holds a parsed `Itinerary`."""
    extra: dict[str, Any] = {}
    if settings.model in SERVER_FALLBACK_MODELS:
        extra = {"betas": [SERVER_FALLBACK_BETA], "fallbacks": "default"}

    try:
        with client.beta.messages.stream(
            model=settings.model,
            max_tokens=MAX_TOKENS,
            system=load_prompt("planner"),
            messages=messages,
            output_format=Itinerary,
            output_config={"effort": "medium"},
            **extra,
        ) as stream:
            response = stream.get_final_message()
    except ValidationError as exc:
        # The SDK parses the text before we can see stop_reason, so a reply cut off
        # by max_tokens or a refusal also lands here, as invalid JSON.
        raise PlanningError(f"The itinerary was incomplete or invalid: {exc}") from exc

    if response.stop_reason == "refusal":
        raise PlanningError("The model declined to plan this trip.")
    if response.stop_reason == "max_tokens":
        raise PlanningError("The model ran out of output tokens before finishing.")
    if response.parsed_output is None:
        raise PlanningError(f"No structured output (stop_reason={response.stop_reason}).")
    return response


def plan_trip(
    request: TripRequest,
    findings: Findings,
    *,
    research_notes: str = "",
    client: anthropic.Anthropic | None = None,
    settings: Settings | None = None,
) -> PlanResult:
    """Write an itinerary for `request` using what the research agent recorded.

    Pass the agent's final answer (`ResearchResult.text`) as `research_notes`: the
    kid- and diet-friendly places it found are only there, not in `findings`.
    """
    if missing := request.missing_required_fields():
        raise ValueError(f"Trip request is missing: {', '.join(missing)}")

    settings = settings or load_settings()
    client = client or anthropic.Anthropic()

    source = build_user_message(request, findings, research_notes)
    messages: list[dict[str, Any]] = [{"role": "user", "content": source}]
    usage = Usage()

    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = _request_itinerary(client, settings, messages)
        usage.add(response.model, response.usage)
        itinerary: Itinerary = response.parsed_output
        problems = find_problems(itinerary, request, findings)
        if not problems:
            break
        if attempt == MAX_ATTEMPTS:
            raise PlanningError(
                f"The itinerary still had problems after {attempt} attempts: {' '.join(problems)}"
            )
        messages += [
            {"role": "assistant", "content": response.content},
            {
                "role": "user",
                "content": "Fix these problems and return the complete itinerary again:\n"
                + "\n".join(f"- {problem}" for problem in problems),
            },
        ]

    removed_links = remove_unknown_links(itinerary, source)
    flight = _with_ids("flight", findings.flights).get(itinerary.flight_id)
    stay = _with_ids("stay", findings.stays).get(itinerary.stay_id)
    car_rental = _with_ids("car", findings.car_rentals).get(itinerary.car_rental_id)

    return PlanResult(
        itinerary=itinerary,
        flight=flight,
        stay=stay,
        car_rental=car_rental,
        cost=estimate_cost(itinerary, request, flight, stay, car_rental),
        usage=usage,
        attempts=attempt,
        removed_links=removed_links,
    )
