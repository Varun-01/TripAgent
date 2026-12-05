from datetime import date

import pytest
from pydantic import ValidationError

from tripagent.models import REQUIRED_FIELDS, Traveler, TripRequest


def complete_request(**overrides) -> TripRequest:
    data = {
        "origin": "SFO",
        "destination": "Lisbon",
        "start_date": date(2027, 3, 12),
        "end_date": date(2027, 3, 19),
        "travelers": [{"type": "adult"}, {"type": "child", "age": 5}],
    }
    data.update(overrides)
    return TripRequest.model_validate(data)


def test_empty_request_is_valid_and_reports_every_required_field():
    request = TripRequest()
    assert request.missing_required_fields() == list(REQUIRED_FIELDS)
    assert not request.is_complete


def test_complete_request_has_no_missing_fields():
    request = complete_request()
    assert request.missing_required_fields() == []
    assert request.is_complete


def test_empty_travelers_list_counts_as_missing():
    assert complete_request(travelers=[]).missing_required_fields() == ["travelers"]


def test_parses_json_like_llm_output():
    raw = (
        '{"origin": "SFO", "destination": "Lisbon", "start_date": "2027-03-12",'
        ' "end_date": "2027-03-19", "travelers": [{"type": "infant", "age": 1}],'
        ' "trip_style": "kid_friendly", "budget_usd": 6000}'
    )
    request = TripRequest.model_validate_json(raw)
    assert request.start_date == date(2027, 3, 12)
    assert request.travelers == [Traveler(type="infant", age=1)]
    assert request.trip_style == "kid_friendly"


def test_end_date_before_start_date_is_rejected():
    with pytest.raises(ValidationError, match="before start_date"):
        complete_request(start_date=date(2027, 3, 19), end_date=date(2027, 3, 12))


def test_same_day_trip_is_allowed():
    assert complete_request(end_date=date(2027, 3, 12)).is_complete


def test_tags_are_normalized_and_deduplicated():
    request = TripRequest(diet_restrictions=[" Vegetarian", "vegetarian", "No Pork", ""])
    assert request.diet_restrictions == ["vegetarian", "no pork"]


@pytest.mark.parametrize(
    "bad",
    [
        {"trip_style": "romantic"},
        {"budget_usd": -1},
        {"travelers": [{"type": "teen"}]},
        {"travelers": [{"type": "child", "age": -3}]},
        {"unexpected_field": "x"},
    ],
)
def test_invalid_values_are_rejected(bad):
    with pytest.raises(ValidationError):
        TripRequest.model_validate(bad)


def test_schema_forbids_extra_properties():
    # Structured outputs require additionalProperties: false on every object.
    schema = TripRequest.model_json_schema()
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["Traveler"]["additionalProperties"] is False
