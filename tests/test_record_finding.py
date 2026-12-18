from concurrent.futures import ThreadPoolExecutor

import pytest
from pydantic import ValidationError

from tripagent.tools.record_finding import (
    TOOL_DEFINITION,
    FindingsStore,
    RecordFindingInput,
    run_tool,
)

FLIGHT = {
    "airlines": ["TAP Air Portugal"],
    "flight_numbers": ["TP 238"],
    "departure_airport": "SFO",
    "trip_type": "round_trip",
    "arrival_airport": "LIS",
    "departure_time": "2027-03-12 18:05",
    "arrival_time": "2027-03-13 13:55",
    "duration_minutes": 710,
    "stops": 0,
    "price_usd": 4306,
    "booking_url": "https://www.google.com/travel/flights?x",
}
STAY = {
    "name": "Martinhal Lisbon Chiado",
    "area": "Chiado",
    "kind": "hotel",
    "why_it_fits": "Family suites and a kids' club in a central, walkable area.",
    "nightly_price_usd": 420,
    "price_note": "Booking.com, family suite, March",
    "url": "https://www.martinhal.com/lisbon-chiado/",
}
CAR = {
    "company": "Europcar",
    "pickup_location": "LIS airport",
    "car_class": "compact",
    "notes": "Child seats on request.",
    "url": "https://www.europcar.com/",
}


def test_records_all_kinds_in_one_call():
    store = FindingsStore()
    message = run_tool({"flights": [FLIGHT], "stays": [STAY], "car_rentals": [CAR]}, store=store)
    findings = store.snapshot()
    assert findings.flights[0].flight_numbers == ["TP 238"]
    assert findings.stays[0].nightly_price_usd == 420
    assert findings.car_rentals[0].daily_price_usd is None
    assert "1 flights, 1 stays, 1 car rentals" in message


def test_later_calls_add_to_earlier_ones():
    store = FindingsStore()
    run_tool({"stays": [STAY]}, store=store)
    message = run_tool({"stays": [{**STAY, "name": "Other"}]}, store=store)
    assert [s.name for s in store.snapshot().stays] == ["Martinhal Lisbon Chiado", "Other"]
    assert "Totals so far: 0 flights, 2 stays" in message


@pytest.mark.parametrize(
    "tool_input",
    [
        {},  # nothing to record
        {"stays": [{**STAY, "kind": "castle"}]},
        {"stays": [{**STAY, "nightly_price_usd": -5}]},
        {"stays": [{k: v for k, v in STAY.items() if k != "url"}]},
        {"car_rentals": [{**CAR, "rating": 5}]},  # unknown field
        {"hotels": [STAY]},
    ],
)
def test_invalid_input_raises_and_records_nothing(tool_input):
    store = FindingsStore()
    with pytest.raises(ValidationError):
        run_tool(tool_input, store=store)
    assert store.snapshot().is_empty


def test_snapshot_is_a_copy():
    store = FindingsStore()
    run_tool({"stays": [STAY]}, store=store)
    store.snapshot().stays.clear()
    assert len(store.snapshot().stays) == 1


def test_parallel_calls_all_land():
    store = FindingsStore()
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: run_tool({"stays": [STAY]}, store=store), range(20)))
    assert len(store.snapshot().stays) == 20


def test_tool_definition_schema():
    assert TOOL_DEFINITION["name"] == "record_finding"
    schema = TOOL_DEFINITION["input_schema"]
    assert schema == RecordFindingInput.model_json_schema()
    assert set(schema["properties"]) == {"flights", "stays", "car_rentals"}
    assert schema["additionalProperties"] is False
