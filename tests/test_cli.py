import json
from datetime import date

import pytest
from typer.testing import CliRunner

from tripagent import __version__, cli
from tripagent.cli import app
from tripagent.extractor import Extraction
from tripagent.models import Itinerary, TripRequest
from tripagent.planner import PlanningError

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_help_lists_commands():
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in ("plan", "extract", "config", "version"):
        assert command in result.output


def test_config_never_prints_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-secret")
    result = runner.invoke(app, ["config"])
    assert result.exit_code == 0
    assert "sk-test-secret" not in result.output
    assert "set" in result.output


# --- extract ----------------------------------------------------------------


@pytest.fixture
def fake_extract(monkeypatch):
    """Replace the Claude call; record what text it was given."""
    seen: list[str] = []

    def extract_trip(text, settings=None, **_):
        seen.append(text)
        request = TripRequest(
            destination="Lisbon",
            start_date=date(2027, 3, 12),
            end_date=date(2027, 3, 19),
            budget_usd=6000,
        )
        return Extraction(request=request, model="test-model", input_tokens=1, output_tokens=1)

    monkeypatch.setattr(cli, "extract_trip", extract_trip)
    return seen


def test_extract_prints_json_with_flags_winning(fake_extract):
    result = runner.invoke(
        app, ["extract", "Lisbon in March", "--origin", "SFO", "--adults", "2", "--budget", "7000"]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["origin"] == "SFO"
    assert data["destination"] == "Lisbon"
    assert data["budget_usd"] == 7000
    assert len(data["travelers"]) == 2
    assert fake_extract == ["Lisbon in March"]


def test_extract_reads_notes_file(fake_extract, tmp_path):
    notes = tmp_path / "notes.txt"
    notes.write_text("from SFO\nvegetarian")
    result = runner.invoke(app, ["extract", "--file", str(notes), "--no-ask"])
    assert result.exit_code == 0, result.output
    assert "from SFO" in fake_extract[0]


def test_extract_with_only_flags_skips_the_api(fake_extract):
    result = runner.invoke(
        app,
        [
            "extract",
            "--origin",
            "SFO",
            "--destination",
            "Rome",
            "--start",
            "2027-05-01",
            "--end",
            "2027-05-08",
            "--adults",
            "1",
            "--children",
            "4",
            "--diet",
            "vegan",
        ],
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["trip_style"] == "kid_friendly"
    assert data["diet_restrictions"] == ["vegan"]
    assert fake_extract == []


def test_extract_reports_missing_fields_when_not_interactive(fake_extract):
    result = runner.invoke(app, ["extract", "Lisbon in March"])
    assert result.exit_code == 0
    assert "Still missing" in result.stderr
    assert "origin" in result.stderr


def test_extract_rejects_bad_date_flag(fake_extract):
    result = runner.invoke(app, ["extract", "--start", "March 1"])
    assert result.exit_code != 0


def test_extract_rejects_conflicting_style_flags(fake_extract):
    result = runner.invoke(app, ["extract", "x", "--kid-friendly", "--adults-only"])
    assert result.exit_code != 0


# --- research ---------------------------------------------------------------


def test_research_prints_answer_and_cost(monkeypatch, tmp_path):
    from tripagent.agent import ResearchResult, Usage

    trip = TripRequest(
        origin="SFO",
        destination="Lisbon",
        start_date=date(2027, 3, 12),
        end_date=date(2027, 3, 19),
        travelers=[{"type": "adult"}],
    )
    path = tmp_path / "trip.json"
    path.write_text(trip.model_dump_json())
    seen = {}

    def fake_research(request, **kwargs):
        seen["request"] = request
        return ResearchResult(
            text="**TP 238** nonstop, $4,306",
            iterations=2,
            hit_iteration_cap=False,
            usage=Usage(input_tokens=1200, output_tokens=300, cost_usd=0.0108),
        )

    monkeypatch.setattr(cli, "research_trip", fake_research)
    result = runner.invoke(app, ["research", str(path)])
    assert result.exit_code == 0, result.output
    assert seen["request"] == trip
    assert "TP 238" in result.output
    assert "$0.0108" in result.output


def test_research_rejects_incomplete_trip(tmp_path):
    path = tmp_path / "trip.json"
    path.write_text(TripRequest(destination="Lisbon").model_dump_json())
    result = runner.invoke(app, ["research", str(path)])
    assert result.exit_code == 2
    assert "missing" in result.output


def test_research_saves_findings(monkeypatch, tmp_path):
    from tripagent.agent import ResearchResult, Usage
    from tripagent.models import Findings, Stay

    trip = TripRequest(
        origin="SFO",
        destination="Lisbon",
        start_date=date(2027, 3, 12),
        end_date=date(2027, 3, 19),
        travelers=[{"type": "adult"}],
    )
    path = tmp_path / "trip.json"
    path.write_text(trip.model_dump_json())
    stay = Stay(name="H", area="A", kind="hotel", why_it_fits="w", url="u")
    monkeypatch.setattr(
        cli,
        "research_trip",
        lambda request, **kw: ResearchResult(
            text="ok",
            iterations=1,
            hit_iteration_cap=False,
            usage=Usage(),
            findings=Findings(stays=[stay]),
        ),
    )
    out = tmp_path / "research.json"
    result = runner.invoke(app, ["research", str(path), "--save", str(out)])
    assert result.exit_code == 0, result.output
    assert "1 stays" in result.output
    assert Findings.model_validate_json(out.read_text()).stays == [stay]


# --- plan -------------------------------------------------------------------

PLAN_ARGS = ["plan", "Lisbon in March", "--origin", "SFO", "--adults", "2"]


@pytest.fixture
def fake_pipeline(fake_extract, monkeypatch, tmp_path):
    """Replace research and planning; run in an empty folder. Returns recorded calls."""
    from tripagent.agent import ResearchResult, Usage
    from tripagent.models import Findings, Stay
    from tripagent.planner import PlanResult, estimate_cost

    calls: dict = {}
    findings = Findings(stays=[Stay(name="H", area="A", kind="hotel", why_it_fits="w", url="u")])

    def fake_research(request, **_):
        calls["research"] = request
        return ResearchResult(
            text="Try PSI",
            iterations=1,
            hit_iteration_cap=False,
            usage=Usage(input_tokens=100, cost_usd=0.5),
            findings=findings,
        )

    def fake_plan(request, findings, *, research_notes, settings):
        calls["plan"] = (request, findings, research_notes)
        itinerary = Itinerary(
            title="Lisbon for two",
            summary="s",
            flight_id=None,
            stay_id="stay-1",
            rooms=1,
            car_rental_id=None,
            car_rental_days=None,
            choice_reason="r",
            days=[],
            notes=[],
        )
        return PlanResult(
            itinerary=itinerary,
            flight=None,
            stay=findings.stays[0],
            car_rental=None,
            cost=estimate_cost(itinerary, request, None, findings.stays[0], None),
            usage=Usage(input_tokens=10, cost_usd=0.25),
            attempts=1,
        )

    monkeypatch.setattr(cli, "research_trip", fake_research)
    monkeypatch.setattr(cli, "plan_trip", fake_plan)
    monkeypatch.chdir(tmp_path)
    return calls


def test_plan_runs_every_step_and_saves_files(fake_pipeline, tmp_path):
    result = runner.invoke(app, PLAN_ARGS)
    assert result.exit_code == 0, result.output
    request, findings, notes = fake_pipeline["plan"]
    assert fake_pipeline["research"] == request
    assert (request.origin, len(request.travelers)) == ("SFO", 2)
    assert len(findings.stays) == 1
    assert notes == "Try PSI"
    assert "Lisbon for two" in result.stdout
    folder = tmp_path / "trips" / "lisbon-2027-03-12"
    assert "# Lisbon for two" in (folder / "trip.md").read_text()
    assert json.loads((folder / "trip.json").read_text())["itinerary"]["title"] == "Lisbon for two"


def test_plan_adds_up_usage_across_steps(fake_pipeline):
    stderr = " ".join(runner.invoke(app, PLAN_ARGS).stderr.split())
    assert "111 input" in stderr
    # The extraction stub uses a model with no known price, so the total is unknown.
    assert "research $0.5000, plan $0.2500" in stderr
    assert "est. cost unknown" in stderr


def test_plan_stops_before_research_when_details_are_missing(fake_pipeline):
    result = runner.invoke(app, ["plan", "Lisbon in March"])
    assert result.exit_code == 2
    assert "Still missing" in result.stderr
    assert fake_pipeline == {}


def test_plan_does_not_overwrite_an_existing_trip(fake_pipeline, fake_extract, tmp_path):
    (tmp_path / "trip.json").write_text("mine")
    result = runner.invoke(app, [*PLAN_ARGS, "--out", "."])
    assert result.exit_code == 2
    assert (tmp_path / "trip.json").read_text() == "mine"
    assert fake_extract == []  # nothing was spent


def test_plan_keeps_the_research_when_planning_fails(fake_pipeline, monkeypatch, tmp_path):
    def fail(*_, **__):
        raise PlanningError("bad [dates]")

    monkeypatch.setattr(cli, "plan_trip", fail)
    result = runner.invoke(app, [*PLAN_ARGS, "--out", "lisbon"])
    assert result.exit_code == 1
    assert "bad [dates]" in result.stderr
    saved = json.loads((tmp_path / "lisbon" / "trip.json").read_text())
    assert saved["itinerary"] is None
    assert saved["research_notes"] == "Try PSI"
    assert not (tmp_path / "lisbon" / "trip.md").exists()
