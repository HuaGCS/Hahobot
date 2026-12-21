# Changelog

All notable changes to this project are documented here. The format is based on
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres
to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.15] - 2026-12-21

### Added

- **Persona continuity for reminders and heartbeat.** Chat and WebUI reminders remember the
  persona, language, audience and delivery route that created them, including supported
  threads. They run in an isolated session after a restart or persona switch. WebUI labels
  proactive replies with their author. Existing jobs without a saved origin keep their
  previous behavior. Each heartbeat selects its private destination once and reads the
  persona's `HEARTBEAT.md`, falling back to the workspace file when the persona file is absent.
- **Persistent scene history.** A successful `/scene` records the request, persona, caption
  and generated file in persistent conversations. The picture survives a WebUI refresh and
  the next turn can refer to it. Temporary chats keep scene exchanges off disk.
- **Visible, correctable local memory.** In private chats, `/memory inspect` shows the local
  fact fragments supplied to the model. Use `/memory list [tag]`, `/memory replace <id> <fact>`
  or `/memory forget <id>` to manage the active persona's facts. Corrections affect future
  recall. Transcripts, Git history and independently synced Mem0 records retain their own histories.

### Changed

- **Channel capabilities.** Companion Doctor, WebUI, Admin and voice delivery share the same
  persona and channel format rules. They distinguish transcription, synthesized replies and
  image delivery. QQ requires SILK output; an Edge persona produces MP3. The configuration
  views flag known missing settings without contacting the provider.
- **Private and group audiences.** Group turns retain persona identity and their own conversation
  history. Private profile layers, local facts and shared Mem0 reads and writes are excluded.
  Group compaction preserves its archive without adding to private persona memory. A proactive
  reply from a previous persona remains visible without becoming the new persona's own speech.

### Fixed

- **Dream and version history.** Dream edits a private snapshot and checks the live files and
  cursor before publishing. Interrupted, conflicting or failed publications preserve existing
  edits for retry. Named personas get independent Git history; restoring the first addition
  of a tracked file removes it. Skill proposals from named personas reach the root approval
  queue, with collision checks and support for proposals left in older persona directories.
- **SQLite recall and archives.** After an exact miss, Chinese and mixed-language chat questions
  can retrieve relevant facts across ordinary punctuation and whitespace. English terms and
  numbers remain constraints. Index rebuilds replace facts and FTS rows in one transaction.
  Markdown headings stay with their facts. Archive search handles UTC ordering, Chinese
  substrings and literal file filters consistently across SQLite and JSONL.
- **December 11 upstream updates.** Streamed tool calls retain their identity when providers
  reuse indexes. Truncated tool batches require a complete reissue before execution. JSONL
  readers handle a leading UTF-8 BOM, archive retries preserve Unicode separators, and URL
  checks cover additional special addresses and ambiguous proxy hostnames. WebUI preserves
  IME confirmation. Local memory lookup and its file fallback use bounded background workers.
- **December 21 upstream updates.** Subjectless mail respects the auto-reply setting. Feishu
  retries unconfirmed delivery parts. Cron validates stored booleans and reachable schedules,
  and records scheduled Dream failures while continuing with other personas. MCP preserves
  structured-only output, Responses streams tolerate non-object frames, and merged messages
  preserve whitespace. Environment proxy exemptions use DNS-pinned direct fetches. Prompt
  builds reuse skill reads, and local SVG files are available as text or file references.

## [0.1.14] - 2026-12-01

### Fixed

- Status-only HTTP apps render the HTML status page without a workspace. Bearer authentication
  still applies when configured.
- One-shot `hahobot agent -m` prints the `/stop` acknowledgement and returns the final reply when
  the model calls the `message` tool without an outbound receiver. Manual session compaction
  also runs without an outbound channel queue.
- New WebUI conversations wait for a workspace switch before checking the form's workspace.
  Persona switches schedule background archive enrichment only after the new session has
  been saved.
- Telegram and Slack add acknowledgement reactions only to accepted messages. Telegram
  button interactions preserve the user's language in overload feedback. Discord and Matrix
  keep the previous turn's typing or reaction state when declining an overloaded message.

### Changed

- The default ordinary inbound limit is 1,000 waiting messages overall and 32 per logical
  session. `/stop` has 16 separate slots, one per session. `/status` and `/restart` share
  another 16 slots, up to two per session. Accepted messages retain FIFO order.

## [0.1.13] - 2026-12-01

### Fixed

- **Workspace switching and session history.** Admitted turns, background writes and queued
  channel deliveries finish in their original workspace before a switch. WebUI clear, delete,
  fork and save-copy operations wait for accepted replies. Stale browser views and subagent
  completions cannot write into a replacement conversation.
- **Recoverable archives.** Before trimming a persistent transcript or advancing its cursor,
  Hahobot reads the privacy-filtered batch back through the archive index. A failed write
  preserves the original messages. Retrying the same batch after a restart reuses its archive,
  summary and facts.
- **Standalone SDK and HTTP delivery.** Tool progress no longer fills an unconsumed channel
  queue in the SDK, OpenAI-compatible API or A2A server. The SDK accepts a per-run
  `on_progress` observer and an optional `on_outbound` receiver for proactive messages.
  Without a receiver the `message` tool reports the delivery error and the caller can still
  receive the final reply.

### Changed

- **Inbound overload.** The gateway's default limit of 1,000 waiting messages includes turns
  waiting for session locks or execution slots. Interactive channels can decline excess work
  and send a busy notice. An exact `/stop` has a reserved slot. Internal publishers and
  committed email batches continue to wait for capacity.
- **Process restarts.** Gateway `/restart` and successful chat updates now use the same shutdown
  procedure as an Admin restart. Interactive CLI restores its terminal before replacing the
  process. The SDK, standalone HTTP/A2A server and one-shot CLI leave mutating updates and
  restarts to their host. `/update check` remains available in those entry points.

## [0.1.12] - 2026-11-30

### Security

- Check sender authorization before channel downloads, transcription and typing feedback. Local
  outbound attachments are served from `<workspace>/out`. The WhatsApp bridge validates group
  senders and uses the patched Baileys `7.0.0-rc12`.
- Protect Admin and WebUI forms with CSRF tokens, validate WebSocket origins, and bound multipart
  audio uploads and external attachment downloads. Config and credential saves use atomic
  replacement and restrict POSIX permissions to the owner.
- Remove private text from newly persisted messages and checkpoints. Existing transcripts are
  retained as written.

### Fixed

- Give each channel instance its own outbound capacity and retry queue. Gateway restarts bound
  each shutdown step so a stalled component cannot prevent process replacement.
- Isolate nested and concurrent tool calls by session. Idle compaction rechecks the transcript
  under the turn lock, and Dream uses the active persona's memory.
- Preserve visible text on filtered model responses and avoid retrying a streamed request after
  output has been delivered. The SDK and HTTP API return per-call results, and A2A clients can
  query and cancel in-flight tasks.
- Discover every MCP tool-list page, preserve pending cron intervals across restarts, and keep
  a one-shot schedule when it changes during execution. Mixed-script memory queries and UTC
  date filters work with existing local indexes.

### Changed

- Python installations can select Discord, Feishu, DingTalk, QQ and MoChat through their channel
  extras, for example `hahobot-ai[discord]`. The shared Docker image includes those SDKs.
- Compose deployments using bubblewrap must include `docker-compose.bwrap.yml`. A separately
  managed WhatsApp bridge serving a custom workspace uses `BRIDGE_MEDIA_ROOTS` to locate its
  delivery directory.

## [0.1.11] - 2026-09-03

### Fixed
- **Channel resilience:** supervise stale Telegram long polling with bounded reconnects and make
  outbound sends wait briefly for channel readiness, honor startup flood limits, bound teardown, and
  redact dependency/error credentials while joining each complete supervisor before restart; use
  UIDVALIDITY-aware stable IMAP UIDs and header-first filtering with bounded socket I/O, strict
  sender/authentication parsing, and cancellation-safe serialized poll shutdown so rejected email
  never downloads message bodies or attachments and committed mail is not lost during stop/restart.
- **Bounded recovery and search:** cap provider retry hints at 60 seconds, let standard provider
  pools fail over on excessive delays, and move recursive glob/grep scans off the event loop with
  path, time, symlink, special-file, regex-backtracking, and four-worker concurrency boundaries.
- **Process and repository safety:** terminate complete shell child trees on POSIX and Windows, and
  stage same-size GitStore changes even when coarse filesystem timestamps are unchanged.

### Security
- **Private web fetches:** keep credential-bearing URLs and redirect chains away from third-party
  Jina delegation, validate direct redirects hop by hop, and redact fetch failures to URL origins.

## [0.1.10] - 2026-08-13

### Added
- **Recoverable WebUI conversations:** add bounded temporary chats, explicit save-copy
  transitions, unknown slash-command correction, and session-scoped recovery of active turns after
  reconnecting.

### Fixed
- **Tool and file safety:** bound shell output while it is being read, reject identical file-edit
  replacements before I/O, and reject non-finite numeric tool arguments after schema-driven casts.
- **Channel and credential isolation:** keep Matrix thread replies in root-event sessions, pass
  configured provider credentials directly to their clients, and run ClawHub's `npx` child with a
  minimal environment plus a private owner-only npm cache.
- **Built-in skill portability:** make the weather workflow scope-aware and portable across Unix
  shells and Windows PowerShell.

### Changed
- **Audited upstream parity:** record the latest nanobot behavior adaptations while retaining
  Hahobot's server-rendered WebUI and workspace-scoped skill architecture.

## [0.1.9] - 2026-07-30

### Fixed
- **Mem0 delivery hardening:** preserve durable shared-memory delivery and recovery behavior across
  construction, shutdown, and retry boundaries.
- **Version reporting:** prefer the adjacent source-tree `pyproject.toml` version over stale
  installed metadata, while retaining a packaged fallback for installed wheels.

## [0.1.8] - 2026-07-28

### Added
- **Explicit Mem0 backfill:** preview and migrate eligible pre-Mem0 local memory
  with `hahobot memory shared backfill`, including `--dry-run`, `--persona`,
  `--json`, and explicit `--force` resend support.
- **Durable migration receipts:** queue every candidate before delivery, retain
  offline work in the existing SQLite outbox, and skip unchanged acknowledged
  content on ordinary reruns.
- **Review-first migration surfaces:** expose the same backfill through a
  configuration-gated `/memory backfill preview|confirm` chat command and an
  authenticated Admin “Preview migration → Confirm sync” page. Confirmations
  are short-lived and invalidated when eligible candidate data or Mem0 routing changes.
- **Shell execution approval:** add hot-reloadable `always`, `model` (default),
  and `allow` confirmation modes, with chat/session/sender-scoped `/approve` and
  `/approve all` commands for short-lived pending exec requests. Approval never
  bypasses the existing command, network, workspace, or sandbox guards.

### Security
- **Conservative memory routing:** send only the default user profile to the
  Hermes-visible public namespace; keep collaboration insights and long-term
  memory persona-private, remove `<private>` content, and reject source-file
  symlinks that escape the active workspace.

## [0.1.7] - 2026-07-28

### Fixed
- **Mem0 SQLite startup concurrency:** read the local snapshot before scheduling
  its background refresh, retry first-use WAL mode upgrades that lose a
  cross-thread or cross-process lock race, and always close connections when
  SQLite PRAGMA initialization fails.

## [0.1.6] - 2026-07-28

### Added
- **Layered Mem0 synchronization:** optionally share a Hermes-compatible public
  memory namespace across devices while keeping separate persona-private Mem0
  namespaces. Local Markdown and SQLite memory remain authoritative and provide
  the offline fallback.
- **Durable shared-memory delivery:** queue Mem0 writes in SQLite, retain offline
  recall snapshots, and expose hot-reloadable `memory.shared.*` settings in the
  built-in admin UI.

### Fixed
- **Shared-memory privacy and reliability:** route
  `<persona-private>...</persona-private>` content only to the active persona,
  strip private content and transport identifiers from public writes, reject
  namespace collisions, fail closed on malformed privacy markers, and preserve
  cached recall when Mem0 returns a potentially truncated 1,000-row refresh.
- **SQLite index stability:** avoid reapplying WAL mode on every read-only memory
  lookup, so reusing an unchanged FTS index no longer mutates its database file.
- **Upstream compatibility:** harden channel delivery retries and streaming,
  preserve legacy runtime entry points, and keep upstream parity records split
  into a compact current ledger plus archived audit history.

## [0.1.5] - 2026-07-21

### Added
- **Apple-inspired gateway UI:** unified the WebUI, admin, and status surfaces
  with restrained translucent materials, responsive navigation, compact language
  dropdowns, cross-surface links, and reduced-motion-aware page transitions.

### Fixed
- **Runtime hardening:** validate each top-level shell segment against exec
  allowlists, load legacy cron records defensively, bound the in-memory session
  cache, prevent non-positive message split loops, and align Kimi K2.5/K2.6
  temperature handling with Moonshot's thinking-mode contract.

## [0.1.4] - 2026-07-17

### Added
- **Restart-aware admin config:** restart-required fields are compared with the
  current process startup baseline and listed by path after a save. Gateway
  changes can restart the current process from the authenticated admin page,
  while `api.*` and `a2a.*` changes show the separate `hahobot serve` command.

### Changed
- **Web UI and admin polish:** refined press, hover, focus, tooltip, typing, and
  recording motion; improved mobile composer layout and status-page typography;
  and added reduced-motion, reduced-transparency, and high-contrast handling.

## [0.1.3] - 2026-07-08

### Fixed
- **CLI interactive streaming:** streamed assistant replies no longer leak raw
  terminal control codes (`\x1b[2K`, `\x1b[?25l`, …) as literal `?[2K` text. In the
  prompt_toolkit REPL, `StreamRenderer` now buffers deltas and renders once through
  the prompt_toolkit-safe path instead of driving Rich `Live` directly on stdout.
  Single-message mode (`hahobot agent -m …`) keeps its live animation unchanged.
- **Memory history read:** `MemoryStore._read_last_entry` no longer crashes with
  `UnicodeDecodeError` when the 4096-byte tail read starts mid-character in
  non-ASCII (`ensure_ascii=False`) history, which had crashed consolidation.

## [0.1.2] - 2026-07-07

### Fixed
- Providers/MCP upstream parity sync: Anthropic thinking passthrough, GitHub
  Copilot token refresh, and MCP tool-name length handling.

## [0.1.1] - 2026-07-07

### Added
- OpenClaw-compatible per-skill config and an `openclaw` CLI alias.
- Web UI: delete conversations, immediate processing indicator, and live
  working-checkpoint streaming during a turn.
- Admin: tabbed config sections, add-provider-by-type, and a model picker that
  fetches a provider's `/models` list with a provider dropdown.

## [0.1.0] - 2026-07-07

- Initial tagged release of Hahobot, the workspace-first local agent runtime
  (CLI agent, multi-channel gateway, OpenAI-compatible API).

[0.1.15]: https://github.com/HuaGCS/Hahobot/compare/v0.1.14...v0.1.15
[0.1.14]: https://github.com/HuaGCS/Hahobot/compare/v0.1.13...v0.1.14
[0.1.13]: https://github.com/HuaGCS/Hahobot/compare/v0.1.12...v0.1.13
[0.1.12]: https://github.com/HuaGCS/Hahobot/compare/v0.1.11...v0.1.12
[0.1.11]: https://github.com/HuaGCS/Hahobot/compare/v0.1.10...v0.1.11
[0.1.10]: https://github.com/HuaGCS/Hahobot/compare/v0.1.9...v0.1.10
[0.1.9]: https://github.com/HuaGCS/Hahobot/compare/v0.1.8...v0.1.9
[0.1.8]: https://github.com/HuaGCS/Hahobot/compare/v0.1.7...v0.1.8
[0.1.7]: https://github.com/HuaGCS/Hahobot/compare/v0.1.6...v0.1.7
[0.1.6]: https://github.com/HuaGCS/Hahobot/compare/v0.1.5...v0.1.6
[0.1.5]: https://github.com/HuaGCS/Hahobot/compare/v0.1.4...v0.1.5
[0.1.4]: https://github.com/HuaGCS/Hahobot/compare/v0.1.3...v0.1.4
[0.1.3]: https://github.com/HuaGCS/Hahobot/compare/v0.1.2...v0.1.3
[0.1.2]: https://github.com/HuaGCS/Hahobot/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/HuaGCS/Hahobot/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/HuaGCS/Hahobot/releases/tag/v0.1.0
