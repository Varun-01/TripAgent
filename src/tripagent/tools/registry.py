"""Tool name → schema and handler, so the agent loop stays tool-agnostic.

Two kinds of tool live here: client tools (we run the handler and send back a
`tool_result`) and server tools such as `web_search`, which Anthropic runs. Server
tools only need their declaration in `tools`; they have no handler.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tripagent.config import Settings
from tripagent.tools import flights, record_finding, web_search

Handler = Callable[[dict[str, Any]], str]


class UnknownToolError(LookupError):
    """The model asked for a tool that is not registered."""


@dataclass
class ToolRegistry:
    # A None handler marks a server tool.
    _tools: dict[str, tuple[dict[str, Any], Handler | None]] = field(default_factory=dict)

    def register(self, definition: dict[str, Any], handler: Handler) -> None:
        self._tools[definition["name"]] = (definition, handler)

    def register_server_tool(self, definition: dict[str, Any]) -> None:
        """Declare a tool that runs on Anthropic's side (e.g. web_search)."""
        self._tools[definition["name"]] = (definition, None)

    @property
    def definitions(self) -> list[dict[str, Any]]:
        """Tool schemas in registration order (a stable order keeps the prompt cacheable)."""
        return [definition for definition, _ in self._tools.values()]

    def run(self, name: str, tool_input: dict[str, Any]) -> str:
        if name not in self._tools:
            raise UnknownToolError(f"Unknown tool: {name}")
        handler = self._tools[name][1]
        if handler is None:
            raise UnknownToolError(f"{name} is a server tool and cannot be run locally")
        return handler(tool_input)


def build_registry(
    settings: Settings, findings: record_finding.FindingsStore | None = None
) -> ToolRegistry:
    """The research agent's tools. `record_finding` saves into `findings`."""
    findings = findings if findings is not None else record_finding.FindingsStore()
    registry = ToolRegistry()
    registry.register(
        flights.TOOL_DEFINITION,
        lambda tool_input: flights.run_tool(tool_input, settings=settings),
    )
    registry.register(
        record_finding.TOOL_DEFINITION,
        lambda tool_input: record_finding.run_tool(tool_input, store=findings),
    )
    registry.register_server_tool(web_search.tool_definition(settings.max_web_searches))
    return registry
