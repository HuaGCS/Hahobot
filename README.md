<div align="center">
  <img src="hahobot_logo.png" alt="hahobot" width="420">
  <h1>hahobot</h1>
  <p>Persona-first local AI agent runtime and companion framework.</p>
  <p>
    <img src="https://img.shields.io/badge/status-local_project-orange" alt="Local Project">
    <img src="https://img.shields.io/badge/python-%3E%3D3.11-blue" alt="Python">
    <img src="https://img.shields.io/badge/license-MIT-green" alt="License">
    <img src="https://img.shields.io/badge/package-source_only-lightgrey" alt="Source Only">
  </p>
</div>

`hahobot` is the canonical local project in this repository.

It started from the lightweight runtime and channel/tool/provider architecture of
[HKUDS/nanobot](https://github.com/HKUDS/nanobot), moved toward the persona and companion
workflow popularized by [shenmintao/NanoMate](https://github.com/shenmintao/NanoMate), and
adapts the "context files + persistent memory + reflective self-maintenance" philosophy from
[Hermes Agent](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart) into a
workspace-first implementation that is easy to inspect and modify locally.

This repo is not a thin mirror of upstream `nanobot`. It is a reorganized local runtime with its
own persona model, memory layout, gateway/admin workflow, compatibility layer, and companion
oriented built-in skills.

## Table of Contents

- [Project DNA](#project-dna)
- [What Hahobot Ships](#what-hahobot-ships)
- [Install](#install)
- [Quick Start](#quick-start)
- [Workspace Model](#workspace-model)
- [Personas and Companion Workflow](#personas-and-companion-workflow)
- [Memory and Self-Iteration](#memory-and-self-iteration)
- [Channels, Gateway, and API](#channels-gateway-and-api)
- [Tools, Skills, and MCP](#tools-skills-and-mcp)
- [External Hook Bridge](#external-hook-bridge)
- [Compatibility with nanobot](#compatibility-with-nanobot)
- [Upstream Parity](#upstream-parity)
- [Repository Layout](#repository-layout)
- [Development](#development)

## Project DNA

| Source | Borrowed idea | Current hahobot implementation |
| --- | --- | --- |
| `HKUDS/nanobot` | Small, readable agent runtime; channel/provider/tool layering; gateway and CLI spirit | `hahobot agent`, `hahobot gateway`, `hahobot serve`, provider registry, channel manager, OpenAI-compatible API, WhatsApp bridge, `nanobot` compatibility entrypoints |
| `shenmintao/NanoMate` | SillyTavern character workflow and companion orientation | Persona import commands, `STYLE.md` / `LORE.md`, persona-local `VOICE.json`, reference-image manifests, built-in `living-together` and `emotional-companion` skills |
| Hermes Agent docs | Context-file driven memory, persistent long-term memory, reflective maintenance over time | Split memory files (`SOUL.md`, `USER.md`, `PROFILE.md`, `INSIGHTS.md`, `memory/MEMORY.md`), history archive, Dream phase 1/2 reflection, embedded SQLite-FTS top-K retrieval backend with file fallback, and optional Mem0 cross-device sharing |

## What Hahobot Ships

Hahobot is a local-first agent runtime centered on one workspace directory and optional named
personas.

Core capabilities:

- Direct CLI chat with a single local workspace as the source of truth.
- Built-in gateway for messaging channels, status pages, and an admin UI.
- Hermes-style gateway surfaces: the built-in admin/status pages now use a darker dashboard shell
  and include read-only sessions, skills, and cron views for the active runtime workspace.
- Persona workspaces with SillyTavern import, voice overrides, reference images, and companion
  focused skills.
- Long-term memory split across stable user facts, learned collaboration patterns, relationship
  framing, and project memory.
- Dream-style reflective maintenance that can update memory files over time instead of only
  appending chat history.
- Structured archived history for lossless recall via `history_search` / `history_expand`.
- Top-K BM25 retrieval over the persona's `MEMORY.md` via an embedded SQLite-FTS5
  derived index, with whole-file injection kept as a conservative fallback.
- Optional Mem0 augmentation for sharing selected memories across Hahobot projects, devices, and
  Hermes while the complete local memory path remains available offline.
- Built-in tools for web, files, shell, image generation, notebook editing, history recall, cron,
  messaging, runtime self-inspection, and MCP.
- OpenAI-compatible HTTP API for embedding the runtime behind other local systems.
- A compatibility layer that still accepts legacy `nanobot` config paths, imports, CLI entrypoints,
  and old admin cookie names.

## Install

This local project is source-first. The repository itself is the distribution.

### Option 1: `uv` sync

```bash
cd /path/to/Hahobot
uv sync --frozen --all-extras
```

For a base installation, run `uv sync --frozen`. Add the extras for the channels you use, for
example `uv sync --frozen --extra discord --extra feishu`. When upgrading an existing installation,
include its enabled channels in the sync command.

- `discord`, `feishu`, `dingtalk`, `qq` and `mochat` install the corresponding platform SDKs.
- `matrix` includes end-to-end encryption. Building its Python bindings can require `libolm-dev`.
- `weixin` and `wecom` install their channel dependencies.
- The base installation includes the gateway and OpenAI-compatible HTTP API. Existing `[api]` installs remain valid.
- `dev` installs pytest, Ruff and mypy.

### Option 2: editable install with `pip`

```bash
cd /path/to/Hahobot
pip install -e ".[api,matrix,weixin]"
```

If you only want the base runtime:

```bash
pip install -e .
```

When `python -m hahobot` or `hahobot` runs directly from this source checkout, the displayed version
comes from `pyproject.toml` even if the environment still contains stale installed distribution
metadata. Installed wheels continue to report their packaged metadata version.

### Docker Compose

Run `docker compose run --rm hahobot-cli onboard` to initialize the mounted config under
`~/.hahobot`, then `docker compose up -d hahobot-gateway`. The shared image installs its
dependencies from `uv.lock` and includes the API and the Discord, Feishu, DingTalk, QQ and Mochat SDKs.
The default services drop all Linux capabilities. For a gateway configured with
`tools.exec.sandbox=bwrap`, start it with the gateway-only security override:

```bash
docker compose -f docker-compose.yml -f docker-compose.bwrap.yml up -d hahobot-gateway
```

### Optional runtime requirements

- Node.js >= 20.18.1 if you use the local WhatsApp bridge.
- `npm` available in `PATH` for `hahobot channels login whatsapp`.

Windows installs automatically include the IANA timezone database through the conditional `tzdata`
dependency, so cron, heartbeat, and configured `ZoneInfo` timezones do not depend on OS-bundled data.

## Quick Start

### 1. Create config and workspace

```bash
hahobot onboard --wizard
```

If you want the non-interactive bootstrap:

```bash
hahobot onboard
```

By default hahobot uses:

- Config: `~/.hahobot/config.json`
- Workspace: `~/.hahobot/workspace`

### 2. Set a provider and model

Minimal config example:

```json
{
  "providers": {
    "openrouter": {
      "apiKey": "sk-or-v1-xxx"
    }
  },
  "agents": {
    "defaults": {
      "provider": "openrouter",
      "model": "openai/gpt-4.1-mini"
    }
  }
}
```

Provider requests keep a finite wall-clock timeout through `HAHOBOT_LLM_TIMEOUT_S` (`0` disables
it). Streaming requests use the wider `max(300, 2 * timeout)` budget in addition to provider idle
timeouts, allowing healthy long reasoning to finish while still bounding trickle streams.
Provider-supplied retry delays are also bounded: hints through 60 seconds are honored, but standard
finite retry returns the current transient error immediately for a larger or infinite hint so a
provider pool can fail over instead of hanging. Explicit persistent retry keeps recovering with each
wait capped at 60 seconds. Compound waits such as `1m30s` count as 90 seconds. A 429
reporting insufficient credits ends rate-limit retries for that target. In a pool, transient failures
put a target on cooldown. Earlier targets get a single attempt and the final available target uses
the configured retry budget, even if the alternatives enter cooldown during the first call.
When every target is cooling, persistent mode waits for the earliest deadline and checks again.
A deterministic client error ends the request. Streaming deltas go
straight to the caller, and delivery of the first delta ends eligibility for replay or failover.
Responses API function arguments retain their optional fields unless the tool opts into strict
mode. Streaming finishes at the completed or incomplete event, even if the connection stays open.
When the provider filters a response, the turn ends with any text already delivered. An empty
filtered segment gets an explanation in the session language.
Provider keys loaded from config are passed directly to their SDK client and are never copied into
process-global environment variables, so one configured provider cannot overwrite another or leak
its credential into hooks and child processes through environment inheritance. Environment keys
that the operator set before startup remain untouched. To use an environment credential for Anthropic,
set `providers.anthropic.apiKey` to `${ANTHROPIC_API_KEY}` in the instance config.
For direct Moonshot requests, Kimi K2.5/K2.6 leave `temperature` to the server's thinking mode;
K2.7 variants keep the provider-required `1.0` override.
Qwen thinking controls are selected by model family rather than applied to every model on an
OpenAI-compatible endpoint. Anthropic reasoning controls are likewise model/version aware: newer
Opus/Sonnet families use adaptive thinking and effort where supported, while an explicit `none`
disables default thinking instead of behaving like an unset value. Provider-bound nested messages
also sanitize malformed UTF-16 surrogates before JSON encoding. If a provider stops with
`finish_reason="length"`, including before returning visible text, hahobot continues the response
and merges recovered segments into one final/streamed reply. A truncated tool-call batch is
discarded and requested again with complete arguments. Distinct tool-call IDs can share a stream index.

Raw Responses streams skip JSON frames that are not event objects. When consecutive user or
assistant text messages are combined for a provider, indentation and trailing line breaks are preserved.

### 3. Start chatting

Interactive CLI:

```bash
hahobot agent
hahobot agent --continue
hahobot agent --pick-session
hahobot agent --multiline
```

Streamed CLI replies finish with a compact throughput footer such as
`⚡ ≈24.6 tok/s · ≈120 tok · 4.9s`. It estimates visible output tokens with the shared tokenizer and
measures active streaming time across tool-call segments; provider usage remains the billing source.
When an interactive `hahobot agent` process exits, it also prints an invocation-only summary with
completed main-agent turns, model-call count, provider-reported input/output/total and cached tokens,
weighted average streaming throughput, and wall-clock duration. Usage observation covers completed
retry-layer requests made through the shared runtime provider, including subagents, memory work,
`/compact`, and `/review`. Resumed history is not added; cancelled requests without returned usage
cannot be counted.

One-shot prompt:

```bash
hahobot agent -m "Summarize this repository."
```

One-shot mode prints its reply directly, including the acknowledgement for `-m "/stop"`.
It has no outbound channel consumer. A model requesting the `message` tool gets a delivery
error and can return its answer on stdout.

### 4. Start other surfaces

Gateway:

```bash
hahobot gateway
```

OpenAI-compatible API:

```bash
hahobot serve
```

The API binds to `127.0.0.1` by default and is unauthenticated for local use. Set
`api.authKey` to require `Authorization: Bearer <authKey>` on every request (the
`/health` probe stays open). Binding to a wildcard address (`api.host` = `0.0.0.0`
or `::`) **requires** `api.authKey`; `hahobot serve` refuses to start otherwise so
a network-reachable API is never left unauthenticated.

Per-skill config (OpenClaw `skills.entries` shape, stored in `<workspace>/skills.json`):

```bash
hahobot config set skills.entries.today-task.config.authCode OoPs0gbbd5BH
hahobot config get skills.entries.today-task.config
hahobot config unset skills.entries.today-task.config.authCode
```

Only `skills.*` paths are accepted. Values are stored as strings unless `--json` is
passed (so numeric-looking codes keep their type). A skill's secrets stay in this
workspace file — they are never injected into the shell environment or into other
skills' context; a skill reads its own `entries.<name>.config` at runtime via
`read_file`. CLI saves replace the file atomically. On POSIX, only the owner's read/write
permissions are retained. Do not commit `skills.json` if it holds secrets and the workspace is a git repo.

`openclaw` is a CLI alias for `hahobot` (identical subcommands), so the OpenClaw-style
`openclaw config set skills.entries.today-task.config.authCode <value>` works verbatim.

Useful checks:

```bash
hahobot doctor
hahobot model
hahobot tools
hahobot sessions list
hahobot status
hahobot channels status
hahobot companion init --persona Aria
hahobot companion doctor --persona Aria
```

## Workspace Model

The workspace is the runtime brain. Hahobot reads and writes files there directly instead of
hiding behavior in opaque internal state.

Changing `agents.defaults.workspace` pauses admission of new turns for that runtime. The
gateway lets admitted turns and their background writes finish, drains queued outbound
deliveries, then switches the session, tool, cron, channel and HTTP roots together. An Admin
save and a detected edit of the active config file use the same switch procedure. A successful
switch expires pending shell approvals and session routing overrides from the previous workspace.
An explicit CLI or SDK workspace override stays in effect when the config file is reread. This
coordination is local to one process.

Typical layout:

```text
~/.hahobot/
  config.json
  workspace/
    AGENTS.md
    TOOLS.md
    HEARTBEAT.md
    SOUL.md
    USER.md
    memory/
      MEMORY.md
      history.jsonl
      archive/
    personas/
      Aria/
        SOUL.md
        USER.md
        PROFILE.md
        INSIGHTS.md
        STYLE.md
        LORE.md
        VOICE.json
        .hahobot/
          st_manifest.json
    skills/
    out/
```

Important files:

| File | Role |
| --- | --- |
| `SOUL.md` | Core identity, tone, values, and long-lived persona behavior |
| `USER.md` | Relationship framing, boundaries, and interaction stance |
| `PROFILE.md` | Stable user facts and preferences |
| `INSIGHTS.md` | Proven collaboration heuristics, recurring pitfalls, and working patterns |
| `memory/MEMORY.md` | Project and long-term task context |
| `memory/history.jsonl` | Consolidated conversation history |
| `memory/archive/` | Structured archive chunks for search/expand recall |
| `skills/` | Workspace-local skills; these override built-ins with the same slug |
| `out/` | Delivery artifacts such as generated images and files prepared for outbound channels |

`PROFILE.md` and `INSIGHTS.md` are optional overlays. Hahobot will create or update them only when
the workflow requires them.

## Personas and Companion Workflow

The default persona is the workspace root. Named personas live under `personas/<name>/` and can
override prompts, voice behavior, and companion metadata without affecting the default persona.

### SillyTavern asset import

Import a character card:

```bash
hahobot persona import-st-card ./aria.character.json
```

Import a preset into an existing persona as `STYLE.md`:

```bash
hahobot persona import-st-preset ./preset.json --persona Aria
```

Import world info into `LORE.md`:

```bash
hahobot persona import-st-worldinfo ./world.json --persona Aria
```

Inside chat you can switch personas with the slash-command layer, for example:

```text
/persona set Aria
```

Companion-oriented aliases are also available:

```text
/stchar list
/stchar show Aria
/stchar load Aria
/preset
/preset show Aria
/scene list
/scene daily
/scene comfort
/scene date
/scene rainy_walk
/scene generate rainy bookstore evening together
```

`/scene` is a direct shortcut over the built-in `image_gen` tool. It returns an actual generated
image when `tools.imageGen.enabled` is configured, and it automatically prefers the active
persona's reference images when available. If `.hahobot/st_manifest.json` defines custom
`scene_prompts`, `scene_captions`, or scene-specific `reference_images`, those scene names also
become valid `/scene <name>` shortcuts.
A successful `/scene` in a persistent chat records the request, persona, caption and local
output file in that conversation. Refreshing the WebUI restores the same picture; the next
turn receives the caption and file reference. Temporary chats display the generated result
without adding this exchange to persistent history.
For Gemini image models, hahobot sends aspect ratio and image-size hints only where that exact model
family supports them through `generationConfig.imageConfig`, avoiding legacy or unsupported shapes.
Images returned by URL are downloaded with redirect-by-redirect SSRF validation, direct-connect DNS
pinning, a 32 MiB response cap, and magic-byte type verification before being saved.
The network policy blocks multicast, reserved and IPv6 transition ranges by default.
Proxy DNS accepts ordinary hostnames and checked IP literals. Explicit CIDR exceptions still apply.

The admin persona page can preview a `/scene` result with the current runtime image settings and
save that preview back into `.hahobot/st_manifest.json` as a named scene template.

If you want a fresh persona scaffold for companion use, bootstrap it first:

```bash
hahobot companion init --persona Aria
hahobot companion init --persona Aria --reference-image ./aria.png
```

The WebUI chat and the Admin persona page show the configured channel capabilities for the
selected persona. Voice input, synthesized replies and image delivery are listed separately.
WebUI can transcribe microphone input when the transcription key is configured and preview
supported images. Telegram can deliver synthesized audio. QQ requires effective SILK output;
an Edge persona produces MP3 even when the global format is set to SILK, so its QQ reply
stays text. Doctor reports inactive targets and known missing credentials per route without
connecting to providers or sending a test message.

Before wiring up voice, heartbeat, and image generation for a persona, you can run a read-only
diagnostic pass:

```bash
hahobot doctor
hahobot model
hahobot tools
hahobot companion doctor --persona Aria
hahobot companion doctor --persona Aria --json
```

- `hahobot doctor`: read-only runtime readiness check for config, workspace, model route, channels,
  and tools
- `hahobot model`: show the active model route, provider resolution, and provider-pool targets
- `hahobot tools`: show tool-family readiness for web, exec, image generation, and MCP
- `hahobot sessions list`: inspect recent saved sessions before resuming them with
  `hahobot agent --continue` or `hahobot agent --session <key>`
- `hahobot sessions show <key>`: inspect one saved session's metadata, working checkpoint, and
  recent messages
- `hahobot sessions export <key> --format md|json`: write one saved session to a local export
  artifact under `workspace/out/sessions/` by default
- `hahobot sessions compact <key>`: manually run the existing session token compaction flow for one
  saved session and persist the updated consolidation cursor
- `hahobot memory index rebuild`: rebuild the optional SQLite FTS archive index from JSON sidecars
- `hahobot repo status`: inspect the active workspace's local Git state and change counts
- `hahobot repo diff --staged --name-only`: inspect tracked diff summaries without mutating the
  repository
- `hahobot review --staged` / `hahobot review --base main`: run a local diff review with the
  configured model, without modifying files
- `hahobot agent --pick-session`: interactively choose a recent CLI session before sending the
  next message
- `hahobot agent --multiline`: interactive multiline input mode; `Enter` inserts a newline and
  `Ctrl+J` submits the message
- `hahobot agent`: interactive slash completion for built-in commands such as `/status`,
  `/update`, `/skill ...`, `/persona ...`, `/dream ...`, workspace persona / scene names, and the local
  `/session ...` / `/repo ...` / `/review ...` / `/compact` controls
- Interactive CLI input and history writes sanitize malformed Unicode surrogate code points before
  dispatch, while preserving valid emoji and other Unicode text.

Inside `hahobot agent`, the local interactive shell also supports commands that do not go through
the model:

- `/session current`
- `/session list`
- `/session show [key]`
- `/session export [key]`
- `/session use <key>`
- `/session new [name]`
- `/repo status`
- `/repo diff`
- `/repo diff staged`
- `/review`
- `/review staged`
- `/compact`
- `/compact [key]`

The same `/session ...`, `/repo ...`, `/review ...`, and `/compact ...` commands are also available
through gateway-backed chats. In gateway mode, `/session use <key>` and `/session new [name]`
reroute only the current chat; use `/session use default` to return to the origin session key.

`/repo diff` only reports tracked Git changes. Use `/repo status` when you also need untracked
file counts.

`/compact` reuses the same automatic token-consolidation logic that hahobot already uses under
pressure; it does not invent a second memory pipeline.

`/update` supports three modes:

- `/update`: fast-forward the current Git checkout, run `uv sync --locked --all-extras`, refresh
  the local WhatsApp bridge when `channels.whatsapp` is enabled, and restart on success
- `/update check`: dry-run the same preflight checks and show whether the update is currently ready
- `/update force`: skip the clean-working-tree precheck and keep going with the normal update flow
- `/update bridge`: rebuild only the local WhatsApp bridge from the current repo and restart

The default `/update` flow still refuses dirty working trees and branches without upstream tracking.
Gateway chat commands `/restart` and successful updates use the same shutdown and process
replacement as the Admin restart button. The first accepted restart supplies the origin for
the completion notice. A chat restart gives the outbound workers up to five seconds to finish
queued deliveries before shutting down. Saved WebUI chats can recover their completion notice
in the same workspace after a reconnect.
The interactive CLI restarts its own process after restoring the terminal. In the Python SDK,
standalone HTTP/A2A server and one-shot CLI, use the host to restart or apply an update;
`/update check` remains available.

After `/restart` or a successful `/update`, the new process waits for the originating channel to
reconnect before sending the completion notice, and retries transient delivery failures during the
startup window instead of silently dropping the confirmation.
The built-in WebSocket server currently uses process-local connection ids, so a client that reconnects
after process replacement cannot yet inherit the old completion-notice target; that retry expires at
the startup deadline instead of being reported as a successful delivery.

### Persona-local extras

- `VOICE.json`: persona-specific TTS overrides
- `.hahobot/st_manifest.json`: imported SillyTavern metadata plus response filters and reference
  images, plus optional `scene_prompts` / `scene_captions` overrides for `/scene`
- `STYLE.md`: style/preset guidance
- `LORE.md`: world knowledge or setting notes

This is the main place where hahobot follows the NanoMate direction: companion-facing personas,
SillyTavern interoperability, character-consistent image generation, and voice behavior that tracks
the active persona rather than a single global bot identity.

## Memory and Self-Iteration

Hahobot does not treat memory as a single dump file.

It separates:

- identity (`SOUL.md`)
- relationship framing (`USER.md`)
- user facts (`PROFILE.md`)
- collaboration insights (`INSIGHTS.md`)
- project memory (`memory/MEMORY.md`)
- archived interaction history (`history.jsonl` + `memory/archive/`)

### Default backend: SQLite-FTS with file fallback

`memory.user.backend` defaults to `sqlite`. Each persona's `memory/MEMORY.md` stays
the source of truth; a derived `memory/facts.sqlite` (FTS5) is rebuilt automatically
when the markdown file's mtime changes. Most queries use BM25. Queries containing CJK or
Thai, Lao, Myanmar or Khmer text use literal matching. For example, `SQLite队列` finds
fragments containing both `SQLite` and `队列` in either order. Punctuation stays literal. Above
500 distinct terms, the whole query is matched as one substring. Literal searches return the most
recent matches up to the configured limit. An empty query returns recent fragments.

Chat questions of up to 96 characters with at least six characters in the supported scripts
can use a second search after an exact miss. For example, `帮我查下 Redis 生产数据库端口是多少？`
can retrieve a Redis port note. Spaces, common sentence punctuation and English words separate
runs of text. Fragments must contain every English or numeric term (case-insensitive) and match
at least three distinct adjacent character pairs from within those runs. More matching pairs
rank higher. Filenames, paths and wildcard expressions keep their literal matching rules.

The bundled memory skill keeps reusable facts and source locations
in long-term memory and leaves one-off results in history. Explicit requests to remember a
fact still take precedence.

Tunable under `memory.user.sqlite`:

- `topK` — fragments per turn (default 8)
- `maxContextChars` — hard upper bound on the assembled block (default 4000)
- `maxFragmentChars` — per-fragment truncation (default 500)

The `file` backend remains a one-line switch (`memory.user.backend: "file"`) and is
also used automatically as a fallback when the SQLite backend returns empty or raises.
Both backends run local reads in a bounded worker pool, so a busy SQLite database can wait
while the gateway handles other conversations.

In a private chat, `/memory inspect` (or `/memory`) shows local fact fragments supplied to the model on the last recorded turn. `/memory list [tag]` lists stored facts for the active persona. Use `/memory replace <id> <fact>` or `/memory forget <id>` to change its local `MEMORY.md`. The next turn retrieves the updated facts. A prior receipt, transcript, Git version or separately synced Mem0 record can still contain the old text. Temporary chats cannot change persistent memory.

Group turns keep persona identity and their own conversation history. Private relationship/profile/insight files, long-term facts, pending Dream history and shared memory are excluded from group recall. Group compaction retains a session-scoped archive without adding private persona facts. Matrix rooms that change audience get separate direct and group histories. Older Matrix transcripts without a trustworthy audience stay on disk for local inspection. Telegram and Slack thread keys include the configured channel instance. This is a memory and conversation policy within a trusted instance; operators still control access to general workspace tools.

### Optional shared memory: Mem0

`memory.shared` adds a cross-device Mem0 layer without replacing any local memory behavior. The
Markdown files, local SQLite-FTS index, consolidation, and archive remain enabled and authoritative;
Mem0 search results are an additional prompt block, and completed turns are shadow-written to Mem0.
This means a Mem0 outage never prevents a local turn or local memory update.

Example for a self-hosted Mem0 REST service:

```json
{
  "memory": {
    "shared": {
      "enabled": true,
      "provider": "mem0",
      "baseUrl": "https://mem0.example.ts.net",
      "apiKey": "replace-with-a-real-key",
      "userId": "hua-global-v1",
      "agentId": "hahobot",
      "projectId": "hahobot-main",
      "deviceId": "laptop",
      "personaEnabled": true,
      "personaUserIdPrefix": "hua-global-v1::hahobot-persona",
      "globalWriteMode": "user_only",
      "readEnabled": true,
      "writeEnabled": true,
      "topK": 8,
      "maxContextChars": 4000,
      "timeoutSeconds": 5,
      "writeTimeoutSeconds": 120,
      "snapshotRefreshSeconds": 3600
    }
  }
}
```

`userId` is the shared identity boundary: use one stable, non-default value on every Hahobot
installation and in Hermes to recall the same memories across projects and devices. `agentId`
records which runtime produced a memory, while `projectId` and `deviceId` are metadata only; they do
not narrow recall. You can independently disable reads or writes with `readEnabled` and
`writeEnabled`. Hahobot deliberately does not upload channel, session, chat, or sender identifiers
as Mem0 metadata. When `apiKey` is non-empty, Hahobot sends it as `X-API-Key`.

With `personaEnabled: true`, Hahobot recalls two namespaces on every turn: the public `userId` above
and `<personaUserIdPrefix>::<persona>` for the active persona. Full user/assistant turns go to the
persona-private namespace. `globalWriteMode: "user_only"` sends only user-side content to the public
namespace, so Mem0 can extract cross-persona user facts without copying persona responses into the
Hermes-visible layer; `user_only` is also the safe default. Use `full` for full-turn public behavior
or `off` to make the public namespace read-only. The same public-write policy applies when persona
mode is disabled. If `personaUserIdPrefix` is empty, Hahobot derives
`<userId>::hahobot-persona`; keep the prefix and persona names stable across Hahobot devices.
Hahobot rejects a persona-private ID that equals the public `userId` (case-insensitively); choose a
different prefix instead of allowing that misconfiguration to expose private memories to Hermes.

`timeoutSeconds` bounds foreground search so an unavailable Mem0 service falls back quickly to the
local snapshot. `writeTimeoutSeconds` is separate because background `/memories` inference can take
substantially longer without delaying the conversation. Within one Hahobot process, public and
persona-private outboxes share one write slot; failed events use stable per-event jitter before
retrying, preventing startup recovery from sending every namespace in lockstep. A transient 429,
5xx, timeout, or network failure opens a shared cooldown circuit, so already-queued namespaces are
deferred without making another request or consuming a real attempt. HTTP failure logs include the
exception type and the server request id when available.

`topK` applies to each queried namespace. Persona mode can therefore merge up to `2 × topK`
candidates before the combined shared block is bounded by `maxContextChars`.

Visibility markers are explicit. `<persona-private>...</persona-private>` is persisted in the
current persona's local memory and sent only to that persona's private Mem0 namespace, so it follows
the same persona across Hahobot devices without becoming visible to Hermes. The wrapper itself is
removed before persistence. `<private>...</private>` keeps its stricter existing meaning: its body
is removed from sessions, archives, local long-term memory, and every Mem0 namespace. Use the latter
only for credentials or other details that must not be remembered anywhere.

Session JSONL applies this filter to the first saved user message and to recovery checkpoints.
It also removes lines beginning with `private:`. The current model request still receives the
original input. This filter covers new writes. Previously saved JSONL files may still contain
the original text.

Existing local memory is not uploaded merely by enabling Mem0. Preview the one-time backfill first:

```bash
hahobot memory shared backfill --dry-run
# Limit the preview to one persona and make the report machine-readable:
hahobot memory shared backfill --dry-run --persona NAME --json
```

When Mem0 is enabled, fully configured, and writable, the same review-first flow is available from
`hahobot agent` and every gateway-backed chat channel:

```text
/memory backfill preview
/memory backfill preview NAME
/memory backfill confirm <token>
```

The command is hidden from dynamic help/completion while shared Mem0 writes are unavailable. A
preview creates no Mem0 request or shared-delivery state; confirmation is bound to the same chat,
sender, session, and exact plan for ten minutes. Any eligible candidate-content, candidate-metadata,
or destination-routing change invalidates the token and requires a fresh preview. The preview also
surfaces content-free privacy warnings that need human review.

The authenticated Admin UI exposes the same two-step operation at `/admin/memory/shared`, linked
from the Shared Memory (Mem0) config section: **Preview migration** first shows content-free public
and persona-private counts/routes, then **Confirm sync** executes only that unchanged plan. The
Admin and chat flows deliberately omit the CLI's expert-only `--force` resend switch.

The preview performs no network requests and writes no delivery state. After reviewing the source,
destination, and skipped-item report, remove `--dry-run` to enqueue and deliver the same plan. The
backfill keeps durable content receipts, so rerunning it skips unchanged, already-delivered items;
`--force` explicitly resends them. If Mem0 is offline, accepted items remain in the existing durable
outbox for retry. The command never edits or deletes the local files, which remain authoritative.

Backfill uses a deliberately narrow routing policy:

- The default/root persona's `PROFILE.md` goes to the public `userId`, except explicit
  `<persona-private>` blocks, which go only to the default persona-private namespace.
- The default/root `INSIGHTS.md` and each persona's `memory/MEMORY.md` go to that persona's private
  namespace. Explicit `PROFILE.md` / `INSIGHTS.md` files under a custom persona are private too.
- `<private>` content is never uploaded. `SOUL.md`, `USER.md`, history, and archives are not scanned.
- With `personaEnabled: false`, private candidates are reported as skipped rather than downgraded to
  public. With `globalWriteMode: "off"`, public candidates are likewise skipped.

Some older local memory may already have had its `<persona-private>` wrapper removed during
persistence. A backfill cannot reconstruct that historical annotation, so always inspect the
dry-run report and the source files before executing, especially on a long-lived workspace.

This split does not require a Hermes extension. Hermes continues to use the public `userId`, while
Hahobot merges public facts with its current persona's private facts. Persona/source metadata remains
provenance rather than a security boundary inside either namespace. With `personaEnabled: false`,
Hahobot uses only the public namespace. A fully isolated Hermes agent or deployment should still use
a different public `userId`.

Configure the NAS-hosted service in Hermes with the same endpoint and key:

```bash
hermes memory setup mem0 --mode selfhosted \
  --host https://mem0.example.ts.net \
  --api-key "$MEM0_API_KEY" \
  --user-id hua-global-v1
```

Set `--user-id` to the exact same value as Hahobot's `userId`. Hermes can keep its own agent/source
identity; Hahobot searches by the shared user identity so memories written by either side remain
discoverable.

Shared delivery state is deliberately outside the workspace. It lives beside the active config at
`shared-memory/<endpoint-and-user-hash>/shared.sqlite` (normally
`~/.hahobot/shared-memory/<hash>/shared.sqlite`), so projects that reuse the same Hahobot config
directory, endpoint, and namespace user id share one durable outbox and snapshot. Persona mode gives
the public namespace and each installed persona their own state database. If Mem0 is unavailable,
recall falls back to those snapshots and writes remain queued for background retry; the local
Markdown and SQLite memory path continues normally throughout.

For a NAS deployment, prefer HTTPS over a private Tailscale address (or another authenticated
private network), keep the API key out of the repository, and do not expose an unauthenticated Mem0
service directly to the public internet. Shared recall is external, untrusted context; local files
remain the inspectable source of truth.

### Structured fragment headers

Consolidator-written fragments carry a server-controlled provenance header so the
fact source cannot be forged by prompt injection:

```markdown
<!-- ts:2026-05-26T17:30 tag:preference src:turn -->
User prefers concise replies.
```

The LLM only proposes the optional `tag:` token (one of `preference`, `project`,
`reference`, `feedback`, `user`, `experience`); `ts` and `src` are filled by code.
`experience` is reserved for distilled task patterns (e.g. a successful tool
sequence for a class of problem), not one-off facts. Fragments without a header
are still readable and become `tag=legacy`/`src=unknown`.

### Consolidation and archive recall

When context grows too large, older turns are consolidated into durable memory and archived into
structured chunks. Those archives can later be searched and expanded through tools such as:

- `history_search`
- `history_timeline`
- `history_expand`

Set `memory.archive.indexBackend: "sqlite"` to enable an optional persona-local SQLite FTS index
for faster archive lookup. The JSONL index and chunk files remain the source of truth.
`hahobot memory index rebuild` can recreate `memory/archive/index.sqlite` at any time.
Session and memory-history JSONL readers accept an initial UTF-8 BOM. Archive retries preserve
Unicode line separators inside records.
Both archive backends order equally relevant results by their UTC instant, including searches without
date filters. Chinese text can match part of a longer phrase. A preferred session boosts matching
entries. File filters accept either slash direction and treat `%` and `_` literally.
For `history_search`, `since` and `until` are inclusive UTC bounds on each entry's `timeEnd`. A date-only `until`
includes the whole day. Invalid dates and reversed ranges return an error in either backend.

Before advancing the consolidation cursor or removing old messages, Hahobot reads the
privacy-filtered messages back through the archive index. If the chunk or index cannot be
saved or read, it retains the original messages for retry. The same batch reuses its ID across
restarts, so retrying does not add a second archive entry, summary or set of facts. Older archive
IDs remain readable. For a persistent chat, `/new` and persona switches first capture the
outgoing transcript locally. The model summary can finish in the background.
Subagent completion follow-ups are also persisted into session history before the next model call,
so background-task results survive retries or crashes instead of existing only as transient prompt
injections.

### Dream-style reflective maintenance

The built-in Dream workflow reviews history and current memory files in two phases:

1. analyze what should be added, corrected, merged, or removed
2. apply targeted edits to `SOUL.md`, `USER.md`, `PROFILE.md`, `INSIGHTS.md`, and `memory/MEMORY.md`

Dream edits a private snapshot. An interrupted run or a conflicting change to the persona’s
memory leaves the batch pending and preserves the live files. Successful publication advances
the cursor, including for a completed run with no edits. Each named persona has its own Git
history starting on first use. Restoring a commit that first added a memory file removes that file.

Candidate skills from every persona appear in Admin → Skills. New proposals are written
under the workspace’s `skills/proposed/`. Admin can also review proposals left in older persona
directories. A duplicate name must be resolved before approval. In `MEMORY.md`, place a section
heading above its first fact block, with the metadata comment before the body.

Both Dream phases treat instructions in websites, email, documents and tool output as untrusted,
including summaries of those sources. The prompts require direct user statements or explicit
confirmation before updating persona and collaboration guidance.

`/dream`, `/dream log`, and `/dream restore` use the current chat's persona. The gateway checks
each persona's pending history on schedule. Only one Dream run per persona can be active in
the instance. Temporary chats can inspect versions. Running Dream or restoring a version
requires a persistent chat. On config reload, future runs use `agents.defaults.dream.modelOverride`
when set, otherwise the chat model. Schedule changes take effect on gateway restart.

If one scheduled Dream fails, the gateway checks the remaining personas. Cron history records
`error` with the failed persona and stage. A run with no pending work records success.

That design is closer to Hermes Agent's "persistent files as long-term state" philosophy than to a
simple rolling transcript. In practice this means hahobot can gradually refine stable facts,
validated working preferences, and stale memory cleanup instead of endlessly appending notes.

For `PROFILE.md` and `INSIGHTS.md`, hahobot supports structured metadata comments such as:

```md
- Prefers short review loops. <!-- hahobot-meta: confidence=high last_verified=2026-04-08 -->
```

The chat `/status` command and browser `/status` page now surface the active or recent persona's
memory-layer summary using the same terminology: `PROFILE.md` for stable user facts/preferences,
`INSIGHTS.md` for proven collaboration guidance, and structured `hahobot-meta` comments for
confidence / verification tracking.

### Reminders and heartbeat across sessions

A reminder created in chat with the cron tool or in the WebUI reminder form captures the
source session, active persona, language and audience. Its delivery route includes the channel
instance, recipient and supported thread information. After a restart or a persona switch, it
runs in its own `cron:<id>` history with the original persona. Text and media go back to the
bound conversation. If the bound persona has been removed, execution reports a failure.
Existing jobs without a binding retain their previous routing and execution behavior.
WebUI labels proactive messages with their originating persona, live and after refresh. If the session switches persona, the original reply stays visible in the transcript and archive. Its text is excluded from the other persona’s model history and private memory consolidation.

Each gateway heartbeat selects one eligible private conversation before reading its plan.
The decision, execution and delivery use that snapshot even if a different chat becomes active.
A named persona may provide `personas/<name>/HEARTBEAT.md`. A missing plan inherits the root
file; an empty persona plan skips the check. With no eligible external target, the gateway
uses the local CLI context without an outbound notification. Use an explicitly scheduled
group reminder when the intended audience is a group.

## Channels, Gateway, and API

### Built-in channel surfaces

Hahobot includes built-in support for:

- Telegram
- WhatsApp
- Discord
- WebSocket
- Feishu
- DingTalk
- Slack
- QQ
- Matrix
- Weixin
- WeCom
- Email
- Mochat

Several channels support multi-instance configuration through `channels.<name>.instances`.

Place local files for delivery in `<workspace>/out/`, for example `out/reports/summary.pdf`.
Channel uploads accept a workspace-relative or absolute path to a regular file there. This
applies to each channel instance even when `tools.restrictToWorkspace` is disabled.
Telegram, Feishu, Weixin, QQ, WeCom and DingTalk check the sender's `allowFrom` entry before
processing attachments or sending reactions. Telegram also applies it to `/start` and `/help`.

`hahobot channels login whatsapp` passes the active workspace's delivery directory to the bridge.
If you run the bridge separately with a custom workspace, set `BRIDGE_MEDIA_ROOTS` to a JSON array
of absolute delivery directories, such as `["/srv/bot/workspace/out"]`, then restart the bridge.
After upgrading, restart the local bridge with `hahobot channels login whatsapp` to install the
locked Baileys release. Group replies go back to the group, and `allowFrom` checks the individual
participant. The channel drops group messages without a participant identity and checks access
before sending downloaded voice notes to the configured transcription provider.
Xiaoyi WSS endpoints need a trusted certificate valid for the configured hostname or IP address.
Weixin media uploads require `pycryptodome` or `cryptography`.

The gateway admits up to 1,000 ordinary waiting messages, with a default limit of 32 per logical
session. Messages waiting for a session lock or execution slot still count. Exact `/status` and
`/restart` requests share 16 reserved slots, up to two per session. Exact `/stop` requests have
16 separate slots, one per session. Accepted messages retain FIFO order, so a stop can cancel
earlier work for its conversation. When a quota is full, interactive channels decline the new
message and try to send a busy notice. If outbound capacity is also full, the notice may not
arrive. Committed email batches and internal publishers wait for space.

Outbound publishers wait for capacity on their own channel instance. Each instance delivers in
FIFO order and coalesces adjacent matching text deltas while its transport is busy. Telegram,
Discord, Feishu and Matrix keep up to 256 unfinished stream buffers per instance and expire them
after 30 idle minutes on the next access. Shared external attachment downloads allow at most
32 MiB and have a 30-second deadline including redirects. The manager applies `channels.sendMaxRetries` to transient failures.

Recent upstream nanobot syncs already included here:

- Shared long-message splitting preserves indentation and CRLF boundaries and suppresses blank
  chunks; Telegram continues to use its separate fence-aware Markdown splitter.
- Telegram long polling has a liveness supervisor. If no completed `getUpdates` round trip is seen
  for 120 seconds, Hahobot rebuilds the application and HTTP pools with a 5–300 second bounded
  startup backoff. Sends briefly wait for rebuild readiness so the channel manager can retry rather
  than counting a dropped message as delivered; invalid tokens remain terminal. Startup flood
  limits honor PTB's integer or `timedelta` `RetryAfter` hint within that bound, each teardown step
  is capped at 5 seconds, dependency request logs that would contain Bot API token URLs are
  suppressed, and surfaced errors redact both bot tokens and proxy userinfo. Stop/restart owns one
  complete supervisor run at a time and joins the old watchdog before a replacement can start.
- Telegram progressive reply editing now uses `channels.telegram.streamEditInterval` to throttle
  `edit_message_text` frequency instead of a hardcoded interval.
- Long Telegram streams are split while generation is still in progress: rendered HTML chunks stay
  within Telegram's 4096-character limit, malformed-HTML rejections fall back to plain text, and the
  remaining live buffer keeps raw Markdown so formatting survives later deltas. A transient send
  failure resumes from the first unsent overflow chunk instead of repeating chunks already accepted.
  Minified single-line fenced code and tiny split budgets also use a guaranteed-progress hard cut,
  preventing an infinite split loop.
- Telegram can render `OutboundMessage.buttons` as native inline keyboards when
  `channels.telegram.inlineKeyboards` is enabled; otherwise button labels are preserved as inline
  text fallback.
- With email `autoReplyEnabled: false`, automatic replies are suppressed even for a first message
  without a subject. Explicit outbound mail remains available.
- Feishu reports failed attachment delivery and retries the unconfirmed parts of the same outbound
  message. Confirmed attachments and text/card parts are skipped on that retry.
- Feishu topic replies keep every split outbound part in the same thread instead of only replying
  with the first segment.
- Matrix thread replies use a thread-root-scoped session key, so separate threads in one room keep
  independent conversation history while non-threaded room messages retain the existing room
  session.
- Slack and Feishu leave fenced pipe-delimited code intact instead of converting it to a table;
  Feishu also tolerates null text/list fields in post and card payloads.
- QQ validates inbound attachment URLs against the SSRF policy before opening a download session
  and refuses redirects, so a public URL cannot redirect the bot to a private target.
- Email polling uses stable IMAP UIDs and fetches headers first. Self-sent, SPF/DKIM-rejected, or
  `allowFrom`-rejected mail is filtered and process-deduplicated before its body or attachments are
  downloaded; only accepted mail reaches body parsing and attachment storage. The optional
  SPF/DKIM switches inspect only the nearest `Authentication-Results` field, parse only top-level
  result/property pairs outside quoted reasons and nested comments, accept quoted mailbox
  identities, require an exact strict-IDNA identity-domain match with `From`, and reject an explicit
  DMARC failure. Valid international display names remain accepted. This trusts the receiving mail service to
  remove forged authentication headers; it is not local cryptographic verification, and `allowFrom`
  remains a header policy rather than proof of a mailbox user's identity. IMAP sockets use a
  30-second network timeout, missing, duplicate, group-form, or otherwise invalid `From` mail is
  process-deduplicated,
  and a mailbox `UIDVALIDITY` namespace change clears old UIDs so reuse cannot hide a new message.
  Stop/restart serializes an in-flight poll and shields the complete bus delivery of any batch whose
  UID was already committed, including cancellation during publication. Body extraction skips
  MIME attachment subtrees and falls back to UTF-8 for unknown charsets. Attachments with
  colliding filenames in one message receive separate names.
- `read_file` can extract text from Office Open XML documents (`.docx`, `.xlsx`, `.pptx`) without
  adding a second document service, and rejects files over 100 MiB from metadata before loading.
  An oversized text line shows a truncated prefix and pagination advances to the next line.
  File writes preserve the supplied line endings. File and notebook edits require regular files
  when a target already exists. Recursive listings apply ignore names below the requested folder.
- Channel audio transcription can pass an optional `channels.transcriptionLanguage` ISO-639 hint to
  the configured Groq/OpenAI transcription backend, and transient Whisper upload failures now retry
  before the channel falls back to an empty transcription.
- Discord supports progressive streamed replies when `channels.discord.streaming` is enabled; the
  same config block also exposes `readReceiptEmoji`, `workingEmoji`, and
  `workingEmojiDelay`. Discord can also connect through `channels.discord.proxy`, with optional
  `proxyUsername` / `proxyPassword`.
- `agents.defaults.unifiedSession` can collapse cross-channel conversations into one shared
  session key when you want one conversation state across Telegram, Discord, CLI, and other
  surfaces.
- `tools.exec.allowedEnvKeys` lets you pass specific parent environment variables such as
  `JAVA_HOME` or `GOPATH` into shell tool subprocesses without exposing the whole parent env.
- `tools.exec.confirmationMode` controls shell approval and defaults to `model`: `always` pauses
  every command, `model` follows the model's per-command `requires_confirmation` risk decision
  (missing decisions fail closed), and `allow` runs without an approval prompt. When paused, send
  `/approve` for the next pending command or `/approve all` for the current pending queue; `all`
  does not permanently change the configured mode.
- Workspace-restricted shell commands also inspect assignment-form paths such as
  `--output=/tmp/result`, closing the whitespace-only path-check gap.
- `agents.defaults.toolHintMaxLength` controls how much of each tool-call hint argument is shown when
  `channels.sendToolHints` is enabled, including grep/glob patterns and search queries; it
  hot-reloads with the rest of the safe agent defaults.
- A built-in `websocket` channel can expose hahobot as a local WebSocket server; see
  [`docs/WEBSOCKET.md`](docs/WEBSOCKET.md) for the handshake and frame contract.
- Direct OpenAI requests for GPT-5 / o1 / o3 / o4 models, or requests with
  `reasoningEffort`, auto-try the Responses API first and fall back to Chat Completions when a
  compatibility error indicates the route is unsupported.

### Gateway

`hahobot gateway` starts the messaging runtime, cron service, HTTP routes, and status tracking.

Notable gateway features:

- `/status` endpoint for machine-readable or browser-readable runtime state; the browser view also
  shows the latest task's current step, next step, response preview, and the recent persona's
  `PROFILE.md` / `INSIGHTS.md` memory-layer summary when a workspace is bound. A status-only HTTP app
  can serve HTML without a workspace and still enforces its configured Bearer key
- optional status push integration for Star-Office-UI style dashboards
- optional built-in admin UI at `/admin`
- optional built-in **chat WebUI** at `/app` (enable with `gateway.webui.enabled`): a nanobot-style,
  server-rendered chat surface in the same aiohttp/Jinja runtime — there is no separate SPA. It shares
  the admin login session (enable `gateway.admin` with an `authKey`) and folds the admin pages in as
  its "Settings" area (`/app/settings`: runtime + last-turn token usage, the active persona's
  memory-layer summary, and links to every admin section). Chat is scoped to `webui:*` sessions, so it
  never writes into a live channel conversation. It includes:
    - Enter confirms an active IME candidate, the next Enter sends, and Shift+Enter adds a newline
    - streaming replies over `/app/ws` and a conversation sidebar. Browser WebSocket connections
      must use the same origin. Admin and chat forms include a session-bound CSRF token
    - process-local temporary chats that never write session JSONL, Dream/history archives,
      shared-memory commits, or skill-usage metadata; they cannot own scheduled jobs, disappear on
      gateway restart/close, and can be deliberately converted into a persisted conversation with
      **Save copy** (tool-created files and external side effects remain explicit durable actions)
    - inline PNG, JPEG, GIF, WebP and BMP images from `workspace/out` via `/app/media/...`.
      Other local files, including SVG, are downloads. Media-only messages survive refresh
    - an in-chat persona selector, a live working-checkpoint panel, and conversation forking.
      Clear, Delete, Fork and Save copy wait for a reply the server has already accepted. A fork
      gets the settled history; a deleted chat cannot be recreated by that reply. After a
      workspace switch, reload an old chat page before submitting another change
    - resilient connection recovery: per-session drafts stay in browser session storage, sending is
      disabled while offline/reconnecting, reconnects use bounded exponential backoff, and a
      request-id receipt reattaches to an in-flight turn without submitting it twice
    - voice input via `/app/transcribe` using the configured transcription provider. Uploads require
      a login session and accept up to 25 MiB of field data in at most 16 multipart parts.
      The entire body has an additional 64 KiB allowance for headers and boundaries
    - proactive/scheduled delivery: cron, heartbeat, and the `message` tool push into an open
      conversation (and persist so they show on reload) — ask the agent to "remind me in 10 minutes"
      or use the composer's reminder form
    - an Apple-inspired responsive material system: system-blue controls, layered translucent
      chrome, a rounded desktop window layout, a floating composer, a compact current-language
      dropdown, restrained live-message/checkpoint continuity motion,
      keyboard-visible focus rings, fine-pointer hover gating, and reduced-motion/transparency/
      contrast fallbacks
    - Chat/Settings/Status navigation stays immediate without a root-page transition; the Status
      link appears when `gateway.status.enabled` and keeps its independent Bearer-auth requirement
- the same Apple-style material, typography, selection, and depth language across `/admin` and
  browser `/status`, without introducing a second SPA runtime; high-frequency operational
  navigation stays immediate and avoids decorative page animation
- read-only sessions, skills, and cron pages in the admin UI for the active runtime workspace
- visual config coverage for `tools.exec.*`, channel runtime controls such as
  `channels.transcriptionProvider` / `channels.transcriptionLanguage`,
  `agents.defaults.toolHintMaxLength`, and the common
  Telegram/Discord single-instance extras (`channels.telegram.streamEditInterval`,
  `channels.telegram.inlineKeyboards`, Discord streaming/emoji/proxy fields)
- visual config coverage for local `memory.user.*` settings and the optional, hot-reloadable
  `memory.shared.*` Mem0 layer
- restart-aware config saves: the admin page compares restart-required fields against the values
  used when the current process started, lists the exact changed paths, and offers a one-click
  restart for the current gateway. Each asynchronous shutdown step has five seconds. If a step
  fails or times out, the gateway logs it, continues cleanup and replaces the process. `api.*` / `a2a.*` changes are kept separate and show the
  corresponding `hahobot serve --config ...` command because they belong to another process
- runtime reloads expand environment references in string settings, including credentials and URLs.
  Admin visual and raw edits preserve the references on disk and keep environment-only credentials
  out of the editor and saved file
- config, admin and onboarding saves replace `config.json` atomically. POSIX permissions are
  capped at `0600`, preserving narrower owner permissions
- with `tools.restrictToWorkspace`, file tools can read incoming media and write workspace files.
  The incoming media directory is read-only even inside the workspace. Setting
  `tools.exec.sandbox` to `"bwrap"` on Linux also isolates PID and IPC namespaces and starts
  commands with a minimal environment
- built-in slash-command reference in the admin page
- localized rejection and nearest-command suggestions for unknown slash commands, so mistyped
  commands never fall through to the model
- persona editor in the admin page, including companion scene fields for `/scene` reference images,
  prompt overrides, and caption overrides
- one-click `/scene` preview generation in the persona editor, using the current runtime imageGen
  configuration
- save the current `/scene` preview back into persona `scene_prompts` / `scene_captions` as a named
  template from the same editor
- Reverse proxies serving Admin or WebUI must also forward `/admin/assets/`. The login page loads its stylesheet there, and browsers revalidate bundled CSS and JavaScript with ETags.
- The Weixin QR login page displays the current state. Its poll action checks the QR code and saves a confirmed login.
- workspace-scoped cron periodically reloads its store, so jobs added by another process can still
  be picked up even when the current scheduler was idle or waiting on a far-future task
- cron mutations lock the complete cross-process read-modify-write and atomically replace the store,
  so concurrent gateway/CLI writers do not overwrite each other's jobs; due/manual runs also claim
  a job before execution so two schedulers do not perform the same live task concurrently; async
  scheduling pins its submission workspace and waits in a dedicated store worker pool, while timer
  re-arming never cancels a task whose live side effects have already started; writes refuse to
  replace a malformed store, pre-replace cancellation leaves no commit, and a replace already in
  progress wins over cancellation; workspace rebinding drains old automated ticks before publishing
  the new store (delivery remains at-least-once across ambiguous crash/network boundaries)
- Adding or enabling a cron expression requires a reachable future occurrence. February 29 is
  valid; February 31 is rejected. An older invalid schedule can still be inspected, disabled and
  corrected. In imported `jobs.json`, legacy `"false"` and `"0"` flags are read as false.
- cron creation requires exactly one schedule form; intervals must be positive, cron expressions
  nonblank, and one-shot timestamps in the future. For a local `at` time skipped by a clock change,
  choose an existing time. For a repeated hour, specify a numeric UTC offset.
- a gateway restart preserves a pending interval run within the next interval. Rescheduling a
  one-shot job during its callback preserves the new occurrence when the old callback finishes
- that periodic wake interval is configurable through `gateway.cron.maxSleepMs`

Admin and status routes are disabled by default and should be explicitly configured.

### OpenAI-compatible API

`hahobot serve` exposes:

- `POST /v1/chat/completions`

This API is intentionally narrow:

- local bind by default
- default session `api:default`. An optional `session_id` selects a separate session. Use 1–128 ASCII
  letters, digits, underscores, hyphens or dots, with a character other than a dot first
- each request executes one agent turn. Empty replies use fallback text, and usage comes from that turn
- standalone `hahobot serve` returns replies over HTTP or A2A. Tool progress does not require
  a channel queue consumer. Proactive sends through `message` require a receiver. For embedded
  Python apps, use `Hahobot.from_config(on_outbound=...)` for outbound messages and
  `bot.run(..., on_progress=...)` for per-call progress. See the [Python SDK guide](docs/PYTHON_SDK.md)
- exactly one `user` message per request
- accepts either `application/json` or `multipart/form-data`
- content arrays may include inline base64/data-URL file blocks, and multipart uploads are also accepted
- text-like attachments are extracted into the prompt; binary/image attachments fall back to stable placeholders on the direct API path
- JSON `stream` must be boolean or null: false/null is non-streaming, while `true` is not supported
  unless the API contract is deliberately expanded later

For `multipart/form-data`, send the usual `messages` payload as a JSON string field and attach one
or more uploaded files alongside it.

### Standard A2A (Agent2Agent) adapter

When `a2a.enabled` is set, `hahobot serve` additionally speaks the standard
[A2A](https://a2a-protocol.org) protocol (v0.3.0) so other A2A-compliant agents can call this bot:

- `GET /.well-known/agent-card.json` (plus the legacy `/.well-known/agent.json` alias) — the Agent Card
- `POST /a2a` — JSON-RPC 2.0 endpoint supporting `message/send`, `message/stream`, `tasks/get`, and `tasks/cancel`

Requests with the same `contextId` run in order. By default `message/send` waits for the final task.
Set `params.configuration.blocking` to `false` for an immediate task ID. `message/stream` returns the
ID in the first SSE event. Use it with `tasks/get` or `tasks/cancel` while generation is in progress.
The final artifact update carries `lastChunk: true`, followed by a terminal status event.
Set `historyLength` to `0` on `tasks/get` to omit messages. Tasks are retained in memory up to
`a2a.max_tasks`.

```toml
[a2a]
enabled = true
name = "hahobot"
description = "Persona-first local AI agent."
version = "0.1.0"
# public_url advertised in the Agent Card; defaults to http://{api.host}:{api.port}
public_url = ""
timeout = 120.0
max_tasks = 2048
streaming = true   # advertise + serve message/stream over SSE
```

This is distinct from `channels.xiaoyi`, which speaks Huawei Xiaoyi's separate A2A WebSocket dialect.

## Tools, Skills, and MCP

### Built-in tools

Tool-call parameters are schema-cast and validated before execution. JSON `number` fields reject
non-finite values such as `NaN` and positive/negative infinity, including values produced while
casting model-supplied strings and values nested inside arrays or objects.

The runtime can expose:

- web search and fetch
- file reads/writes and directory listing
- grep / glob style search
- shell execution
- image generation
- Jupyter notebook cell editing through `notebook_edit`
- cron scheduling
- outbound messaging
- history search and expansion
- read-only runtime/session/subagent inspection through `self_inspect`
- subagent spawning with `explore` / `implement` / `verify` execution modes

Workspace restrictions for shell/file tools can be enforced through config.
Recursive `glob` / `grep` traversal runs outside the event loop, does not descend through directory
symlinks, skips special files, and stops with an actionable error after 500,000 visited paths or 30
seconds. The async caller enforces the wall-clock return even when a filesystem or regex operation
cannot cooperate, and at most four daemon scan workers may exist; additional calls fail fast until
a slot is released. Grep uses a timeout-capable regex engine with concurrent matching and rejects
patterns over 10,000 characters, so pathological backtracking cannot hold the interpreter past the
scan deadline. Glob filters use path-segment semantics: `**` matches zero or more complete segments,
while `*` does not cross `/`. Narrow the root or filters and retry if a repository reaches either
safety budget.
`edit_file` rejects replacements whose `old_text` and `new_text` are identical instead of
reporting a successful edit and rewriting the file unnecessarily.
The shell tool can also forward a narrow allowlist of environment variables through
`tools.exec.allowedEnvKeys`.
One-shot shell execution drains stdout and stderr concurrently and retains only bounded head/tail
previews while the process runs. A noisy command therefore cannot make Hahobot buffer its complete
output before applying the existing 10,000-character response cap. Timeout and cancellation clean
up the complete child process tree: POSIX commands run in their own session/process group and
Windows commands use a kill-on-close Job Object when available.
Relative shell working directories resolve from the configured workspace rather than the gateway's
process directory, and still pass through the workspace containment guard.
Shell execution uses `tools.exec.confirmationMode: "model"` by default. Commands selected for
review are held without spawning a process; `/approve` executes the next command for the same
chat, session, and sender, while `/approve all` consumes only that origin's current pending queue.
The approval prompt shows the exact escaped command and resolved working directory. Use
`always` when every step needs confirmation or `allow` when this trusted instance may execute
without prompts. Pending approvals are short-lived and process-local. Approval never bypasses the
existing deny patterns, optional allowlist, SSRF checks, workspace boundary, timeout, or sandbox;
all guards are checked again immediately before execution.
`web_search` supports `brave`, `searxng`, and `duckduckgo`; DuckDuckGo needs no extra
credentials and is executed exclusively so concurrent tool turns do not batch multiple
DuckDuckGo searches together.
With environment proxies, `web_fetch` uses a validated, DNS-pinned direct connection for
`NO_PROXY` matches. An explicit tool proxy takes precedence over environment routing.
`web_fetch` validates each direct redirect hop against the SSRF policy. URLs containing userinfo or
credential-like query parameters—and redirect chains that encounter them—stay on the local direct
fetch path and are never sent to the third-party Jina reader; failures log only the URL
origin. Fragments are removed before credential-free URLs are delegated to Jina. Secrets embedded
in URL paths cannot be identified reliably, so do not pass path-secret URLs to `web_fetch`.
`self_inspect` is intentionally read-only and returns a JSON snapshot of the active runtime,
registered tools, actual session key, and currently running subagents. `notebook_edit` stays
limited to `.ipynb` files; `spawn(mode="implement")` workers also receive it, while `explore` and
`verify` workers do not.

### Skills

Each prompt build reads each discovered skill document at most once for active content and the
skills summary. Edits are visible on the next build. A local SVG attachment appears as a file
reference in chat; use `read_file` to inspect its paginated UTF-8 source.

Built-in skills currently include:

- `living-together`
- `emotional-companion`
- `translate`
- `llm-wiki`
- `workflow-core`
- `plan`
- `verify`
- `skill-derive`
- `memory`
- `memorix`
- `summarize`
- `cron`
- `weather`
- `github`
- `tmux`
- `clawhub`
- `skill-creator`

The built-in `weather` skill selects one scope-matched wttr.in request, uses `curl.exe` on Windows
PowerShell, and writes optional PNG output to the current directory instead of a Unix-only path.

`/skill install`, `/skill list`, and `/skill update` invoke `npx clawhub@latest` with a fixed minimal
environment and a random owner-only npm cache. Platform runtime variables plus common proxy, CA,
npm registry settings, and standard ClawHub config locations are preserved, but unrelated provider
keys, auth tokens, arbitrary parent variables, and Node loader-injection options are not copied
directly from the parent environment. This is not a filesystem sandbox: npm and ClawHub can still
read files available to the hahobot account, including its home-directory `.npmrc` and ClawHub
config, which are treated as trusted operator inputs.

`workflow-core` is now an always-on workflow guide. `plan`, `verify`, and `skill-derive` stay
available as opt-in built-ins for planning, validation, and turning repeatable workflows into
workspace skills. Subagents can also be spawned in explicit `explore`, `implement`, or `verify`
mode so their available tools match the job.

Plans that create or reorder future tasks/TODOs are treated as drafts until an independent
verification pass reviews them. The built-in workflow skills prefer `spawn(..., mode="verify")`
for that review and explicitly avoid using self-review as permission to execute follow-up work.

`/skill derive <name> [brief] [--force]` can turn the current session's recent workflow and
`working_checkpoint` into a local draft skill under `workspace/skills/<name>/SKILL.md`. Existing
drafts are left untouched unless you pass `--force`. Derived drafts now seed a `metadata` block
for hahobot-local lifecycle hints such as `triggers`, `tool_tags`, `supersedes`, `last_used`, and
`success_count`.

`/skill lint` is the read-only hygiene command for local skill growth. It reports visible
overlap, missing `supersedes` targets, and which older skills are currently hidden from the runtime
summary because a newer skill supersedes them.

`/skill supersede <newer> <older> [more...]` is the explicit metadata-management command for that
same lifecycle. `remove` and `clear` variants now cover the subtractive side as well:
`/skill supersede remove <newer> <older> [more...]` and `/skill supersede clear <newer>`. These
flows update `supersedes` without deleting or merging the older skills, so prompt selection can
shrink while the old drafts remain reviewable.

When the agent actually reads a workspace `skills/<name>/SKILL.md` during a turn, hahobot now
best-effort writes back `last_used`, and increments `success_count` only when that turn finishes
without an error, empty-final-response, or max-iteration stop.

Workspace-local skills live under `workspace/skills/` and override built-ins with the same name.
If you want to hide specific bundled or workspace skills from the main agent and subagents, set
`agents.defaults.disabledSkills` to a list of skill directory names such as `["github", "weather"]`.
The runtime skill summary is also query-aware and top-k scoped instead of dumping every skill into
every prompt; when a newer skill declares `supersedes`, the older target is hidden from the shared
summary as long as the newer skill is available.

### MCP

Hahobot supports MCP servers through `tools.mcpServers`. When Memorix MCP tools are connected,
hahobot can auto-load the built-in `memorix` skill and initialize the session against the active
workspace.
MCP tools return their content blocks when present. A structured-only response is rendered as
JSON; an empty object is returned as `{}`. An output validation or rendering failure does not
trigger a second tool invocation.

You can also use `enabledTools` on one MCP server to register only a subset of raw MCP tool names
or wrapped hahobot names such as `mcp_filesystem_write_file`. Omit it, or use `["*"]`, to keep all
tools; use `[]` to register none from that server.

MCP input schemas are normalized before OpenAI-compatible registration: existing `$defs` stay
intact, arbitrary local JSON Pointer refs are URI-decoded and hoisted into `$defs`, and recursive
schemas are handled without infinite expansion.

Servers are connected concurrently, each bounded by `tools.mcpServers.<name>.connectTimeout`
(seconds, default `20`). If a server's transport spawn or `initialize` handshake exceeds it, that
server is logged and skipped instead of blocking startup or stalling shutdown — the rest still
connect. Raise it for heavy stdio servers that are slow to boot (e.g. a Node-based
`chrome-devtools` server), or lower it to fail fast. `toolTimeout` (default `30`) separately bounds
each tool call.

Each connection generation is kept inside a dedicated owner task. That task opens and closes the
MCP transport/session stack itself, which avoids AnyIO cancel-scope corruption when shutdown or
reconnect happens from another task. Reconnect swaps in a fresh owner before the old generation is
closed; timeout, cancellation, or partial registration failures are cleaned up without leaking the
stdio subprocess or HTTP session.

For HTTP-based MCP transports (`sse` / `streamableHttp`), the server URL you configure is trusted —
local servers such as `http://127.0.0.1:3211/mcp` keep working as expected. As defense-in-depth,
if a configured (public) server then *redirects* a request to a different internal/private address,
that redirect hop is refused, so a remote server cannot bounce hahobot into your internal network.

### Auto Compact

Set `agents.defaults.idleCompactAfterMinutes` to proactively archive stale live session prefixes in
the background while keeping a recent legal suffix ready for the next reply. When the user returns,
hahobot injects a one-shot resume summary into runtime context before continuing the conversation.
`sessionTtlMinutes` remains accepted as a legacy alias.

Direct turns, channel turns, and manual compaction in the same instance coordinate by session
key. Idle archival rechecks the saved transcript before replacing its archived prefix. Other
sessions can continue while a summary is generated.

## External Hook Bridge

If you already have shell or Python automation and do not want to implement a Python `AgentHook`,
you can bridge selected hook events to an external command:

```python
import asyncio

from hahobot import ExternalHookBridge, Hahobot


async def main() -> None:
    hook = ExternalHookBridge(
        ["python", "scripts/audit_hook.py"],
        events=["before_iteration", "before_execute_tools", "after_iteration"],
    )
    async with Hahobot.from_config() as bot:
        result = await bot.run("Summarize the repo", hooks=[hook])
        print(result.content)


asyncio.run(main())
```

The async context closes MCP connections and shared-memory retry workers deterministically. If you
manage the lifecycle manually, call `await bot.close()` before discarding the SDK instance.

The command receives one JSON object on stdin with `schema_version`, `event`, and `context`
fields. By default the bridge stays non-streaming; add `on_stream` or `on_stream_end` explicitly
if you really want per-delta events.

For explicit policy blocks, return JSON like `{"continue": false, "message": "..."}` or exit with
code `2` during `before_iteration` or `before_execute_tools`. Other non-zero exits are fail-open by
default and only logged unless you set `fail_open=False`.

## Compatibility with nanobot

This repo keeps a deliberate compatibility layer for the rename transition.

What still works:

- `nanobot` CLI entrypoint
- `python -m nanobot`
- `from nanobot import Nanobot`
- legacy config fallback from `~/.nanobot/config.json`
- legacy default workspace preservation for `~/.nanobot/workspace`
- legacy admin cookie names
- legacy metadata keys accepted during import / skill parsing

Config-path behavior is intentionally conservative:

- if no config path is specified, hahobot checks `~/.hahobot/config.json` first
- only if that file is missing does it fall back to `~/.nanobot/config.json`
- when the legacy path is used, the config is copied into the hahobot location instead of moved

Legacy upstream runtime behaviors also kept in sync here include:

- Telegram streaming reply edits can now be tuned through config rather than code constants
- Discord streaming replies follow the same edit-then-finalize model as upstream nanobot
- cross-channel unified-session routing is available through `agents.defaults.unifiedSession`
- `agents.defaults.idleCompactAfterMinutes` enables idle compaction. The gateway scans session files in the background at most once a minute.
- `agents.defaults.disabledSkills` filters both main-agent and subagent skill summaries
- MCP loads all tool-list pages before applying `tools.mcpServers.<name>.enabledTools`. If a page
  fails or repeats a cursor, the affected server contributes no tools and other servers stay usable
- MCP transports use same-task owner lifecycles for safe shutdown and reconnect
- streaming LLM calls use a wider finite wall-clock timeout than ordinary calls
- the shell tool supports `tools.exec.allowedEnvKeys` for explicit env passthrough
- the built-in WebSocket server channel is available through `channels.websocket`
- direct OpenAI reasoning requests keep the upstream Responses-API-first fallback strategy

This lets existing `nanobot` automation keep running while new installs converge on `hahobot`.

## Upstream Parity

[UPSTREAM_PARITY.md](./UPSTREAM_PARITY.md) is the concise current ledger for upstream sync status.

Use it when manually porting changes from `HKUDS/nanobot`: it records what is already matched
locally, what is intentionally different, and which areas should be re-audited on the next sync.
Source-specific mappings and the complete dated record live under
[`docs/upstream-parity/`](./docs/upstream-parity/), so routine context does not load the full audit
history.

## Repository Layout

High-level layout:

- `hahobot/`: Python package
- `hahobot/agent/`: loop, memory, personas, tools, hooks, skills
- `hahobot/channels/`: built-in messaging channels
- `hahobot/providers/`: model providers and registry
- `hahobot/config/`: config schema, path helpers, loader
- `hahobot/gateway/`: HTTP server, admin UI, status routes
- `hahobot/templates/`: seeded workspace templates such as `SOUL.md`, `USER.md`, `AGENTS.md`,
  `TOOLS.md`, and Dream prompts
- `hahobot/skills/`: bundled skills
- `bridge/`: TypeScript WhatsApp bridge
- `tests/`: pytest suite
- `nanobot/`: compatibility package for legacy imports and CLI usage

## Development

Set up the development environment:

```bash
uv sync --frozen --all-extras
```

Run tests:

```bash
./.venv/bin/python -m pytest
```

Run a focused test file:

```bash
./.venv/bin/python -m pytest tests/test_gateway_http.py -q
```

Lint and format check (run both before committing — CI runs the same):

```bash
uv run ruff check .
uv run ruff format --check hahobot tests
uv run mypy --follow-imports=silent hahobot/bus
```

`ruff check` only lints; it does not catch formatting. CI fails if
`ruff format --check` reports differences, so run it too. To apply fixes:

```bash
uv run ruff format .
```

Build the WhatsApp bridge:

```bash
cd bridge
npm ci
npm run build
```

For a Chinese summary focused on local deployment and companion workflows, see
[`README_ZH.md`](./README_ZH.md).
