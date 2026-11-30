import asyncio

import pytest

from hahobot.agent.runner import AgentRunner, AgentRunSpec
from hahobot.agent.tools.registry import ToolRegistry
from hahobot.providers.base import GenerationSettings, LLMProvider, LLMResponse
from hahobot.providers.pool_provider import ProviderPoolEntry, ProviderPoolProvider


class ScriptedProvider(LLMProvider):
    def __init__(self, responses, *, default_model: str = "test-model"):
        super().__init__()
        self._responses = list(responses)
        self._default_model = default_model
        self.calls = 0
        self.models: list[str | None] = []
        self.last_kwargs: dict = {}

    async def chat(self, *args, **kwargs) -> LLMResponse:
        self.calls += 1
        self.last_kwargs = kwargs
        self.models.append(kwargs.get("model"))
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response

    async def chat_stream(self, *args, on_content_delta=None, **kwargs) -> LLMResponse:
        self.calls += 1
        self.last_kwargs = kwargs
        self.models.append(kwargs.get("model"))
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        if on_content_delta and response.content:
            midpoint = max(1, len(response.content) // 2)
            await on_content_delta(response.content[:midpoint])
            await on_content_delta(response.content[midpoint:])
        return response

    def get_default_model(self) -> str:
        return self._default_model


@pytest.mark.asyncio
async def test_pool_failover_uses_next_provider_after_error() -> None:
    first = ScriptedProvider(
        [
            LLMResponse(
                content="service unavailable",
                error_status_code=503,
                finish_reason="error",
                usage={"prompt_tokens": 5, "completion_tokens": 1},
            )
        ]
    )
    second = ScriptedProvider(
        [LLMResponse(content="ok from second", usage={"prompt_tokens": 7, "completion_tokens": 2})]
    )
    pool = ProviderPoolProvider(
        [
            ProviderPoolEntry(name="openrouter", provider=first),
            ProviderPoolEntry(name="deepseek", provider=second),
        ],
        strategy="failover",
        default_model="shared-model",
    )
    observed: list[dict[str, int]] = []
    pool.add_usage_observer(observed.append)

    response = await pool.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "ok from second"
    assert first.calls == 1
    assert second.calls == 1
    assert first.models == ["shared-model"]
    assert second.models == ["shared-model"]
    assert pool.api_key == second.api_key
    assert pool.api_base == second.api_base
    assert observed == [
        {"prompt_tokens": 5, "completion_tokens": 1},
        {"prompt_tokens": 7, "completion_tokens": 2},
    ]


@pytest.mark.asyncio
async def test_pool_fails_over_without_sleeping_on_oversized_retry_hint(monkeypatch) -> None:
    first_error = LLMResponse(
        content="429 rate limit",
        finish_reason="error",
        retry_after=61.0,
    )
    first = ScriptedProvider([first_error])
    second = ScriptedProvider([LLMResponse(content="recovered")])
    pool = ProviderPoolProvider(
        [
            ProviderPoolEntry(name="primary", provider=first),
            ProviderPoolEntry(name="secondary", provider=second),
        ],
        strategy="failover",
        default_model="shared-model",
    )
    delays: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", _fake_sleep)

    response = await pool.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "recovered"
    assert first.calls == 1
    assert second.calls == 1
    assert delays == []


@pytest.mark.asyncio
async def test_agent_runner_can_pass_retry_contract_through_provider_pool() -> None:
    concrete = ScriptedProvider([LLMResponse(content="pool reply")])
    pool = ProviderPoolProvider(
        [ProviderPoolEntry(name="primary", provider=concrete)],
        default_model="shared-model",
    )

    result = await AgentRunner(pool).run(
        AgentRunSpec(
            initial_messages=[{"role": "user", "content": "hello"}],
            tools=ToolRegistry(),
            model="shared-model",
            max_iterations=1,
            provider_retry_mode="persistent",
        )
    )

    assert result.final_content == "pool reply"
    assert concrete.calls == 1


def test_pool_usage_observer_add_rolls_back_partial_registration() -> None:
    first = ScriptedProvider([])

    class _RejectingProvider(ScriptedProvider):
        def add_usage_observer(self, observer) -> None:
            raise RuntimeError("observer rejected")

    rejecting = _RejectingProvider([])
    pool = ProviderPoolProvider(
        [
            ProviderPoolEntry(name="first", provider=first),
            ProviderPoolEntry(name="rejecting", provider=rejecting),
        ]
    )

    def observer(_usage) -> None:
        return None

    with pytest.raises(RuntimeError, match="observer rejected"):
        pool.add_usage_observer(observer)

    assert observer not in pool._usage_observers
    assert observer not in first._usage_observers


@pytest.mark.asyncio
async def test_pool_round_robin_rotates_starting_provider() -> None:
    first = ScriptedProvider(
        [LLMResponse(content="first turn"), LLMResponse(content="fallback turn")]
    )
    second = ScriptedProvider(
        [LLMResponse(content="second turn"), LLMResponse(content="fourth turn")]
    )
    pool = ProviderPoolProvider(
        [
            ProviderPoolEntry(name="openrouter", provider=first),
            ProviderPoolEntry(name="deepseek", provider=second),
        ],
        strategy="round_robin",
        default_model="rr-model",
    )

    response_one = await pool.chat_with_retry(messages=[{"role": "user", "content": "1"}])
    response_two = await pool.chat_with_retry(messages=[{"role": "user", "content": "2"}])

    assert response_one.content == "first turn"
    assert response_two.content == "second turn"
    assert first.calls == 1
    assert second.calls == 1


@pytest.mark.asyncio
async def test_pool_round_robin_falls_through_after_selected_provider_error() -> None:
    first = ScriptedProvider(
        [LLMResponse(content="service unavailable", error_status_code=503, finish_reason="error")]
    )
    second = ScriptedProvider([LLMResponse(content="recovered")])
    pool = ProviderPoolProvider(
        [
            ProviderPoolEntry(name="openrouter", provider=first),
            ProviderPoolEntry(name="deepseek", provider=second),
        ],
        strategy="round_robin",
        default_model="rr-model",
    )

    response = await pool.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert response.content == "recovered"
    assert first.calls == 1
    assert second.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("first_target", [True, False])
async def test_pool_forwards_deltas_immediately_and_never_replays_after_output(first_target):
    started = asyncio.Event()
    finish = asyncio.Event()
    deltas = []

    class InterruptedStream(ScriptedProvider):
        async def chat_stream(self, *, on_content_delta, **kwargs):
            self.calls += 1
            await on_content_delta("partial")
            started.set()
            await finish.wait()
            return LLMResponse(
                content="stream timeout", finish_reason="error", error_kind="timeout"
            )

    interrupted = InterruptedStream([])
    other = ScriptedProvider([RuntimeError("connection reset")])
    entries = [ProviderPoolEntry("first", interrupted), ProviderPoolEntry("other", other)]
    pool = ProviderPoolProvider(entries if first_target else entries[::-1])
    task = asyncio.create_task(
        pool.chat_stream_with_retry(
            messages=[],
            on_content_delta=lambda d: _collect_delta(deltas, d),
            retry_mode="persistent",
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 1)
        assert deltas == ["partial"]
    finally:
        finish.set()
        response = await asyncio.wait_for(task, 1)

    assert response.error_kind == "timeout"
    assert interrupted.calls == 1
    assert other.calls == (0 if first_target else 1)
    assert deltas == ["partial"]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422, 429])
async def test_pool_deterministic_client_errors_stop_at_current_target(status):
    error = LLMResponse(
        content="invalid parameter: timeout",
        finish_reason="error",
        error_status_code=status,
        error_code="insufficient_quota" if status == 429 else None,
    )
    first, second = ScriptedProvider([error]), ScriptedProvider([])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)])

    assert await pool.chat_with_retry(messages=[], retry_mode="persistent") is error
    assert (first.calls, second.calls) == (1, 0)


async def test_pool_skips_cooling_targets_and_resumes_after_cooldown(monkeypatch):
    now = 1000.0
    monkeypatch.setattr("hahobot.providers.pool_provider.monotonic", lambda: now)
    error = LLMResponse(content="busy", finish_reason="error", error_status_code=503)
    first = ScriptedProvider([error, LLMResponse(content="primary")])
    second = ScriptedProvider([LLMResponse(content="fallback"), error])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)])

    assert (await pool.chat([])).content == "fallback"
    assert await pool.chat([]) is error
    backoff = await pool.chat([])
    assert backoff.error_status_code == 503
    assert backoff.retry_after == 30
    assert (first.calls, second.calls) == (1, 2)
    now += backoff.retry_after
    assert (await pool.chat([])).content == "primary"


async def test_only_final_target_spends_persistent_retry_budget(monkeypatch):
    error = LLMResponse(content="busy", finish_reason="error", error_status_code=503)
    first = ScriptedProvider([error])
    second = ScriptedProvider([error, LLMResponse(content="ready")])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)])
    progress = []

    async def wait_message(message):
        progress.append(message)

    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_sleep)
    result = await pool.chat_with_retry([], retry_mode="persistent", on_retry_wait=wait_message)
    assert result.content == "ready"
    assert (first.calls, second.calls) == (1, 2)
    assert len(progress) == 1 and "persistent retry" in progress[0]


@pytest.mark.asyncio
async def test_pool_generation_settings_propagate_to_children() -> None:
    first = ScriptedProvider([LLMResponse(content="ok")])
    second = ScriptedProvider([LLMResponse(content="ok2")])
    pool = ProviderPoolProvider(
        [
            ProviderPoolEntry(name="openrouter", provider=first),
            ProviderPoolEntry(name="deepseek", provider=second),
        ],
        strategy="failover",
        default_model="shared-model",
    )
    pool.generation = GenerationSettings(temperature=0.2, max_tokens=321, reasoning_effort="high")

    await pool.chat_with_retry(messages=[{"role": "user", "content": "hello"}])

    assert first.last_kwargs["temperature"] == 0.2
    assert first.last_kwargs["max_tokens"] == 321
    assert first.last_kwargs["reasoning_effort"] == "high"
    assert second.generation.max_tokens == 321


async def _collect_delta(deltas: list[str], delta: str) -> None:
    deltas.append(delta)
    await asyncio.sleep(0)


async def test_callback_failure_does_not_replay_or_cool_healthy_target():
    first = ScriptedProvider([LLMResponse(content="first"), LLMResponse(content="still healthy")])
    second = ScriptedProvider([])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)])
    delivered = []

    async def broken_sink(delta):
        delivered.append(delta)
        raise ConnectionError("client disconnected")

    failed = await pool.chat_stream_with_retry(
        [], on_content_delta=broken_sink, retry_mode="persistent"
    )
    assert failed.finish_reason == "error" and len(delivered) == 1
    assert (await pool.chat([])).content == "still healthy"
    assert (first.calls, second.calls) == (2, 0)


async def test_concurrent_failover_skips_target_cooled_during_primary_attempt():
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    error = LLMResponse(content="busy", finish_reason="error", error_status_code=503)

    class BlockFirst(ScriptedProvider):
        async def chat(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                first_started.set()
                await release_first.wait()
            return error

    first, second = BlockFirst([]), ScriptedProvider([error])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)])
    task = asyncio.create_task(pool.chat([]))
    try:
        await asyncio.wait_for(first_started.wait(), 1)
        assert await pool.chat([]) is error
    finally:
        release_first.set()
        assert await asyncio.wait_for(task, 1) is error
    assert (first.calls, second.calls) == (2, 1)
    assert (await pool.chat([])).retry_after is not None


@pytest.mark.parametrize(
    "mode,expected_waits", [("standard", [1, 2, 4]), ("persistent", [1, 2, 4, 4])]
)
async def test_inflight_last_available_target_keeps_one_retry_budget(
    monkeypatch, mode, expected_waits
):
    started, release = asyncio.Event(), asyncio.Event()
    busy = LLMResponse(content="busy", finish_reason="error", error_status_code=503)
    now = 1000.0
    monkeypatch.setattr("hahobot.providers.pool_provider.monotonic", lambda: now)
    waits = []

    async def wait(delay):
        nonlocal now
        waits.append(delay)
        now += 31  # The alternative becomes ready after the first target claimed the budget.

    class BlockPrimary(ScriptedProvider):
        async def chat(self, **kwargs):
            if not self.calls:
                started.set()
                await release.wait()
            return await super().chat(**kwargs)

    first = BlockPrimary([busy] * 4 + [LLMResponse(content="recovered")])
    second = ScriptedProvider([busy])
    pool = ProviderPoolProvider(
        [ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)], strategy="round_robin"
    )
    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", wait)
    task = asyncio.create_task(pool.chat_with_retry([], retry_mode=mode))
    async with asyncio.timeout(2):
        await started.wait()

        # This independent round-robin stream hits the fallback, exposes a delta, then fails.
        async def consume(_text):
            pass

        assert await pool.chat_stream([], on_content_delta=consume) is busy
        release.set()
        result = await task
    assert waits == expected_waits
    assert first.calls == len(waits) + 1
    assert second.calls == 1
    assert result.content == ("busy" if mode == "standard" else "recovered")


async def test_persistent_pool_waits_for_earliest_cooldown_before_selecting(monkeypatch):
    now = 2000.0
    monkeypatch.setattr("hahobot.providers.pool_provider.monotonic", lambda: now)
    busy = LLMResponse(content="busy", finish_reason="error", error_status_code=503)
    first = ScriptedProvider([LLMResponse(content="busy", finish_reason="error", retry_after=45)])
    second = ScriptedProvider([busy, LLMResponse(content="ready")])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", first), ProviderPoolEntry("b", second)])
    assert await pool.chat([]) is busy
    assert (await pool.chat_with_retry([])).retry_after == 30

    waits, progress = [], []

    async def wait(delay):
        nonlocal now
        waits.append(delay)
        now += delay

    async def on_wait(notice):
        progress.append(notice)

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", wait)
    result = await pool.chat_with_retry([], retry_mode="persistent", on_retry_wait=on_wait)
    assert result.content == "ready"
    assert waits == [30] and len(progress) == 1
    assert (first.calls, second.calls) == (1, 2)


async def test_persistent_pool_all_cooldown_wait_propagates_cancel(monkeypatch):
    busy = LLMResponse(content="busy", finish_reason="error", error_status_code=503)
    provider = ScriptedProvider([busy])
    pool = ProviderPoolProvider([ProviderPoolEntry("a", provider)])
    assert await pool.chat([]) is busy
    waiting = asyncio.Event()

    async def wait(delay):
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr("hahobot.providers.base.asyncio.sleep", wait)
    task = asyncio.create_task(pool.chat_stream_with_retry([], retry_mode="persistent"))
    async with asyncio.timeout(2):
        await waiting.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert provider.calls == 1
