"""Step 2: ask the user for required fields the extractor could not fill.

Plain code, no LLM: it finds the gaps with `TripRequest.missing_required_fields()`,
asks one question per gap, and re-validates the result. The `ask` callable is
injectable so tests can script the answers.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

from pydantic import ValidationError
from rich.console import Console
from rich.prompt import Prompt

from tripagent.extractor import travelers_from_counts
from tripagent.models import TripRequest

Ask = Callable[[str], str]

QUESTIONS = {
    "origin": "Where are you flying from? (city or airport code)",
    "destination": "Where do you want to go?",
    "start_date": "Departure date? (YYYY-MM-DD)",
    "end_date": "Return date? (YYYY-MM-DD)",
}


def rich_ask(console: Console) -> Ask:
    def ask(question: str) -> str:
        return Prompt.ask(f"[bold cyan]?[/bold cyan] {question}", console=console)

    return ask


def clarify(request: TripRequest, ask: Ask, *, max_attempts: int = 3) -> TripRequest:
    """Fill every missing required field by asking, then return a re-validated request.

    Each question is retried up to `max_attempts` times on an unusable answer;
    after that a `ValueError` is raised.
    """
    data = request.model_dump()
    for field in request.missing_required_fields():
        data[field] = _ask_until_valid(field, data, ask, max_attempts)
        has_kids = field == "travelers" and any(t["type"] != "adult" for t in data[field])
        if has_kids and data["trip_style"] == "any":
            data["trip_style"] = "kid_friendly"
    return TripRequest.model_validate(data)


def _ask_until_valid(field: str, data: dict[str, Any], ask: Ask, max_attempts: int) -> Any:
    last_error = ""
    for _ in range(max_attempts):
        question = QUESTIONS.get(field, "")
        if last_error:
            question = f"{last_error} {question}".strip()
        try:
            if field == "travelers":
                return _ask_travelers(ask)
            if field in ("start_date", "end_date"):
                return _parse_date(field, ask(question), data)
            answer = ask(question).strip()
            if not answer:
                raise ValueError("An answer is required.")
            return answer
        except (ValueError, ValidationError) as exc:
            last_error = str(exc)
    raise ValueError(f"No usable answer for {field} after {max_attempts} attempts.")


def _parse_date(field: str, answer: str, data: dict[str, Any]) -> date:
    try:
        value = date.fromisoformat(answer.strip())
    except ValueError:
        raise ValueError(f"'{answer}' is not a date in YYYY-MM-DD form.") from None
    start = data.get("start_date")
    if field == "end_date" and start and value < start:
        raise ValueError(f"The return date must be on or after {start}.")
    end = data.get("end_date")
    if field == "start_date" and end and value > end:
        raise ValueError(f"The departure date must be on or before {end}.")
    return value


def _ask_travelers(ask: Ask) -> list[dict[str, Any]]:
    adults = _parse_count(ask("How many adults (18+)?"))
    ages_answer = ask("Ages of any children, comma-separated (blank for none)").strip()
    child_ages = [_parse_count(part) for part in ages_answer.split(",") if part.strip()]
    if adults + len(child_ages) == 0:
        raise ValueError("At least one traveler is required.")
    return travelers_from_counts(adults, child_ages)


def _parse_count(answer: str) -> int:
    try:
        value = int(answer.strip())
    except ValueError:
        raise ValueError(f"'{answer.strip()}' is not a whole number.") from None
    if value < 0:
        raise ValueError("Numbers can't be negative.")
    return value
