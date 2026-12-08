import pytest

from tripagent.config import Settings
from tripagent.tools import web_search
from tripagent.tools.record_finding import FindingsStore
from tripagent.tools.registry import ToolRegistry, UnknownToolError, build_registry


def test_registry_runs_handler_and_lists_definitions():
    registry = ToolRegistry()
    registry.register({"name": "a"}, lambda i: f"a:{i['x']}")
    registry.register({"name": "b"}, lambda i: "b")
    assert [d["name"] for d in registry.definitions] == ["a", "b"]
    assert registry.run("a", {"x": 1}) == "a:1"
    with pytest.raises(UnknownToolError):
        registry.run("c", {})


def test_build_registry_has_all_tools():
    settings = Settings(
        anthropic_api_key=None, serpapi_key=None, model="m", max_agent_iterations=15
    )
    registry = build_registry(settings)
    assert [d["name"] for d in registry.definitions] == [
        "search_flights",
        "record_finding",
        "web_search",
    ]
    assert registry.definitions[2] == {
        "type": "web_search_20260318",
        "name": "web_search",
        "max_uses": settings.max_web_searches,
    }


def test_server_tools_are_declared_but_not_run_locally():
    registry = ToolRegistry()
    registry.register_server_tool({"type": "web_search_20260318", "name": "web_search"})
    assert [d["name"] for d in registry.definitions] == ["web_search"]
    with pytest.raises(UnknownToolError, match="server tool"):
        registry.run("web_search", {"query": "x"})


def test_web_search_needs_at_least_one_use():
    with pytest.raises(ValueError):
        web_search.tool_definition(0)


def test_record_finding_writes_to_the_given_store():
    settings = Settings(
        anthropic_api_key=None, serpapi_key=None, model="m", max_agent_iterations=15
    )
    store = FindingsStore()
    registry = build_registry(settings, store)
    stay = {"name": "H", "area": "A", "kind": "hotel", "why_it_fits": "w", "url": "u"}
    registry.run("record_finding", {"stays": [stay]})
    assert [s.name for s in store.snapshot().stays] == ["H"]
