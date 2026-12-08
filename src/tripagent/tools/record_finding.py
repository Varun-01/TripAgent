"""record_finding tool: the agent saves the options it recommends as structured data.

Research results otherwise exist only as prose in Claude's final answer. With this
tool the agent hands over validated `FlightOption` / `Stay` / `CarRental` objects
that the planner (and `trip.json`) can use directly.

One call may carry several items of each kind, so the agent can record everything
in a single call at the end. Invalid input raises `ValidationError`; the agent loop
turns that into an `is_error` result, so Claude sees what was wrong and can resend.
"""

from __future__ import annotations

import threading
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tripagent.models import CarRental, Findings, FlightOption, Stay

TOOL_NAME = "record_finding"


class RecordFindingInput(BaseModel):
    """Arguments of `record_finding`. Its JSON schema is the tool schema."""

    model_config = ConfigDict(extra="forbid")

    flights: list[FlightOption] = Field(
        default_factory=list,
        description="Flight options to recommend, copied exactly from search_flights results.",
    )
    stays: list[Stay] = Field(
        default_factory=list, description="Places to stay to recommend, from web_search."
    )
    car_rentals: list[CarRental] = Field(
        default_factory=list, description="Car rental options to recommend, from web_search."
    )

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not (self.flights or self.stays or self.car_rentals):
            raise ValueError("record at least one flight, stay or car rental")
        return self


TOOL_DEFINITION: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Save the options you recommend as structured data for the itinerary planner. "
        "Call this once your research is done and before your final answer, with every "
        "flight, stay and car rental you will recommend; one call can hold all of them. "
        "Copy flight details exactly from search_flights results, and take stay and car "
        "details, prices and links only from web_search results. Call it again only to "
        "fix an error it returned or to add options you missed."
    ),
    "input_schema": RecordFindingInput.model_json_schema(),
}


class FindingsStore:
    """Collects recorded findings for one research run. Safe for parallel tool calls."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._findings = Findings()

    def add(self, item: RecordFindingInput) -> None:
        with self._lock:
            self._findings.flights.extend(item.flights)
            self._findings.stays.extend(item.stays)
            self._findings.car_rentals.extend(item.car_rentals)

    def snapshot(self) -> Findings:
        with self._lock:
            return self._findings.model_copy(deep=True)


def run_tool(tool_input: dict[str, Any], *, store: FindingsStore) -> str:
    item = RecordFindingInput.model_validate(tool_input)
    store.add(item)
    total = store.snapshot()
    return (
        f"Recorded {len(item.flights)} flights, {len(item.stays)} stays, "
        f"{len(item.car_rentals)} car rentals. Totals so far: {len(total.flights)} flights, "
        f"{len(total.stays)} stays, {len(total.car_rentals)} car rentals."
    )
