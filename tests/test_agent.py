from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tripagent.agent import ResearchError, Usage, research
from tripagent.config import SERVER_FALLBACK_BETA, Settings
from tripagent.extractor import load_prompt
from tripagent.models import Traveler, TripRequest
from tripagent.tools.registry import ToolRegistry

TODAY = date(2026, 12, 7)
TRIP = TripRequest(
    origin="San Francisco",
    destination="Lisbon",
    start_date=date(2027, 3, 12),
    end_date=date(2027, 3, 19),
    travelers=[Traveler(type="adult"), Traveler(type="child", age=5)],
)


def settings(model: str = "claude-opus-5-5", cap: int = 15) -> Settings:
    return Settings(anthropic_api_key=None, serpapi_key=None, model=model, max_agent_iterations=cap)


def text(value: str):
    return SimpleNamespace(type="text", text=value)


def tool_use(id_: str, name: str = "echo", **tool_input):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=tool_input)


def reply(stop_reason: str, *content, model: str = "claude-opus-5-5", tokens=(1000, 100)):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=list(content),
        model=model,
        usage=SimpleNamespace(
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            cache_creation_input_tokens=0,
            cache_read_input_tokens=0,
        ),
    )


def fake_client(*replies) -> MagicMock:
    """A client that returns `replies` in order and snapshots the messages of each call."""
    client = MagicMock()
    client.sent = []
    queue = list(replies)

    def create(**kwargs):
        client.sent.append(list(kwargs["messages"]))
        return queue.pop(0)

    client.beta.messages.create.side_effect = create
    return client


def echo_registry() -> ToolRegistry:
    registry = ToolRegistry()

    def echo(tool_input):
        if tool_input.get("fail"):
            raise RuntimeError("search failed")
        return f"echo:{tool_input.get('value')}"

    registry.register({"name": "echo", "description": "d", "input_schema": {}}, echo)
    return registry


def run(client, **kwargs):
    kwargs.setdefault("settings", settings())
    return research(TRIP, client=client, registry=echo_registry(), today=TODAY, **kwargs)


def sent_messages(client, call: int = -1):
    return client.sent[call]


def test_runs_tool_then_returns_final_text():
    client = fake_client(
        reply("tool_use", text("Searching."), tool_use("t1", value="a")),
        reply("end_turn", text("Here are your flights.")),
    )
    result = run(client)

    assert result.text == "Here are your flights."
    assert (result.iterations, result.hit_iteration_cap) == (2, False)
    tool_message = sent_messages(client)[2]
    assert tool_message == {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "echo:a"}],
    }
    assert [(c.name, c.is_error) for c in result.tool_calls] == [("echo", False)]


def test_sends_model_prompt_tools_and_trip():
    client = fake_client(reply("end_turn", text("done")))
    run(client)
    kwargs = client.beta.messages.create.call_args.kwargs
    assert kwargs["model"] == "claude-opus-5-5"
    assert kwargs["system"] == load_prompt("research")
    assert [t["name"] for t in kwargs["tools"]] == ["echo"]
    assert kwargs["betas"] == [SERVER_FALLBACK_BETA] and kwargs["fallbacks"] == "default"
    first = kwargs["messages"][0]["content"]
    assert "2026-12-07" in first and '"destination": "Lisbon"' in first


def test_no_fallbacks_on_models_without_them():
    client = fake_client(reply("end_turn", text("done"), model="claude-haiku-5-5"))
    run(client, settings=settings(model="claude-haiku-5-5"))
    kwargs = client.beta.messages.create.call_args.kwargs
    assert "betas" not in kwargs and "fallbacks" not in kwargs


def test_parallel_calls_answered_in_one_message_in_order():
    client = fake_client(
        reply("tool_use", tool_use("t1", value="a"), tool_use("t2", value="b")),
        reply("end_turn", text("done")),
    )
    run(client)
    results = sent_messages(client)[2]["content"]
    assert [(r["tool_use_id"], r["content"]) for r in results] == [
        ("t1", "echo:a"),
        ("t2", "echo:b"),
    ]


def test_tool_failure_is_reported_to_model_and_loop_continues():
    client = fake_client(
        reply("tool_use", tool_use("t1", fail=True), tool_use("t2", name="nope")),
        reply("end_turn", text("Sorry, search is down.")),
    )
    result = run(client)
    failed, unknown = sent_messages(client)[2]["content"]
    assert failed["is_error"] and failed["content"] == "RuntimeError: search failed"
    assert unknown["is_error"] and "Unknown tool: nope" in unknown["content"]
    assert result.text == "Sorry, search is down."
    assert all(c.is_error for c in result.tool_calls)


def test_pause_turn_resends_without_tool_results():
    client = fake_client(reply("pause_turn", text("…")), reply("end_turn", text("done")))
    result = run(client)
    assert result.text == "done"
    assert [m["role"] for m in sent_messages(client)] == ["user", "assistant"]


def test_iteration_cap_stops_the_loop():
    client = fake_client(
        *[reply("tool_use", text(f"try {i}"), tool_use(f"t{i}")) for i in range(5)]
    )
    result = run(client, settings=settings(cap=3))
    assert client.beta.messages.create.call_count == 3
    assert result.hit_iteration_cap and result.iterations == 3
    assert result.text == "try 2"


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens"])
def test_unrecoverable_stop_reasons_raise(stop_reason):
    with pytest.raises(ResearchError):
        run(fake_client(reply(stop_reason)))


def test_incomplete_request_is_rejected_before_any_call():
    client = fake_client()
    with pytest.raises(ValueError, match="origin"):
        research(TripRequest(), client=client, registry=echo_registry(), settings=settings())
    client.beta.messages.create.assert_not_called()


def test_usage_and_cost_summed_across_turns():
    client = fake_client(
        reply("tool_use", tool_use("t1"), tokens=(2000, 300)),
        reply("end_turn", text("done"), tokens=(3000, 200)),
    )
    u = run(client).usage
    assert (u.input_tokens, u.output_tokens) == (5000, 500)
    assert u.cost_usd == pytest.approx((5000 * 4 + 500 * 20) / 1e6)  # Opus 5.5: $4 / $20


def test_cost_counts_cache_tokens_and_flags_unknown_models():
    usage = Usage()
    cached = SimpleNamespace(
        input_tokens=0,
        output_tokens=0,
        cache_creation_input_tokens=1_000_000,
        cache_read_input_tokens=1_000_000,
    )
    usage.add("claude-opus-5-5", cached)
    assert usage.cost_usd == pytest.approx(4 * 1.25 + 0.20)
    usage.add("claude-unknown", cached)
    assert not usage.cost_complete
