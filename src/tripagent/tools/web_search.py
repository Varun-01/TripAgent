"""web_search tool: Anthropic's server-side web search, for stays, car rentals and places.

Unlike `search_flights`, this tool runs on Anthropic's side: we only declare it, Claude
issues the queries, and the results come back inside the same response as
`server_tool_use` / `web_search_tool_result` blocks. There is no handler to run here.

The `_20260318` version filters results with code before they reach the context
(dynamic filtering), which needs Claude 4.6 or later. Searches are billed per request
($10 / 1,000) on top of tokens, so `max_uses` caps them per research request.

Docs: https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool
"""

from __future__ import annotations

from typing import Any

TOOL_NAME = "web_search"
TOOL_TYPE = "web_search_20260318"


def tool_definition(max_uses: int) -> dict[str, Any]:
    """The server tool declaration sent in `tools`."""
    if max_uses < 1:
        raise ValueError("max_uses must be at least 1")
    return {"type": TOOL_TYPE, "name": TOOL_NAME, "max_uses": max_uses}
