"""Step 1: turn free text into a validated `TripRequest` with one structured-output call."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from importlib.resources import files
from typing import Any

import anthropic
from pydantic import ValidationError

from tripagent.config import (
    SERVER_FALLBACK_BETA,
    SERVER_FALLBACK_MODELS,
    Settings,
    load_settings,
)
from tripagent.models import Traveler, TripRequest

MAX_TOKENS = 16_000


class ExtractionError(RuntimeError):
    """The model did not return a usable `TripRequest`."""


@dataclass(frozen=True)
class Extraction:
    request: TripRequest
    model: str
    input_tokens: int
    output_tokens: int


def load_prompt(name: str) -> str:
    return (files("tripagent") / "prompts" / f"{name}.md").read_text(encoding="utf-8")


def build_user_message(text: str, today: date) -> str:
    # Today's date lives in the user message, not the system prompt, so the system
    # prompt stays byte-identical across runs (cacheable, and diffable in git).
    return (
        f"Today's date: {today.isoformat()} ({today:%A})\n\n"
        f"<trip_description>\n{text.strip()}\n</trip_description>"
    )


def extract_trip(
    text: str,
    *,
    client: anthropic.Anthropic | None = None,
    settings: Settings | None = None,
    today: date | None = None,
) -> Extraction:
    """Extract a `TripRequest` from free text. Missing details are left empty, not guessed."""
    if not text.strip():
        raise ValueError("Nothing to extract: the trip description is empty.")

    settings = settings or load_settings()
    client = client or anthropic.Anthropic()
    today = today or date.today()

    extra: dict[str, Any] = {}
    if settings.model in SERVER_FALLBACK_MODELS:
        extra = {"betas": [SERVER_FALLBACK_BETA], "fallbacks": "default"}

    try:
        response = client.beta.messages.parse(
            model=settings.model,
            max_tokens=MAX_TOKENS,
            system=load_prompt("extractor"),
            messages=[{"role": "user", "content": build_user_message(text, today)}],
            output_format=TripRequest,
            output_config={"effort": "medium"},
            **extra,
        )
    except ValidationError as exc:
        # Schema-valid JSON can still break a model validator (e.g. end before start).
        raise ExtractionError(f"Model output failed validation: {exc}") from exc

    if response.stop_reason == "refusal":
        raise ExtractionError("The model declined to process this trip description.")
    if response.stop_reason == "max_tokens":
        raise ExtractionError("The model ran out of output tokens before finishing.")
    if response.parsed_output is None:
        raise ExtractionError(f"No structured output (stop_reason={response.stop_reason}).")

    return Extraction(
        request=response.parsed_output,
        model=response.model,
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
    )


def apply_overrides(
    request: TripRequest,
    *,
    origin: str | None = None,
    destination: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
    adults: int | None = None,
    child_ages: list[int] | None = None,
    trip_style: str | None = None,
    diet: list[str] | None = None,
    budget_usd: int | None = None,
    needs_car: bool | None = None,
) -> TripRequest:
    """Merge CLI flags over extracted values. A flag that is set always wins.

    `adults` / `child_ages` replace the whole traveler list when either is given.
    `diet` adds to the extracted restrictions rather than replacing them.
    The result is re-validated, so conflicting flags (e.g. end before start) raise.
    """
    data = request.model_dump()
    scalar_flags = {
        "origin": origin,
        "destination": destination,
        "start_date": start_date,
        "end_date": end_date,
        "trip_style": trip_style,
        "budget_usd": budget_usd,
        "needs_car": needs_car,
    }
    data.update({key: value for key, value in scalar_flags.items() if value is not None})

    if adults is not None or child_ages is not None:
        data["travelers"] = travelers_from_counts(adults or 0, child_ages or [])
        if child_ages and trip_style is None and data["trip_style"] == "any":
            data["trip_style"] = "kid_friendly"

    if diet:
        data["diet_restrictions"] = [*data["diet_restrictions"], *diet]

    return TripRequest.model_validate(data)


def travelers_from_counts(adults: int, child_ages: list[int]) -> list[dict[str, Any]]:
    travelers = [Traveler(type="adult").model_dump() for _ in range(adults)]
    for age in child_ages:
        kind = "infant" if age < 2 else "child" if age < 18 else "adult"
        travelers.append(Traveler(type=kind, age=age).model_dump())
    return travelers
