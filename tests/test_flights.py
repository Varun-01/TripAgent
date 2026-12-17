import copy
import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from tripagent.config import Settings
from tripagent.tools.flights import (
    TOOL_DEFINITION,
    FlightCache,
    FlightSearchError,
    FlightSearchInput,
    build_params,
    parse_response,
    run_tool,
    search_flights,
)

FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures" / "serpapi_flights_sfo_lis.json").read_text()
)
QUERY = FlightSearchInput(
    origin="SFO",
    destination="LIS",
    outbound_date=date(2027, 3, 12),
    return_date=date(2027, 3, 19),
    adults=2,
    children=2,
)


def mock_client(payload: dict, status: int = 200, calls: list | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        return httpx.Response(status, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler))


# --- input / params ---


def test_build_params_round_trip():
    params = build_params(QUERY)
    assert params["engine"] == "google_flights"
    assert params["type"] == "1"
    assert params["return_date"] == "2027-03-19"
    assert (params["adults"], params["children"]) == ("2", "2")
    assert params["currency"] == "USD"
    assert "stops" not in params and "api_key" not in params


def test_build_params_one_way_with_filters():
    query = FlightSearchInput(
        origin="SFO,OAK",
        destination="LIS",
        outbound_date=date(2027, 3, 12),
        travel_class="business",
        max_stops=0,
        max_price_usd=900,
    )
    params = build_params(query)
    assert params["type"] == "2"
    assert "return_date" not in params
    assert params["departure_id"] == "SFO,OAK"
    assert (params["travel_class"], params["stops"], params["max_price"]) == ("3", "1", "900")


@pytest.mark.parametrize(
    "overrides",
    [
        {"origin": "San Francisco"},
        {"origin": "sfo"},
        {"return_date": "2027-03-01"},
        {"adults": 0},
        {"unknown": 1},
    ],
)
def test_input_rejects_bad_values(overrides):
    base = {"origin": "SFO", "destination": "LIS", "outbound_date": "2027-03-12"}
    with pytest.raises(ValidationError):
        FlightSearchInput.model_validate(base | overrides)


def test_tool_definition_schema():
    schema = TOOL_DEFINITION["input_schema"]
    assert TOOL_DEFINITION["name"] == "search_flights"
    assert set(schema["required"]) == {"origin", "destination", "outbound_date"}


# --- response parsing ---


def test_parse_response_trims_and_orders_best_first():
    result = parse_response(FIXTURE, QUERY)  # recorded SFO→LIS round trip, 2 adults + 2 kids
    assert result.trip_type == "round_trip"
    assert {o.trip_type for o in result.options} == {"round_trip"}
    assert [o.price_usd for o in result.options] == [3418, 3418, 4306, 3708, 3717]
    assert [o.is_best for o in result.options] == [True, True, True, False, False]
    first = result.options[0]
    assert first.airlines == ["British Airways"]
    assert first.flight_numbers == ["BA 284", "BA 510"]
    assert (first.departure_airport, first.arrival_airport) == ("SFO", "LIS")
    assert (first.departure_time, first.arrival_time) == ("2027-03-12 17:25", "2027-03-13 17:55")
    assert (first.stops, first.layover_airports, first.duration_minutes) == (1, ["LHR"], 990)
    assert first.travel_class == "Economy"
    assert first.booking_url == FIXTURE["search_metadata"]["google_flights_url"]
    nonstop = result.options[2]
    assert (nonstop.flight_numbers, nonstop.stops) == (["TP 238"], 0)
    assert result.options[3].airlines == ["American", "British Airways"]
    assert (result.lowest_price_usd, result.price_level) == (3418, "typical")
    assert result.typical_price_range_usd == [2000, 4500]


def test_parse_response_skips_malformed_results():
    data = copy.deepcopy(FIXTURE)
    data["best_flights"][0]["flights"] = []
    del data["best_flights"][1]["flights"][0]["departure_airport"]
    prices = [o.price_usd for o in parse_response(data, QUERY).options]
    assert prices == [4306, 3708, 3717, 3796, 3975]


def test_parse_response_respects_max_results():
    query = QUERY.model_copy(update={"max_results": 1})
    assert len(parse_response(FIXTURE, query).options) == 1


def test_parse_response_no_results_is_empty_not_error():
    data = {"error": "Google Flights hasn't returned any results for this query."}
    assert parse_response(data, QUERY).options == []


def test_parse_response_raises_on_api_error():
    with pytest.raises(FlightSearchError, match="Invalid API key"):
        parse_response({"error": "Invalid API key."}, QUERY)


# --- search + cache ---


def test_search_sends_key_and_caches(tmp_path):
    calls: list[httpx.Request] = []
    cache = FlightCache(tmp_path)
    client = mock_client(FIXTURE, calls=calls)

    first = search_flights(QUERY, api_key="secret", http_client=client, cache=cache)
    second = search_flights(QUERY, api_key="secret", http_client=client, cache=cache)

    assert len(calls) == 1
    assert calls[0].url.params["api_key"] == "secret"
    assert not first.from_cache and second.from_cache
    assert first.options == second.options
    assert all("secret" not in p.read_text() for p in tmp_path.iterdir())


def test_cache_expires(tmp_path):
    cache = FlightCache(tmp_path, ttl_seconds=-1)
    cache.put(build_params(QUERY), FIXTURE)
    assert cache.get(build_params(QUERY)) is None


EMPTY = {"error": "Google Flights hasn't returned any results for this query."}


def sequence_client(*payloads: dict, calls: list) -> httpx.Client:
    """Answers with each payload in turn."""
    remaining = iter(payloads)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json=next(remaining))

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_empty_result_is_retried_once_and_the_retry_is_cached(tmp_path):
    calls: list[httpx.Request] = []
    cache = FlightCache(tmp_path)
    client = sequence_client(EMPTY, FIXTURE, calls=calls)
    result = search_flights(QUERY, api_key="k", http_client=client, cache=cache)
    assert len(result.options) == 5
    assert result.note is None
    assert ["no_cache" in call.url.params for call in calls] == [False, True]
    again = search_flights(QUERY, api_key="k", http_client=client, cache=cache)
    assert again.from_cache and len(calls) == 2


def test_result_still_empty_after_retry_is_flagged_and_not_cached(tmp_path):
    calls: list[httpx.Request] = []
    client = sequence_client(EMPTY, EMPTY, calls=calls)
    result = search_flights(QUERY, api_key="k", http_client=client, cache=FlightCache(tmp_path))
    assert result.options == []
    assert "failed search" in result.note
    assert len(calls) == 2
    assert not list(tmp_path.iterdir())


def test_empty_response_already_in_the_cache_is_ignored(tmp_path):
    cache = FlightCache(tmp_path)
    cache.put(build_params(QUERY), EMPTY)
    result = search_flights(QUERY, api_key="k", http_client=mock_client(FIXTURE), cache=cache)
    assert result.options and not result.from_cache


def test_errors_are_not_cached(tmp_path):
    cache = FlightCache(tmp_path)
    client = mock_client({"error": "Invalid API key."}, status=401)
    with pytest.raises(FlightSearchError):
        search_flights(QUERY, api_key="bad", http_client=client, cache=cache)
    assert not list(tmp_path.iterdir())


def test_http_error_without_body_message():
    client = mock_client({}, status=500)
    with pytest.raises(FlightSearchError, match="HTTP 500"):
        search_flights(QUERY, api_key="k", http_client=client)


def test_network_error_is_wrapped():
    def handler(request):
        raise httpx.ConnectError("boom")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    with pytest.raises(FlightSearchError, match="Could not reach SerpAPI"):
        search_flights(QUERY, api_key="k", http_client=client)


def test_missing_key_raises():
    with pytest.raises(FlightSearchError, match="SERPAPI_KEY"):
        search_flights(QUERY, api_key=None, http_client=mock_client(FIXTURE))


# --- tool handler ---


def test_run_tool_returns_json(tmp_path):
    settings = Settings(
        anthropic_api_key=None, serpapi_key="k", model="claude-opus-5-5", max_agent_iterations=15
    )
    out = run_tool(
        {"origin": "SFO", "destination": "LIS", "outbound_date": "2027-03-12", "max_results": 2},
        settings=settings,
        http_client=mock_client(FIXTURE),
        cache=FlightCache(tmp_path),
    )
    data = json.loads(out)
    assert data["trip_type"] == "one_way"
    assert len(data["options"]) == 2
    assert data["options"][0]["trip_type"] == "one_way"
