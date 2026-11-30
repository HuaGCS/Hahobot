# Python SDK

Use hahobot programmatically — load config, run the agent, get results.

## Quick Start

```python
import asyncio
from hahobot import Hahobot


async def main():
    async with Hahobot.from_config() as bot:
        result = await bot.run("What time is it in Tokyo?")
        print(result.content)


asyncio.run(main())
```

## API

### `Hahobot.from_config(config_path?, *, workspace?, on_outbound?)`

Create a `Hahobot` from a config file.

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `config_path` | `str \| Path \| None` | `None` | Path to `config.json`. Defaults to `~/.hahobot/config.json`. |
| `workspace` | `str \| Path \| None` | `None` | Override workspace directory from config. |
| `on_outbound` | async callable | `None` | Receive an `OutboundMessage` from the `message` tool or a background command. Return after accepting it, or raise if delivery fails. |

Raises `FileNotFoundError` if an explicit path doesn't exist.

### `await bot.run(message, *, session_key?, hooks?, on_progress?)`

Run the agent once. Returns a `RunResult`.

| Param | Type | Default | Description |
|-------|------|---------|-------------|
| `message` | `str` | *(required)* | The user message to process. |
| `session_key` | `str` | `"sdk:default"` | Session identifier for conversation isolation. Different keys get independent history. |
| `hooks` | `list[AgentHook] \| None` | `None` | Lifecycle hooks for this run only. |
| `on_progress` | async callable | `None` | Receive progress text for this call. Accept the optional keyword `tool_hint=False` to distinguish tool activity. |

```python
# Isolated sessions — each user gets independent conversation history
await bot.run("hi", session_key="user-alice")
await bot.run("hi", session_key="user-bob")
```

The embedding application owns process restarts and updates. A chat `/restart` or mutating
`/update` returns guidance to the caller. `/update check` is available for inspection.

By default the SDK returns the final reply directly. It skips unobserved progress, and
the `message` tool reports that sending is unconfigured. To display progress for one run:

```python
async def show_progress(text: str, *, tool_hint: bool = False) -> None:
    print("Tool" if tool_hint else "Progress", text, flush=True)


async with Hahobot.from_config() as bot:
    result = await bot.run("List the files in this workspace", on_progress=show_progress)
    print(result.content)
```

With an `on_outbound` receiver, a successful `message` call to the current chat delivers
the reply through that receiver once. In that case `RunResult.content` is empty and
`RunResult.messages` retains the turn. A failed send leaves the direct reply available.

### `RunResult`

| Field | Type | Description |
|-------|------|-------------|
| `content` | `str` | The agent's final text response. |
| `tools_used` | `list[str]` | Tool names invoked during the run. |
| `messages` | `list[dict]` | Current input and the messages generated in this run, including assistant tool calls and tool results. |

## Hooks

Hooks let you observe or modify the agent loop without touching internals.

Subclass `AgentHook` and override any method:

| Method | When |
|--------|------|
| `before_iteration(ctx)` | Before each LLM call |
| `on_stream(ctx, delta)` | On each streamed token |
| `on_stream_end(ctx, *, resuming)` | When streaming finishes |
| `before_execute_tools(ctx)` | Before tool execution (inspect `ctx.tool_calls`) |
| `after_iteration(ctx)` | After each LLM response |
| `finalize_content(ctx, content)` | Transform final output text |

### Example: Audit Hook

```python
from hahobot.agent import AgentHook, AgentHookContext


class AuditHook(AgentHook):
    def __init__(self):
        self.calls = []

    async def before_execute_tools(self, ctx: AgentHookContext) -> None:
        for tc in ctx.tool_calls:
            self.calls.append(tc.name)
            print(f"[audit] {tc.name}({tc.arguments})")


hook = AuditHook()
result = await bot.run("List files in /tmp", hooks=[hook])
print(f"Tools used: {hook.calls}")
```

### Composing Hooks

Pass multiple hooks — they run in order, errors in one don't block others:

```python
result = await bot.run("hi", hooks=[AuditHook(), MetricsHook()])
```

Under the hood this uses `CompositeHook` for fan-out with error isolation.

### `finalize_content` Pipeline

Unlike the async methods (fan-out), `finalize_content` is a pipeline — each hook's output feeds the next:

```python
class Censor(AgentHook):
    def finalize_content(self, ctx, content):
        return content.replace("secret", "***") if content else content
```

## Full Example

```python
import asyncio
import time
from hahobot import Hahobot
from hahobot.agent import AgentHook, AgentHookContext


class TimingHook(AgentHook):
    async def before_iteration(self, ctx: AgentHookContext) -> None:
        self.started = time.monotonic()

    async def after_iteration(self, ctx: AgentHookContext) -> None:
        elapsed = time.monotonic() - self.started
        print(f"[timing] iteration took {elapsed:.2f}s")


async def main():
    async with Hahobot.from_config(workspace="/my/project") as bot:
        result = await bot.run("Explain the main function", hooks=[TimingHook()])
        print(result.content)


asyncio.run(main())
```
