# Upstream Parity

This is the current parity ledger for Hahobot. It records the latest audited upstream boundaries,
the decisions that still affect the codebase, and the next items worth checking. Detailed historical
notes are kept outside this root file so routine contributor and agent context stays bounded.

## Reading Guide

Use these sources in this order:

1. This file for current boundaries, dispositions, divergences, and watchlist items.
2. The source-specific notes for durable mappings and rationale:
   - [`nanobot`](docs/upstream-parity/NANOBOT.md)
   - [`GenericAgent`](docs/upstream-parity/GENERICAGENT.md)
   - [`claude-mem` and `nocturne_memory`](docs/upstream-parity/MEMORY_UPSTREAMS.md)
   - [`jiuwenswarm`](docs/upstream-parity/JIUWENSWARM.md)
3. [`AUDIT_LOG_2026.md`](docs/upstream-parity/AUDIT_LOG_2026.md) for the complete dated audit
   record and superseded evaluations.
4. Git history for the implementation diff itself.

The current ledger is authoritative when an older audit entry describes a superseded state.

## Scope And Current Boundaries

| Upstream | Tracking role | Audited ref | Previous boundary | Audit date |
| --- | --- | --- | --- | --- |
| `HKUDS/nanobot` | Primary behavior-parity target | `main@7379c99f7` | `6bf604d43` | 2026-11-30 |
| `lsdefine/GenericAgent` | Architecture/workflow ideas | `main@509f518ad` | `9d1add778` | 2026-11-30 |
| `thedotmack/claude-mem` | Memory-architecture ideas | `main@a9db4e011` | `4520de9e0` | 2026-11-30 |
| `Dataojitori/nocturne_memory` | Memory-architecture ideas | `main@f55f10d57` | `ffb5c709b` | 2026-11-30 |
| `openJiuwen/jiuwenswarm` | Architecture/channel ideas | `develop@3f1bd45a4` | `1b2221adf` | 2026-11-30 |

`nanobot` and `GenericAgent` remotes must retain `tagOpt = --no-tags`. Hahobot owns its independent
`v0.x` release line; upstream tags are not imported into the local `v*` namespace.

Related projects such as NanoMate, Hermes Agent, and `soongenwong/claudecode` may inspire local
design, but they are not tracked parity targets.

## Status Legend

- `synced`: the behavior exists locally, possibly through a different implementation.
- `local_extension`: Hahobot-owned behavior for which upstream parity is not the goal.
- `intentional_divergence`: local behavior deliberately differs from upstream.
- `watchlist`: re-evaluate when the related local surface or upstream behavior changes.

## Latest Audit / Port Update — 2026-11-30

All five previous boundaries are ancestors of the fetched heads. Counts below include merged
commits. First-parent counts and regression evidence are in the [dated log](docs/upstream-parity/AUDIT_LOG_2026.md#dated-audit-log-newest-first).

- **nanobot** (937 commits). Adapted Responses stream termination, optional tool arguments,
  provider retry hints, MCP tool-list pagination, file-tool pagination and write behavior,
  email body and attachment handling, and cron restart/reschedule semantics. Codex TLS
  verification already held locally. Session compaction races, interrupted stream recovery and
  channel rendering remain on the watchlist. [nanobot notes](docs/upstream-parity/NANOBOT.md)
- **GenericAgent** (94). The bundled memory skill now asks what future use justifies retaining a
  fact, updates existing facts and records where to recheck volatile values. Explicit requests
  to remember information retain priority. [GenericAgent notes](docs/upstream-parity/GENERICAGENT.md)
- **claude-mem** (2,406). Persona SQLite facts recall matches mixed-script terms within a fragment.
  Archive date filters use the same UTC bounds with JSONL and SQLite, including existing
  caches. **nocturne_memory** (7) entered maintenance; the migration and graph-specific audit
  guidance introduce no Hahobot runtime change. [Memory notes](docs/upstream-parity/MEMORY_UPSTREAMS.md)
- **jiuwenswarm** (2,268). The cron tool validates skipped and repeated local times. The
  per-skill config CLI saves atomically with owner-only POSIX permissions. The upstream Xiaoyi
  HTTP push limits apply to a different transport from Hahobot's A2A WebSocket.
  [jiuwenswarm notes](docs/upstream-parity/JIUWENSWARM.md)

## Current Snapshot

| Area | Status | Current local disposition |
| --- | --- | --- |
| Tool/runtime policy | `synced` | Central policy controls tool availability, hot reload, doctor output, explicit exec environment passthrough, finite-number validation before dispatch, and bounded plain-value tool hints. |
| Recursive file search | `synced` | Glob/grep traversal runs off the event loop, skips directory symlink descent and special files, and fails after 500,000 paths or a caller-enforced 30-second wall clock; a four-slot gate bounds non-cooperative daemon workers, timeout-capable concurrent regex matching and a 10,000-character pattern cap prevent GIL-bound backtracking, and `**` matches zero or more complete path segments. |
| File editing | `synced` | Oversized single lines return a bounded prefix and progress to the next line. Existing file and notebook write targets must be regular files. Newline characters survive writes on all platforms. |
| File/config durability | `synced` | Oversized reads fail before allocation; config/admin and cron commits use mode-preserving atomic replacement, and CLI saves of `skills.json` additionally cap POSIX permissions at 0600; Git snapshots detect staged content even across same-size, same-mtime rewrites. |
| Exec isolation | `synced` | Segment-wise allow rules, deny-first matching, assignment/home-path guards, workspace-relative working directories, bounded-at-read one-shot output, bounded execution, and POSIX/Windows process-tree ownership remain local invariants. |
| External CLI isolation | `synced` | ClawHub `npx` subprocesses receive a fixed platform/network/npm allowlist instead of inheriting provider keys, tokens, arbitrary parent variables, or loader injection. |
| Provider normalization | `synced` | Empty content, malformed surrogates, reasoning fields, versioned Anthropic adaptive effort, model-specific thinking, provider error detail, and process-global credential isolation are enforced before transport. |
| Responses API | `synced` | Function strictness is explicit, terminal events finish SDK/SSE reads immediately, and content-filtered incompletes are distinguished from token truncation. |
| Provider retry safety | `synced` | Compound duration hints are summed before the 60-second retry decision. Quota-exhaustion 429s end target retries. Server retry hints up to 60 seconds are honored; oversized/non-finite positive hints stop finite retries and are capped only for persistent recovery. |
| Web fetching | `synced` | Every direct redirect hop is SSRF-validated and DNS-pinned; detectable credential-bearing URLs/chains stay local rather than reaching Jina, and failure logs retain only the origin. |
| Image generation | `synced` | Gemini Flash uses live `imageConfig`; generated-image downloads are redirect-safe, DNS-pinned, byte-capped, and content-verified while persona `/scene` keeps local reference-image behavior. |
| Length recovery | `synced` | Truncated provider segments are retried/merged and streamed as one visible response without losing already-produced text. |
| Hook streaming ownership | `synced` | Composite hooks fan out safely; only the primary output owner suppresses runner-side delta accumulation. |
| MCP schemas | `synced` | Local URI-decoded JSON Pointers are resolved/hoisted into `$defs`, including recursion and unresolved-ref fallback. |
| MCP lifecycle | `synced` | Each server's owner collects all tool pages under its connection deadline before registration. A failed page or repeated cursor skips that server. Each connection generation has one owner task; terminated sessions reconnect without cross-task context-manager teardown. |
| Session persistence | `synced` | Atomic rewrites, malformed-row tolerance, bounded strong LRU caching, and checkpoint recovery protect saved conversations. |
| Temporary WebUI chat | `synced` | Bounded process-local sessions skip JSONL, memory/skill writeback, and scheduling; **Save copy** is the explicit transition into persisted history. |
| Memory/archive | `local_extension` | Persona SQLite facts recall matches literal mixed-script terms within a fragment. Archive JSONL and SQLite accept inclusive UTC date bounds and reject invalid or reversed bounds. |
| Dream maintenance | `local_extension` | Two-phase reflection updates local memory layers, advances only after completed phase 2, preserves all pending history, and emits real Git object IDs. |
| Skill lifecycle | `local_extension` | Query-aware summaries, usage metadata, derive/supersede/lint commands, and operator review govern local skill growth. |
| Bundled skill portability | `synced` | The weather workflow uses one scope-matched HTTPS request, PowerShell-safe `curl.exe`, and platform-neutral PNG output. |
| Subagent modes | `local_extension` | Explore/implement/verify tool boundaries and durable completion announcements extend the local runtime. |
| Cron persistence | `synced` | One-shots require an unambiguous instant. Restarts retain eligible pending interval deadlines and callback completion preserves an edited occurrence. Add-time validation requires exactly one schedule form and a future one-shot time; syntax validation, cross-process transactions, expiring claims, merged history, worker-pool I/O, cancellation linearization, and safe store rebinding prevent common invalid/duplicate/lost-update paths. |
| Channel streaming | `synced` | Stateful delivery IDs, retry cursors, indentation/CRLF-safe generic message splitting, special-character-safe Telegram fences, and channel-specific overflow handling preserve exactly-once chunk progress within a delivery attempt. |
| Email MIME | `synced` | Body selection skips attachment subtrees, unknown body charsets fall back to UTF-8, and colliding attachment names in one message receive distinct paths. |
| Email polling | `synced` | Stable UID search and header-first self/auth/allowlist checks reject unwanted mail before body or attachment download, with 30-second socket I/O, structurally strict From parsing that still accepts valid international display names, serialized stop/restart, committed-batch draining, and bounded dedupe reset on UIDVALIDITY namespace changes. Authentication-Results is only a receiving-service policy hint: the nearest field is parsed outside quoted/comment text, quoted mailbox identities are supported, exact strict-IDNA From-domain matches are required, explicit DMARC failure is rejected, and Seen failures never discard accepted delivery. |
| QQ inbound media | `synced` | Attachment URLs pass asynchronous SSRF validation before the HTTP session is opened, and redirects are refused so a public URL cannot hop to a private target. |
| OpenAI-compatible API | `intentional_divergence` | JSON `stream` accepts only boolean or null; `true` remains explicitly unsupported while false/null use the fixed-session non-streaming response contract. |
| Telegram polling | `synced` | Completed getUpdates round trips feed a liveness watchdog; stale polling rebuilds with bounded, RetryAfter-aware backoff, readiness-gated sends, credential-free terminal propagation/dependency logs, incrementally owned request pools, and per-step-bounded serialized teardown. |
| Matrix joins | `synced` | Invite joins send `{}` for strict homeservers and retry allowed pending invites from the same sync response. |
| Matrix thread sessions | `synced` | Text and media replies isolate conversation state by room + thread root while delivery remains room-scoped. |
| Slack/Feishu rendering | `synced` | Fenced tables stay intact and malformed/null rich-message fields degrade safely. |
| WebUI persisted media | `synced` | Initial history and live frames share the traversal-guarded `workspace/out` media mapping. |
| WebUI connection recovery | `local_extension` | Per-session drafts, offline send gating, capped reconnect backoff, and request-id turn receipts reattach safely without duplicate model calls. |
| Slash-command UX | `synced` | Unknown or mistyped slash commands are rejected before model dispatch with localized nearest-command guidance. |
| Proactive delivery | `local_extension` | Cron, heartbeat, and cross-session messages persist into the destination session and can push to an open WebUI connection. |
| Server-rendered operations UI | `intentional_divergence` | WebUI/admin/status remain in the aiohttp/Jinja gateway instead of adopting a React/Vite or desktop stack. |
| Legacy compatibility | `local_extension` | `nanobot` CLI/module/SDK aliases and legacy config/cookie migration remain supported during the rename. |
| Versioning | `intentional_divergence` | Hahobot owns its `v0.x` tags independently of every upstream. |

The detailed historical matrix remains searchable in
[`AUDIT_LOG_2026.md`](docs/upstream-parity/AUDIT_LOG_2026.md#current-snapshot).

## Intentional Local Differences

- Hahobot is workspace-first and keeps richer CLI, gateway, admin, status, review, and channel
  surfaces instead of converging on a minimal single-loop runtime.
- WebUI stays server-rendered in the existing aiohttp/Jinja process; no parallel React/Vite SPA is
  introduced solely for parity.
- Memory stays human-readable and file-first. SQLite, embeddings, or graph relationships may be
  rebuildable indexes, but a graph database or hosted service does not become the source of truth.
- `PROFILE.md` and `INSIGHTS.md` remain separate memory layers, maintained through Dream and explicit
  metadata rules.
- Skill derivation and supersession remain operator-reviewed; background processes do not silently
  promote, merge, or delete skills.
- GenericAgent and jiuwenswarm are ideas upstreams. Their file layouts, Tauri/desktop applications,
  distributed Team mode, and separate sandbox runtimes are not parity requirements.
- The OpenAI-compatible API remains non-streaming until its contract is deliberately expanded.
- Workspace switching remains single-workspace-per-instance and uses runtime/admin configuration,
  rather than adopting a multi-workspace UI abstraction.

## Active Watchlist

| Upstream | Revisit when | Candidate |
| --- | --- | --- |
| nanobot | Session compaction or recovery work | Recheck idleness under the session lock immediately before archiving. Preserve already-delivered text and suppress ambiguous replay across runner/provider/MCP recovery. |
| nanobot | Channel identity or provider breadth is touched | DingTalk DM gating/sender labels; demand-driven provider/channel additions. |
| nanobot | OpenRouter server tools or provider `extraBody` are exposed locally | Merge configured server tools without replacing Hahobot function tools. |
| nanobot | Session retention is redesigned | Session-file retention/archiving and cross-session references adapted to Hahobot's incremental JSONL and session-authority model. |
| nanobot | Reasoning model routing expands | Kimi/MiMo and other model-specific reasoning parameters not already covered locally. |
| nanobot | Remote authenticated MCP becomes an operator requirement | Browser OAuth with explicit callback binding, token storage/redaction, refresh, revocation, and admin-session security. |
| nanobot | Private diagnostics or temporary-turn logging is redesigned | One task-local redaction policy spanning runner, MCP, hooks, and logs; do not copy only one sink. |
| GenericAgent | Workflow or unattended background behavior becomes concrete | Reviewable planning/memory SOPs without copying desktop/conductor structure. |
| claude-mem | Archive sidecar schema changes | File evidence with migration/query semantics. Raw tool evidence search also needs an explicit capture, privacy and retention contract. |
| nocturne_memory | Upstream maintenance or a new diagnostics requirement | Track the existing repository. Re-evaluate its successor separately if its data model becomes relevant locally. |
| nocturne_memory | Memory diagnostics are expanded | Bloat reporting and stable per-entry IDs without replacing Markdown as source of truth. |
| jiuwenswarm | Config concurrency/security work begins | Cross-process config transactions and secret redaction. |
| jiuwenswarm | Local exec or orchestration requirements materially expand | `jiuwenbox` isolation or Team concepts, only with explicit authority boundaries. |
| jiuwenswarm | Multiple gateway processes may share one workspace | Explicit single-owner or lease semantics in addition to existing cron job claims. |

## Update Protocol

When manually porting, adapting, or intentionally skipping tracked upstream behavior, update parity
state in the same patch:

1. Fetch without importing upstream tags and record the exact audited ref, previous boundary, date,
   and whether history was rewritten.
2. Classify each meaningful delta as `synced`, `local_extension`, `intentional_divergence`, or
   `watchlist`.
3. Update the boundary and current disposition here; do not append old audit prose to this root file.
4. Update the relevant source-specific document when durable mapping or rationale changed.
5. Add a dated entry to the yearly audit log with commit IDs and implementation/test evidence.
6. Record the concrete local owner: code path, command, config field, documentation, and regression
   tests where applicable.
7. If behavior or contributor workflow changed, update `README.md`, `README_ZH.md`, and `AGENTS.md`
   together.

This keeps current decisions fast to load while preserving the complete audit trail.
