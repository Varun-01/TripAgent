from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from tripagent.config import Settings
from tripagent.extractor import (
    ExtractionError,
    apply_overrides,
    build_user_message,
    extract_trip,
    load_prompt,
)
from tripagent.models import Traveler, TripRequest

TODAY = date(2026, 12, 4)
LISBON = TripRequest(
    origin="SFO",
    destination="Lisbon",
    start_date=date(2027, 3, 12),
    end_date=date(2027, 3, 19),
    travelers=[Traveler(type="adult"), Traveler(type="adult"), Traveler(type="child")],
    trip_style="kid_friendly",
    diet_restrictions=["vegetarian"],
    budget_usd=6000,
)


def settings(model: str = "claude-opus-5-5") -> Settings:
    return Settings(anthropic_api_key=None, serpapi_key=None, model=model, max_agent_iterations=15)


def fake_client(parsed: TripRequest | None = LISBON, stop_reason: str = "end_turn") -> MagicMock:
    client = MagicMock()
    client.beta.messages.parse.return_value = SimpleNamespace(
        parsed_output=parsed,
        stop_reason=stop_reason,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=900, output_tokens=150),
    )
    return client


def test_returns_parsed_request_and_usage():
    result = extract_trip("Lisbon trip", client=fake_client(), settings=settings(), today=TODAY)
    assert result.request == LISBON
    assert (result.input_tokens, result.output_tokens) == (900, 150)


def test_sends_model_schema_prompt_and_todays_date():
    client = fake_client()
    extract_trip("Lisbon Mar 12-19", client=client, settings=settings(), today=TODAY)
    kwargs = client.beta.messages.parse.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["output_format"] is TripRequest
    assert kwargs["system"] == load_prompt("extractor")
    user_message = kwargs["messages"][0]["content"]
    assert "2026-12-04" in user_message
    assert "Lisbon Mar 12-19" in user_message


def test_fallback_only_on_models_that_support_it():
    client = fake_client()
    extract_trip("x", client=client, settings=settings("claude-opus-5-5"), today=TODAY)
    assert client.beta.messages.parse.call_args.kwargs["fallbacks"] == "default"

    client = fake_client()
    extract_trip("x", client=client, settings=settings("claude-haiku-5-5"), today=TODAY)
    kwargs = client.beta.messages.parse.call_args.kwargs
    assert "fallbacks" not in kwargs
    assert "betas" not in kwargs


def test_empty_text_is_rejected_without_calling_the_api():
    client = fake_client()
    with pytest.raises(ValueError):
        extract_trip("   ", client=client, settings=settings(), today=TODAY)
    client.beta.messages.parse.assert_not_called()


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_bad_stop_reasons_raise(stop_reason):
    client = fake_client(parsed=None, stop_reason=stop_reason)
    with pytest.raises(ExtractionError):
        extract_trip("x", client=client, settings=settings(), today=TODAY)


def test_missing_parsed_output_raises():
    with pytest.raises(ExtractionError, match="No structured output"):
        extract_trip("x", client=fake_client(parsed=None), settings=settings(), today=TODAY)


def test_validation_error_from_sdk_becomes_extraction_error():
    client = MagicMock()
    try:
        TripRequest(start_date=date(2027, 3, 19), end_date=date(2027, 3, 12))
    except ValidationError as exc:
        client.beta.messages.parse.side_effect = exc
    with pytest.raises(ExtractionError, match="failed validation"):
        extract_trip("x", client=client, settings=settings(), today=TODAY)


def test_user_message_wraps_text_and_names_weekday():
    message = build_user_message("  hello  ", TODAY)
    assert "Friday" in message
    assert "<trip_description>\nhello\n</trip_description>" in message


# --- apply_overrides --------------------------------------------------------


def test_no_flags_changes_nothing():
    assert apply_overrides(LISBON) == LISBON


def test_flags_win_over_extracted_values():
    merged = apply_overrides(LISBON, origin="OAK", budget_usd=8000, needs_car=True)
    assert merged.origin == "OAK"
    assert merged.budget_usd == 8000
    assert merged.needs_car is True
    assert merged.destination == "Lisbon"


def test_traveler_flags_replace_the_whole_party():
    merged = apply_overrides(LISBON, adults=1, child_ages=[1, 9])
    assert merged.travelers == [
        Traveler(type="adult"),
        Traveler(type="infant", age=1),
        Traveler(type="child", age=9),
    ]


def test_child_flags_make_an_unstyled_trip_kid_friendly():
    assert apply_overrides(TripRequest(), child_ages=[5]).trip_style == "kid_friendly"
    explicit = apply_overrides(TripRequest(), child_ages=[5], trip_style="any")
    assert explicit.trip_style == "any"


def test_diet_flags_add_to_extracted_restrictions():
    merged = apply_overrides(LISBON, diet=["No Pork", "vegetarian"])
    assert merged.diet_restrictions == ["vegetarian", "no pork"]


def test_conflicting_date_flag_is_rejected():
    with pytest.raises(ValidationError):
        apply_overrides(LISBON, end_date=date(2027, 3, 1))
