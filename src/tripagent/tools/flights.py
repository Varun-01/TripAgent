"""search_flights tool: SerpAPI's Google Flights engine, trimmed and disk-cached.

The research agent calls this with airport codes and dates; it gets back a short list
of `FlightOption`s (airline, times, stops, price, link) instead of SerpAPI's full
response. Successful responses are cached on disk so repeated dev runs don't spend
free-tier searches.

Empty results: SerpAPI sometimes reports no flights for routes that have plenty, so an
empty answer is retried once, never cached, and passed on with a note saying it may be
a failed search.

Round trips: Google Flights returns *outbound* options first, priced as the round-trip
total; picking the return leg needs a second call with `departure_token`. We stop at
the first call — the price and outbound times are enough to compare options, and it
halves quota use.

Docs: https://serpapi.com/google-flights-api
"""

from __future__ import annotations

import hashlib
import json
import time
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from typing import Any, Literal, Self

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from tripagent.config import Settings, load_settings
from tripagent.models import FlightOption, TripType

TOOL_NAME = "search_flights"
SERPAPI_URL = "https://serpapi.com/search"
DEFAULT_CACHE_DIR = Path(".cache/serpapi")
DEFAULT_CACHE_TTL_SECONDS = 24 * 60 * 60
REQUEST_TIMEOUT_SECONDS = 60.0  # SerpAPI scrapes live; responses can take a while.

TRAVEL_CLASS_CODES = {"economy": 1, "premium_economy": 2, "business": 3, "first": 4}
# SerpAPI `stops`: 0 = any, 1 = nonstop only, 2 = up to 1 stop, 3 = up to 2 stops.
MAX_STOPS_CODES = {0: 1, 1: 2, 2: 3}

# SerpAPI reports "no flights" as an error string rather than an empty list.
_NO_RESULTS_MARKERS = ("hasn't returned any results", "no results")

EMPTY_RESULT_NOTE = (
    "No flights came back, even after a retry. This can be a failed search rather than a "
    "route without flights, so do not say that no flights exist. Give the traveler "
    "google_flights_url, if present, to check."
)

AIRPORT_ID_PATTERN = r"^[A-Z]{3}(,[A-Z]{3})*$"


class FlightSearchError(RuntimeError):
    """The flight search could not be completed (bad key, network, API error)."""


class FlightSearchInput(BaseModel):
    """Arguments the agent passes to `search_flights`. Its JSON schema is the tool schema."""

    model_config = ConfigDict(extra="forbid")

    origin: str = Field(
        pattern=AIRPORT_ID_PATTERN,
        description="IATA airport code(s) to depart from, uppercase, e.g. 'SFO'. Use a "
        "comma-separated list to search several airports at once, e.g. 'SFO,OAK,SJC'.",
    )
    destination: str = Field(
        pattern=AIRPORT_ID_PATTERN,
        description="IATA airport code(s) to fly to, e.g. 'LIS'. Comma-separate for several.",
    )
    outbound_date: date = Field(description="Departure date, YYYY-MM-DD.")
    return_date: date | None = Field(
        default=None,
        description="Return date, YYYY-MM-DD, for a round trip. Omit for one way.",
    )
    adults: int = Field(default=1, ge=1, le=9)
    children: int = Field(default=0, ge=0, le=8, description="Ages 2–11.")
    infants_in_seat: int = Field(default=0, ge=0, le=8)
    infants_on_lap: int = Field(default=0, ge=0, le=8)
    travel_class: Literal["economy", "premium_economy", "business", "first"] = "economy"
    max_stops: Literal[0, 1, 2] | None = Field(
        default=None, description="0 for nonstop only, 1 or 2 for at most that many stops."
    )
    max_price_usd: int | None = Field(default=None, gt=0)
    max_results: int = Field(
        default=5, ge=1, le=10, description="How many options to return, best first."
    )

    @model_validator(mode="after")
    def _check_dates(self) -> Self:
        if self.return_date and self.return_date < self.outbound_date:
            raise ValueError("return_date is before outbound_date")
        return self


TOOL_DEFINITION: dict[str, Any] = {
    "name": TOOL_NAME,
    "description": (
        "Search Google Flights for live prices. Returns up to max_results options with "
        "airlines, flight numbers, local departure/arrival times, total duration, stops, "
        "price in USD for the whole party, and a Google Flights link. With a return_date, "
        "options are the outbound flights and the price is the round-trip total. "
        "Use IATA airport codes, not city names."
    ),
    "input_schema": FlightSearchInput.model_json_schema(),
}


class FlightSearchResult(BaseModel):
    """What the tool returns to the agent."""

    options: list[FlightOption]
    trip_type: TripType
    lowest_price_usd: int | None = None
    price_level: str | None = Field(
        default=None, description="Google's verdict on current prices: low, typical or high."
    )
    typical_price_range_usd: list[int] | None = None
    google_flights_url: str | None = None
    note: str | None = None
    from_cache: bool = False


# --- request / response mapping ---------------------------------------------------------


def build_params(query: FlightSearchInput) -> dict[str, str]:
    """SerpAPI query parameters for `query`, without the API key."""
    params: dict[str, str] = {
        "engine": "google_flights",
        "departure_id": query.origin,
        "arrival_id": query.destination,
        "outbound_date": query.outbound_date.isoformat(),
        "type": "1" if query.return_date else "2",
        "currency": "USD",
        "hl": "en",
        "gl": "us",
        "adults": str(query.adults),
        "children": str(query.children),
        "infants_in_seat": str(query.infants_in_seat),
        "infants_on_lap": str(query.infants_on_lap),
        "travel_class": str(TRAVEL_CLASS_CODES[query.travel_class]),
    }
    if query.return_date:
        params["return_date"] = query.return_date.isoformat()
    if query.max_stops is not None:
        params["stops"] = str(MAX_STOPS_CODES[query.max_stops])
    if query.max_price_usd is not None:
        params["max_price"] = str(query.max_price_usd)
    return params


def _to_option(
    raw: dict[str, Any], *, trip_type: TripType, is_best: bool, url: str | None
) -> FlightOption:
    legs = raw["flights"]
    first, last = legs[0], legs[-1]
    airlines = list(dict.fromkeys(leg["airline"] for leg in legs if leg.get("airline")))
    return FlightOption(
        airlines=airlines,
        flight_numbers=[leg["flight_number"] for leg in legs if leg.get("flight_number")],
        departure_airport=first["departure_airport"]["id"],
        arrival_airport=last["arrival_airport"]["id"],
        departure_time=first["departure_airport"]["time"],
        arrival_time=last["arrival_airport"]["time"],
        duration_minutes=raw.get("total_duration") or sum(leg["duration"] for leg in legs),
        stops=len(legs) - 1,
        layover_airports=[lay["id"] for lay in raw.get("layovers", []) if lay.get("id")],
        travel_class=first.get("travel_class"),
        price_usd=raw.get("price"),
        trip_type=trip_type,
        is_best=is_best,
        booking_url=url,
    )


def parse_response(
    data: dict[str, Any], query: FlightSearchInput, *, from_cache: bool = False
) -> FlightSearchResult:
    """Trim a SerpAPI Google Flights response to what the agent needs."""
    trip_type: TripType = "round_trip" if query.return_date else "one_way"
    url = data.get("search_metadata", {}).get("google_flights_url")

    if error := data.get("error"):
        if any(marker in error.lower() for marker in _NO_RESULTS_MARKERS):
            return FlightSearchResult(
                options=[], trip_type=trip_type, google_flights_url=url, from_cache=from_cache
            )
        raise FlightSearchError(f"SerpAPI error: {error}")

    tagged = [(raw, True) for raw in data.get("best_flights", [])] + [
        (raw, False) for raw in data.get("other_flights", [])
    ]
    options: list[FlightOption] = []
    for raw, is_best in tagged:
        if len(options) == query.max_results:
            break
        try:
            options.append(_to_option(raw, trip_type=trip_type, is_best=is_best, url=url))
        except (KeyError, IndexError, TypeError, ValidationError):
            continue  # skip a malformed result rather than failing the whole search

    insights = data.get("price_insights", {})
    return FlightSearchResult(
        options=options,
        trip_type=trip_type,
        lowest_price_usd=insights.get("lowest_price"),
        price_level=insights.get("price_level"),
        typical_price_range_usd=insights.get("typical_price_range"),
        google_flights_url=url,
        from_cache=from_cache,
    )


# --- disk cache -------------------------------------------------------------------------


class FlightCache:
    """Raw SerpAPI responses on disk, keyed by request parameters (never the API key)."""

    def __init__(
        self, directory: Path = DEFAULT_CACHE_DIR, ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS
    ) -> None:
        self.directory = directory
        self.ttl_seconds = ttl_seconds

    def _path(self, params: dict[str, str]) -> Path:
        key = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:32]
        return self.directory / f"flights-{key}.json"

    def get(self, params: dict[str, str]) -> dict[str, Any] | None:
        path = self._path(params)
        if not path.exists() or time.time() - path.stat().st_mtime > self.ttl_seconds:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def put(self, params: dict[str, str], data: dict[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path(params).write_text(json.dumps(data), encoding="utf-8")


# --- entry points -----------------------------------------------------------------------


def _fetch(params: dict[str, str], api_key: str, http_client: httpx.Client) -> dict[str, Any]:
    try:
        response = http_client.get(
            SERPAPI_URL, params={**params, "api_key": api_key}, timeout=REQUEST_TIMEOUT_SECONDS
        )
    except httpx.HTTPError as exc:
        raise FlightSearchError(f"Could not reach SerpAPI: {type(exc).__name__}") from exc
    try:
        data = response.json()
    except ValueError as exc:
        raise FlightSearchError(f"SerpAPI returned HTTP {response.status_code}") from exc
    # SerpAPI puts a readable message in "error", on 4xx responses too.
    if response.is_error and not data.get("error"):
        raise FlightSearchError(f"SerpAPI returned HTTP {response.status_code}")
    return data


def search_flights(
    query: FlightSearchInput,
    *,
    api_key: str | None,
    http_client: httpx.Client | None = None,
    cache: FlightCache | None = None,
) -> FlightSearchResult:
    """Run one Google Flights search, using the disk cache when possible.

    An empty result costs one extra search: it is retried once before being believed.
    """
    params = build_params(query)
    if cache and (cached := cache.get(params)) is not None:
        result = parse_response(cached, query, from_cache=True)
        if result.options:  # an empty response cached by an older version is ignored
            return result

    if not api_key:
        raise FlightSearchError("SERPAPI_KEY is not set; add it to .env.")

    with nullcontext(http_client) if http_client else httpx.Client() as client:
        data = _fetch(params, api_key, client)
        result = parse_response(data, query)  # raises on API errors, so those are never cached
        if not result.options:
            # `no_cache` makes SerpAPI search again instead of repeating its stored answer.
            data = _fetch({**params, "no_cache": "true"}, api_key, client)
            result = parse_response(data, query)

    if not result.options:
        return result.model_copy(update={"note": EMPTY_RESULT_NOTE})
    if cache:
        cache.put(params, data)
    return result


def run_tool(
    tool_input: dict[str, Any],
    *,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
    cache: FlightCache | None = None,
) -> str:
    """Tool handler for the agent loop: validate input, search, return JSON text.

    Raises `FlightSearchError` (or pydantic's `ValidationError` for bad input); the
    agent loop turns either into an `is_error` tool result.
    """
    settings = settings or load_settings()
    query = FlightSearchInput.model_validate(tool_input)
    result = search_flights(
        query,
        api_key=settings.serpapi_key,
        http_client=http_client,
        cache=cache if cache is not None else FlightCache(),
    )
    return result.model_dump_json(exclude_none=True)
