"""Field-by-field scoring for extraction evals. Pure functions, no API calls.

A case's `expected` dict lists only the fields that case tests; other fields are
not scored. Matching rules per field:

Scalar fields (origin, destination, start_date, end_date, trip_style, budget_usd,
needs_car): a list in `expected` means "any of these", and null may be one of the
options, e.g. `end_date: ["2027-03-19", "2027-03-21"]` or `budget_usd: [3000, null]`.

- origin, destination: case-insensitive; either string contains the other.
- start_date, end_date, trip_style, budget_usd, needs_car: exact.
- budget_usd also takes an inclusive range, `{min: 6000, max: 7000}`; either bound
  may be left out. A range can be one of the alternatives in a list.
- travelers: same multiset of (type, age).
- diet_restrictions: one-to-one match between expected and actual items, each by
  case-insensitive containment; "a|b" in an expected item gives alternatives.
  Extra actual items fail the field.
- interests: every expected item must match some actual item; extras are fine.
- notes: a list of snippets that must all appear in the actual notes
  (case-insensitive; "a|b" gives alternatives per snippet).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from tripagent.models import TripRequest

SCORED_FIELDS = (
    "origin",
    "destination",
    "start_date",
    "end_date",
    "travelers",
    "trip_style",
    "diet_restrictions",
    "budget_usd",
    "needs_car",
    "interests",
    "notes",
)
SCALAR_FIELDS = (
    "origin",
    "destination",
    "start_date",
    "end_date",
    "trip_style",
    "budget_usd",
    "needs_car",
)


def _norm(text: str) -> str:
    return " ".join(text.lower().replace("-", " ").split())


def _contains_either(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    return bool(a and b) and (a in b or b in a)


def _in_range(expected: dict[str, Any], actual: Any) -> bool:
    if not isinstance(actual, int | float) or isinstance(actual, bool):
        return False
    low, high = expected.get("min"), expected.get("max")
    return (low is None or actual >= low) and (high is None or actual <= high)


def _scalar_matches(field: str, expected: Any, actual: Any) -> bool:
    if isinstance(expected, dict):
        return _in_range(expected, actual)
    if expected is None or actual is None:
        return expected is None and actual is None
    if field in ("origin", "destination"):
        return _contains_either(expected, actual)
    return expected == actual


def _item_matches(expected_item: str, actual_item: str) -> bool:
    return any(_contains_either(option, actual_item) for option in expected_item.split("|"))


def _match_items(expected: list[str], actual: list[str]) -> tuple[int, list[str]]:
    """Greedy one-to-one matching. Returns (matched count, unmatched actual items)."""
    unused = list(actual)
    matched = 0
    for item in expected:
        hit = next((a for a in unused if _item_matches(item, a)), None)
        if hit is not None:
            unused.remove(hit)
            matched += 1
    return matched, unused


def _travelers_key(travelers: list[dict[str, Any]]) -> Counter:
    return Counter((t["type"], t.get("age")) for t in travelers)


def _notes_match(expected: list[str], actual: str) -> bool:
    return all(
        any(_norm(option) in _norm(actual) for option in item.split("|")) for item in expected
    )


def field_correct(field: str, expected: Any, actual: TripRequest) -> bool:
    value = actual.model_dump(mode="json")[field]
    if field in SCALAR_FIELDS:
        options = expected if isinstance(expected, list) else [expected]
        return any(_scalar_matches(field, option, value) for option in options)
    if field == "notes":
        return _notes_match(expected, value)
    if field == "travelers":
        return _travelers_key(expected) == _travelers_key(value)
    if field == "diet_restrictions":
        matched, extra = _match_items(expected, value)
        return matched == len(expected) and not extra
    if field == "interests":
        matched, _ = _match_items(expected, value)
        return matched == len(expected)
    return expected == value


def score_case(expected: dict[str, Any], actual: TripRequest) -> dict[str, bool]:
    """Per-field correctness for one case, only for fields the case lists."""
    unknown = set(expected) - set(SCORED_FIELDS)
    if unknown:
        raise ValueError(f"Unknown expected fields: {sorted(unknown)}")
    return {field: field_correct(field, expected[field], actual) for field in expected}
