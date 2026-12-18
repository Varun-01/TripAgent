"""Pydantic models for all LLM input/output.

Week 1 covers the extraction side: `Traveler` and `TripRequest`. Week 2 adds the
research findings: `FlightOption`, `Stay`, `CarRental` and `Findings`. Week 3 adds
the planner's output: `Itinerary` and its parts.

Field descriptions end up in the JSON schema sent to Claude with structured
outputs, so they double as extraction instructions — keep them precise.
"""

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TravelerType = Literal["adult", "child", "infant"]
TripStyle = Literal["kid_friendly", "adults_only", "any"]
TripType = Literal["round_trip", "one_way"]

# Fields the research step cannot run without. `travelers` counts as missing when empty.
REQUIRED_FIELDS: tuple[str, ...] = ("origin", "destination", "start_date", "end_date", "travelers")


class Traveler(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: TravelerType = Field(
        description="adult (18+), child (2–17) or infant (under 2).",
    )
    age: int | None = Field(
        default=None,
        ge=0,
        le=120,
        description="Age in years if stated, otherwise null. Do not guess.",
    )


class TripRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    origin: str | None = Field(
        default=None,
        description="Departure city or airport code, e.g. 'SFO' or 'San Francisco'. "
        "Null if not stated.",
    )
    destination: str | None = Field(
        default=None,
        description="Destination city or region, e.g. 'Lisbon'. Null if not stated.",
    )
    start_date: date | None = Field(
        default=None,
        description="First day of the trip (departure date). Resolve relative dates "
        "against today's date. Null if it cannot be determined.",
    )
    end_date: date | None = Field(
        default=None,
        description="Last day of the trip (return date). Null if it cannot be determined.",
    )
    travelers: list[Traveler] = Field(
        default_factory=list,
        description="One entry per person travelling. Empty if the party is not stated.",
    )
    trip_style: TripStyle = Field(
        default="any",
        description="kid_friendly if children are travelling or it is requested; "
        "adults_only for e.g. honeymoons or explicit requests; otherwise any.",
    )
    diet_restrictions: list[str] = Field(
        default_factory=list,
        description="Dietary needs, short and lowercase, e.g. 'vegetarian', 'no pork', "
        "'gluten-free'.",
    )
    budget_usd: int | None = Field(
        default=None,
        ge=0,
        description="Total trip budget in US dollars. Null if not stated.",
    )
    interests: list[str] = Field(
        default_factory=list,
        description="Activities or themes the travelers care about, e.g. 'beaches', 'museums'.",
    )
    needs_car: bool | None = Field(
        default=None,
        description="True/false only if a rental car is explicitly wanted or ruled out; "
        "otherwise null.",
    )
    notes: str = Field(
        default="",
        description="Anything relevant that did not fit another field.",
    )

    @field_validator("diet_restrictions", "interests")
    @classmethod
    def _normalize_tags(cls, values: list[str]) -> list[str]:
        """Lowercase, trim and de-duplicate while keeping order."""
        seen: dict[str, None] = {}
        for value in values:
            cleaned = value.strip().lower()
            if cleaned:
                seen.setdefault(cleaned, None)
        return list(seen)

    @model_validator(mode="after")
    def _check_date_order(self) -> Self:
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError(f"end_date {self.end_date} is before start_date {self.start_date}")
        return self

    def missing_required_fields(self) -> list[str]:
        """Names of required fields that are still empty, in `REQUIRED_FIELDS` order."""
        return [name for name in REQUIRED_FIELDS if not getattr(self, name)]

    @property
    def is_complete(self) -> bool:
        return not self.missing_required_fields()


class FlightOption(BaseModel):
    """One bookable flight itinerary, trimmed from a Google Flights result."""

    airlines: list[str] = Field(description="Operating airlines, in leg order, de-duplicated.")
    flight_numbers: list[str] = Field(description="Flight number of each leg, e.g. 'TP 238'.")
    departure_airport: str = Field(description="IATA code of the first departure airport.")
    arrival_airport: str = Field(description="IATA code of the final arrival airport.")
    departure_time: str = Field(description="Local departure time, 'YYYY-MM-DD HH:MM'.")
    arrival_time: str = Field(description="Local arrival time, 'YYYY-MM-DD HH:MM'.")
    duration_minutes: int = Field(ge=0, description="Total travel time including layovers.")
    stops: int = Field(ge=0, description="Number of connections; 0 means nonstop.")
    layover_airports: list[str] = Field(default_factory=list)
    travel_class: str | None = None
    price_usd: int | None = Field(
        default=None,
        description="Ticket price for the whole party in USD; for a round-trip search "
        "this is the round-trip total. Null if Google showed no price.",
    )
    trip_type: TripType = Field(
        description="What price_usd covers: round_trip includes the return flight, one_way "
        "does not. Same as trip_type in the search result it came from."
    )
    is_best: bool = Field(default=False, description="Listed under Google's 'best flights'.")
    booking_url: str | None = Field(
        default=None, description="Google Flights page for this search."
    )


class Stay(BaseModel):
    """A place to stay found by web search. Prices are indicative, not quotes."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Hotel or property name as the source gives it.")
    area: str = Field(description="Neighborhood or district, e.g. 'Alfama'.")
    kind: Literal["hotel", "apartment", "hostel", "resort", "guesthouse", "other"] = Field(
        description="Type of property."
    )
    why_it_fits: str = Field(
        description="One sentence on why it suits this party (kids, budget, interests)."
    )
    sleeps: int | None = Field(
        default=None,
        ge=1,
        description="How many guests, children included, the room or apartment fits: the same "
        "one nightly_price_usd is for. Only if a source states it; otherwise null.",
    )
    nightly_price_usd: int | None = Field(
        default=None,
        ge=0,
        description="Indicative price per night in USD for one room or apartment, only if a "
        "source states one; otherwise null. Convert other currencies roughly and say so in "
        "price_note.",
    )
    price_note: str | None = Field(
        default=None,
        description="Where the price came from and what it covers, e.g. "
        "'Booking.com, family room, March dates'. Null if there is no price.",
    )
    is_starting_price: bool = Field(
        default=False,
        description="True if the source gives only a starting rate ('from $65', 'starting at'), "
        "which may not cover this party or these dates. "
        "False for a typical price, a range or no price.",
    )
    url: str = Field(description="Link from the search results: official site or listing.")


class CarRental(BaseModel):
    """A car rental option found by web search. Prices are indicative, not quotes."""

    model_config = ConfigDict(extra="forbid")

    company: str = Field(description="Rental company, e.g. 'Europcar'.")
    pickup_location: str = Field(description="Where the car is picked up, e.g. 'LIS airport'.")
    car_class: str | None = Field(
        default=None, description="Car size or class if stated, e.g. 'compact', '7-seater'."
    )
    daily_price_usd: int | None = Field(
        default=None,
        ge=0,
        description="Indicative price per day in USD, only if a source states one; otherwise "
        "null. If a source gives a weekly or whole-rental price instead, divide it by the days "
        "it covers and say so in price_note. Convert other currencies roughly and say so too.",
    )
    price_note: str | None = Field(
        default=None, description="Where the price came from and what it covers."
    )
    is_starting_price: bool = Field(
        default=False,
        description="True if the source gives only a starting rate ('from $65', 'starting at'), "
        "which may not cover this car class or these dates. "
        "False for a typical price, a range or no price.",
    )
    notes: str = Field(
        default="", description="Anything that matters for this party, e.g. child seats."
    )
    url: str = Field(description="Link from the search results.")


class Findings(BaseModel):
    """Everything the research agent recorded, for the planner to build on."""

    flights: list[FlightOption] = Field(default_factory=list)
    stays: list[Stay] = Field(default_factory=list)
    car_rentals: list[CarRental] = Field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not (self.flights or self.stays or self.car_rentals)


class Activity(BaseModel):
    """One thing to do. The planner fills these in, so descriptions are instructions."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="Place or activity, e.g. 'Oceanário de Lisboa'.")
    details: str = Field(
        description="One or two sentences: what to do there and any practical tip for this party."
    )
    url: str | None = Field(
        default=None,
        description="Link copied exactly from the research. Null if the research has none.",
    )


class Meal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suggestion: str = Field(
        description="Restaurant named in the research, otherwise a type of place and an area."
    )
    diet_note: str | None = Field(
        default=None,
        description="How it fits every diet restriction, including what to check with the "
        "restaurant. Null only if the trip has no diet restrictions.",
    )
    url: str | None = Field(
        default=None,
        description="Link copied exactly from the research. Null if the research has none.",
    )


class DayPart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    activities: list[Activity] = Field(
        description="Usually one, at most two. Empty for rest or while travelling."
    )
    meal: Meal | None = Field(
        description="Breakfast, lunch or dinner in this part of the day. Null if in transit."
    )


class ItineraryDay(BaseModel):
    model_config = ConfigDict(extra="forbid")

    date: date
    title: str = Field(description="Short theme for the day, e.g. 'Belém and the river'.")
    morning: DayPart
    afternoon: DayPart
    evening: DayPart
    estimated_spend_usd: int = Field(
        ge=0,
        description="Rough spend for the whole party on food, tickets and local transport "
        "this day, in USD. Exclude flights, accommodation and car rental.",
    )


class Itinerary(BaseModel):
    """The day-by-day plan Claude returns.

    Bookable options are referenced by ID rather than copied, so the planner cannot
    alter a price or flight time; code looks the records up afterwards.
    """

    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="Short name for the trip.")
    summary: str = Field(description="Two or three sentences on the shape of the trip.")
    flight_id: str | None = Field(
        description="ID of the chosen flight, e.g. 'flight-1'. Null only if none are listed."
    )
    stay_id: str | None = Field(
        description="ID of the chosen stay, e.g. 'stay-1'. Null only if none are listed."
    )
    rooms: int | None = Field(
        description="How many rooms (or apartments) of the chosen stay the party books. At least "
        "the stay's min_rooms. Null only if no stay is chosen."
    )
    car_rental_id: str | None = Field(
        description="ID of the chosen car rental, e.g. 'car-1'. Null if none is listed or needed."
    )
    car_rental_days: int | None = Field(
        description="How many days the car is rented: from 1 up to the chosen flight's "
        "hotel_nights, which means the whole trip. Null if no car is chosen."
    )
    choice_reason: str = Field(
        description="One or two sentences on why these options suit the party and budget."
    )
    days: list[ItineraryDay] = Field(
        description="One entry per calendar day from start_date to end_date, in order."
    )
    notes: list[str] = Field(
        description="Assumptions, trade-offs and things to check before booking."
    )
