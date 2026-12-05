from datetime import date

import pytest

from tripagent.clarify import clarify
from tripagent.models import Traveler, TripRequest


def scripted(*answers: str):
    """An `ask` function that replays answers in order and records the questions."""
    remaining = list(answers)
    questions: list[str] = []

    def ask(question: str) -> str:
        questions.append(question)
        return remaining.pop(0)

    ask.questions = questions  # type: ignore[attr-defined]
    return ask


def test_complete_request_asks_nothing():
    request = TripRequest(
        origin="SFO",
        destination="Lisbon",
        start_date=date(2027, 3, 12),
        end_date=date(2027, 3, 19),
        travelers=[Traveler(type="adult")],
    )
    ask = scripted()
    assert clarify(request, ask) == request
    assert ask.questions == []


def test_fills_every_missing_field_in_order():
    ask = scripted("SFO", "Lisbon", "2027-03-12", "2027-03-19", "2", "5, 9")
    result = clarify(TripRequest(), ask)
    assert result.origin == "SFO"
    assert result.destination == "Lisbon"
    assert (result.start_date, result.end_date) == (date(2027, 3, 12), date(2027, 3, 19))
    assert [t.type for t in result.travelers] == ["adult", "adult", "child", "child"]
    assert result.trip_style == "kid_friendly"
    assert result.is_complete


def test_only_asks_for_missing_fields():
    request = TripRequest(origin="SFO", destination="Lisbon", travelers=[Traveler(type="adult")])
    ask = scripted("2027-03-12", "2027-03-19")
    clarify(request, ask)
    assert len(ask.questions) == 2
    assert all("date" in q for q in ask.questions)


def test_bad_date_is_asked_again_with_the_reason():
    request = TripRequest(
        origin="SFO",
        destination="Lisbon",
        end_date=date(2027, 3, 19),
        travelers=[Traveler(type="adult")],
    )
    ask = scripted("March 12", "2027-03-12")
    assert clarify(request, ask).start_date == date(2027, 3, 12)
    assert "not a date" in ask.questions[1]


def test_return_before_departure_is_asked_again():
    request = TripRequest(
        origin="SFO",
        destination="Lisbon",
        start_date=date(2027, 3, 12),
        travelers=[Traveler(type="adult")],
    )
    ask = scripted("2027-03-01", "2027-03-19")
    assert clarify(request, ask).end_date == date(2027, 3, 19)
    assert "on or after" in ask.questions[1]


def test_zero_travelers_is_asked_again():
    request = TripRequest(
        origin="SFO", destination="Lisbon", start_date=date(2027, 3, 12), end_date=date(2027, 3, 19)
    )
    ask = scripted("0", "", "1", "")
    assert clarify(request, ask).travelers == [Traveler(type="adult")]


def test_gives_up_after_max_attempts():
    ask = scripted("", "", "")
    with pytest.raises(ValueError, match="origin"):
        clarify(TripRequest(), ask, max_attempts=3)
