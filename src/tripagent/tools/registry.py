"""Tool name → schema and handler, so the agent loop stays tool-agnostic."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tripagent.config import Settings
from tripagent.tools import flights

Handler = Callable[[dict[str, Any]], str]


class UnknownToolError(LookupError):
    """The model asked for a tool that is not registered."""


@dataclass
class ToolRegistry:
    _tools: dict[str, tuple[dict[str, Any], Handler]] = field(default_factory=dict)

    def register(self, definition: dict[str, Any], handler: Handler) -> None:
        self._tools[definition["name"]] = (definition, handler)

    @property
    def definitions(self) -> list[dict[str, Any]]:
        """Tool schemas in registration order (a stable order keeps the prompt cacheable)."""
        return [definition for definition, _ in self._tools.values()]

    def run(self, name: str, tool_input: dict[str, Any]) -> str:
        if name not in self._tools:
            raise UnknownToolError(f"Unknown tool: {name}")
        return self._tools[name][1](tool_input)


def build_registry(settings: Settings) -> ToolRegistry:
    """The research agent's tools."""
    registry = ToolRegistry()
    registry.register(
        flights.TOOL_DEFINITION,
        lambda tool_input: flights.run_tool(tool_input, settings=settings),
    )
    return registry
