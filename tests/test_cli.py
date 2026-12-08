import json
from datetime import date

import pytest
from typer.testing import CliRunner

from tripagent import __version__, cli
from tripagent.cli import app
from tripagent.extractor import Extraction
from tripagent.models import TripRequest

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
