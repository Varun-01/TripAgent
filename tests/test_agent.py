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


def server_search(id_: str, query: str):
    """A web_search call and its result, as the API returns them in one reply."""
    return (
        SimpleNamespace(type="server_tool_use", id=id_, name="web_search", input={"query": query}),
        SimpleNamespace(type="web_search_tool_result", tool_use_id=id_, content=[]),
    )


def reply(
    stop_reason: str,
    *content,
    model: str = "claude-opus-5-5",
    tokens=(1000, 100),
    searches: int = 0,
    container: str | None = None,
):
    return SimpleNamespace(
        stop_reason=stop_reason,
        content=list(content),
        model=model,
        container=SimpleNamespace(id=container) if container else None,
        usage=SimpleNamespace(
            input_tokens=tokens[0],
            output_tokens=tokens[1],
            cache_creation_input_tokens=0,
            cache_read_input_tokens=0,
            server_tool_use=SimpleNamespace(web_search_requests=searches),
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


def test_web_search_calls_are_reported_not_run_and_sent_back_unchanged():
    call, result = server_search("s1", "family hotels Alfama Lisbon")
    seen = []
    client = fake_client(
        reply("tool_use", call, result, tool_use("t1", value="a"), searches=1),
        reply("end_turn", text("done")),
    )
    out = run(client, on_tool_call=lambda name, i: seen.append((name, i)))

    assert seen == [
        ("web_search", {"query": "family hotels Alfama Lisbon"}),
        ("echo", {"value": "a"}),
    ]
    assistant, tool_results = sent_messages(client)[1:3]
    assert assistant["content"][:2] == [call, result]
    # Only the client tool gets a tool_result; the server tool already has its result.
    assert [r["tool_use_id"] for r in tool_results["content"]] == ["t1"]
    assert [c.name for c in out.tool_calls] == ["echo"]


def test_container_id_is_sent_on_later_requests():
    call, result = server_search("s1", "car rental Lisbon airport")
    client = fake_client(
        reply("pause_turn", call, result, container="cntr_1", searches=1),
        reply("tool_use", tool_use("t1")),  # a later reply without a container keeps the id
        reply("end_turn", text("done")),
    )
    run(client)
    calls = client.beta.messages.create.call_args_list
    assert "container" not in calls[0].kwargs
    assert [c.kwargs["container"] for c in calls[1:]] == ["cntr_1", "cntr_1"]


def test_web_searches_are_counted_and_priced():
    client = fake_client(
        reply("pause_turn", tokens=(0, 0), searches=3),
        reply("end_turn", text("done"), tokens=(0, 0), searches=2),
    )
    u = run(client).usage
    assert u.web_search_requests == 5
    assert u.cost_usd == pytest.approx(5 * 10 / 1000)  # $10 per 1,000 searches


def test_findings_come_back_on_the_result():
    from tripagent.tools import record_finding

    store = record_finding.FindingsStore()
    registry = echo_registry()
    registry.register(
        record_finding.TOOL_DEFINITION,
        lambda i: record_finding.run_tool(i, store=store),
    )
    stay = {"name": "H", "area": "A", "kind": "hotel", "why_it_fits": "w", "url": "u"}
    client = fake_client(
        reply("tool_use", tool_use("t1", name="record_finding", stays=[stay])),
        reply("end_turn", text("done")),
    )
    result = research(
        TRIP, client=client, registry=registry, findings=store, settings=settings(), today=TODAY
    )
    assert [s.name for s in result.findings.stays] == ["H"]
    assert sent_messages(client)[2]["content"][0].get("is_error") is None


def test_no_findings_by_default():
    assert run(fake_client(reply("end_turn", text("done")))).findings.is_empty


def test_cited_text_stays_in_one_sentence_but_tool_calls_separate_text():
    result = run(
        fake_client(
            reply(
                "end_turn",
                text("Searching now."),
                *server_search("s1", "lisbon hotels"),
                text("**Novotel:** rooms are "),
                text("€120–€200/night"),
                text(", so it fits.\n\n## Car rental"),
            )
        )
    )
    assert result.text == (
        "Searching now.\n\n**Novotel:** rooms are €120–€200/night, so it fits.\n\n## Car rental"
    )
