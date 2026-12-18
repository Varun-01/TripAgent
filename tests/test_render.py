import io
from datetime import date

import pytest
from rich.console import Console

from tripagent.agent import Usage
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
from tripagent.planner import PlanResult, estimate_cost
from tripagent.render import (
    TripFile,
    default_output_dir,
    print_plan,
    save_plan,
    save_research,
    to_markdown,
)

TRIP = TripRequest(
    origin="SFO",
    destination="Lisbon",
    start_date=date(2027, 3, 12),
    end_date=date(2027, 3, 14),
    travelers=[Traveler(type="adult"), Traveler(type="child", age=5), Traveler(type="child")],
    diet_restrictions=["vegetarian"],
    budget_usd=6000,
)
FLIGHT = FlightOption(
    airlines=["TAP"],
    flight_numbers=["TP 238"],
    departure_airport="SFO",
    arrival_airport="LIS",
    departure_time="2027-03-12 19:15",
    arrival_time="2027-03-13 14:20",
    duration_minutes=665,
    stops=0,
    price_usd=3925,
    trip_type="round_trip",
    booking_url="https://google.example/flights",
)
EMPTY = DayPart(activities=[], meal=None)


def stay(price: int | None = 185) -> Stay:
    return Stay(
        name="Novotel",
        area="Sete Rios",
        kind="hotel",
        why_it_fits="Family rooms.",
        nightly_price_usd=price,
        url="https://hotel.example",
    )


def make_plan(nightly: int | None = 185) -> PlanResult:
    evening = DayPart(
        activities=[
            Activity(name="Park [bold]", details="Play <b>here</b>.", url="javascript:alert(1)")
        ],
        meal=Meal(suggestion="PSI", diet_note="All vegan", url="https://psi.example/a_(b)"),
    )
    days = [
        ItineraryDay(
            date=date(2027, 3, day),
            title=f"Title {day}",
            morning=EMPTY,
            afternoon=EMPTY,
            evening=evening if day == 13 else EMPTY,
            estimated_spend_usd=100,
        )
        for day in (12, 13, 14)
    ]
    itinerary = Itinerary(
        title="Lisbon with kids",
        summary="Easy days.",
        flight_id="flight-1",
        stay_id="stay-1",
        rooms=1,
        car_rental_id=None,
        car_rental_days=None,
        choice_reason="Good fit.",
        days=days,
        notes=["Check the return flight."],
    )
    chosen = stay(nightly)
    return PlanResult(
        itinerary=itinerary,
        flight=FLIGHT,
        stay=chosen,
        car_rental=None,
        cost=estimate_cost(itinerary, TRIP, FLIGHT, chosen, None),
        usage=Usage(),
        attempts=1,
    )


def terminal(plan: PlanResult, trip: TripRequest = TRIP) -> str:
    console = Console(file=io.StringIO(), width=100)
    print_plan(console, trip, plan)
    return console.file.getvalue()


@pytest.mark.parametrize("view", [terminal, lambda plan: to_markdown(TRIP, plan)])
def test_both_views_show_the_plan(view):
    output = view(make_plan())
    for expected in (
        "Lisbon with kids",
        "1 adult, 2 children",
        "TP 238",
        "Sat, Mar 13 14:20",
        "11h 05m, nonstop",
        "Novotel",
        "Title 13",
        "PSI",
        "All vegan",
        "Stay (1 room, 1 night at about $185)",
        "about $4,410",  # 3925 + 185 + 3 * 100
        "about $1,590 to spare",
        "Check the return flight.",
    ):
        assert expected in output


def test_markdown_links_only_http_and_escapes_text():
    markdown = to_markdown(TRIP, make_plan())
    assert "[PSI](<https://psi.example/a_(b)>)" in markdown
    assert "javascript:" not in markdown
    assert r"Park \[bold\]" in markdown
    assert "<b>" not in markdown.replace(r"\<b", "")


def test_terminal_does_not_interpret_markup_in_text():
    assert "Park [bold]" in terminal(make_plan())


def test_missing_price_makes_the_total_a_lower_bound():
    markdown = to_markdown(TRIP, make_plan(nightly=None))
    assert "| Stay (1 room, 1 night) | no price found |" in markdown
    assert "at least $4,225" in markdown
    assert "no price was found for: stay" in markdown


def test_starting_price_makes_the_total_a_lower_bound():
    plan = make_plan()
    plan.stay = plan.stay.model_copy(update={"is_starting_price": True})
    plan.cost = estimate_cost(plan.itinerary, TRIP, plan.flight, plan.stay, None)
    for output in (to_markdown(TRIP, plan), " ".join(terminal(plan).split())):
        assert "Stay (1 room, 1 night from $185)" in output
        assert "at least $185" in output
        assert "at least $4,410" in output
        assert "only a starting price was found for: stay" in output
        assert "to spare" not in output


def test_car_row_shows_days_and_daily_rate():
    plan = make_plan()
    plan.itinerary.car_rental_id, plan.itinerary.car_rental_days = "car-1", 1
    plan.car_rental = CarRental(
        company="Hertz", pickup_location="LIS", daily_price_usd=45, url="https://car.example"
    )
    plan.cost = estimate_cost(plan.itinerary, TRIP, plan.flight, plan.stay, plan.car_rental)
    markdown = to_markdown(TRIP, plan)
    assert "| Car rental (1 day at about $45 a day, before taxes and fees) | $45 |" in markdown
    assert "about $4,455" in markdown


def test_budget_line_when_over_or_absent():
    over = TRIP.model_copy(update={"budget_usd": 4000})
    assert "Over your $4,000 budget by about $410" in to_markdown(over, make_plan())
    none = TRIP.model_copy(update={"budget_usd": None})
    assert "budget" not in to_markdown(none, make_plan())
    assert "budget" not in terminal(make_plan(), none)


def test_saved_json_round_trips(tmp_path):
    plan, findings = make_plan(), Findings(flights=[FLIGHT], stays=[stay()])
    md_path, json_path = save_plan(tmp_path / "new", TRIP, findings, "notes", plan)
    saved = TripFile.model_validate_json(json_path.read_text())
    assert saved.request == TRIP
    assert saved.itinerary == plan.itinerary
    assert saved.findings == findings
    assert saved.cost == plan.cost
    assert '"total": 4410' in json_path.read_text()
    assert md_path.read_text() == to_markdown(TRIP, plan)


def test_research_can_be_saved_before_planning(tmp_path):
    saved = TripFile.model_validate_json(
        save_research(tmp_path, TRIP, Findings(flights=[FLIGHT]), "notes").read_text()
    )
    assert saved.itinerary is None
    assert saved.research_notes == "notes"


def test_default_folder_is_readable_and_never_reused(tmp_path):
    trip = TRIP.model_copy(update={"destination": "São Paulo, Brazil"})
    first = default_output_dir(trip, tmp_path)
    assert first.name == "sao-paulo-brazil-2027-03-12"
    save_research(first, trip, Findings(), "")
    assert default_output_dir(trip, tmp_path).name == "sao-paulo-brazil-2027-03-12-2"


def test_room_count_is_shown_with_its_assumption():
    plan = make_plan()
    plan.itinerary.rooms = 2
    plan.cost = estimate_cost(plan.itinerary, TRIP, plan.flight, plan.stay, None)
    for output in (to_markdown(TRIP, plan), " ".join(terminal(plan).split())):
        assert "Stay (2 rooms, 1 night at about $185 each)" in output
        assert "$370" in output
        assert "up to 2 children under 10 sharing" in output

    plan.stay = plan.stay.model_copy(update={"sleeps": 2})
    assert "sharing" not in to_markdown(TRIP, plan)


def test_one_way_fare_is_labelled_and_never_looks_within_budget():
    plan = make_plan()
    plan.flight = FLIGHT.model_copy(update={"trip_type": "one_way"})
    plan.cost = estimate_cost(plan.itinerary, TRIP, plan.flight, plan.stay, None)
    markdown = to_markdown(TRIP, plan)
    assert "Flights (outbound only, return not included, whole party)" in markdown
    assert "no price was found for: return flight" in markdown
    assert "to spare" not in markdown
