"""Provider adapter tests: wire conversions and normalized failures."""

from __future__ import annotations

import pytest

from cairn.providers import (
    OpenAICompatibleProvider,
    ProviderError,
    _from_anthropic_response,
    _from_openai_response,
    _to_anthropic_messages,
    _to_openai_messages,
    _to_openai_tools,
)
from cairn.types import Message, ToolCall, ToolSpec


def test_tool_arguments_are_serialized_as_json_string() -> None:
    """OpenAI requires `arguments` to be a JSON string, not an object."""
    msgs = [Message.assistant(None, [ToolCall("c1", "query_logs", {"level": "ERROR"})])]
    wire = _to_openai_messages(msgs)
    assert wire[0]["tool_calls"][0]["function"]["arguments"] == '{"level": "ERROR"}'
    assert isinstance(wire[0]["tool_calls"][0]["function"]["arguments"], str)


def test_tool_result_becomes_role_tool() -> None:
    wire = _to_openai_messages([Message.tool_result("c1", "some logs")])
    assert wire[0] == {"role": "tool", "tool_call_id": "c1", "content": "some logs"}


def test_system_and_user_pass_through() -> None:
    wire = _to_openai_messages([Message(role="system", content="sys"), Message.user("hi")])
    assert wire == [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
    ]


def test_tools_are_wrapped_as_functions() -> None:
    spec = ToolSpec(
        name="get_metric",
        description="Fetch a metric",
        input_schema={"type": "object", "properties": {}},
    )
    wire = _to_openai_tools([spec])
    assert wire[0]["type"] == "function"
    assert wire[0]["function"]["name"] == "get_metric"
    assert wire[0]["function"]["parameters"] == spec.input_schema


def test_response_with_tool_calls_maps_to_tool_use() -> None:
    data = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {
                                "name": "list_deploys",
                                "arguments": '{"limit": 5}',
                            },
                        }
                    ],
                },
            }
        ],
        "usage": {"prompt_tokens": 78, "completion_tokens": 16},
    }
    resp = _from_openai_response(data)
    assert resp.stop_reason == "tool_use"
    assert resp.message.tool_calls[0].name == "list_deploys"
    assert resp.message.tool_calls[0].arguments == {"limit": 5}
    assert resp.usage.input_tokens == 78
    assert resp.usage.output_tokens == 16


def test_plain_text_response_maps_to_end_turn() -> None:
    data = {"choices": [{"finish_reason": "stop", "message": {"content": "done"}}]}
    resp = _from_openai_response(data)
    assert resp.stop_reason == "end_turn"
    assert resp.message.content == "done"


def test_length_finish_maps_to_max_tokens() -> None:
    data = {"choices": [{"finish_reason": "length", "message": {"content": "trunc"}}]}
    assert _from_openai_response(data).stop_reason == "max_tokens"


def test_invalid_json_arguments_do_not_raise() -> None:
    """Small local models sometimes emit malformed arguments; the tool layer
    must report 'bad arguments' instead of crashing the run."""
    data = {
        "choices": [
            {
                "finish_reason": "tool_calls",
                "message": {
                    "tool_calls": [
                        {
                            "id": "c1",
                            "function": {"name": "get_metric", "arguments": "{oops"},
                        }
                    ]
                },
            }
        ]
    }
    resp = _from_openai_response(data)
    assert resp.message.tool_calls[0].arguments == {"__invalid_json": "{oops"}


def test_anthropic_wire_format_groups_system_and_tool_results() -> None:
    system, wire = _to_anthropic_messages(
        [
            Message(role="system", content="sys rules"),
            Message.user("investigate"),
            Message.assistant("thinking", [ToolCall("c1", "query_logs", {"level": "ERROR"})]),
            Message.tool_result("c1", "ERROR boom"),
        ]
    )
    assert system == "sys rules"
    assert wire[0] == {"role": "user", "content": "investigate"}
    assert wire[1]["role"] == "assistant"
    assert wire[1]["content"][0] == {"type": "text", "text": "thinking"}
    assert wire[1]["content"][1] == {
        "type": "tool_use",
        "id": "c1",
        "name": "query_logs",
        "input": {"level": "ERROR"},
    }
    assert wire[2]["role"] == "user"
    assert wire[2]["content"][0]["type"] == "tool_result"
    assert wire[2]["content"][0]["tool_use_id"] == "c1"


def test_anthropic_response_normalization() -> None:
    class Block:
        def __init__(self, **kwargs) -> None:
            self.__dict__.update(kwargs)

    class Usage:
        input_tokens = 12
        output_tokens = 4
        cache_read_input_tokens = 2

    class Response:
        content = [
            Block(type="text", text="checking"),
            Block(type="tool_use", id="c1", name="get_metric", input={"name": "cpu_pct"}),
        ]
        stop_reason = "tool_use"
        usage = Usage()

    resp = _from_anthropic_response(Response())
    assert resp.stop_reason == "tool_use"
    assert resp.message.content == "checking"
    assert resp.message.tool_calls[0].name == "get_metric"
    assert resp.usage.cache_read_tokens == 2


def test_connection_failure_is_a_provider_error() -> None:
    """Must be retryable (ProviderError), not a raw URLError."""
    p = OpenAICompatibleProvider("http://127.0.0.1:9/v1", "model", "")
    with pytest.raises(ProviderError):
        p.complete([Message.user("hi")], [], timeout_s=1.0)
