import pytest

from tripagent.config import Settings
from tripagent.tools.registry import ToolRegistry, UnknownToolError, build_registry


def test_registry_runs_handler_and_lists_definitions():
    registry = ToolRegistry()
    registry.register({"name": "a"}, lambda i: f"a:{i['x']}")
    registry.register({"name": "b"}, lambda i: "b")
    assert [d["name"] for d in registry.definitions] == ["a", "b"]
    assert registry.run("a", {"x": 1}) == "a:1"
    with pytest.raises(UnknownToolError):
        registry.run("c", {})


def test_build_registry_has_search_flights():
    settings = Settings(
        anthropic_api_key=None, serpapi_key=None, model="m", max_agent_iterations=15
    )
    assert [d["name"] for d in build_registry(settings).definitions] == ["search_flights"]
