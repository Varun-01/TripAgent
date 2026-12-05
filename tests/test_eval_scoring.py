"""Tests for the eval scorer and the eval cases file. A wrong scorer makes the eval lie."""

import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

EVALS_DIR = Path(__file__).resolve().parent.parent / "evals"
sys.path.insert(0, str(EVALS_DIR))

from scoring import SCALAR_FIELDS, SCORED_FIELDS, score_case  # noqa: E402

from tripagent.models import Traveler, TripRequest  # noqa: E402

ACTUAL = TripRequest(
    origin="San Francisco (SFO)",
    destination="Lisbon, Portugal",
    start_date=date(2027, 3, 12),
    end_date=date(2027, 3, 19),
    travelers=[Traveler(type="adult"), Traveler(type="child", age=5)],
    trip_style="kid_friendly",
    diet_restrictions=["vegetarian", "pork-free"],
    budget_usd=6000,
    interests=["theme parks", "beaches"],
)


def test_places_match_by_containment_and_alternatives():
    assert score_case({"origin": "SFO", "destination": "lisbon"}, ACTUAL) == {
        "origin": True,
        "destination": True,
    }
    assert score_case({"origin": ["LAX", "san francisco"]}, ACTUAL) == {"origin": True}
    assert score_case({"origin": "Oakland"}, ACTUAL) == {"origin": False}


def test_null_expected_requires_null():
    assert score_case({"origin": None}, TripRequest()) == {"origin": True}
    assert score_case({"origin": None}, ACTUAL) == {"origin": False}
    assert score_case({"budget_usd": None}, ACTUAL) == {"budget_usd": False}


def test_dates_are_exact():
    assert score_case({"start_date": "2027-03-12", "end_date": "2027-03-20"}, ACTUAL) == {
        "start_date": True,
        "end_date": False,
    }


def test_travelers_compare_as_multiset_including_ages():
    right = [{"type": "child", "age": 5}, {"type": "adult", "age": None}]
    assert score_case({"travelers": right}, ACTUAL) == {"travelers": True}
    wrong_age = [{"type": "child", "age": 6}, {"type": "adult", "age": None}]
    assert score_case({"travelers": wrong_age}, ACTUAL) == {"travelers": False}


def test_diet_needs_one_to_one_match_with_alternatives():
    assert score_case({"diet_restrictions": ["vegetarian", "no pork|pork free"]}, ACTUAL) == {
        "diet_restrictions": True
    }
    # An extra, unexpected restriction fails the field.
    assert score_case({"diet_restrictions": ["vegetarian"]}, ACTUAL) == {"diet_restrictions": False}


def test_interests_only_require_expected_items():
    assert score_case({"interests": ["theme park"]}, ACTUAL) == {"interests": True}
    assert score_case({"interests": ["museum"]}, ACTUAL) == {"interests": False}


def test_scalar_fields_accept_alternatives_including_null():
    assert score_case({"end_date": ["2027-03-18", "2027-03-19"]}, ACTUAL) == {"end_date": True}
    assert score_case({"end_date": ["2027-03-20", "2027-03-21"]}, ACTUAL) == {"end_date": False}
    assert score_case({"budget_usd": [3000, None]}, TripRequest()) == {"budget_usd": True}
    assert score_case({"budget_usd": [3000, None]}, ACTUAL) == {"budget_usd": False}
    assert score_case({"trip_style": ["any", "kid_friendly"]}, ACTUAL) == {"trip_style": True}


def test_notes_need_every_snippet_with_alternatives():
    request = TripRequest(notes="Budget is $3,000, could stretch to $5k. Sometime in July.")
    assert score_case({"notes": ["3,000", "july"]}, request) == {"notes": True}
    assert score_case({"notes": ["5,000|5k", "July"]}, request) == {"notes": True}
    assert score_case({"notes": ["3,000", "august"]}, request) == {"notes": False}
    assert score_case({"notes": ["anything"]}, TripRequest()) == {"notes": False}


def test_unknown_expected_field_is_an_error():
    with pytest.raises(ValueError):
        score_case({"destinaton": "Lisbon"}, ACTUAL)


def test_budget_range_is_inclusive_and_bounds_are_optional():
    assert score_case({"budget_usd": {"min": 6000, "max": 7000}}, ACTUAL) == {"budget_usd": True}
    assert score_case({"budget_usd": {"min": 5000, "max": 6000}}, ACTUAL) == {"budget_usd": True}
    assert score_case({"budget_usd": {"min": 6500, "max": 7000}}, ACTUAL) == {"budget_usd": False}
    assert score_case({"budget_usd": {"min": 5000}}, ACTUAL) == {"budget_usd": True}
    assert score_case({"budget_usd": {"max": 5000}}, ACTUAL) == {"budget_usd": False}


def test_budget_range_rejects_null_and_works_as_an_alternative():
    assert score_case({"budget_usd": {"min": 0}}, TripRequest()) == {"budget_usd": False}
    assert score_case({"budget_usd": [{"min": 6000}, None]}, TripRequest()) == {"budget_usd": True}
    assert score_case({"budget_usd": [{"max": 100}, 6000]}, ACTUAL) == {"budget_usd": True}


def load_cases(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "cases_path", sorted(EVALS_DIR.glob("extraction_cases*.yaml")), ids=lambda p: p.name
)
def test_eval_cases_are_well_formed(cases_path):
    cases = load_cases(cases_path)
    assert len(cases) >= 15
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        assert set(case) >= {"id", "today", "input", "expected"}
        # Unquoted dates in YAML load as datetime.date; the eval expects ISO strings.
        assert isinstance(case["today"], str), f"{case['id']}: quote the today date"
        date.fromisoformat(case["today"])
        for field in ("start_date", "end_date"):
            value = case["expected"].get(field)
            options = value if isinstance(value, list) else [value]
            assert all(o is None or isinstance(o, str) for o in options), (
                f"{case['id']}: quote {field}"
            )
        assert set(case["expected"]) <= set(SCORED_FIELDS), case["id"]
        expected = case["expected"]
        if "notes" in expected:
            assert isinstance(expected["notes"], list), f"{case['id']}: notes must be a list"
        # Every expected value (each option, for alternatives) must be valid TripRequest data.
        # "a|b" items in diet/interests are scorer syntax, so those fields are skipped.
        for field, value in expected.items():
            if field in ("diet_restrictions", "interests", "notes"):
                continue
            options = value if field in SCALAR_FIELDS and isinstance(value, list) else [value]
            for option in options:
                if field == "budget_usd" and isinstance(option, dict):
                    assert option and set(option) <= {"min", "max"}, case["id"]
                    for bound in option.values():
                        TripRequest.model_validate({field: bound})
                    if len(option) == 2:
                        assert option["min"] <= option["max"], case["id"]
                    continue
                TripRequest.model_validate({field: option})
