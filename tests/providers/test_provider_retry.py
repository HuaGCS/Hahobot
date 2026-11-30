import asyncio

import pytest

from hahobot.providers.base import GenerationSettings, LLMProvider, LLMResponse


class ScriptedProvider(LLMProvider):
    def __init__(self, responses):
        super().__init__()
        self._responses = list(responses)
        self.calls = 0
        self.last_kwargs: dict = {}

    async def chat(self, *args, **kwargs) -> LLMResponse:
        self.calls += 1
        self.last_kwargs = kwargs
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response

    def get_default_model(self) -> str:
        return "test-model"


def test_error_response_keeps_nested_connection_cause() -> None:
    provider = ScriptedProvider([])
    err = RuntimeError("Connection error.")
    err.__cause__ = OSError("[Errno 111] Connection refused")

    response = provider._error_response(err)

    assert response.finish_reason == "error"
    assert response.content is not None
    assert "RuntimeError: Connection error." in response.content
    assert "OSError: [Errno 111] Connection refused" in response.content


def test_sanitize_empty_content_drops_whitespace_only_text_blocks() -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": " \n\t "},
                {"type": "text", "text": "keep me"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64,abc"},
                    "_meta": {"path": "/tmp/demo.png"},
                },
            ],
        }
    ]

    sanitized = LLMProvider._sanitize_empty_content(messages)

    assert sanitized == [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "keep me"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
            ],
        }
    ]


def test_sanitize_empty_content_replaces_all_blank_text_blocks() -> None:
    messages = [{"role": "user", "content": [{"type": "text", "text": "   "}]}]

    sanitized = LLMProvider._sanitize_empty_content(messages)

    assert sanitized == [{"role": "user", "content": "(empty)"}]


@pytest.mark.asyncio
async def test_chat_with_retry_retries_transient_error_then_succeeds(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(content="429 rate limit", finish_reason="error"),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[int] = []

    async def _fake_sleep(delay: int) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.finish_reason == "stop"
    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [1]


@pytest.mark.asyncio
async def test_usage_observer_sees_every_retry_attempt(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="429 rate limit",
                finish_reason="error",
                usage={"prompt_tokens": 8, "completion_tokens": 1},
            ),
            LLMResponse(
                content="ok",
                usage={"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 12},
            ),
        ]
    )
    observed: list[dict[str, int]] = []
    provider.add_usage_observer(observed.append)

    async def _fake_sleep(_delay: int) -> None:
        return None

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert observed == [
        {"prompt_tokens": 8, "completion_tokens": 1},
        {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 12},
    ]


@pytest.mark.asyncio
async def test_chat_with_retry_retries_relay_upstream_failure(monkeypatch) -> None:
    # new-api/one-api wrap a transient upstream blip as a generic 400
    # invalid_request_error; the body phrase is the only retry signal.
    relay_error = (
        'Error: {"message": "Error from provider (Console): Upstream request failed", '
        '"type": "invalid_request_error", "param": "", "code": "invalid_request_error"}'
    )
    provider = ScriptedProvider(
        [
            LLMResponse(content=relay_error, finish_reason="error", error_status_code=400),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[int] = []

    async def _fake_sleep(delay: int) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.finish_reason == "stop"
    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [1]


@pytest.mark.asyncio
async def test_chat_with_retry_does_not_retry_non_transient_error(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(content="401 unauthorized", finish_reason="error"),
        ]
    )
    delays: list[int] = []

    async def _fake_sleep(delay: int) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "401 unauthorized"
    assert provider.calls == 1
    assert delays == []


@pytest.mark.asyncio
async def test_chat_with_retry_returns_final_error_after_retries(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(content="429 rate limit a", finish_reason="error"),
            LLMResponse(content="429 rate limit b", finish_reason="error"),
            LLMResponse(content="429 rate limit c", finish_reason="error"),
            LLMResponse(content="503 final server error", finish_reason="error"),
        ]
    )
    delays: list[int] = []

    async def _fake_sleep(delay: int) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "503 final server error"
    assert provider.calls == 4
    assert delays == [1, 2, 4]


@pytest.mark.asyncio
async def test_chat_with_retry_preserves_cancelled_error() -> None:
    provider = ScriptedProvider([asyncio.CancelledError()])

    with pytest.raises(asyncio.CancelledError):
        await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])


@pytest.mark.asyncio
async def test_chat_with_retry_uses_provider_generation_defaults() -> None:
    """When callers omit generation params, provider.generation defaults are used."""
    provider = ScriptedProvider([LLMResponse(content="ok")])
    provider.generation = GenerationSettings(
        temperature=0.2, max_tokens=321, reasoning_effort="high"
    )

    await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert provider.last_kwargs["temperature"] == 0.2
    assert provider.last_kwargs["max_tokens"] == 321
    assert provider.last_kwargs["reasoning_effort"] == "high"


@pytest.mark.asyncio
async def test_chat_with_retry_explicit_override_beats_defaults() -> None:
    """Explicit kwargs should override provider.generation defaults."""
    provider = ScriptedProvider([LLMResponse(content="ok")])
    provider.generation = GenerationSettings(
        temperature=0.2, max_tokens=321, reasoning_effort="high"
    )

    await provider.chat_with_retry(
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.9,
        max_tokens=9999,
        reasoning_effort="low",
    )

    assert provider.last_kwargs["temperature"] == 0.9
    assert provider.last_kwargs["max_tokens"] == 9999
    assert provider.last_kwargs["reasoning_effort"] == "low"


# ---------------------------------------------------------------------------
# Image fallback tests
# ---------------------------------------------------------------------------

_IMAGE_MSG = [
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "describe this"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/png;base64,abc"},
                "_meta": {"path": "/media/test.png"},
            },
        ],
    },
]

_IMAGE_MSG_NO_META = [
    {
        "role": "user",
        "content": [
            {"type": "text", "text": "describe this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,abc"}},
        ],
    },
]


@pytest.mark.asyncio
async def test_non_transient_error_with_images_retries_without_images() -> None:
    """Any non-transient error retries once with images stripped when images are present."""
    provider = ScriptedProvider(
        [
            LLMResponse(content="API调用参数有误,请检查文档", finish_reason="error"),
            LLMResponse(content="ok, no image"),
        ]
    )

    response = await provider.chat_with_retry(messages=_IMAGE_MSG)

    assert response.content == "ok, no image"
    assert provider.calls == 2
    msgs_on_retry = provider.last_kwargs["messages"]
    for msg in msgs_on_retry:
        content = msg.get("content")
        if isinstance(content, list):
            assert all(b.get("type") != "image_url" for b in content)
            assert any("[image: /media/test.png]" in (b.get("text") or "") for b in content)


@pytest.mark.asyncio
async def test_non_transient_error_without_images_no_retry() -> None:
    """Non-transient errors without image content are returned immediately."""
    provider = ScriptedProvider(
        [
            LLMResponse(content="401 unauthorized", finish_reason="error"),
        ]
    )

    response = await provider.chat_with_retry(
        messages=[{"role": "user", "content": "hello"}],
    )

    assert provider.calls == 1
    assert response.finish_reason == "error"


@pytest.mark.asyncio
async def test_image_fallback_returns_error_on_second_failure() -> None:
    """If the image-stripped retry also fails, return that error."""
    provider = ScriptedProvider(
        [
            LLMResponse(content="some model error", finish_reason="error"),
            LLMResponse(content="still failing", finish_reason="error"),
        ]
    )

    response = await provider.chat_with_retry(messages=_IMAGE_MSG)

    assert provider.calls == 2
    assert response.content == "still failing"
    assert response.finish_reason == "error"


@pytest.mark.asyncio
async def test_image_fallback_without_meta_uses_default_placeholder() -> None:
    """When _meta is absent, fallback placeholder is '[image omitted]'."""
    provider = ScriptedProvider(
        [
            LLMResponse(content="error", finish_reason="error"),
            LLMResponse(content="ok"),
        ]
    )

    response = await provider.chat_with_retry(messages=_IMAGE_MSG_NO_META)

    assert response.content == "ok"
    assert provider.calls == 2
    msgs_on_retry = provider.last_kwargs["messages"]
    for msg in msgs_on_retry:
        content = msg.get("content")
        if isinstance(content, list):
            assert any("[image omitted]" in (b.get("text") or "") for b in content)


@pytest.mark.asyncio
async def test_chat_with_retry_uses_retry_after_and_emits_wait_progress(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(content="429 rate limit, retry after 7s", finish_reason="error"),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []
    progress: list[str] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    async def _progress(msg: str) -> None:
        progress.append(msg)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(
        messages=[{"role": "user", "content": "hello"}],
        on_retry_wait=_progress,
    )

    assert response.content == "ok"
    assert delays == [7.0]
    assert progress and "7s" in progress[0]


def test_extract_retry_after_supports_common_provider_formats() -> None:
    assert LLMProvider._extract_retry_after('{"error":{"retry_after":20}}') == 20.0
    assert LLMProvider._extract_retry_after("Rate limit reached, please try again in 20s") == 20.0
    assert LLMProvider._extract_retry_after("retry-after: 20") == 20.0


@pytest.mark.parametrize(
    ("hint", "seconds"),
    [
        ("try again in 1m30s", 90),
        ("try again in 1h2m3s400ms", 3723.4),
        ("try again in 2.5s50ms", 2.55),
        ("try again in 100 milliseconds", 0.1),
        ("retry after 2s; try again in 3m2s", 2),
    ],
)
def test_compound_retry_duration(hint, seconds):
    assert LLMProvider._extract_retry_after(hint) == pytest.approx(seconds)


def test_extract_retry_after_from_headers_supports_numeric_and_http_date() -> None:
    assert LLMProvider._extract_retry_after_from_headers({"Retry-After": "20"}) == 20.0
    assert LLMProvider._extract_retry_after_from_headers({"retry-after": "20"}) == 20.0
    assert (
        LLMProvider._extract_retry_after_from_headers(
            {"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"},
        )
        == 0.1
    )


def test_extract_retry_after_from_headers_supports_retry_after_ms() -> None:
    assert LLMProvider._extract_retry_after_from_headers({"retry-after-ms": "250"}) == 0.25
    assert LLMProvider._extract_retry_after_from_headers({"Retry-After-Ms": "1000"}) == 1.0
    assert (
        LLMProvider._extract_retry_after_from_headers(
            {"retry-after-ms": "500", "retry-after": "10"},
        )
        == 0.5
    )


@pytest.mark.asyncio
async def test_chat_with_retry_prefers_structured_retry_after_when_present(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(content="429 rate limit", finish_reason="error", retry_after=9.0),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok"
    assert delays == [9.0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "retry_kwargs",
    [
        {"retry_after": 61.0},
        {"error_retry_after_s": float("inf")},
    ],
)
async def test_standard_retry_rejects_oversized_provider_delay(
    monkeypatch, retry_kwargs: dict[str, float]
) -> None:
    error = LLMResponse(content="429 rate limit", finish_reason="error", **retry_kwargs)
    provider = ScriptedProvider([error, LLMResponse(content="should not run")])
    delays: list[float] = []
    progress: list[str] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    async def _progress(message: str) -> None:
        progress.append(message)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(
        messages=[{"role": "user", "content": "hello"}],
        on_retry_wait=_progress,
    )

    assert response is error
    assert provider.calls == 1
    assert delays == []
    assert progress == []


@pytest.mark.asyncio
async def test_standard_retry_accepts_delay_at_safety_boundary(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(content="429 rate limit", finish_reason="error", retry_after=60.0),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [30.0, 30.0]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_after", [61.0, float("inf")])
async def test_persistent_retry_caps_oversized_provider_delay(
    monkeypatch, retry_after: float
) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="429 rate limit",
                finish_reason="error",
                retry_after=retry_after,
            ),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(
        messages=[{"role": "user", "content": "hello"}],
        retry_mode="persistent",
    )

    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [30.0, 30.0]


@pytest.mark.asyncio
async def test_chat_with_retry_retries_structured_status_code_without_keyword(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="request failed",
                finish_reason="error",
                error_status_code=409,
            ),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [1]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "code"),
    [
        ("quota exhausted", "insufficient_quota"),
        ("rate limit", "insufficient_credits"),
        ("You have insufficient credits to make this request", None),
    ],
)
async def test_chat_with_retry_stops_on_429_quota_exhausted(monkeypatch, content, code) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content=content,
                finish_reason="error",
                error_status_code=429,
                error_code=code,
            ),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.finish_reason == "error"
    assert provider.calls == 1
    assert delays == []


@pytest.mark.asyncio
async def test_chat_with_retry_retries_429_transient_rate_limit(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content='{"error":{"type":"rate_limit_exceeded","code":"rate_limit_exceeded"}}',
                finish_reason="error",
                error_status_code=429,
                error_type="rate_limit_exceeded",
                error_code="rate_limit_exceeded",
                error_retry_after_s=0.2,
            ),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [0.2]


@pytest.mark.asyncio
async def test_chat_with_retry_retries_structured_timeout_kind(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="request failed",
                finish_reason="error",
                error_kind="timeout",
            ),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok"
    assert provider.calls == 2
    assert delays == [1]


@pytest.mark.asyncio
async def test_chat_with_retry_structured_should_retry_false_disables_retry(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="429 rate limit",
                finish_reason="error",
                error_should_retry=False,
            ),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.finish_reason == "error"
    assert provider.calls == 1
    assert delays == []


@pytest.mark.asyncio
async def test_chat_with_retry_prefers_structured_retry_after(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            LLMResponse(
                content="429 rate limit, retry after 99s",
                finish_reason="error",
                error_retry_after_s=0.2,
            ),
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok"
    assert delays == [0.2]


@pytest.mark.asyncio
async def test_persistent_retry_aborts_after_ten_identical_transient_errors(monkeypatch) -> None:
    provider = ScriptedProvider(
        [
            *[LLMResponse(content="429 rate limit", finish_reason="error") for _ in range(10)],
            LLMResponse(content="ok"),
        ]
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await provider.chat_with_retry(
        messages=[{"role": "user", "content": "hello"}],
        retry_mode="persistent",
    )

    assert response.finish_reason == "error"
    assert response.content == "429 rate limit"
    assert provider.calls == 10
    assert delays == [1, 2, 4, 4, 4, 4, 4, 4, 4]
