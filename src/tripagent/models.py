"""Pydantic models for all LLM input/output.

Week 1 covers the extraction side: `Traveler` and `TripRequest`. Research and
itinerary models (FlightOption, Stay, CarRental, Itinerary) arrive in weeks 2–3.

Field descriptions end up in the JSON schema sent to Claude with structured
outputs, so they double as extraction instructions — keep them precise.
"""

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TravelerType = Literal["adult", "child", "infant"]
TripStyle = Literal["kid_friendly", "adults_only", "any"]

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
