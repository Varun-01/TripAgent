"""Step 3: the research agent — a hand-written tool-use loop on Claude.

Each turn: send the conversation, run every tool call in the reply (in parallel),
send all results back in one user message, repeat until Claude ends its turn or
the iteration cap is hit. A tool failure becomes an `is_error` result so Claude can
adjust; only API-level problems (refusal, truncation) stop the run.

Server tools (web_search) run inside the API call itself: their calls and results
arrive as `server_tool_use` / `web_search_tool_result` blocks in the reply and are
sent back untouched with the rest of the assistant turn. We only report them, and
pass back the `container` that the search's dynamic filtering runs in.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from itertools import groupby
from typing import Any

import anthropic

from tripagent.config import (
    MODEL_PRICING,
    SERVER_FALLBACK_BETA,
    SERVER_FALLBACK_MODELS,
    WEB_SEARCH_USD_PER_REQUEST,
    Settings,
    load_settings,
)
from tripagent.extractor import load_prompt
from tripagent.models import Findings, TripRequest
from tripagent.tools import web_search
from tripagent.tools.record_finding import FindingsStore
from tripagent.tools.registry import ToolRegistry, build_registry

MAX_TOKENS = 16_000
MAX_PARALLEL_TOOLS = 4

ToolCallback = Callable[[str, dict[str, Any]], None]


class ResearchError(RuntimeError):
    """The research run could not finish (refusal, truncated reply)."""


@dataclass
class Usage:
    """Token counts summed over every API call in a run, with a cost estimate."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    web_search_requests: int = 0
    cost_usd: float = 0.0
    cost_complete: bool = True  # False if some call used a model with no known price

    def add(self, model: str, usage: Any) -> None:
        inp = usage.input_tokens or 0
        out = usage.output_tokens or 0
        write = getattr(usage, "cache_creation_input_tokens", None) or 0
        read = getattr(usage, "cache_read_input_tokens", None) or 0
        self.input_tokens += inp
        self.output_tokens += out
        self.cache_write_tokens += write
        self.cache_read_tokens += read
        server_tool_use = getattr(usage, "server_tool_use", None)
        searches = getattr(server_tool_use, "web_search_requests", None) or 0
        self.web_search_requests += searches
        # Search fees are per request and don't depend on the model.
        self.cost_usd += searches * WEB_SEARCH_USD_PER_REQUEST

        pricing = MODEL_PRICING.get(model)
        if pricing is None:
            self.cost_complete = False
            return
        self.cost_usd += (
            inp * pricing.input
            + out * pricing.output
            + write * pricing.cache_write
            + read * pricing.cache_read
        ) / 1_000_000

    def merge(self, other: Usage) -> None:
        """Add another step's usage, to total a run across steps."""
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_write_tokens += other.cache_write_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.web_search_requests += other.web_search_requests
        self.cost_usd += other.cost_usd
        self.cost_complete = self.cost_complete and other.cost_complete


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    is_error: bool


@dataclass
class ResearchResult:
    text: str
    iterations: int
    hit_iteration_cap: bool
    usage: Usage
    findings: Findings = field(default_factory=Findings)
    tool_calls: list[ToolCall] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)


def build_user_message(request: TripRequest, today: date) -> str:
    return (
        f"Today's date: {today.isoformat()}\n\n"
        f"<trip_request>\n{request.model_dump_json(indent=2)}\n</trip_request>"
    )


def _run_one(registry: ToolRegistry, block: Any) -> tuple[dict[str, Any], ToolCall]:
    """Run one tool call; any failure becomes an `is_error` result for the model."""
    try:
        content = registry.run(block.name, block.input)
        is_error = False
    except Exception as exc:  # noqa: BLE001 — the model should see and handle tool failures
        content = f"{type(exc).__name__}: {exc}"
        is_error = True
    result: dict[str, Any] = {"type": "tool_result", "tool_use_id": block.id, "content": content}
    if is_error:
        result["is_error"] = True
    return result, ToolCall(name=block.name, input=block.input, is_error=is_error)


def run_tools(registry: ToolRegistry, blocks: list[Any]) -> tuple[list[dict], list[ToolCall]]:
    """Run tool calls concurrently; results keep the order of the calls."""
    if len(blocks) == 1:
        outcomes = [_run_one(registry, blocks[0])]
    else:
        with ThreadPoolExecutor(max_workers=min(MAX_PARALLEL_TOOLS, len(blocks))) as pool:
            outcomes = list(pool.map(lambda b: _run_one(registry, b), blocks))
    return [r for r, _ in outcomes], [c for _, c in outcomes]


def _final_text(content: list[Any]) -> str:
    """Join the reply's text. Citations split a sentence into several adjacent text
    blocks, so those are joined as is; text on either side of a tool call is separated."""
    runs = groupby(content, key=lambda b: b.type == "text")
    texts = ("".join(b.text for b in blocks).strip() for is_text, blocks in runs if is_text)
    return "\n\n".join(text for text in texts if text)


def research(
    request: TripRequest,
    *,
    client: anthropic.Anthropic | None = None,
    settings: Settings | None = None,
    registry: ToolRegistry | None = None,
    today: date | None = None,
    on_tool_call: ToolCallback | None = None,
    findings: FindingsStore | None = None,
) -> ResearchResult:
    """Research flights, stays and car rentals for `request` with a tool-use loop.

    What the agent saves with `record_finding` comes back as `ResearchResult.findings`.
    Pass `findings` only with a custom `registry` whose record_finding writes to it.
    """
    missing = request.missing_required_fields()
    if missing:
        raise ValueError(f"Trip request is missing: {', '.join(missing)}")

    settings = settings or load_settings()
    client = client or anthropic.Anthropic()
    findings = findings if findings is not None else FindingsStore()
    registry = registry or build_registry(settings, findings)
    today = today or date.today()

    extra: dict[str, Any] = {}
    if settings.model in SERVER_FALLBACK_MODELS:
        extra = {"betas": [SERVER_FALLBACK_BETA], "fallbacks": "default"}

    system = load_prompt("research")
    tools = registry.definitions
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": build_user_message(request, today)}
    ]
    usage = Usage()
    tool_calls: list[ToolCall] = []
    last_content: list[Any] = []
    container_id: str | None = None  # where web_search's dynamic filtering runs

    for iteration in range(1, settings.max_agent_iterations + 1):
        response = client.beta.messages.create(
            model=settings.model,
            max_tokens=MAX_TOKENS,
            system=system,
            tools=tools,
            messages=messages,
            output_config={"effort": "medium"},
            **({"container": container_id} if container_id else {}),
            **extra,
        )
        usage.add(response.model, response.usage)
        if container := getattr(response, "container", None):
            container_id = container.id
        last_content = response.content
        messages.append({"role": "assistant", "content": response.content})
        if on_tool_call:
            for block in response.content:
                if block.type == "server_tool_use" and block.name == web_search.TOOL_NAME:
                    on_tool_call(block.name, block.input)

        match response.stop_reason:
            case "end_turn" | "stop_sequence":
                return ResearchResult(
                    text=_final_text(response.content),
                    iterations=iteration,
                    hit_iteration_cap=False,
                    usage=usage,
                    findings=findings.snapshot(),
                    tool_calls=tool_calls,
                    messages=messages,
                )
            case "pause_turn":
                continue  # a server tool paused; re-sending resumes it
            case "refusal":
                raise ResearchError("The model declined to research this trip.")
            case "max_tokens":
                raise ResearchError("The model ran out of output tokens mid-reply.")
            case "tool_use":
                blocks = [b for b in response.content if b.type == "tool_use"]
                if on_tool_call:
                    for block in blocks:
                        on_tool_call(block.name, block.input)
                results, calls = run_tools(registry, blocks)
                tool_calls.extend(calls)
                messages.append({"role": "user", "content": results})
            case other:
                raise ResearchError(f"Unexpected stop reason: {other}")

    # Cap reached mid-research: return whatever Claude last said.
    return ResearchResult(
        text=_final_text(last_content),
        iterations=settings.max_agent_iterations,
        hit_iteration_cap=True,
        usage=usage,
        findings=findings.snapshot(),
        tool_calls=tool_calls,
        messages=messages,
    )
