import json
from datetime import date, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from tripagent.config import Settings
from tripagent.extractor import load_prompt
from tripagent.models import (
    Activity,
    CarRental,
    DayPart,
    Findings,
    FlightOption,
    Itinerary,
    ItineraryDay,
    Meal,
    Stay,
    Traveler,
    TripRequest,
)
from tripagent.planner import (
    PlanningError,
    build_user_message,
    estimate_cost,
    find_problems,
    min_rooms,
    plan_trip,
)

START = date(2027, 3, 12)
TRIP = TripRequest(
    origin="SFO",
    destination="Lisbon",
    start_date=START,
    end_date=date(2027, 3, 15),
    travelers=[Traveler(type="adult"), Traveler(type="child", age=5)],
    diet_restrictions=["vegetarian"],
    budget_usd=6000,
)


def flight(number: str, price: int | None) -> FlightOption:
    return FlightOption(
        airlines=["TAP"],
        flight_numbers=[number],
        departure_airport="SFO",
        arrival_airport="LIS",
        departure_time="2027-03-12 19:15",
        arrival_time="2027-03-13 14:20",  # lands the next day
        duration_minutes=665,
        stops=0,
        price_usd=price,
        trip_type="round_trip",
    )


def stay(name: str, price: int | None) -> Stay:
    return Stay(
        name=name,
        area="Chiado",
        kind="hotel",
        why_it_fits="Family rooms",
        nightly_price_usd=price,
        url=f"https://example.com/{name}",
    )


CAR = CarRental(
    company="Europcar", pickup_location="LIS", daily_price_usd=100, url="https://example.com/car"
)
FINDINGS = Findings(
    flights=[flight("TP 1", 3000), flight("TP 2", 2000)],
    stays=[stay("a", 250), stay("b", None)],
)


def itinerary(days: int = 4, **overrides) -> Itinerary:
    empty = DayPart(activities=[], meal=None)
    fields = {
        "title": "Lisbon",
        "summary": "s",
        "flight_id": "flight-2",
        "stay_id": "stay-1",
        "rooms": 1,
        "car_rental_id": None,
        "car_rental_days": None,
        "choice_reason": "r",
        "days": [
            ItineraryDay(
                date=START + timedelta(days=n),
                title="d",
                morning=empty,
                afternoon=empty,
                evening=empty,
                estimated_spend_usd=100,
            )
            for n in range(days)
        ],
        "notes": [],
    }
    return Itinerary(**(fields | overrides))


def settings(model: str = "claude-opus-5-5") -> Settings:
    return Settings(anthropic_api_key=None, serpapi_key=None, model=model, max_agent_iterations=15)


def reply(parsed: Itinerary | None, stop_reason: str = "end_turn") -> SimpleNamespace:
    return SimpleNamespace(
        parsed_output=parsed,
        content=[SimpleNamespace(type="text", text="{}")],
        stop_reason=stop_reason,
        model="claude-opus-5-5",
        usage=SimpleNamespace(input_tokens=1000, output_tokens=100),
    )


def fake_client(*replies: SimpleNamespace) -> MagicMock:
    client = MagicMock()
    stream = client.beta.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = replies
    # `with` must not swallow exceptions, as a bare MagicMock would.
    client.beta.messages.stream.return_value.__exit__.return_value = False
    return client


# --- plan_trip --------------------------------------------------------------


def test_resolves_chosen_options_from_findings():
    client = fake_client(reply(itinerary()))
    result = plan_trip(TRIP, FINDINGS, client=client, settings=settings())
    assert result.flight == FINDINGS.flights[1]
    assert result.stay == FINDINGS.stays[0]
    assert result.car_rental is None
    assert result.attempts == 1
    assert result.usage.input_tokens == 1000


def test_sends_schema_prompt_options_and_notes():
    client = fake_client(reply(itinerary()))
    plan_trip(TRIP, FINDINGS, research_notes="Try Ao 26", client=client, settings=settings())
    kwargs = client.beta.messages.stream.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["output_format"] is Itinerary
    assert kwargs["system"] == load_prompt("planner")
    assert kwargs["fallbacks"] == "default"
    message = kwargs["messages"][0]["content"]
    for expected in ('"id": "flight-2"', '"id": "stay-1"', "vegetarian", "Try Ao 26"):
        assert expected in message


def test_no_fallback_on_models_without_support():
    client = fake_client(reply(itinerary()))
    plan_trip(TRIP, FINDINGS, client=client, settings=settings("claude-haiku-5-5"))
    assert "fallbacks" not in client.beta.messages.stream.call_args.kwargs


def test_notes_section_is_left_out_when_empty():
    assert "<research_notes>" not in build_user_message(TRIP, FINDINGS, "  ")


def test_each_flight_carries_its_hotel_nights():
    same_day = flight("TP 3", 2500).model_copy(update={"arrival_time": "2027-03-12 22:00"})
    findings = Findings(flights=[FINDINGS.flights[0], same_day])
    message = build_user_message(TRIP, findings)
    options = json.loads(message.split("<options>")[1].split("</options>")[0])
    assert [f["hotel_nights"] for f in options["flights"]] == [2, 3]


def test_problems_are_sent_back_once_and_usage_is_summed():
    client = fake_client(reply(itinerary(days=3)), reply(itinerary()))
    result = plan_trip(TRIP, FINDINGS, client=client, settings=settings())
    assert result.attempts == 2
    assert result.usage.input_tokens == 2000
    messages = client.beta.messages.stream.call_args.kwargs["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert "2027-03-15" in messages[-1]["content"]


def test_gives_up_when_the_second_attempt_is_still_wrong():
    client = fake_client(reply(itinerary(days=3)), reply(itinerary(days=3)))
    with pytest.raises(PlanningError, match="after 2 attempts"):
        plan_trip(TRIP, FINDINGS, client=client, settings=settings())


def test_removes_links_that_were_not_in_the_research():
    plan = itinerary()
    plan.days[1].evening = DayPart(
        activities=[Activity(name="Invented", details="d", url="https://made-up.example")],
        meal=Meal(suggestion="Ao 26", diet_note="vegan", url="https://ao26.example"),
    )
    result = plan_trip(
        TRIP,
        FINDINGS,
        research_notes="[Ao 26](https://ao26.example)",
        client=fake_client(reply(plan)),
        settings=settings(),
    )
    evening = result.itinerary.days[1].evening
    assert evening.activities[0].url is None
    assert evening.meal.url == "https://ao26.example"
    assert result.removed_links == ["https://made-up.example"]


def test_incomplete_request_is_rejected_without_calling_the_api():
    client = fake_client()
    with pytest.raises(ValueError, match="origin"):
        plan_trip(TripRequest(), FINDINGS, client=client, settings=settings())
    client.beta.messages.stream.assert_not_called()


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens", "end_turn"])
def test_reply_without_an_itinerary_raises(stop_reason):
    client = fake_client(reply(None, stop_reason))
    with pytest.raises(PlanningError):
        plan_trip(TRIP, FINDINGS, client=client, settings=settings())


def test_truncated_json_becomes_planning_error():
    client = fake_client()
    with pytest.raises(ValidationError) as caught:
        Itinerary.model_validate_json('{"title": "Lis')
    stream = client.beta.messages.stream.return_value.__enter__.return_value
    stream.get_final_message.side_effect = caught.value
    with pytest.raises(PlanningError, match="incomplete or invalid"):
        plan_trip(TRIP, FINDINGS, client=client, settings=settings())


# --- find_problems ----------------------------------------------------------


def test_valid_itinerary_has_no_problems():
    assert find_problems(itinerary(), TRIP, FINDINGS) == []


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"flight_id": "flight-9"}, "flight-9"),
        ({"rooms": 0}, "at least 1"),
        ({"rooms": None}, "at least 1"),
        ({"rooms": 3}, "no more than 2"),
        ({"stay_id": None}, "`stay_id` is null"),
        ({"car_rental_id": "car-1"}, "none are listed"),
    ],
)
def test_bad_option_ids_are_reported(overrides, expected):
    [problem] = find_problems(itinerary(**overrides), TRIP, FINDINGS)
    assert expected in problem


@pytest.mark.parametrize(
    ("days", "fine"), [(None, True), (1, True), (2, True), (0, False), (3, False)]
)
def test_car_rental_days_must_fit_the_trip(days, fine):
    plan = itinerary(car_rental_id="car-1", car_rental_days=days)
    problems = find_problems(plan, TRIP, FINDINGS.model_copy(update={"car_rentals": [CAR]}))
    if fine:
        assert problems == []
    else:
        # flight-2 lands on the 13th and the trip ends on the 15th: two rental days
        [problem] = problems
        assert "between 1 and 2" in problem


def test_null_ids_are_fine_when_research_found_nothing():
    plan = itinerary(flight_id=None, stay_id=None, rooms=None)
    assert find_problems(plan, TRIP, Findings()) == []


# --- estimate_cost ----------------------------------------------------------


def test_cost_counts_nights_from_landing():
    cost = estimate_cost(itinerary(), TRIP, FINDINGS.flights[1], FINDINGS.stays[0], CAR)
    assert cost.nights == 2  # lands on the 13th, leaves on the 15th
    assert (cost.flights, cost.stay, cost.car_rental, cost.daily_spend) == (2000, 500, 200, 400)
    assert cost.car_days == 2  # no days chosen: the car is kept for the whole trip
    assert cost.total == 3100
    assert cost.unpriced == []


def test_car_cost_uses_the_days_the_plan_needs_it():
    plan = itinerary(car_rental_id="car-1", car_rental_days=1)
    cost = estimate_cost(plan, TRIP, FINDINGS.flights[1], FINDINGS.stays[0], CAR)
    assert (cost.car_days, cost.car_rental) == (1, 100)


def test_car_without_a_daily_price_is_unpriced():
    unpriced = CAR.model_copy(update={"daily_price_usd": None})
    cost = estimate_cost(itinerary(), TRIP, FINDINGS.flights[1], FINDINGS.stays[0], unpriced)
    assert cost.car_rental is None
    assert cost.unpriced == ["car rental"]


def test_cost_lists_parts_without_a_price():
    trip = TRIP.model_copy(update={"needs_car": True})
    cost = estimate_cost(itinerary(), trip, None, FINDINGS.stays[1], None)
    assert cost.nights == 3  # no flight: count from start_date
    assert cost.unpriced == ["flights", "stay", "car rental"]
    assert cost.total == 400


def test_one_way_fare_is_not_counted_as_the_whole_flight_cost():
    one_way = FINDINGS.flights[1].model_copy(update={"trip_type": "one_way"})
    cost = estimate_cost(itinerary(), TRIP, one_way, FINDINGS.stays[0], None)
    assert cost.unpriced == ["return flight"]
    assert cost.is_minimum


def test_cost_flags_starting_prices():
    from_stay = FINDINGS.stays[0].model_copy(update={"is_starting_price": True})
    from_car = CAR.model_copy(update={"is_starting_price": True})
    cost = estimate_cost(itinerary(), TRIP, FINDINGS.flights[1], from_stay, from_car)
    assert cost.starting_prices == ["stay", "car rental"]
    assert cost.is_minimum
    assert cost.total == 3100  # flagged, not inflated with a guess
    firm = estimate_cost(itinerary(), TRIP, FINDINGS.flights[1], FINDINGS.stays[0], CAR)
    assert not firm.is_minimum


# --- rooms ------------------------------------------------------------------


def party(adults: int, *child_ages: int | None, infants: int = 0) -> TripRequest:
    travelers = [
        *[Traveler(type="adult")] * adults,
        *[Traveler(type="child", age=age) for age in child_ages],
        *[Traveler(type="infant")] * infants,
    ]
    return TRIP.model_copy(update={"travelers": travelers})


@pytest.mark.parametrize(
    ("trip", "sleeps", "rooms"),
    [
        (party(1), None, 1),
        (party(6), None, 3),
        (party(3), None, 2),
        (party(2, 5, 9), None, 1),  # two young children share
        (party(2, 5, 10), None, 2),  # a 10-year-old does not
        (party(2, 3, 4, 5), None, 2),  # at most two share per room
        (party(2, None, None), None, 1),  # unknown ages: lowest possible count
        (party(2, infants=1), None, 1),
        (party(6), 6, 1),  # a stated capacity beats the default
        (party(6), 4, 2),
        (party(2, 5, 9), 2, 2),
        (party(2, 5, 9, infants=1), 4, 1),
    ],
)
def test_min_rooms(trip, sleeps, rooms):
    assert min_rooms(trip, stay("a", 100).model_copy(update={"sleeps": sleeps})) == rooms


def test_stay_cost_covers_every_room():
    cost = estimate_cost(itinerary(rooms=3), party(6), None, FINDINGS.stays[0], None)
    assert (cost.rooms, cost.nights) == (3, 3)
    assert cost.stay == 3 * 3 * 250


def test_claude_sees_the_price_for_the_whole_party():
    message = build_user_message(party(6), FINDINGS)
    options = json.loads(message.split("<options>")[1].split("</options>")[0])
    assert [(s["min_rooms"], s["party_nightly_usd"]) for s in options["stays"]] == [
        (3, 750),
        (3, None),
    ]


def test_too_few_rooms_is_sent_back_to_fix():
    client = fake_client(reply(itinerary(rooms=1)), reply(itinerary(rooms=3)))
    result = plan_trip(party(6), FINDINGS, client=client, settings=settings())
    assert result.attempts == 2
    assert result.cost.rooms == 3
    sent = client.beta.messages.stream.call_args.kwargs["messages"][-1]["content"]
    assert "at least 3" in sent
