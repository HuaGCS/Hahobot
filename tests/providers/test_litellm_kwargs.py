"""Tests for OpenAICompatProvider spec-driven behavior.

Validates that:
- OpenRouter (no strip) keeps model names intact.
- AiHubMix (strip_model_prefix=True) strips provider prefixes.
- Standard providers pass model names through as-is.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from hahobot.providers.openai_compat_provider import OpenAICompatProvider
from hahobot.providers.registry import find_by_name


def _fake_chat_response(content: str = "ok") -> SimpleNamespace:
    """Build a minimal OpenAI chat completion response."""
    message = SimpleNamespace(
        content=content,
        tool_calls=None,
        reasoning_content=None,
    )
    choice = SimpleNamespace(message=message, finish_reason="stop")
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return SimpleNamespace(choices=[choice], usage=usage)


def _fake_tool_call_response() -> SimpleNamespace:
    """Build a minimal chat response that includes Gemini-style extra_content."""
    function = SimpleNamespace(
        name="exec",
        arguments='{"cmd":"ls"}',
        provider_specific_fields={"inner": "value"},
    )
    tool_call = SimpleNamespace(
        id="call_123",
        index=0,
        type="function",
        function=function,
        extra_content={"google": {"thought_signature": "signed-token"}},
    )
    message = SimpleNamespace(
        content=None,
        tool_calls=[tool_call],
        reasoning_content=None,
    )
    choice = SimpleNamespace(message=message, finish_reason="tool_calls")
    usage = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    return SimpleNamespace(choices=[choice], usage=usage)


class _ManagedTestStream:
    closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        self.closed = True


class _StalledStream(_ManagedTestStream):
    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(3600)
        raise StopAsyncIteration


class _CompatibilityError(Exception):
    def __init__(self, body: str, status_code: int = 400) -> None:
        super().__init__(body)
        self.body = body
        self.status_code = status_code


class _ChunkStream(_ManagedTestStream):
    def __init__(self, chunks: list[object]) -> None:
        self._chunks = iter(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._chunks)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


@pytest.mark.parametrize("sdk_objects", [False, True])
async def test_chat_stream_keeps_distinct_calls_when_indices_collide(sdk_objects):
    def chunk(index, call_id, name, args, signature=None):
        fn = {"name": name, "arguments": args}
        tc = {"index": index, "id": call_id, "function": fn, "extra_content": signature}
        if sdk_objects:
            tc = SimpleNamespace(**{**tc, "function": SimpleNamespace(**fn)})
            delta = SimpleNamespace(content=None, tool_calls=[tc])
            return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)])
        return {"choices": [{"delta": {"tool_calls": [tc]}}]}

    chunks = [
        chunk(0, "first", "lookup", '{"city":', {"signature": "berlin"}),
        chunk(0, "second", "lookup", '{"city":', {"signature": "paris"}),
        chunk(0, None, None, '"Paris"}'),
        chunk(0, "first", None, '"Berlin"}'),
        # A provider can also reuse an ID at a different parallel index.
        chunk(1, "first", "count", '{"n":3}'),
    ]
    provider = OpenAICompatProvider(default_model="test-model")
    provider._client.chat.completions.create = AsyncMock(return_value=_ChunkStream(chunks))
    result = await provider.chat_stream(messages=[{"role": "user", "content": "compare"}])
    assert [(c.name, c.arguments, c.extra_content) for c in result.tool_calls] == [
        ("lookup", {"city": "Berlin"}, {"signature": "berlin"}),
        ("lookup", {"city": "Paris"}, {"signature": "paris"}),
        ("count", {"n": 3}, None),
    ]
    assert [c.id for c in result.tool_calls[:2]] == ["first", "second"]
    assert len({c.id for c in result.tool_calls}) == 3


def test_stream_repeated_anonymous_name_restarts_only_after_complete_arguments():
    def chunk(name, arguments):
        tc = {"index": 0, "function": {"name": name, "arguments": arguments}}
        return {"choices": [{"delta": {"tool_calls": [tc]}}]}

    first, second = OpenAICompatProvider._parse_chunks(
        [
            chunk("read", '{"selection":{"path":"a"}'),
            chunk("read", "}"),  # the nested closing brace did not end the outer object
            chunk("read", ""),  # the provider announces its next call before sending arguments
            chunk(None, '{"path":"b"}'),
        ]
    ).tool_calls
    assert first.arguments == {"selection": {"path": "a"}}
    assert second.arguments == {"path": "b"}
    assert first.id != second.id


def _fake_responses_output(content: str = "ok") -> dict:
    return {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": content}],
            }
        ],
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    }


def test_openrouter_spec_is_gateway() -> None:
    spec = find_by_name("openrouter")
    assert spec is not None
    assert spec.is_gateway is True
    assert spec.default_api_base == "https://openrouter.ai/api/v1"


def test_openrouter_sets_default_attribution_headers() -> None:
    spec = find_by_name("openrouter")
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        OpenAICompatProvider(
            api_key="sk-or-test-key",
            api_base="https://openrouter.ai/api/v1",
            default_model="anthropic/claude-sonnet-4-5",
            spec=spec,
        )

    headers = mock_client_cls.call_args.kwargs["default_headers"]
    assert headers["HTTP-Referer"] == "https://github.com/HKUDS/hahobot"
    assert headers["X-OpenRouter-Title"] == "hahobot"
    assert headers["X-OpenRouter-Categories"] == "cli-agent,personal-agent"
    assert "x-session-affinity" in headers


def test_openrouter_user_headers_override_default_attribution() -> None:
    spec = find_by_name("openrouter")
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        OpenAICompatProvider(
            api_key="sk-or-test-key",
            api_base="https://openrouter.ai/api/v1",
            default_model="anthropic/claude-sonnet-4-5",
            extra_headers={
                "HTTP-Referer": "https://hahobot.ai",
                "X-OpenRouter-Title": "Hahobot Pro",
                "X-Custom-App": "enabled",
            },
            spec=spec,
        )

    headers = mock_client_cls.call_args.kwargs["default_headers"]
    assert headers["HTTP-Referer"] == "https://hahobot.ai"
    assert headers["X-OpenRouter-Title"] == "Hahobot Pro"
    assert headers["X-OpenRouter-Categories"] == "cli-agent,personal-agent"
    assert headers["X-Custom-App"] == "enabled"


@pytest.mark.asyncio
async def test_openrouter_keeps_model_name_intact() -> None:
    """OpenRouter gateway keeps the full model name (gateway does its own routing)."""
    mock_create = AsyncMock(return_value=_fake_chat_response())
    spec = find_by_name("openrouter")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.chat.completions.create = mock_create

        provider = OpenAICompatProvider(
            api_key="sk-or-test-key",
            api_base="https://openrouter.ai/api/v1",
            default_model="anthropic/claude-sonnet-4-5",
            spec=spec,
        )
        await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="anthropic/claude-sonnet-4-5",
        )

    call_kwargs = mock_create.call_args.kwargs
    assert call_kwargs["model"] == "anthropic/claude-sonnet-4-5"


@pytest.mark.asyncio
async def test_aihubmix_strips_model_prefix() -> None:
    """AiHubMix strips the provider prefix (strip_model_prefix=True)."""
    mock_create = AsyncMock(return_value=_fake_chat_response())
    spec = find_by_name("aihubmix")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.chat.completions.create = mock_create

        provider = OpenAICompatProvider(
            api_key="sk-aihub-test-key",
            api_base="https://aihubmix.com/v1",
            default_model="claude-sonnet-4-5",
            spec=spec,
        )
        await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="anthropic/claude-sonnet-4-5",
        )

    call_kwargs = mock_create.call_args.kwargs
    assert call_kwargs["model"] == "claude-sonnet-4-5"


@pytest.mark.asyncio
async def test_standard_provider_passes_model_through() -> None:
    """Standard provider (e.g. deepseek) passes model name through as-is."""
    mock_create = AsyncMock(return_value=_fake_chat_response())
    spec = find_by_name("deepseek")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.chat.completions.create = mock_create

        provider = OpenAICompatProvider(
            api_key="sk-deepseek-test-key",
            default_model="deepseek-chat",
            spec=spec,
        )
        await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="deepseek-chat",
        )

    call_kwargs = mock_create.call_args.kwargs
    assert call_kwargs["model"] == "deepseek-chat"


@pytest.mark.asyncio
async def test_openai_compat_preserves_extra_content_on_tool_calls() -> None:
    """Gemini extra_content (thought signatures) must survive parse→serialize round-trip."""
    mock_create = AsyncMock(return_value=_fake_tool_call_response())
    spec = find_by_name("gemini")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.chat.completions.create = mock_create

        provider = OpenAICompatProvider(
            api_key="test-key",
            api_base="https://generativelanguage.googleapis.com/v1beta/openai/",
            default_model="google/gemini-3.1-pro-preview",
            spec=spec,
        )
        result = await provider.chat(
            messages=[{"role": "user", "content": "run exec"}],
            model="google/gemini-3.1-pro-preview",
        )

    assert len(result.tool_calls) == 1
    tool_call = result.tool_calls[0]
    assert tool_call.extra_content == {"google": {"thought_signature": "signed-token"}}
    assert tool_call.function_provider_specific_fields == {"inner": "value"}

    serialized = tool_call.to_openai_tool_call()
    assert serialized["extra_content"] == {"google": {"thought_signature": "signed-token"}}
    assert serialized["function"]["provider_specific_fields"] == {"inner": "value"}


@pytest.mark.asyncio
async def test_openai_direct_reasoning_uses_responses_api() -> None:
    spec = find_by_name("openai")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.responses.create = AsyncMock(return_value=_fake_responses_output("hello"))
        client_instance.chat.completions.create = AsyncMock()

        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-5-chat",
            spec=spec,
        )
        result = await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-5-chat",
        )

    assert result.content == "hello"
    assert client_instance.responses.create.call_count == 1
    assert client_instance.chat.completions.create.call_count == 0
    assert "max_output_tokens" in client_instance.responses.create.call_args.kwargs


@pytest.mark.asyncio
async def test_openai_direct_reasoning_falls_back_when_responses_api_is_unsupported() -> None:
    spec = find_by_name("openai")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.responses.create = AsyncMock(
            side_effect=_CompatibilityError("Responses API not supported")
        )
        client_instance.chat.completions.create = AsyncMock(
            return_value=_fake_chat_response("fallback")
        )

        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-5-chat",
            spec=spec,
        )
        result = await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-5-chat",
        )

    assert result.content == "fallback"
    assert client_instance.responses.create.call_count == 1
    assert client_instance.chat.completions.create.call_count == 1


@pytest.mark.asyncio
async def test_openai_direct_reasoning_stream_falls_back_when_responses_api_is_unsupported() -> (
    None
):
    spec = find_by_name("openai")
    deltas: list[str] = []

    async def on_delta(text: str) -> None:
        deltas.append(text)

    chunks = [
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content="hello", tool_calls=None, reasoning_content=None),
                    finish_reason=None,
                )
            ],
            usage=None,
        ),
        SimpleNamespace(
            choices=[
                SimpleNamespace(
                    delta=SimpleNamespace(content=None, tool_calls=None, reasoning_content=None),
                    finish_reason="stop",
                )
            ],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        ),
    ]

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.responses.create = AsyncMock(
            side_effect=_CompatibilityError("response api unsupported")
        )
        client_instance.chat.completions.create = AsyncMock(return_value=_ChunkStream(chunks))

        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-5-chat",
            spec=spec,
        )
        result = await provider.chat_stream(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-5-chat",
            on_content_delta=on_delta,
        )

    assert result.content == "hello"
    assert deltas == ["hello"]
    assert client_instance.responses.create.call_count == 1
    assert client_instance.chat.completions.create.call_count == 1


@pytest.mark.asyncio
async def test_openai_responses_fallback_opens_short_circuit_after_repeated_failures() -> None:
    spec = find_by_name("openai")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.responses.create = AsyncMock(
            side_effect=_CompatibilityError("Responses API not supported")
        )
        client_instance.chat.completions.create = AsyncMock(
            return_value=_fake_chat_response("fallback")
        )

        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-5-chat",
            spec=spec,
        )

        for _ in range(4):
            result = await provider.chat(
                messages=[{"role": "user", "content": "hello"}],
                model="gpt-5-chat",
            )
            assert result.content == "fallback"

    assert client_instance.responses.create.call_count == 3
    assert client_instance.chat.completions.create.call_count == 4


@pytest.mark.asyncio
async def test_openai_responses_fallback_reprobes_after_circuit_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = find_by_name("openai")
    clock = {"value": 0.0}

    def _now() -> float:
        return clock["value"]

    monkeypatch.setattr("hahobot.providers.openai_compat_provider.time.monotonic", _now)

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.responses.create = AsyncMock(
            side_effect=[
                _CompatibilityError("Responses API not supported"),
                _CompatibilityError("Responses API not supported"),
                _CompatibilityError("Responses API not supported"),
                _fake_responses_output("probe-ok"),
                _fake_responses_output("steady-ok"),
            ]
        )
        client_instance.chat.completions.create = AsyncMock(
            return_value=_fake_chat_response("fallback")
        )

        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-5-chat",
            spec=spec,
        )

        for _ in range(3):
            result = await provider.chat(
                messages=[{"role": "user", "content": "hello"}],
                model="gpt-5-chat",
            )
            assert result.content == "fallback"

        clock["value"] = 10.0
        skipped = await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-5-chat",
        )
        assert skipped.content == "fallback"

        clock["value"] = 301.0
        probe = await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-5-chat",
        )
        steady = await provider.chat(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-5-chat",
        )

    assert skipped.content == "fallback"
    assert probe.content == "probe-ok"
    assert steady.content == "steady-ok"
    assert client_instance.responses.create.call_count == 5
    assert client_instance.chat.completions.create.call_count == 4


def test_openai_model_passthrough() -> None:
    """OpenAI models pass through unchanged."""
    spec = find_by_name("openai")
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-4o",
            spec=spec,
        )
    assert provider.get_default_model() == "gpt-4o"


def test_openai_compat_supports_temperature_matches_reasoning_model_rules() -> None:
    assert OpenAICompatProvider._supports_temperature("gpt-4o") is True
    assert OpenAICompatProvider._supports_temperature("gpt-5-chat") is False
    assert OpenAICompatProvider._supports_temperature("o3-mini") is False
    assert OpenAICompatProvider._supports_temperature("gpt-4o", reasoning_effort="medium") is False


def test_openai_compat_build_kwargs_uses_gpt5_safe_parameters() -> None:
    spec = find_by_name("openai")
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-5-chat",
            spec=spec,
        )

    kwargs = provider._build_kwargs(
        messages=[{"role": "user", "content": "hello"}],
        tools=None,
        model="gpt-5-chat",
        max_tokens=4096,
        temperature=0.7,
        reasoning_effort=None,
        tool_choice=None,
    )

    assert kwargs["model"] == "gpt-5-chat"
    assert kwargs["max_completion_tokens"] == 4096
    assert "max_tokens" not in kwargs
    assert "temperature" not in kwargs


def test_openai_compat_preserves_message_level_reasoning_fields() -> None:
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider()

    sanitized = provider._sanitize_messages(
        [
            {"role": "user", "content": "hi"},
            {
                "role": "assistant",
                "content": "done",
                "reasoning_content": "hidden",
                "extra_content": {"debug": True},
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "fn", "arguments": "{}"},
                        "extra_content": {"google": {"thought_signature": "sig"}},
                    }
                ],
            },
            {"role": "user", "content": "thanks"},
        ]
    )

    assert sanitized[1]["reasoning_content"] == "hidden"
    assert sanitized[1]["extra_content"] == {"debug": True}
    assert sanitized[1]["tool_calls"][0]["extra_content"] == {
        "google": {"thought_signature": "sig"}
    }


def test_openai_compat_deduplicates_duplicate_tool_call_ids_in_history() -> None:
    """Providers that reuse one id for parallel calls must not produce an
    ambiguous pairing between assistant tool_calls and their tool results."""
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider()

    sanitized = provider._sanitize_messages(
        [
            {"role": "user", "content": "check both files"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": "dup_call",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'},
                    },
                    {
                        "id": "dup_call",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": '{"path":"b.txt"}'},
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "dup_call", "content": "a contents"},
            {"role": "tool", "tool_call_id": "dup_call", "content": "b contents"},
            {"role": "user", "content": "thanks"},
        ]
    )

    tc_ids = [tc["id"] for tc in sanitized[1]["tool_calls"]]
    assert len(tc_ids) == 2
    assert tc_ids[0] != tc_ids[1]

    result_ids = [m["tool_call_id"] for m in sanitized if m.get("role") == "tool"]
    assert result_ids == tc_ids


@pytest.mark.asyncio
async def test_openai_compat_stream_watchdog_returns_error_on_stall(monkeypatch) -> None:
    monkeypatch.setenv("HAHOBOT_STREAM_IDLE_TIMEOUT_S", "0.01")
    stream = _StalledStream()
    mock_create = AsyncMock(return_value=stream)
    spec = find_by_name("openai")

    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI") as mock_client_cls:
        client_instance = mock_client_cls.return_value
        client_instance.chat.completions.create = mock_create

        provider = OpenAICompatProvider(
            api_key="sk-test-key",
            default_model="gpt-4o",
            spec=spec,
        )
        result = await provider.chat_stream(
            messages=[{"role": "user", "content": "hello"}],
            model="gpt-4o",
        )

    assert result.finish_reason == "error"
    assert result.content is not None
    assert "stream stalled" in result.content
    assert stream.closed


# ---------------------------------------------------------------------------
# Provider-specific thinking parameters (extra_body)
# ---------------------------------------------------------------------------


def _build_kwargs_for(provider_name: str, model: str, reasoning_effort=None):
    spec = find_by_name(provider_name)
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        p = OpenAICompatProvider(api_key="k", default_model=model, spec=spec)
    return p._build_kwargs(
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        model=model,
        max_tokens=1024,
        temperature=0.7,
        reasoning_effort=reasoning_effort,
        tool_choice=None,
    )


def test_dashscope_thinking_enabled_with_reasoning_effort() -> None:
    kw = _build_kwargs_for("dashscope", "qwen3-plus", reasoning_effort="medium")
    assert kw["extra_body"] == {"enable_thinking": True}


def test_dashscope_thinking_disabled_for_minimal() -> None:
    kw = _build_kwargs_for("dashscope", "qwen3-plus", reasoning_effort="minimal")
    assert kw["extra_body"] == {"enable_thinking": False}


def test_dashscope_no_extra_body_when_reasoning_effort_none() -> None:
    kw = _build_kwargs_for("dashscope", "qwen-turbo", reasoning_effort=None)
    assert "extra_body" not in kw


def test_qwen_thinking_enabled_through_openrouter_model_mapping() -> None:
    kw = _build_kwargs_for("openrouter", "qwen/qwen3.6-flash", reasoning_effort="medium")

    assert kw["reasoning_effort"] == "medium"
    assert kw["extra_body"] == {"enable_thinking": True}


def test_qwen_thinking_disabled_through_custom_model_mapping() -> None:
    kw = _build_kwargs_for("custom", "qwen3.5-flash", reasoning_effort="none")

    assert "reasoning_effort" not in kw
    assert kw["extra_body"] == {"enable_thinking": False}


def test_qwen_model_mapping_preserves_provider_default_when_effort_omitted() -> None:
    kw = _build_kwargs_for("openrouter", "qwen/qwen3.7-plus", reasoning_effort=None)

    assert "reasoning_effort" not in kw
    assert "extra_body" not in kw


def test_volcengine_thinking_enabled() -> None:
    kw = _build_kwargs_for("volcengine", "doubao-seed-2-0-pro", reasoning_effort="high")
    assert kw["extra_body"] == {"thinking": {"type": "enabled"}}


def test_byteplus_thinking_disabled_for_minimal() -> None:
    kw = _build_kwargs_for("byteplus", "doubao-seed-2-0-pro", reasoning_effort="minimal")
    assert kw["extra_body"] == {"thinking": {"type": "disabled"}}


def test_byteplus_no_extra_body_when_reasoning_effort_none() -> None:
    kw = _build_kwargs_for("byteplus", "doubao-seed-2-0-pro", reasoning_effort=None)
    assert "extra_body" not in kw


def test_openai_no_thinking_extra_body() -> None:
    """Non-thinking providers should never get extra_body for thinking."""
    kw = _build_kwargs_for("openai", "gpt-4o", reasoning_effort="medium")
    assert "extra_body" not in kw


@pytest.mark.parametrize("model", ["kimi-k2.5", "kimi-k2.6"])
@pytest.mark.parametrize("reasoning_effort", [None, "none", "minimal", "medium", "high"])
def test_moonshot_kimi_k25_k26_omit_temperature(
    model: str,
    reasoning_effort: str | None,
) -> None:
    kw = _build_kwargs_for("moonshot", model, reasoning_effort=reasoning_effort)
    assert "temperature" not in kw


@pytest.mark.parametrize("model", ["kimi-k2.7", "kimi-k2.7-code-highspeed"])
def test_moonshot_kimi_k27_forces_temperature(model: str) -> None:
    kw = _build_kwargs_for("moonshot", model)
    assert kw["temperature"] == 1.0


def test_deepseek_thinking_enabled_and_backfills_legacy_assistant_reasoning() -> None:
    spec = find_by_name("deepseek")
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider(api_key="k", default_model="deepseek-reasoner", spec=spec)
    kw = provider._build_kwargs(
        messages=[
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "legacy response"},
            {"role": "user", "content": "continue"},
        ],
        tools=None,
        model="deepseek-reasoner",
        max_tokens=1024,
        temperature=0.7,
        reasoning_effort="medium",
        tool_choice=None,
    )

    assert kw["extra_body"] == {"thinking": {"type": "enabled"}}
    assert kw["messages"][1]["reasoning_content"] == ""


def test_minimax_uses_reasoning_split_style() -> None:
    kw = _build_kwargs_for("minimax", "MiniMax-M1", reasoning_effort="high")
    assert kw["extra_body"] == {"reasoning_split": True}


def test_dashscope_accepts_minimum_alias_as_minimal() -> None:
    kw = _build_kwargs_for("dashscope", "qwen3-plus", reasoning_effort="minimum")
    assert kw["reasoning_effort"] == "minimal"
    assert kw["extra_body"] == {"enable_thinking": False}


def test_github_copilot_responses_route_for_gpt5() -> None:
    spec = find_by_name("github_copilot")
    with patch("hahobot.providers.openai_compat_provider.AsyncOpenAI"):
        provider = OpenAICompatProvider(
            api_key="",
            api_base="https://api.githubcopilot.com",
            default_model="github_copilot/gpt-5",
            spec=spec,
        )

    assert provider._should_use_responses_api("github_copilot/gpt-5", None) is True


def test_responses_replay_preserves_call_and_item_ids_and_strips_configured_model_prefix():
    provider = OpenAICompatProvider(spec=find_by_name("github_copilot"))
    messages = [
        {"role": "user", "content": "look"},
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "call_1|fc_abc", "function": {"name": "read", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "tool_call_id": "call_1|fc_abc", "content": "result"},
    ]
    body = provider._build_responses_body(
        messages, None, "github-copilot/gpt-5", 20, 0.1, None, None
    )
    assert body["model"] == "gpt-5"
    assert body["input"][1]["id"] == "fc_abc"
    assert body["input"][1]["call_id"] == body["input"][2]["call_id"] == "call_1"


@pytest.mark.parametrize("raw", ["null", "12", "[1, 2]", '"text"'])
def test_chat_tool_arguments_are_objects_for_both_sdk_and_stream(raw):
    provider = OpenAICompatProvider()
    reply = _fake_tool_call_response()
    reply.choices[0].message.tool_calls[0].function.arguments = raw
    chunk = {
        "choices": [
            {
                "delta": {
                    "tool_calls": [
                        {"index": 0, "id": "c1", "function": {"name": "exec", "arguments": raw}}
                    ]
                }
            }
        ]
    }
    assert provider._parse(reply).tool_calls[0].arguments == {}
    assert provider._parse_chunks([chunk]).tool_calls[0].arguments == {}


async def test_responses_callback_failure_after_first_delta_cannot_trigger_compat_fallback():
    provider = OpenAICompatProvider(default_model="gpt-5")
    event = SimpleNamespace(type="response.output_text.delta", delta="only prefix")
    stream = _ChunkStream([event])
    provider._client.responses.create = AsyncMock(return_value=stream)
    provider._client.chat.completions.create = AsyncMock()
    received = []

    async def sink(delta):
        received.append(delta)
        raise _CompatibilityError("responses unsupported")

    result = await provider.chat_stream_with_retry([], on_content_delta=sink)
    assert result.finish_reason == "error"
    assert received == ["only prefix"] and stream.closed
    provider._client.responses.create.assert_awaited_once()
    provider._client.chat.completions.create.assert_not_called()
    await provider._client.close()
